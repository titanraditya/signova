"""Logic of the guided watch check (tools/watch_check_gui.py): serial link, boot-log parsing,
"which sensor moved" (TCA channel order) and the axis-map derivation from three hand poses.

Everything here is GUI-free so it can be tested (tests/test_watch_check.py).
Slot = position in the firmware's current sensor order (palm, thumb, index, middle, ring, pinky as the
firmware believes them); the check finds which real hand part each slot is.
"""

from __future__ import annotations

import glob
import queue
import re
import threading
import time

import numpy as np

from signova.watch import Frame, parse_serial_line

PARTS = ("palm", "thumb", "index", "middle", "ring", "pinky")
PART_ID = {"palm": "telapak (palm)", "thumb": "jempol", "index": "telunjuk", "middle": "jari tengah",
           "ring": "jari manis", "pinky": "kelingking"}
AXES = "XYZ"


# ---------------------------------------------------------------- serial link
class SerialLink:
    """Background line reader for the watch's USB serial. Opening the port resets the board (ESP32-S3)."""

    def __init__(self, port: str, baud: int = 115200):
        import serial
        self.ser = serial.Serial()
        self.ser.port, self.ser.baudrate, self.ser.timeout, self.ser.write_timeout = port, baud, 0.1, 1.0
        self.ser.dtr = False
        self.ser.rts = False
        self.ser.open()
        self.lines: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self.alive = True
        self.csv_on = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        buf = b""
        while not self._stop.is_set():
            try:
                chunk = self.ser.read(4096)
            except Exception as e:   # unplugged
                self.lines.put((time.monotonic(), f"[TOOL] port terputus: {e}"))
                self.alive = False
                return
            if chunk:
                buf += chunk
                *done, buf = buf.split(b"\n")
                now = time.monotonic()
                for raw in done:
                    self.lines.put((now, raw.decode("utf-8", "replace").rstrip("\r")))

    def send(self, s: str) -> None:
        self.ser.write(s.encode())

    def set_csv(self, on: bool) -> None:
        if on != self.csv_on:
            self.send("s")
            self.csv_on = on

    def close(self) -> None:
        self._stop.set()
        try:
            if self.csv_on:
                self.send("s")
            self.ser.close()
        except Exception:
            pass


def find_port() -> str | None:
    ports = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
    return ports[0] if len(ports) == 1 else None


# ---------------------------------------------------------------- boot log
_IMU_RE = re.compile(r"^\[IMU\]\s+(\w+)\s+(?:TCA )?ch(\d+):\s+(OK|TIDAK ADA)")   # left watch (3 ESP): no "TCA"
_MAP_RE = re.compile(r"map ([+-][XYZ])([+-][XYZ])([+-][XYZ])")


class BootInfo:
    def __init__(self):
        self.side: str | None = None           # "R" / "L"
        self.slot_channel: dict[int, int] = {}
        self.slot_ok: dict[int, bool] = {}
        self.slot_map: dict[int, tuple[int, int, int]] = {}
        self.ready = False                     # BLE line seen = setup() finished
        self.fusion: str | None = None

    def feed(self, line: str) -> None:
        if line.startswith("[BOOT]"):
            self.side = "R" if "KANAN" in line else "L" if "KIRI" in line else None
            self.fusion = "DMP" if "DMP" in line else "Mahony"
            self.slot_channel.clear(); self.slot_ok.clear(); self.slot_map.clear(); self.ready = False
        m = _IMU_RE.match(line)
        if m and m.group(1) in PARTS:
            i = PARTS.index(m.group(1))
            self.slot_channel[i] = int(m.group(2))
            self.slot_ok[i] = m.group(3) == "OK"
            mm = _MAP_RE.search(line)
            if mm:
                self.slot_map[i] = tuple(code_from_text(t) for t in mm.groups())
        if line.startswith("[BLE] iklan"):
            self.ready = True

    def ok_count(self) -> int:
        return sum(self.slot_ok.values())


def code_from_text(t: str) -> int:
    return (1 if t[0] == "+" else -1) * (AXES.index(t[1]) + 1)


def code_text(c: int) -> str:
    return ("+" if c > 0 else "-") + AXES[abs(c) - 1]


# ---------------------------------------------------------------- which sensor moved
def motion_per_slot(frames: list[Frame]) -> np.ndarray:
    """Total rotation (degrees) of each slot's quaternion over the frames."""
    tot = np.zeros(6)
    for a, b in zip(frames, frames[1:]):
        for i in range(6):
            if a.ok(i) and b.ok(i):
                d = abs(float(np.dot(a.q[i], b.q[i])) / (np.linalg.norm(a.q[i]) * np.linalg.norm(b.q[i])))
                tot[i] += np.degrees(2 * np.arccos(min(1.0, d)))
    return tot


