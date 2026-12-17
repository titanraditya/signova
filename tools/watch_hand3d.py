"""Live 3D hand from the Signova watch ("motion capture" view).

    .venv/bin/python tools/watch_hand3d.py              # watch on USB (auto-detect port)
    .venv/bin/python tools/watch_hand3d.py --ble        # over Bluetooth (no cable)
    .venv/bin/python tools/watch_hand3d.py --demo       # synthetic motion, no watch needed
    .venv/bin/python tools/watch_hand3d.py --replay data/glove/raw/tes1.csv   # recording of watch_serial.py

At start: hold the hand FLAT (palm down, fingers straight forward) and still -> pose calibration.
Keys in the window: c = calibrate again, v = change view, q = quit.
Palm orientation and one segment per finger are measured; the other finger joints are estimated
(see signova/hand_model.py).
"""

from __future__ import annotations

import argparse
import asyncio
import queue
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402

from signova import hand_model as H  # noqa: E402
from signova import watch as W  # noqa: E402
from signova.rotations import FINGERS, quat_from_rotvec, quat_mul  # noqa: E402

BONES = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11), (11, 12),
         (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17)]
COLORS = {"thumb": "#e67e22", "index": "#2F7BFF", "middle": "#16a085", "ring": "#8e44ad", "pinky": "#c0392b",
          "palm": "#34495e"}
NAMES_ID = {"thumb": "jempol", "index": "telunjuk", "middle": "tengah", "ring": "manis", "pinky": "kelingking"}
VIEWS = [("dari belakang-samping (seperti melihat tangan sendiri)", 30, 215), ("dari samping", 10, 90),
         ("dari atas", 88, 180), ("dari depan (seperti lawan bicara)", 20, 0)]


def bone_color(a: int, b: int) -> str:
    for f, chain in H.CHAINS.items():
        if b in chain and (a in chain or a == 0):
            return COLORS[f]
    return COLORS["palm"]


# ---------------------------------------------------------------- frame sources -> queue of (t, Frame)
def usb_source(q: queue.Queue, stop: threading.Event, port: str | None) -> None:
    import watch_serial as S
    src = S.SerialSource(port or S.find_port())
    time.sleep(0.6)
    src.send("s")
    t0 = time.monotonic()
    try:
        for line in src.lines(stop):
            f = W.parse_serial_line(line)
            if f is not None:
                q.put((time.monotonic() - t0, f))
            elif line.startswith("[TOOL]"):
                q.put((None, line))
    finally:
        try:
            src.send("s")
        except Exception:
            pass
        src.close()


def replay_source(q: queue.Queue, stop: threading.Event, path: str) -> None:
    import watch_serial as S
    t0 = time.monotonic()
    for line in S.ReplaySource(path).lines(stop):
        f = W.parse_serial_line(line)
        if f is not None:
            q.put((time.monotonic() - t0, f))
    q.put((None, "[TOOL] rekaman selesai"))


def ble_source(q: queue.Queue, stop: threading.Event, side: str) -> None:
    import watch_ble as B

    class Link(B.WatchLink):
        def on_frame_bytes(self, data, t=None):
            try:
                q.put((self.now(), W.decode_frame(bytes(data))))
            except ValueError:
                pass

    async def run():
        found = await B.scan(5.0)
        t0 = time.monotonic()
        for dev, _rssi, s in sorted(found, key=lambda x: x[2] is None):
            if s not in (None, side):
                continue
            link = Link(s or "?", t0)
            await B.connect(link, dev, start=False)
            if link.side != side:
                await link.client.disconnect()
                continue
            await B.start_stream(link)
            q.put((None, f"[TOOL] tersambung Bluetooth ke {W.NAMES[side]}"))
            while not stop.is_set():
                await asyncio.sleep(0.2)
            await link.cmd(W.CMD_STREAM_STOP, timeout=1.0)
            await link.client.disconnect()
            return
        q.put((None, f"[TOOL] {W.NAMES[side]} tidak ditemukan lewat Bluetooth"))

    asyncio.run(run())


