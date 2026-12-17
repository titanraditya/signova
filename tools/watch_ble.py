"""Check the Signova watches over Bluetooth from the laptop (both at once), without the phone app.

    .venv/bin/python tools/watch_ble.py                 # find Signova-R and Signova-L, stream, live status
    .venv/bin/python tools/watch_ble.py --side R --duration 30 --record data/glove/raw/ble_tes1.csv
    .venv/bin/python tools/watch_ble.py --scan          # only list nearby Signova watches

Every second each watch prints: frame rate, lost frames, valid sensors (P palm, J jempol, T telunjuk,
E tengah, M manis, K kelingking) and, after pose calibration, the bend per finger. Events (buttons,
audio, gyro calibration) are printed as they arrive. Type a command + Enter:

    c            kalibrasi pose (tangan datar, diam 1,5 s) - semua jam
    g            kalibrasi gyro (diamkan tangan 1 s) - semua jam
    t TEKS       tampilkan teks di OLED jam kanan          y TEKS  sama, dengan petunjuk B1: YA / B2: BUKAN
    p 1 2 3      putar /MP3/0001.mp3, 0002, 0003 (kanan)   v 20    volume 0..30      x  hentikan audio
    i            minta STATUS                              q       keluar

The watch clock (t_us) is mapped to the laptop clock with PING every 5 s; the recording stores both,
so frames of the two watches can be merged by time (seq is per watch).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import warnings  # noqa: E402

from signova import watch as W  # noqa: E402

warnings.filterwarnings("ignore", message="Using default MTU value")   # bleak/BlueZ: harmless, MTU is read from STATUS

PING_INTERVAL_S = 5.0


class ClockMap:
    """Maps the watch micros() (u32, wraps every 71.6 min) to laptop time, from PING round trips."""

    def __init__(self):
        self.offset: float | None = None   # laptop_time - watch_time (s)
        self.best_rtt = float("inf")
        self.history: list[tuple[float, float, float]] = []   # (laptop t, offset, rtt)
        self._wrap = 0
        self._last_us: int | None = None

    def unwrap(self, t_us: int) -> float:
        if self._last_us is not None and t_us < self._last_us and self._last_us - t_us > 2**31:
            self._wrap += 1
        self._last_us = t_us
        return (t_us + self._wrap * 2**32) / 1e6

    def on_pong(self, t_send: float, t_recv: float, t_us: int) -> None:
        rtt = t_recv - t_send
        off = (t_send + rtt / 2) - self.unwrap(t_us)
        self.history.append((t_recv, off, rtt))
        # prefer the sample with the smallest round trip (least queueing), but follow drift
        if rtt <= self.best_rtt * 1.5 or self.offset is None:
            self.offset = off
            self.best_rtt = min(self.best_rtt, rtt)

    def to_pc(self, t_us: int) -> float | None:
        s = self.unwrap(t_us)   # always, so wraps are tracked from the first frame
        return None if self.offset is None else s + self.offset

    def drift_ppm(self) -> float | None:
        h = [x for x in self.history if x[2] < 3 * self.best_rtt]
        if len(h) < 2 or h[-1][0] - h[0][0] < 10:
            return None
        return (h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0]) * 1e6


class WatchLink:
    """One watch: BLE notifications -> monitor, commands -> watch. Notification handling is
    independent of bleak so it can be tested with plain bytes (tests/test_watch_tools.py)."""

    def __init__(self, side: str, t0: float, recorder=None):
        self.side = side
        self.t0 = t0
        self.mon = W.GloveMonitor(label=side)
        self.clock = ClockMap()
        self.client = None
        self.seq = 0
        self.acks: dict[int, dict] = {}
        self.hello: dict | None = None
        self.status: dict | None = None
        self.recorder = recorder
        self._ping_sent: dict[int, float] = {}
        self.events: list[dict] = []

    def now(self) -> float:
        return time.monotonic() - self.t0

    # ---- notifications
    def on_frame_bytes(self, data: bytes, t: float | None = None) -> None:
        t = self.now() if t is None else t
        try:
            f = W.decode_frame(bytes(data))
        except ValueError as e:
            print(f"[{self.side}] paket frame rusak: {e}")
            return
        t_watch = self.clock.to_pc(f.t_us)
        self.mon.on_frame(f, t)
        if self.mon.cal_message:
            print(f"[{self.side}] >>> {self.mon.cal_message}")
            self.mon.cal_message = None
        if self.recorder:
            self.recorder.write(self.side, t, t_watch, f)

    def on_event_bytes(self, data: bytes, t: float | None = None) -> None:
        t = self.now() if t is None else t
        ev = W.decode_event(bytes(data))
        self.events.append(ev)
        name = ev["name"]
        if name == "ACK":
            self.acks[ev["seq"]] = ev
            if ev["status"] != 0:
                print(f"[{self.side}] perintah 0x{ev['cmd']:02X} ditolak: {ev['text']}")
        elif name == "PONG":
            ts = self._ping_sent.pop(ev["seq"], None)
            if ts is not None:
                self.clock.on_pong(ts, t, ev["t_us"])
        elif name == "STATUS":
            self.status = ev
        elif name == "HELLO":
            self.hello = ev
            print(f"[{self.side}] HELLO: jam {'kanan' if ev['side'] == 'R' else 'kiri'}, fw {ev['fw']}, fusi {ev['fusion']}, "
                  f"{ev['rate_hz']} Hz, accel ±{ev['acc_fs_g']} g, caps {ev['caps']}")
        elif name == "BUTTON":
            print(f"[{self.side}] TOMBOL B{ev['button']} {ev['kind']}")
        elif name == "AUDIO":
            why = f" ({ev['reason_text']})" if ev.get("reason_text") else ""
            print(f"[{self.side}] AUDIO {ev['state']} trek {ev['track']:04d}{why}")
        elif name == "GYRO_CAL":
            print(f"[{self.side}] kalibrasi gyro: {ev['text']} (sensor {W.mask_letters(ev['ok_mask'])})")

    # ---- commands
    async def cmd(self, cmd: int, payload: bytes = b"", wait_ack: bool = True, timeout: float = 2.0) -> dict | None:
        self.seq = (self.seq + 1) & 0xFF
        seq = self.seq
        if cmd == W.CMD_PING:
            self._ping_sent[seq] = self.now()
        await self.client.write_gatt_char(W.CMD_UUID, W.encode_cmd(cmd, seq, payload), response=True)
        if not wait_ack or cmd == W.CMD_PING:
            return None
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end:
            if seq in self.acks:
                return self.acks.pop(seq)
            await asyncio.sleep(0.02)
        print(f"[{self.side}] tidak ada ACK untuk perintah 0x{cmd:02X}")
        return None


class Recorder:
    COLS = ["side", "t_pc", "t_watch_pc", "seq", "flags", "ok_mask"] + W.SERIAL_COLUMNS[1:]

    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(path, "w")
        self.fh.write(",".join(self.COLS) + "\n")
        self.path = path

    def write(self, side: str, t: float, t_watch: float | None, f: W.Frame) -> None:
        vals = list(f.q.reshape(-1)) + list(f.gyro) + list(f.acc)
        tw = "" if t_watch is None else f"{t_watch:.5f}"
        self.fh.write(f"{side},{t:.5f},{tw},{f.seq},{f.flags},{f.ok_mask}," + ",".join(f"{v:.5f}" for v in vals) + "\n")

    def close(self) -> None:
        self.fh.close()


# ---------------------------------------------------------------- BLE plumbing
async def scan(timeout: float) -> list[tuple[object, int, str | None]]:
    """Watches nearby: (device, rssi, side or None). Matched by the Signova service UUID; the name (side) can be
    missing when it did not fit into the advertising packet - the side is then read from HELLO after connecting."""
    from bleak import BleakScanner
    found = []
    devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
    for dev, adv in devices.values():
        name = adv.local_name or dev.name or ""
        uuids = [u.lower() for u in (adv.service_uuids or [])]
        side = next((s for s, n in W.NAMES.items() if name == n), None)
        if side or W.SVC_UUID in uuids:
            found.append((dev, adv.rssi, side))
    return found


async def connect(link: WatchLink, device, start: bool = True) -> None:
    from bleak import BleakClient
    client = BleakClient(device, disconnected_callback=lambda c: print(f"[{link.side}] TERPUTUS"))
    await client.connect()
    link.client = client
    await client.start_notify(W.EVENT_UUID, lambda _c, d: link.on_event_bytes(d))
    await client.start_notify(W.FRAME_UUID, lambda _c, d: link.on_frame_bytes(d))
    await link.cmd(W.CMD_HELLO)
    if link.hello and link.side == "?":
        link.side = link.mon.label = link.hello["side"]
    await link.cmd(W.CMD_GET_STATUS)   # the watch reports the negotiated MTU (bleak on Linux only shows a default)
    mtu = link.status["mtu"] if link.status else "?"
    print(f"[{link.side}] tersambung ({device.address}), MTU {mtu}")
    if start:
        await start_stream(link)


async def start_stream(link: WatchLink) -> None:
    await link.cmd(W.CMD_SET_TIME, W.set_time_payload())
    await link.cmd(W.CMD_PING, wait_ack=False)
    ack = await link.cmd(W.CMD_STREAM_START)
    if ack and ack["status"] == 4:
        print(f"[{link.side}] MTU terlalu kecil untuk frame 70 B. BlueZ biasanya menaikkan MTU otomatis; "
              f"coba sambung ulang.")


async def run(args) -> int:
    t0 = time.monotonic()
    print(f"Mencari jam Signova ({args.scan_time:.0f} s)...")
    found = await scan(args.scan_time)
    for dev, rssi, side in found:
        print(f"  {W.NAMES.get(side, 'Signova (sisi belum diketahui)')}  {dev.address}  RSSI {rssi} dBm")
    if args.scan:
        return 0 if found else 1
    want = ["R", "L"] if args.side == "both" else [args.side]
    rec = Recorder(args.record) if args.record else None
    links: dict[str, WatchLink] = {}
    for dev, _rssi, side in sorted(found, key=lambda x: x[2] is None):   # named watches first
        if side is not None and (side not in want or side in links):
            continue
        link = WatchLink(side or "?", t0, rec)
        await connect(link, dev, start=False)
        if link.side in want and link.side not in links:
            links[link.side] = link
            await start_stream(link)
        else:
            await link.client.disconnect()
    for s in want:
        if s not in links:
            print(f"  {W.NAMES[s]} tidak ditemukan (menyala? masih tersambung ke HP lain?)")
    if not links:
        return 1
    if args.gyro_cal:
        for link in links.values():
            await link.cmd(W.CMD_GYRO_CAL)
    print("Perintah: c kalibrasi pose, g kalibrasi gyro, t/y teks, p trek, v volume, x stop audio, i status, q keluar")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    if sys.stdin.isatty():
        def on_stdin():
            line = sys.stdin.readline()
            if not line:
                return
            asyncio.ensure_future(handle(line.strip(), links, stop))
        loop.add_reader(sys.stdin, on_stdin)

    next_ping = time.monotonic() + PING_INTERVAL_S
    t_end = time.monotonic() + args.duration if args.duration else None
    try:
        while not stop.is_set() and (t_end is None or time.monotonic() < t_end):
            await asyncio.sleep(1.0)
            for link in links.values():
                print(link.mon.status_line())
            if len(links) == 2 and all(l.clock.offset is not None and l.mon.last for l in links.values()):
                lr = [l.clock.to_pc(l.mon.last.t_us) for l in links.values()]
                print(f"      selisih waktu frame terakhir kanan-kiri (jam laptop): {abs(lr[0] - lr[1]) * 1000:.0f} ms")
            if time.monotonic() >= next_ping:
                next_ping += PING_INTERVAL_S
                for link in links.values():
                    await link.cmd(W.CMD_PING, wait_ack=False)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        if sys.stdin.isatty():
            loop.remove_reader(sys.stdin)
        for link in links.values():
            try:
                await link.cmd(W.CMD_STREAM_STOP, timeout=1.0)
                await link.client.disconnect()
            except Exception:
                pass
        if rec:
            rec.close()
            print(f"Rekaman: {rec.path}")
    print()
    for link in links.values():
        print(link.mon.summary())
        d = link.clock.drift_ppm()
        if d is not None:
            print(f"[{link.side}] drift jam terhadap laptop {d:+.0f} ppm ({d * 3.6:+.1f} ms per jam)")
        if link.status:
            st = link.status
            print(f"[{link.side}] STATUS terakhir: frame terkirim {st['frames_sent']}, gagal kirim {st['notify_fail']}, "
                  f"siklus sensor terlewat {st['sample_overrun']}, MTU {st['mtu']}")
    return 0


async def handle(line: str, links: dict[str, WatchLink], stop: asyncio.Event) -> None:
    if not line:
        return
    cmd, _, arg = line.partition(" ")
    cmd = cmd.lower()
    right = links.get("R")
    try:
        if cmd == "q":
            stop.set()
        elif cmd == "c":
            for link in links.values():
                link.mon.start_calibration(1.5)
            print(">>> kalibrasi pose: tahan tangan datar (telapak ke bawah, jari lurus ke depan) dan diam 1,5 s")
        elif cmd == "g":
            for link in links.values():
                await link.cmd(W.CMD_GYRO_CAL)
            print(">>> kalibrasi gyro: diamkan tangan 1 s")
        elif cmd == "i":
            for link in links.values():
                await link.cmd(W.CMD_GET_STATUS)
                st = link.status
                if st:
                    print(f"[{link.side}] {st}")
        elif cmd in ("t", "y", "p", "v", "x"):
            if right is None:
                print("perintah ini hanya untuk jam kanan (tidak tersambung)")
            elif cmd in ("t", "y"):
                await right.cmd(W.CMD_DISPLAY_TEXT, W.display_text_payload(arg, prompt=cmd == "y"))
            elif cmd == "p":
                await right.cmd(W.CMD_PLAY, W.play_payload([int(x) for x in arg.split()]))
            elif cmd == "v":
                await right.cmd(W.CMD_SET_VOLUME, bytes([int(arg)]))
            elif cmd == "x":
                await right.cmd(W.CMD_AUDIO_STOP)
        else:
            print(f"perintah tidak dikenal: {line}")
    except (ValueError, IndexError):
        print(f"argumen salah: {line}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--side", choices=["R", "L", "both"], default="both")
    ap.add_argument("--scan", action="store_true", help="hanya cari jam, lalu keluar")
    ap.add_argument("--scan-time", type=float, default=6.0)
    ap.add_argument("--duration", type=float, default=0, help="berhenti setelah N detik (0 = sampai q / Ctrl+C)")
    ap.add_argument("--record", help="simpan frame ke CSV (kedua jam, dengan waktu laptop)")
    ap.add_argument("--gyro-cal", action="store_true", help="kalibrasi gyro setelah tersambung")
    args = ap.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0
    except Exception as e:   # bleak errors: adapter off, permission, connection lost
        name = type(e).__name__
        if name == "BleakBluetoothNotAvailableError":
            print("Bluetooth laptop mati / tidak tersedia. Nyalakan dulu (Pengaturan > Bluetooth, atau "
                  "`bluetoothctl power on`), lalu ulangi.")
        else:
            print(f"Galat Bluetooth ({name}): {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
