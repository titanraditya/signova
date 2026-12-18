"""Signova watch (glove) data: BLE protocol v1, serial CSV, sequence tracking, pose calibration.

Source of truth for the byte layout: firmware/signova_watch/protocol.h (see its README §6).
Conventions as in rotations.py: quaternions (w, x, y, z), body -> world, world Z up.
The watch quaternions are absolute with an arbitrary yaw; `PoseCalibration` turns them into the
contract features (q_palm in W, calibrated q_rel, palm gyro, palm linear acceleration).
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field

import numpy as np

from signova.rotations import FINGERS, SENSORS, flexion_deg, quat_conj, quat_mul, quat_normalize, quat_to_matrix

# ---------------------------------------------------------------- GATT
SVC_UUID = "53494e4f-5641-4f00-8000-000000000100"
CMD_UUID = "53494e4f-5641-4f00-8000-000000000101"
FRAME_UUID = "53494e4f-5641-4f00-8000-000000000102"
EVENT_UUID = "53494e4f-5641-4f00-8000-000000000103"
NAMES = {"R": "Signova-R", "L": "Signova-L"}

# ---------------------------------------------------------------- codes
CMD_HELLO, CMD_PING, CMD_GET_STATUS, CMD_STREAM_START, CMD_STREAM_STOP, CMD_GYRO_CAL, CMD_SET_TIME = range(1, 8)
CMD_DISPLAY_TEXT, CMD_PLAY, CMD_AUDIO_STOP, CMD_SET_VOLUME = 0x20, 0x30, 0x31, 0x32
EV_ACK, EV_STATUS, EV_BUTTON, EV_AUDIO, EV_HELLO, EV_PONG, EV_GYRO_CAL = range(0x81, 0x88)
ACK_TEXT = {0: "OK", 1: "parameter salah", 2: "state salah", 3: "tidak didukung", 4: "MTU kurang",
            5: "perintah tak dikenal", 6: "antrean penuh", 7: "belum subscribe"}
CAL_TEXT = {0: "OK", 1: "tangan bergerak", 2: "tidak ada sensor"}
AUDIO_TEXT = {1: "mulai", 2: "selesai", 3: "error", 4: "dihentikan"}
AUDIO_REASON = {1: "DFPlayer sibuk", 2: "DFPlayer tidur", 3: "galat serial", 4: "galat checksum",
                5: "trek di luar jumlah file", 6: "file tidak ada (harus MP3/0001.mp3)", 7: "galat sisip",
                8: "kartu SD gagal dibaca", 9: "DFPlayer tidur", 20: "DFPlayer tidak menjawab (daya/kabel)",
                21: "tidak mulai memutar", 22: "batas waktu"}

FF_GYRO_BIAS_OK, FF_FUSION_DMP, FF_CALIBRATING, FF_SENSOR_RESET = 1, 2, 4, 8
QUAT_UNITS, GYRO_UNITS, ACC_UNITS = 16384.0, 500.0, 100.0
GRAVITY = 9.80665
PKT_FRAME = 0x10
FRAME_SIZE = 70
_FRAME = struct.Struct("<BBHI24h3h3hBB")
assert _FRAME.size == FRAME_SIZE


@dataclass
class Frame:
    seq: int
    t_us: int
    flags: int
    q: np.ndarray        # (6, 4) palm, thumb, index, middle, ring, pinky; zeros where invalid
    gyro: np.ndarray     # (3,) rad/s, palm sensor frame
    acc: np.ndarray      # (3,) m/s^2 incl. gravity, palm sensor frame
    ok_mask: int

    def ok(self, i: int) -> bool:
        return bool(self.ok_mask >> i & 1)


def decode_frame(data: bytes) -> Frame:
    if len(data) != FRAME_SIZE or data[0] != PKT_FRAME:
        raise ValueError(f"bukan FramePkt ({len(data)} B, tipe 0x{data[0] if data else 0:02X})")
    v = _FRAME.unpack(data)
    q = np.array(v[4:28], dtype=float).reshape(6, 4) / QUAT_UNITS
    return Frame(seq=v[2], t_us=v[3], flags=v[1], q=q, gyro=np.array(v[28:31], float) / GYRO_UNITS,
                 acc=np.array(v[31:34], float) / ACC_UNITS, ok_mask=v[34])


def encode_cmd(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    return bytes([cmd & 0xFF, seq & 0xFF]) + payload


def set_time_payload(epoch_s: int | None = None, tz_min: int | None = None) -> bytes:
    if epoch_s is None:
        epoch_s = int(time.time())
    if tz_min is None:
        tz_min = -time.timezone // 60 if not time.localtime().tm_isdst else -time.altzone // 60
    return struct.pack("<Ih", epoch_s, tz_min)


def display_text_payload(text: str, prompt: bool = False) -> bytes:
    b = text.encode("utf-8")[:120]
    return bytes([1 if prompt else 0]) + b


def play_payload(ids: list[int], append: bool = False) -> bytes:
    return bytes([1 if append else 0, len(ids)]) + b"".join(struct.pack("<H", i) for i in ids)


def decode_event(data: bytes) -> dict:
    """EVENT notification -> dict with at least 'type' and 'seq'."""
    t, seq, p = data[0], data[1], data[2:]
    ev: dict = {"type": t, "seq": seq}
    if t == EV_ACK:
        ev.update(name="ACK", cmd=p[0], status=p[1], text=ACK_TEXT.get(p[1], str(p[1])))
    elif t == EV_STATUS:
        (side, fusion, ok_mask, state, mtu, _r, uptime, sent, nfail, overrun) = struct.unpack("<BBBBHHIIII", p[:24])
        ev.update(name="STATUS", side="R" if side else "L", fusion="DMP" if fusion else "Mahony", ok_mask=ok_mask,
                  streaming=bool(state & 1), bias_ok=bool(state & 2), calibrating=bool(state & 4),
                  time_set=bool(state & 8), playing=bool(state & 16), mtu=mtu, uptime_s=uptime,
                  frames_sent=sent, notify_fail=nfail, sample_overrun=overrun)
    elif t == EV_BUTTON:
        ev.update(name="BUTTON", button=p[0], kind="tahan" if p[1] == 2 else "tekan")
    elif t == EV_AUDIO:
        reason = p[3] if len(p) > 3 else 0
        ev.update(name="AUDIO", state=AUDIO_TEXT.get(p[0], str(p[0])), track=p[1] | p[2] << 8, reason=reason,
                  reason_text=AUDIO_REASON.get(reason, "" if reason == 0 else str(reason)))
    elif t == EV_HELLO:
        (ver, side, fmaj, fmin, fusion, n, rate, caps, gu, au, accfs, minmtu) = struct.unpack("<BBBBBBHHHHBB", p[:16])
        ev.update(name="HELLO", proto=ver, side="R" if side else "L", fw=f"{fmaj}.{fmin}",
                  fusion="DMP" if fusion else "Mahony", n_sensors=n, rate_hz=rate, caps=caps,
                  gyro_units=gu, acc_units=au, acc_fs_g=accfs, min_mtu=minmtu)
    elif t == EV_PONG:
        ev.update(name="PONG", t_us=struct.unpack("<I", p[:4])[0])
    elif t == EV_GYRO_CAL:
        ev.update(name="GYRO_CAL", result=p[0], text=CAL_TEXT.get(p[0], str(p[0])), ok_mask=p[1])
    else:
        ev.update(name=f"0x{t:02X}")
    return ev


# ---------------------------------------------------------------- left watch -> right-hand convention
_Q_MIRROR = np.array([1.0, -1.0, 1.0, -1.0])


def mirror_frame(f: Frame) -> Frame:
    """Left watch frame -> the frame a right watch on the mirror-image hand would send.

    The left watch builds its sensor frames like the right one (X along the bone, Z out of the back of the hand,
    Y = Z x X, which points towards the little finger on a left hand). Reflecting the world and the body in their
    Y axes (as the training data mirrors a left hand: camera x flip = world Y) gives R' = M R M, M = diag(1, -1, 1):
    quaternion (w, -x, y, -z), angular velocity (pseudovector) -M w = (-x, y, -z), acceleration M a = (x, -y, z).
    Invalid (all-zero) quaternions stay zero."""
    return Frame(seq=f.seq, t_us=f.t_us, flags=f.flags, q=np.asarray(f.q, float) * _Q_MIRROR,
                 gyro=np.asarray(f.gyro, float) * [-1.0, 1.0, -1.0], acc=np.asarray(f.acc, float) * [1.0, -1.0, 1.0],
                 ok_mask=f.ok_mask)


# ---------------------------------------------------------------- serial CSV (contract Fase 4 line)
SERIAL_COLUMNS = (["seq"] + [f"{s}_{c}" for s in SENSORS for c in "wxyz"]
                  + ["gyro_x", "gyro_y", "gyro_z", "acc_x", "acc_y", "acc_z"])


def parse_serial_line(line: str) -> Frame | None:
    """`seq,palm_w,...,pinky_z,gyro_x..z,acc_x..z` -> Frame (t_us = 0; quaternion all-zero = invalid).
    Log lines (starting with '[' or anything not numeric) return None."""
    parts = line.strip().split(",")
    if len(parts) != len(SERIAL_COLUMNS) or not parts[0].isdigit():
        return None
    try:
        v = np.array([float(x) for x in parts[1:]])
    except ValueError:
        return None
    q = v[:24].reshape(6, 4)
    ok = sum(1 << i for i in range(6) if np.abs(q[i]).sum() > 0.5)
    return Frame(seq=int(parts[0]), t_us=0, flags=0, q=q, gyro=v[24:27], acc=v[27:30], ok_mask=ok)


# ---------------------------------------------------------------- sequence tracking
@dataclass
class SeqTracker:
    """Counts received / lost frames from the u16 sequence number."""
    received: int = 0
    lost: int = 0
    last: int | None = None
    resets: int = 0

    def update(self, seq: int) -> int:
        """Returns the number of frames lost just before this one."""
        lost = 0
        if self.last is not None:
            d = (seq - self.last) & 0xFFFF
            if d == 0 or d > 0x8000:      # duplicate or restart (watch rebooted)
                self.resets += 1
            else:
                lost = d - 1
        self.last = seq
        self.received += 1
        self.lost += lost
        return lost


# ---------------------------------------------------------------- pose calibration
def _yaw_quat(q: np.ndarray) -> np.ndarray:
    """Heading part of q (rotation about world Z that points the sensor X axis like q does)."""
    w, x, y, z = q
    fx = 1 - 2 * (y * y + z * z)          # world coordinates of the body X axis
    fy = 2 * (x * y + w * z)
    psi = np.arctan2(fy, fx)
    return np.array([np.cos(psi / 2), 0.0, 0.0, np.sin(psi / 2)])


def _twist_z(q: np.ndarray) -> np.ndarray:
    """Rotation about world Z contained in q (swing-twist decomposition)."""
    w, z = q[0], q[3]
    n = np.hypot(w, z)
    return np.array([1.0, 0, 0, 0]) if n < 1e-9 else np.array([w / n, 0.0, 0.0, z / n])


def average_quat(qs: np.ndarray) -> np.ndarray:
    """Mean of nearby unit quaternions (sign-aligned sum, normalised)."""
    qs = np.asarray(qs, float)
    ref = qs[0]
    s = np.where((qs @ ref)[:, None] < 0, -qs, qs).sum(axis=0)
    return quat_normalize(s)


@dataclass
class PoseCalibration:
    """Calibration pose = hand flat, palm down, fingers forward (CLAUDE.md).

    Every sensor's fusion has its OWN arbitrary heading (yaw about world Z: no magnetometer). In the flat pose
    a heading difference between palm and finger looks like a sideways finger offset and would be absorbed by
    q_rel_ref - but once the hand turns (e.g. thumb side up) world Z becomes the finger's hinge axis and the same
    difference appears as a fake bend (measured on the real glove 2026-12-14: -85 deg with straight fingers).
    So each finger is first brought to the palm's heading:

    yaw_i     = rotation about world Z that aligns finger i's heading to the palm (from the calibration pose)
    q_palm_W  = yaw_ref^-1 ⊗ q_palm                  (heading removed; tilt stays gravity-true)
    q_rel     = q_palm^-1 ⊗ (yaw_i ⊗ q_finger)
    q_rel_cal = q_rel_ref^-1 ⊗ q_rel                (identity in the calibration pose)
    acc_lin   = acc - R(q_palm)^T (0, 0, g)
    """
    yaw_ref: np.ndarray = field(default_factory=lambda: np.array([1.0, 0, 0, 0]))
    rel_ref: dict = field(default_factory=dict)
    finger_yaw: dict = field(default_factory=dict)
    done: bool = False
    # Heading-drift tracking (see track()): fingers can bend a lot but spread sideways only ~20 deg, so a finger
    # that keeps pointing sideways while the palm is level is drifting; its heading is pulled back slowly.
    drift_tau: float = 5.0            # s; 0 disables
    drift_level: float = 0.85         # |palm Z . world Z| needed (palm roughly level, up or down)
    drift_fingers: tuple = ("index", "middle", "ring", "pinky")   # the thumb really moves sideways a lot
    # "hinge" (2026-12-17): track the finger's hinge axis (sensor Y) instead of its X axis. The hinge does not move
    # when the finger bends, so folded fingers (ring / pinky in most letters) are tracked too, and with the palm
    # vertical as long as the palm Y axis is not (`hinge_vertical`); default since 2026-12-17 (real sessions: ring
    # 67 -> 43 deg, pinky 48 -> 40 deg between sessions). "level" = the original rule.
    drift_mode: str = "hinge"
    hinge_vertical: float = 0.87      # |palm Y . world Z| above this: heading unobservable from the hinge

    @classmethod
    def from_frames(cls, frames: list[Frame]) -> "PoseCalibration":
        good = [f for f in frames if f.ok_mask & 0x3F == 0x3F]
        if not good:
            raise ValueError("tidak ada frame dengan 6 sensor valid untuk kalibrasi")
        q = np.stack([f.q for f in good])                       # (n, 6, 4)
        palm = average_quat(q[:, 0])
        rel_ref, finger_yaw = {}, {}
        for i, name in enumerate(FINGERS, start=1):
            finger = average_quat(q[:, i])
            finger_yaw[name] = _twist_z(quat_mul(palm, quat_conj(finger)))
            aligned = quat_mul(finger_yaw[name], q[:, i])
            rel_ref[name] = average_quat(quat_mul(quat_conj(q[:, 0]), aligned))
        return cls(yaw_ref=_yaw_quat(palm), rel_ref=rel_ref, finger_yaw=finger_yaw, done=True)

    def apply(self, f: Frame) -> dict:
        palm = quat_normalize(f.q[0])
        out = {"q_palm": quat_mul(quat_conj(self.yaw_ref), palm), "gyro": f.gyro.copy()}
        w, x, y, z = palm
        up_body = np.array([2 * (x * z - w * y), 2 * (w * x + y * z), w * w - x * x - y * y + z * z])
        out["acc_lin"] = f.acc - GRAVITY * up_body
        ident = np.array([1.0, 0, 0, 0])
        for i, name in enumerate(FINGERS, start=1):
            finger = quat_mul(self.finger_yaw.get(name, ident), quat_normalize(f.q[i])) if f.ok(i) else palm
            rel = quat_mul(quat_conj(palm), finger)
            out[name] = quat_mul(quat_conj(self.rel_ref.get(name, ident)), rel)
        return out

    def track(self, f: Frame, dt: float) -> None:
        """Pull each finger's heading towards the palm while the palm is level (world Z = palm Z axis):
        then a sideways deviation of the finger (rotation about the palm normal) is mostly heading drift."""
        if self.drift_tau <= 0 or not f.ok(0) or dt <= 0:
            return
        if self.drift_mode == "hinge":
            return self._track_hinge(f, dt)
        palm = quat_normalize(f.q[0])
        w, x, y, z = palm
        palm_z_up = w * w - x * x - y * y + z * z          # world-z component of the palm Z axis
        if abs(palm_z_up) < self.drift_level:
            return
        k = min(1.0, dt / self.drift_tau)
        cal = self.apply(f)
        ident = np.array([1.0, 0, 0, 0])
        for i, name in enumerate(FINGERS, start=1):
            if name not in self.drift_fingers or not f.ok(i):
                continue
            xr = quat_to_matrix(cal[name])[:, 0]           # finger X axis in the palm frame
            h = np.hypot(xr[0], xr[1])
            if h < 0.5:                                    # finger bent towards vertical: sideways angle undefined
                continue
            side = np.arctan2(xr[1], xr[0])                # rotation about the palm normal
            corr = -side * k * np.sign(palm_z_up)          # palm up: palm Z = -world Z
            rz = np.array([np.cos(corr / 2), 0.0, 0.0, np.sin(corr / 2)])
            self.finger_yaw[name] = quat_normalize(quat_mul(rz, self.finger_yaw.get(name, ident)))

    def _track_hinge(self, f: Frame, dt: float) -> None:
        """Rotate each finger's heading (about world Z) so that its hinge axis lines up with the palm's Y axis,
        seen around world Z (expressed in the palm frame: `up`). Bending does not move the hinge; heading drift
        and sideways spread do."""
        palm = quat_normalize(f.q[0])
        w, x, y, z = palm
        up = np.array([2 * (x * z - w * y), 2 * (w * x + y * z), w * w - x * x - y * y + z * z])
        if abs(up[1]) > self.hinge_vertical:
            return
        ey = np.array([0.0, 1.0, 0.0])
        b = ey - up[1] * up
        k = min(1.0, dt / self.drift_tau)
        cal = self.apply(f)
        ident = np.array([1.0, 0, 0, 0])
        for i, name in enumerate(FINGERS, start=1):
            if name not in self.drift_fingers or not f.ok(i):
                continue
            yr = quat_to_matrix(cal[name])[:, 1]           # finger hinge axis in the palm frame
            a = yr - (yr @ up) * up
            if np.linalg.norm(a) < 0.5:                    # hinge close to vertical: no heading information
                continue
            corr = float(np.arctan2(up @ np.cross(a, b), a @ b)) * k
            rz = np.array([np.cos(corr / 2), 0.0, 0.0, np.sin(corr / 2)])
            self.finger_yaw[name] = quat_normalize(quat_mul(rz, self.finger_yaw.get(name, ident)))

    def flexion(self, f: Frame) -> dict:
        """Bend per finger in degrees (same definition as the virtual-IMU plots); NaN if the sensor is invalid."""
        cal = self.apply(f)
        return {n: (float(flexion_deg(cal[n])) if f.ok(i) and f.ok(0) else float("nan"))
                for i, n in enumerate(FINGERS, start=1)}

    def contract_row(self, f: Frame) -> np.ndarray:
        """30 values in CSV-schema order: palm_wxyz, 5 x finger q_rel_cal, gyro_xyz, acc_xyz (linear)."""
        cal = self.apply(f)
        parts = [cal["q_palm"]] + [cal[n] for n in FINGERS] + [cal["gyro"], cal["acc_lin"]]
        return np.concatenate(parts)


FINGER_LABEL = dict(zip(FINGERS, "JTEMK"))   # jempol, telunjuk, tengah, manis, kelingking


def mask_letters(mask: int) -> str:
    """'PJTTMK'-style: letter if the sensor is valid, '.' if not (palm, jempol, telunjuk, tengah, manis, kelingking)."""
    return "".join(c if mask >> i & 1 else "." for i, c in enumerate("PJTEMK"))


# ---------------------------------------------------------------- live monitor (shared by the tools)
# Pose-calibration quality (2026-12-17). The calibration defines "flat hand" for every finger angle of the session:
# letter recordings calibrated while the hand moved (or the left palm tilted 21-35 deg) shifted the same letter
# by 60-130 deg between sessions. GloveStream (recorder, realtime) only accepts a still, roughly flat window.
# Revised 2026-12-17 (users: "always refused as not still"): of 46 refused windows in the real sessions 36 failed
# on tilt, 20 of them with the hand perfectly still (gyro 0.01-0.04 rad/s) at 16-20 deg - the natural flat hand
# reads 9-20 deg with the palm sensor on the back of the hand. The calibration tilt does not enter the model
# features (q_rel is relative to the palm, gravity is read in the palm sensor frame), so the limit only catches
# gross mistakes now (25 deg). Gyro and finger motion use the 90th percentile: one twitch no longer fails a window.
CAL_LIMITS = {"tilt_deg": 25.0,          # palm normal vs gravity (palm sensor accelerometer)
              "gyro_max": 0.5,           # rad/s, palm, 90th percentile of the window
              "finger_motion_deg": 10.0}  # finger deviation (relative to the palm) from its mean, 90th percentile
CAL_CHECK_EVERY = 5                      # frames between two checks of the sliding calibration window (0.1 s)


def robust_max(values) -> float:
    """90th percentile, nearest rank (same in the app): ignores the top 10% (single-frame twitches / spikes)."""
    v = sorted(float(x) for x in values)
    return v[max(0, int(np.ceil(0.9 * len(v))) - 1)] if v else 0.0


def calibration_quality(frames: list[Frame]) -> dict:
    """Tilt of the palm from flat, palm rotation speed and finger motion over the calibration frames
    (`gyro_max` / `finger_motion_deg` = 90th percentile, see `robust_max`)."""
    good = [f for f in frames if f.ok_mask & 0x3F == 0x3F] or list(frames)
    acc = np.mean([f.acc for f in good], axis=0)
    n = float(np.linalg.norm(acc))
    tilt = float(np.degrees(np.arccos(np.clip(acc[2] / n, -1.0, 1.0)))) if n > 1e-6 else 180.0
    gyro = robust_max(np.linalg.norm(f.gyro) for f in good)
    q = np.stack([f.q for f in good])
    motion = 0.0
    for i in range(1, 6):
        rel = quat_mul(quat_conj(q[:, 0]), q[:, i])
        m = average_quat(rel)
        dots = np.clip(np.abs(rel @ m), -1.0, 1.0)
        motion = max(motion, robust_max(np.degrees(2 * np.arccos(dots))))
    return {"tilt_deg": tilt, "gyro_max": gyro, "finger_motion_deg": motion, "n": len(good)}


def calibration_problems(quality: dict, limits: dict) -> list[str]:
    """Human-readable reasons (Indonesian) why a calibration window fails `limits`; empty = acceptable."""
    out = []
    if quality["tilt_deg"] > limits["tilt_deg"]:
        out.append(f"telapak miring {quality['tilt_deg']:.0f} deg (maks {limits['tilt_deg']:.0f}): letakkan DATAR")
    if quality["gyro_max"] > limits["gyro_max"]:
        out.append(f"tangan bergerak ({quality['gyro_max']:.1f} rad/s): DIAM")
    if quality["finger_motion_deg"] > limits["finger_motion_deg"]:
        out.append(f"jari bergerak ({quality['finger_motion_deg']:.0f} deg): jari lurus & diam")
    return out


class GloveMonitor:
    """Per-watch bookkeeping: frame counting, pose calibration capture, flexion history, summary.

    Feed every frame with `on_frame(frame, t)` (t = PC time in seconds). `start_calibration(seconds)` starts a
    search: the last `seconds` of frames are checked every `CAL_CHECK_EVERY` frames and become the calibration as
    soon as they pass `cal_limits` (no limits: the first full window). While searching, `cal_hint` says what is
    still wrong; after `timeout` s without a good window the search stops (`cal_message` = GAGAL + reason).
    """

    def __init__(self, label: str = "", history_s: float = 10.0, rate_hz: float = 50.0, cal_limits: dict | None = None):
        self.label = label
        self.cal_limits = cal_limits      # None = accept any calibration window (viewer / check tools)
        self.cal_quality: dict | None = None
        self.cal_rejected = 0
        self.seq = SeqTracker()
        self.cal: PoseCalibration | None = None
        self._cal_n = 1                   # frames in the calibration window
        self._cal_timeout_n: int | None = None
        self._cal_seen = 0
        self._cal_frames: list[Frame] = []
        self.cal_hint: str | None = None             # while calibrating: why the current window is not good yet
        self.cal_message: str | None = None          # set when a calibration finished / failed
        n = int(history_s * rate_hz * 1.5)
        self.t_hist: list[float] = []
        self.flex_hist: dict[str, list[float]] = {f: [] for f in FINGERS}
        self._n_hist = n
        self.rate_hz = rate_hz
        self.flex_max = {f: float("-inf") for f in FINGERS}
        self.flex_min = {f: float("inf") for f in FINGERS}
        self.last: Frame | None = None
        self.first_t: float | None = None
        self.last_t: float | None = None
        self.max_gap_s = 0.0
        self.partial_frames = 0
        self._win_t0: float | None = None
        self._win_n = 0
        self.fps = 0.0

    def start_calibration(self, seconds: float = 1.0, timeout: float | None = None) -> None:
        self._cal_n = max(1, int(round(seconds * self.rate_hz)))
        self._cal_timeout_n = None if timeout is None else max(self._cal_n, int(round(timeout * self.rate_hz)))
        self._cal_seen = 0
        self._cal_frames = []
        self.cal_message = None
        self.cal_hint = None
        self._calibrating = True

    def _check_calibration(self) -> None:
        """One check of the sliding window: accept it, or keep searching with the reason in `cal_hint`."""
        self.cal_quality = calibration_quality(self._cal_frames)
        problems = calibration_problems(self.cal_quality, self.cal_limits) if self.cal_limits else []
        if not problems:
            try:
                cal = PoseCalibration.from_frames(self._cal_frames)
            except ValueError:
                problems = ["sensor tidak lengkap"]
        if problems:
            self.cal_rejected += 1
            self.cal_hint = "; ".join(problems)
            return
        self.cal = cal
        self._calibrating = False
        self.cal_hint = None
        self.cal_message = (f"kalibrasi pose OK ({len(self._cal_frames)} frame, miring "
                            f"{self.cal_quality['tilt_deg']:.0f} deg)")
        for k in self.flex_max:
            self.flex_max[k], self.flex_min[k] = float("-inf"), float("inf")

    @property
    def calibrating(self) -> bool:
        return getattr(self, "_calibrating", False)

    def on_frame(self, f: Frame, t: float) -> None:
        self._prev_t, self._last_t_frame = getattr(self, "_last_t_frame", None), t
        lost = self.seq.update(f.seq)
        if self.last_t is not None and lost:
            self.max_gap_s = max(self.max_gap_s, t - self.last_t)
        if self.first_t is None:
            self.first_t = t
        self.last_t = t
        self.last = f
        if f.ok_mask & 0x3F != 0x3F:
            self.partial_frames += 1
        # fps over ~1 s windows
        if self._win_t0 is None:
            self._win_t0, self._win_n = t, 0
        self._win_n += 1
        if t - self._win_t0 >= 1.0:
            self.fps = (self._win_n - 1) / (t - self._win_t0) if self._win_n > 1 else 0.0
            self._win_t0, self._win_n = t, 1
        # calibration: sliding window, checked every CAL_CHECK_EVERY frames
        if self.calibrating:
            self._cal_frames.append(f)
            self._cal_seen += 1
            if len(self._cal_frames) > self._cal_n:
                del self._cal_frames[0]
            if len(self._cal_frames) == self._cal_n and (self._cal_seen - self._cal_n) % CAL_CHECK_EVERY == 0:
                self._check_calibration()
            if self.calibrating and self._cal_timeout_n is not None and self._cal_seen >= self._cal_timeout_n:
                self._calibrating = False
                self.cal_message = "kalibrasi pose GAGAL: " + (self.cal_hint or "waktu habis")
        if self.cal is not None:
            if self._prev_t is not None:
                self.cal.track(f, min(0.1, t - self._prev_t))
            flex = self.cal.flexion(f)
            self.t_hist.append(t)
            for k, v in flex.items():
                self.flex_hist[k].append(v)
                if v == v:   # not NaN
                    self.flex_max[k] = max(self.flex_max[k], v)
                    self.flex_min[k] = min(self.flex_min[k], v)
            if len(self.t_hist) > self._n_hist:
                del self.t_hist[: -self._n_hist]
                for k in self.flex_hist:
                    del self.flex_hist[k][: -self._n_hist]

    def status_line(self) -> str:
        f = self.last
        if f is None:
            return f"[{self.label}] belum ada data"
        parts = [f"[{self.label}] {self.fps:4.1f} fps", f"hilang {self.seq.lost}", f"sensor {mask_letters(f.ok_mask)}"]
        if f.flags:
            fl = []
            if not f.flags & FF_GYRO_BIAS_OK:
                fl.append("bias-gyro-belum")
            if f.flags & FF_CALIBRATING:
                fl.append("kalibrasi-gyro")
            if f.flags & FF_FUSION_DMP:
                fl.append("DMP")
            if fl:
                parts.append(",".join(fl))
        elif f.t_us:   # BLE frame with flags == 0 -> bias not calibrated
            parts.append("bias-gyro-belum")
        if self.calibrating:
            parts.append("KALIBRASI POSE: tahan tangan datar & diam..." + (f" ({self.cal_hint})" if self.cal_hint else ""))
        elif self.cal is not None:
            flex = self.cal.flexion(f)
            parts.append("tekuk " + " ".join(f"{FINGER_LABEL[n]}{v:+4.0f}" if v == v else f"{FINGER_LABEL[n]}  --"
                                             for n, v in flex.items()))
            acc_lin = self.cal.apply(f)["acc_lin"]
            parts.append(f"|acc_lin| {np.linalg.norm(acc_lin):4.1f}")
        else:
            parts.append(f"|acc| {np.linalg.norm(f.acc):4.1f} |gyro| {np.linalg.norm(f.gyro):4.2f}")
        return "  ".join(parts)

    def summary(self) -> str:
        n, lost = self.seq.received, self.seq.lost
        dur = (self.last_t - self.first_t) if self.first_t is not None and self.last_t is not None else 0.0
        rate = (n - 1) / dur if dur > 0 and n > 1 else 0.0
        lines = [f"[{self.label}] {n} frame dalam {dur:.1f} s = {rate:.2f} fps; hilang {lost} "
                 f"({100.0 * lost / max(1, n + lost):.2f}%), celah terpanjang {self.max_gap_s * 1000:.0f} ms, "
                 f"frame dengan sensor tidak lengkap {self.partial_frames}, restart seq {self.seq.resets}"]
        if self.cal is not None:
            rng = "  ".join(f"{k} {self.flex_min[k]:+.0f}..{self.flex_max[k]:+.0f}" for k in FINGERS
                            if self.flex_max[k] > float("-inf"))
            lines.append(f"[{self.label}] rentang tekuk (derajat) sejak kalibrasi: {rng}")
        return "\n".join(lines)