def demo_source(q: queue.Queue, stop: threading.Event) -> None:
    """Synthetic watch: arbitrary yaw, hand still for 3 s (calibration), then wrist turns and fingers wave."""
    yaw = quat_from_rotvec(np.array([0, 0, 1.1]))
    t0 = time.monotonic()
    seq = 0
    while not stop.is_set():
        t = time.monotonic() - t0
        m = 0.0 if t < 3 else min(1.0, (t - 3) / 2)
        u = t - 3
        palm = quat_mul(yaw, quat_mul(quat_from_rotvec(np.array([0, 0, 0.5 * m * np.sin(0.4 * u)])),
                                      quat_from_rotvec(np.array([0.9 * m * np.sin(0.3 * u), 0.3 * m * np.sin(0.5 * u), 0]))))
        qs = [palm]
        for k, f in enumerate(FINGERS):
            bend = m * 0.75 * (1 - np.cos(1.6 * u - 0.6 * k))
            axis = np.array([0.25, 1, 0.0]) if f == "thumb" else np.array([0, 1.0, 0])
            qs.append(quat_mul(palm, quat_from_rotvec(axis / np.linalg.norm(axis) * bend)))
        f = W.Frame(seq=seq & 0xFFFF, t_us=int(t * 1e6), flags=1, q=np.array(qs), gyro=np.zeros(3),
                    acc=np.array([0, 0, W.GRAVITY]), ok_mask=0x3F)
        q.put((t, f))
        seq += 1
        time.sleep(0.02)


# ---------------------------------------------------------------- viewer
class Viewer:
    def __init__(self, side: str, cal_delay: float = 2.0, cal_seconds: float = 1.5):
        self.side = side
        self.mon = W.GloveMonitor(label=side)
        self.cal_at: float | None = cal_delay
        self.cal_seconds = cal_seconds
        self.msg = "Tahan tangan DATAR & diam: kalibrasi sebentar lagi..."
        self.view = 0
        self.last_t = 0.0

    def feed(self, t, f) -> None:
        if t is None:
            self.msg = f[7:] if isinstance(f, str) else str(f)
            return
        self.last_t = t
        if self.cal_at is not None and t >= self.cal_at:
            self.mon.start_calibration(self.cal_seconds)
            self.cal_at = None
            self.msg = "Kalibrasi... tahan tangan datar & diam"
        self.mon.on_frame(f, t)
        if self.mon.cal_message:
            self.msg = self.mon.cal_message
            self.mon.cal_message = None

    def recalibrate(self) -> None:
        self.cal_at = self.last_t + 0.5
        self.msg = "Kalibrasi ulang: tahan tangan DATAR & diam..."

    def points(self) -> np.ndarray | None:
        f, cal = self.mon.last, self.mon.cal
        if f is None:
            return None
        if cal is None:   # before calibration: palm only roughly (heading unknown), fingers straight
            return H.hand_points(np.array([1.0, 0, 0, 0]), {}, self.side)
        out = cal.apply(f)
        return H.hand_points(out["q_palm"], {n: out[n] for n in FINGERS if f.ok(FINGERS.index(n) + 1)}, self.side)

    def forearm(self) -> np.ndarray:
        """End of a 12 cm forearm stub behind the wrist (palm -X direction)."""
        f, cal = self.mon.last, self.mon.cal
        if f is None or cal is None:
            return np.array([-0.12, 0, 0])
        from signova.rotations import quat_to_matrix
        return quat_to_matrix(cal.apply(f)["q_palm"]) @ np.array([-0.12, 0, 0])

    def status(self) -> str:
        f, cal = self.mon.last, self.mon.cal
        if f is None:
            return "menunggu data..."
        s = f"{self.mon.fps:4.1f} fps  sensor {W.mask_letters(f.ok_mask)}"
        if cal is not None:
            flex = cal.flexion(f)
            s += "   tekuk: " + "  ".join(f"{NAMES_ID[n]} {v:+.0f}°" if v == v else f"{NAMES_ID[n]} --"
                                         for n, v in flex.items())
        return s