def pick_moving_slot(motion: np.ndarray, exclude: set[int]) -> tuple[int | None, float]:
    """Slot that moved most (not yet assigned) and how clearly: ratio to the runner-up."""
    cand = [(m, i) for i, m in enumerate(motion) if i not in exclude]
    if not cand:
        return None, 0.0
    cand.sort(reverse=True)
    best, i = cand[0]
    second = cand[1][0] if len(cand) > 1 else 0.0
    if best < 20.0:   # less than 20 degrees in total: the finger was not really moved
        return None, 0.0
    return i, best / max(second, 1e-6)


# ---------------------------------------------------------------- axis map from poses
def up_in_body(q: np.ndarray) -> np.ndarray:
    w, x, y, z = q / np.linalg.norm(q)
    return np.array([2 * (x * z - w * y), 2 * (w * x + y * z), w * w - x * x - y * y + z * z])


def mean_up(frames: list[Frame]) -> dict[int, np.ndarray]:
    out = {}
    for i in range(6):
        ups = [up_in_body(f.q[i]) for f in frames if f.ok(i)]
        if ups:
            u = np.mean(ups, axis=0)
            out[i] = u / np.linalg.norm(u)
    return out


def dominant(u: np.ndarray) -> tuple[int, float]:
    """(+-axis code 1..3, |component|) of the axis closest to u."""
    k = int(np.argmax(np.abs(u)))
    return (k + 1) * (1 if u[k] > 0 else -1), float(abs(u[k]))


def _vec(code: int) -> np.ndarray:
    v = np.zeros(3)
    v[abs(code) - 1] = 1.0 if code > 0 else -1.0
    return v


def derive_axis_map(up_a: np.ndarray, up_b: np.ndarray, up_c: np.ndarray | None) -> dict:
    """Contract axes of one sensor, in the sensor's CURRENT body axes, from three poses:
      A: hand flat, palm down, fingers forward  -> up = +Z
      B: fingers pointing to the floor          -> up = -X
      C: right hand thumb side up / left hand little-finger side up -> up = +Y  (check only)
    Returns codes (contract X, Y, Z) plus quality notes."""
    z, sz = dominant(up_a)
    xneg, sx = dominant(up_b)
    x = -xneg
    notes = []
    if abs(z) == abs(x):
        return {"ok": False, "codes": None, "notes": ["pose A dan B memberi sumbu yang sama: ulangi pose"]}
    yv = np.cross(_vec(z), _vec(x))
    y, _ = dominant(yv)
    if sz < 0.8:
        notes.append(f"pose A kurang tegak ({np.degrees(np.arccos(sz)):.0f} deg dari sumbu)")
    if sx < 0.8:
        notes.append(f"pose B kurang tegak ({np.degrees(np.arccos(sx)):.0f} deg dari sumbu)")
    c_ok = None
    if up_c is not None:
        yc, sy = dominant(up_c)
        c_ok = yc == y
        if not c_ok:
            notes.append(f"pose C tidak cocok (atas = {code_text(yc)}, seharusnya {code_text(y)})")
    return {"ok": True, "codes": (x, y, z), "check_c": c_ok, "notes": notes,
            "strength": (round(sx, 3), round(sz, 3))}


def compose(derived: tuple[int, int, int], current: tuple[int, int, int] = (1, 2, 3)) -> tuple[int, int, int]:
    """derived: contract axis -> current body axis; current: current body axis -> chip axis. Returns contract -> chip."""
    out = []
    for c in derived:
        cur = current[abs(c) - 1]
        out.append((1 if c > 0 else -1) * cur)
    return tuple(out)


def det_codes(codes) -> int:
    M = np.zeros((3, 3))
    for i, c in enumerate(codes):
        M[i, abs(c) - 1] = 1 if c > 0 else -1
    return int(round(np.linalg.det(M)))


# ---------------------------------------------------------------- result -> config.h
def config_snippet(part_slot: dict[str, int], boot: BootInfo, axis: dict[int, dict]) -> tuple[str, dict]:
    """part_slot: real hand part -> slot. Returns (config.h text, data)."""
    channels, rows, data = [], [], {}
    for part in PARTS:
        slot = part_slot.get(part)
        ch = boot.slot_channel.get(slot) if slot is not None else None
        res = axis.get(slot) if slot is not None else None
        codes = compose(res["codes"], boot.slot_map.get(slot, (1, 2, 3))) if res and res.get("ok") else None
        channels.append(ch)
        rows.append(codes)
        data[part] = {"slot": slot, "channel": ch, "axis_map": codes,
                      "notes": res.get("notes") if res else ["tidak diukur"]}
    ch_txt = ", ".join("?" if c is None else str(c) for c in channels)
    lines = [f"constexpr uint8_t SENSOR_TCA_CH[proto::N_SENSORS] = {{{ch_txt}}};",
             "constexpr sq::AxisMap AXIS_MAP[proto::N_SENSORS] = {"]
    for part, codes in zip(PARTS, rows):
        body = "?, ?, ?" if codes is None else ", ".join(str(c) for c in codes)
        lines.append(f"  {{{{{body}}}}},   // {part}")
    lines.append("};")
    return "\n".join(lines), data


