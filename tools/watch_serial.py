"""Check a Signova watch over USB: live finger-bend plot + raw CSV recording.

    .venv/bin/python tools/watch_serial.py                       # auto-detect port, live plot
    .venv/bin/python tools/watch_serial.py --port /dev/ttyACM0 --out data/glove/raw/tes1.csv
    .venv/bin/python tools/watch_serial.py --no-plot --duration 20   # text only
    .venv/bin/python tools/watch_serial.py --replay data/glove/raw/tes1.csv   # play back a recording

At start the tool asks for the calibration pose (hand flat, palm down, fingers forward, still) for
--cal-seconds. Recalibrate any time: key 'c' in the plot window, or type c + Enter in the terminal.
The watch streams its contract CSV line (seq, 6 quaternions, palm gyro, palm acc) after the serial
command 's'; the tool sends it and turns it off again when it exits.
"""

from __future__ import annotations

import argparse
import glob
import queue
import select
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from signova.rotations import FINGERS  # noqa: E402
from signova.watch import SERIAL_COLUMNS, FINGER_LABEL, GloveMonitor, parse_serial_line  # noqa: E402

NAMES_ID = {"thumb": "jempol", "index": "telunjuk", "middle": "tengah", "ring": "manis", "pinky": "kelingking"}


# ---------------------------------------------------------------- line sources
class SerialSource:
    def __init__(self, port: str, baud: int = 115200):
        import serial  # pyserial
        self.ser = serial.Serial(port, baud, timeout=0.2)
        self.csv_started_by_us = False

    def lines(self, stop: threading.Event):
        buf = b""
        while not stop.is_set():
            try:
                chunk = self.ser.read(4096)
            except Exception as e:   # unplugged
                yield f"[TOOL] port tertutup: {e}"
                return
            if not chunk:
                continue
            buf += chunk
            *done, buf = buf.split(b"\n")
            for raw in done:
                yield raw.decode("utf-8", "replace").rstrip("\r")

    def send(self, s: str) -> None:
        self.ser.write(s.encode())
        self.ser.flush()

    def close(self) -> None:
        self.ser.close()


class ReplaySource:
    """Plays back a CSV written by --out (t_pc column + firmware columns), in real time."""

    def __init__(self, path: str, speed: float = 1.0):
        self.path, self.speed = path, speed

    def lines(self, stop: threading.Event):
        with open(self.path) as fh:
            header = fh.readline()
            if not header.startswith("t_pc,"):
                raise SystemExit(f"{self.path}: bukan rekaman watch_serial (kolom pertama harus t_pc)")
            t0_rec, t0 = None, time.monotonic()
            for line in fh:
                if stop.is_set():
                    return
                t_rec, rest = line.split(",", 1)
                t_rec = float(t_rec)
                if t0_rec is None:
                    t0_rec = t_rec
                wait = (t_rec - t0_rec) / self.speed - (time.monotonic() - t0)
                if wait > 0:
                    time.sleep(wait)
                yield rest.rstrip("\n")

    def send(self, s: str) -> None:
        pass

    def close(self) -> None:
        pass