def run_viewer(viewer: Viewer, q: queue.Queue, stop: threading.Event, title: str) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.animation import FuncAnimation

    fig = plt.figure(figsize=(9, 8))
    if fig.canvas.manager is not None:
        fig.canvas.manager.set_window_title(title)
    ax = fig.add_subplot(111, projection="3d")
    lines = [ax.plot([], [], [], color=bone_color(a, b), lw=6, solid_capstyle="round")[0] for a, b in BONES]
    arm = ax.plot([], [], [], color="#bdc3c7", lw=14, solid_capstyle="round")[0]   # forearm stub: shows the wrist turn
    dots = ax.plot([], [], [], "o", color="#123", ms=5)[0]
    R = 0.19
    ax.set_xlim(-R, R); ax.set_ylim(-R, R); ax.set_zlim(-R, R)
    ax.set_box_aspect((1, 1, 1), zoom=1.7)
    ax.set_xlabel("depan (X)"); ax.set_ylabel("kiri (Y)"); ax.set_zlabel("atas (Z)")
    ax.set_xticklabels([]); ax.set_yticklabels([]); ax.set_zticklabels([])
    ax.view_init(VIEWS[0][1], VIEWS[0][2])
    head = fig.text(0.02, 0.96, "", fontsize=11, weight="bold", color="#1646D6")
    foot = fig.text(0.02, 0.02, "", fontsize=9, family="monospace")
    fig.text(0.98, 0.96, "c = kalibrasi ulang   v = sudut pandang   q = keluar", fontsize=9, ha="right", color="#555")

    def on_key(ev):
        if ev.key == "c":
            viewer.recalibrate()
        elif ev.key == "v":
            viewer.view = (viewer.view + 1) % len(VIEWS)
            ax.view_init(VIEWS[viewer.view][1], VIEWS[viewer.view][2])
        elif ev.key == "q":
            plt.close(fig)

    fig.canvas.mpl_connect("key_press_event", on_key)

    def update(_=None):
        while True:
            try:
                t, f = q.get_nowait()
            except queue.Empty:
                break
            viewer.feed(t, f)
        p = viewer.points()
        if p is not None:
            for ln, (a, b) in zip(lines, BONES):
                ln.set_data_3d([p[a, 0], p[b, 0]], [p[a, 1], p[b, 1]], [p[a, 2], p[b, 2]])
            dots.set_data_3d(p[:, 0], p[:, 1], p[:, 2])
            back = viewer.forearm()
            arm.set_data_3d([0, back[0]], [0, back[1]], [0, back[2]])
        head.set_text(f"{viewer.msg}   [{VIEWS[viewer.view][0]}]")
        foot.set_text(viewer.status())
        return lines

    update.figure = fig
    anim = FuncAnimation(fig, update, interval=40, cache_frame_data=False)  # noqa: F841
    plt.show()
    stop.set()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--ble", action="store_true", help="lewat Bluetooth")
    src.add_argument("--demo", action="store_true", help="gerakan sintetis tanpa jam")
    src.add_argument("--replay", help="putar ulang rekaman watch_serial.py --out")
    ap.add_argument("--port", help="port USB (bawaan: deteksi otomatis)")
    ap.add_argument("--side", choices=["R", "L"], default="R", help="jam kanan / kiri")
    args = ap.parse_args(argv)

    q: queue.Queue = queue.Queue()
    stop = threading.Event()
    if args.demo:
        target, targs, title = demo_source, (q, stop), "Signova 3D - DEMO"
    elif args.replay:
        target, targs, title = replay_source, (q, stop, args.replay), f"Signova 3D - {args.replay}"
    elif args.ble:
        target, targs, title = ble_source, (q, stop, args.side), f"Signova 3D - Bluetooth {W.NAMES[args.side]}"
    else:
        target, targs, title = usb_source, (q, stop, args.port), "Signova 3D - USB"
    threading.Thread(target=target, args=targs, daemon=True).start()
    run_viewer(Viewer(args.side), q, stop, title)
    stop.set()
    time.sleep(0.3)   # let the source turn the watch's CSV stream off
    return 0


if __name__ == "__main__":
    sys.exit(main())