# ---------------------------------------------------------------- accelerometer calibration (6 hand poses)
GRAVITY = 9.80665
# Hand poses with straight fingers: every sensor's axes then see +-g (the palm and finger sensors are parallel).
ACC_POSES = (
    ("Telapak ke BAWAH", "Tangan lurus ke depan, telapak menghadap ke BAWAH (seperti di meja), jari lurus rapat."),
    ("Telapak ke ATAS", "Balik tangan: telapak menghadap ke ATAS, jari lurus rapat."),
    ("Sisi JEMPOL ke atas", "Tangan lurus ke depan, miringkan sampai sisi JEMPOL di atas (telapak menghadap ke samping)."),
    ("Sisi KELINGKING ke atas", "Tangan lurus ke depan, miringkan ke arah lain sampai sisi KELINGKING di atas."),
    ("Jari menunjuk ke ATAS", "Angkat tangan, jari lurus menunjuk ke LANGIT-LANGIT."),
    ("Jari menunjuk ke BAWAH", "Turunkan tangan, jari lurus menunjuk ke LANTAI."),
)


def parse_raw_line(line: str):
    """'A,<18 accel>,<6 |gyro|>' -> (acc (6,3) chip m/s^2, gyro_norm (6,)) or None."""
    if not line.startswith("A,"):
        return None
    parts = line.split(",")[1:]
    if len(parts) != 24:
        return None
    try:
        v = np.array([float(x) for x in parts])
    except ValueError:
        return None
    return v[:18].reshape(6, 3), v[18:]


def still_mean(samples: list, gyro_max: float = 0.12, need: int = 25):
    """Mean accel over the most recent `need` samples if every sensor's |gyro| stayed below gyro_max; else None."""
    if len(samples) < need:
        return None
    win = samples[-need:]
    g = np.stack([s[1] for s in win])
    if np.nanmax(g) >= gyro_max:
        return None
    return np.mean(np.stack([s[0] for s in win]), axis=0)


def fit_accel(means: np.ndarray, g: float = GRAVITY) -> dict:
    """Offset + scale per axis from static readings (n,3):  a_cal = (a - offset) * scale,  |a_cal| = g.
    Returns offset, scale, rms error before/after (m/s^2), coverage per axis and ok/notes."""
    from scipy.optimize import least_squares
    m = np.asarray(means, float)
    before = float(np.sqrt(np.mean((np.linalg.norm(m, axis=1) - g) ** 2)))
    cover = [(float(m[:, k].max() / g), float(m[:, k].min() / g)) for k in range(3)]
    notes = []
    full = [hi > 0.5 and lo < -0.5 for hi, lo in cover]
    if len(m) < 6 or not all(full):
        notes.append("arah kurang lengkap: sumbu " + ",".join("XYZ"[k] for k in range(3) if not full[k]))
        return {"ok": False, "offset": [0.0] * 3, "scale": [1.0] * 3, "rms_before": before, "rms_after": before,
                "coverage": cover, "notes": notes}

    def res(p):
        return np.linalg.norm((m - p[:3]) * p[3:], axis=1) - g

    sol = least_squares(res, np.r_[np.zeros(3), np.ones(3)])
    off, sc = sol.x[:3], sol.x[3:]
    after = float(np.sqrt(np.mean(res(sol.x) ** 2)))
    ok = bool(np.all(np.abs(off) < 3.0) and np.all((sc > 0.7) & (sc < 1.3)) and after < 0.2)
    if not ok:
        notes.append(f"hasil tidak wajar (sisa galat {after:.2f} m/s2): ulangi pose")
    return {"ok": ok, "offset": [float(x) for x in off], "scale": [float(x) for x in sc], "rms_before": before,
            "rms_after": after, "coverage": cover, "notes": notes}


def acc_cal_command(ch: int, fit: dict) -> str:
    o, s = fit["offset"], fit["scale"]
    return f"K {ch} {o[0]:.4f} {o[1]:.4f} {o[2]:.4f} {s[0]:.5f} {s[1]:.5f} {s[2]:.5f}\n"


_AXIS_RE = re.compile(r"^\s+(\w+)\s+:\s+X\s+([-+\d.]+)\s+Y\s+([-+\d.]+)\s+Z\s+([-+\d.]+)")


def parse_axis_line(line: str):
    """'  palm   : X  +0.31  Y  +3.18  Z  +9.76   -> atas = +Z' -> ('palm', (x,y,z)) or None."""
    m = _AXIS_RE.match(line)
    if not m or m.group(1) not in PARTS:
        return None
    return m.group(1), np.array([float(m.group(i)) for i in (2, 3, 4)])