def find_port() -> str:
    ports = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
    if not ports:
        raise SystemExit("Tidak ada port serial (/dev/ttyACM*, /dev/ttyUSB*). Colokkan jam, atau pakai --port.")
    if len(ports) > 1:
        raise SystemExit(f"Lebih dari satu port: {', '.join(ports)}. Pilih dengan --port.")
    return ports[0]


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="port serial (bawaan: deteksi otomatis)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--out", help="simpan CSV mentah (t_pc + kolom firmware)")
    ap.add_argument("--no-plot", action="store_true", help="tanpa jendela plot, hanya teks")
    ap.add_argument("--duration", type=float, default=0, help="berhenti setelah N detik (0 = sampai Ctrl+C / q)")
    ap.add_argument("--cal-seconds", type=float, default=1.5, help="lama kalibrasi pose di awal")
    ap.add_argument("--cal-delay", type=float, default=2.0, help="jeda sebelum kalibrasi awal (waktu menyiapkan tangan)")
    ap.add_argument("--replay", help="putar ulang rekaman --out alih-alih membaca port")
    ap.add_argument("--speed", type=float, default=1.0, help="kecepatan --replay")
    args = ap.parse_args(argv)

    src = ReplaySource(args.replay, args.speed) if args.replay else SerialSource(args.port or find_port(), args.baud)
    mon = GloveMonitor(label="USB")
    stop = threading.Event()
    lines_q: queue.Queue = queue.Queue()
    out = None
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        out = open(args.out, "w")
        out.write("t_pc," + ",".join(SERIAL_COLUMNS) + "\n")

    t_start = time.monotonic()
    csv_seen = threading.Event()

    def reader():
        for line in src.lines(stop):
            lines_q.put((time.monotonic() - t_start, line))
        lines_q.put((time.monotonic() - t_start, None))

    threading.Thread(target=reader, daemon=True).start()

    # turn the CSV stream on (the 's' command toggles, so only if it is not already flowing)
    if not args.replay:
        time.sleep(0.6)
        early = []
        while not lines_q.empty():
            early.append(lines_q.get())
        if any(line and parse_serial_line(line) for _, line in early):
            csv_seen.set()
        for item in early:
            lines_q.put(item)
        src.send("i")
        if not csv_seen.is_set():
            src.send("s")
            src.csv_started_by_us = True

    cal_at = [time.monotonic() - t_start + args.cal_delay]
    print(f"Tahan tangan DATAR (telapak ke bawah, jari lurus ke depan) dan DIAM. Kalibrasi pose dalam "
          f"{args.cal_delay:.0f} s, selama {args.cal_seconds:.1f} s. Ulangi kapan saja: c (+Enter) / tombol c di plot.")
    lock = threading.Lock()
    ended = threading.Event()

    def process_available():
        while True:
            try:
                t, line = lines_q.get_nowait()
            except queue.Empty:
                return
            if line is None:
                ended.set()
                return
            f = parse_serial_line(line)
            if f is None:
                if line.strip():
                    print(f"  jam| {line}")
                continue
            with lock:
                if cal_at[0] is not None and t >= cal_at[0]:
                    mon.start_calibration(args.cal_seconds)
                    cal_at[0] = None
                mon.on_frame(f, t)
                if mon.cal_message:
                    print(f"  >>> {mon.cal_message}")
                    mon.cal_message = None
            if out:
                out.write(f"{t:.4f},{line}\n")

    def recalibrate():
        with lock:
            cal_at[0] = time.monotonic() - t_start
        print("  >>> kalibrasi pose: tahan tangan datar & diam...")

    def finished() -> bool:
        return ended.is_set() or stop.is_set() or (args.duration and time.monotonic() - t_start >= args.duration)

    try:
        if args.no_plot:
            next_print = 0.0
            while not finished():
                process_available()
                if select.select([sys.stdin], [], [], 0)[0] if sys.stdin.isatty() else False:
                    cmd = sys.stdin.readline().strip().lower()
                    if cmd == "c":
                        recalibrate()
                    elif cmd == "q":
                        break
                now = time.monotonic() - t_start
                if now >= next_print:
                    next_print = now + 0.5
                    with lock:
                        print(mon.status_line())
                time.sleep(0.02)
            process_available()
        else:
            run_plot(mon, lock, process_available, recalibrate, finished)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if not args.replay and src.csv_started_by_us:
            try:
                src.send("s")
            except Exception:
                pass
        src.close()
        if out:
            out.close()
            print(f"Rekaman: {args.out}")
    print(mon.summary())
    return 0


def make_plot(mon: GloveMonitor, lock, process_available, recalibrate, finished):
    """Builds the live figure; returns (fig, update). Separate from run_plot so tests can render it headless."""
    import matplotlib.pyplot as plt

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10, 7), height_ratios=[3, 1])
    if fig.canvas.manager is not None:
        fig.canvas.manager.set_window_title("Signova - sudut tekuk jari (USB)")
    lines = {f: ax1.plot([], [], label=f"{NAMES_ID[f]} ({FINGER_LABEL[f]})", lw=1.8)[0] for f in FINGERS}
    ax1.set_ylabel("tekuk (derajat)")
    ax1.set_xlabel("waktu (s)")
    ax1.set_ylim(-40, 130)
    ax1.axhline(0, color="k", lw=0.6)
    ax1.legend(loc="upper left", ncol=5, fontsize=9)
    ax1.grid(alpha=0.3)
    title = ax1.set_title("", fontsize=8)
    bars = ax2.bar(range(6), [0.3] * 6, color="tab:gray")
    ax2.set_xticks(range(6), ["palm", "jempol", "telunjuk", "tengah", "manis", "kelingking"])
    ax2.set_ylim(0, 1.2)
    ax2.set_yticks([])
    ax2.set_title("sensor valid (hijau) / tidak (merah)", fontsize=9)

    def on_key(ev):
        if ev.key == "c":
            recalibrate()
        elif ev.key == "q":
            plt.close(fig)

    fig.canvas.mpl_connect("key_press_event", on_key)

    def update(_=None):
        process_available()
        if finished():
            plt.close(fig)
            return []
        with lock:
            t = list(mon.t_hist)
            flex = {k: list(v) for k, v in mon.flex_hist.items()}
            f = mon.last
            status = mon.status_line()
        if t:
            for k, ln in lines.items():
                ln.set_data(t, flex[k])
            ax1.set_xlim(max(0, t[-1] - 10), max(10, t[-1]))
        title.set_text(status if len(status) < 120 else status[:117] + "...")
        if f is not None:
            for i, b in enumerate(bars):
                ok = f.ok_mask >> i & 1
                b.set_height(1 if ok else 0.3)
                b.set_color("tab:green" if ok else "tab:red")
        return list(lines.values())

    return fig, update


def run_plot(mon: GloveMonitor, lock, process_available, recalibrate, finished) -> None:
    import matplotlib.pyplot as plt
    from matplotlib.animation import FuncAnimation

    fig, update = make_plot(mon, lock, process_available, recalibrate, finished)
    anim = FuncAnimation(fig, update, interval=100, cache_frame_data=False)  # noqa: F841
    plt.show()


if __name__ == "__main__":
    sys.exit(main())
