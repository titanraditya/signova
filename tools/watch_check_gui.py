"""Guided check of a Signova watch over USB (window with big buttons, no typing).

    .venv/bin/python tools/watch_check_gui.py          # real watch on USB
    .venv/bin/python tools/watch_check_gui.py --demo   # simulated watch (try the flow without hardware)
    .venv/bin/python tools/watch_check_gui.py --accel  # only the accelerometer calibration (6 hand poses)

Steps: connect -> gyro calibration -> wiggle each finger (finds the TCA channel order) -> three hand poses
(finds the axis map) -> buttons, OLED, audio (right watch). The result (proposed SENSOR_TCA_CH / AXIS_MAP for
config.h and all measurements) is saved to reports/watch_check/<side>_<time>.json and .txt.
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from signova import watch_check as C  # noqa: E402
from signova.watch import parse_serial_line  # noqa: E402

OUT_DIR = ROOT / "reports" / "watch_check"
FINGER_STEPS = ("thumb", "index", "middle", "ring", "pinky")
POSES = {
    "A": ("Pose 1 dari 3: tangan DATAR",
          "Letakkan tangan di meja: telapak ke BAWAH, jari lurus ke DEPAN (menjauhi badan), rapat.\n"
          "Klik Rekam, lalu diam sampai selesai."),
    "B": ("Pose 2 dari 3: jari ke LANTAI",
          "Biarkan lengan menggantung lurus di samping badan, jari lurus menunjuk ke LANTAI.\n"
          "Klik Rekam, lalu diam sampai selesai."),
    "C": ("Pose 3 dari 3: tangan MIRING",
          "Tangan lurus ke depan seperti pose 1, lalu putar sehingga {side_txt} menghadap ke ATAS "
          "(telapak menghadap ke {face}).\nKlik Rekam, lalu diam sampai selesai."),
}


class App:
    TIMING = {"finger": (2.0, 4.0), "pose": (3.0, 1.5), "gyro": 3.0, "acc": 2.0}   # (countdown, recording) seconds

    def __init__(self, root: tk.Tk, link_factory, port_label: str, mode: str = "full"):
        self.root = root
        self.mode = mode
        self.raw_on = False
        self.raw_capturing = False
        self.raw_buf: list = []
        self.acc_means: dict[int, np.ndarray] = {}
        self.acc_fits: dict[int, dict] = {}
        self.acc_saved: set[int] = set()
        self.acc_saved_failed: list[str] = []
        self.axis_read: dict[str, np.ndarray] = {}
        self.acc_verify: dict[str, float] = {}
        self.link_factory = link_factory
        self.port_label = port_label
        self.link = None
        self.boot = C.BootInfo()
        self.capturing = False
        self.cap_frames: list = []
        self.cap_until = 0.0
        self.countdown_until = 0.0
        self.cap_done = None
        self.cal_result: str | None = None
        self.gyro_ok_once = False          # any successful gyro calibration (e.g. at power-on)
        self.btn_seen: list[str] = []
        self.part_slot: dict[str, int] = {}
        self.finger_info: dict[str, dict] = {}
        self.ups: dict[str, dict] = {}
        self.answers: dict[str, str] = {}
        self.log_lines: list[str] = []
        self.saved: Path | None = None

        root.title("Cek Jam Signova")
        root.geometry("980x640")
        root.configure(bg="#F0F4FA")
        left = tk.Frame(root, bg="#E3EAF5", width=250)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        tk.Label(left, text="Langkah", font=("Sans", 14, "bold"), bg="#E3EAF5").pack(anchor="w", padx=14, pady=(14, 6))
        self.step_labels: list[tk.Label] = []
        self.steps: list[tuple[str, str]] = []
        self.step_box = tk.Frame(left, bg="#E3EAF5")
        self.step_box.pack(fill="x", padx=10)

        right = tk.Frame(root, bg="#F0F4FA")
        right.pack(side="left", fill="both", expand=True, padx=24, pady=18)
        self.title = tk.Label(right, font=("Sans", 22, "bold"), bg="#F0F4FA", fg="#1646D6", anchor="w", justify="left")
        self.title.pack(fill="x")
        self.text = tk.Label(right, font=("Sans", 15), bg="#F0F4FA", anchor="nw", justify="left", wraplength=660)
        self.text.pack(fill="x", pady=(12, 8))
        self.status = tk.Label(right, font=("Sans", 17, "bold"), bg="#F0F4FA", anchor="w", justify="left", wraplength=660)
        self.status.pack(fill="x", pady=8)
        self.btns = tk.Frame(right, bg="#F0F4FA")
        self.btns.pack(fill="x", pady=10)
        self.log = tk.Label(right, font=("Mono", 9), bg="#F0F4FA", fg="#667", anchor="sw", justify="left")
        self.log.pack(side="bottom", fill="x")

        self.set_steps([("connect", "Sambungkan jam")])
        self.idx = 0
        self.show()
        self.root.after(50, self.poll)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)

    # ------------------------------------------------------------ step list
    def set_steps(self, steps):
        self.steps = steps
        for w in self.step_labels:
            w.destroy()
        self.step_labels = []
        for _, name in steps:
            lb = tk.Label(self.step_box, text="○  " + name, font=("Sans", 12), bg="#E3EAF5", anchor="w")
            lb.pack(fill="x", pady=2)
            self.step_labels.append(lb)

    def mark(self, idx, sym, color):
        if idx < len(self.step_labels):
            self.step_labels[idx].configure(text=f"{sym}  {self.steps[idx][1]}", fg=color)

    def build_steps(self):
        right = self.boot.side == "R"
        acc = [(f"accpose:{k}", f"Accel: {C.ACC_POSES[k][0].lower()}") for k in range(len(C.ACC_POSES))]
        acc += [("accfit", "Accel: hitung & simpan")]
        if self.mode == "accel":
            self.set_steps([("connect", "Sambungkan jam")] + acc + [("done", "Selesai & simpan")])
            self.mark(0, "✓", "#1a7f37")
            return
        steps = [("connect", "Sambungkan jam"), ("gyro", "Kalibrasi gyro")] + acc
        steps += [(f"finger:{p}", f"Goyang {C.PART_ID[p]}") for p in FINGER_STEPS]
        steps += [("pose:A", "Pose datar"), ("pose:B", "Pose jari ke lantai"), ("pose:C", "Pose miring"),
                  ("axis", "Hasil arah sensor")]
        if right:
            steps += [("button", "Tombol B1 & B2"), ("oled", "Layar OLED"), ("audio", "Suara (DFPlayer)")]
        steps += [("done", "Selesai & simpan")]
        self.set_steps(steps)
        self.mark(0, "✓", "#1a7f37")

    # ------------------------------------------------------------ UI helpers
    def buttons(self, *specs):
        for w in self.btns.winfo_children():
            w.destroy()
        for label, cmd, primary in specs:
            tk.Button(self.btns, text=label, command=cmd, font=("Sans", 15, "bold" if primary else "normal"),
                      bg="#2F7BFF" if primary else "#DDE5F2", fg="white" if primary else "#123",
                      activebackground="#1646D6", padx=22, pady=10, relief="flat").pack(side="left", padx=(0, 12))

    def say(self, title, text, status="", color="#123"):
        self.title.configure(text=title)
        self.text.configure(text=text)
        self.status.configure(text=status, fg=color)

    def next(self):
        self.mark(self.idx, "✓", "#1a7f37")
        self.idx += 1
        self.show()

    def skip(self):
        self.mark(self.idx, "–", "#888")
        self.idx += 1
        self.show()

    # ------------------------------------------------------------ steps
    def show(self):
        kind = self.steps[self.idx][0]
        if self.idx < len(self.step_labels):
            self.step_labels[self.idx].configure(text=f"▶  {self.steps[self.idx][1]}", fg="#1646D6")
        getattr(self, "step_" + kind.split(":")[0])(*(kind.split(":")[1:]))

    def step_connect(self):
        self.say("Sambungkan jam", f"Colokkan jam ke laptop dengan kabel USB, lalu klik Sambungkan.\n"
                 f"Jam akan restart sendiri. Pakai glove dan diamkan tangan di meja beberapa detik.",
                 f"Port: {self.port_label}")
        self.buttons(("Sambungkan", self.do_connect, True))

    def do_connect(self):
        try:
            self.link = self.link_factory()
        except Exception as e:
            self.say("Sambungkan jam", "Jam tidak ditemukan atau port sedang dipakai program lain "
                     "(tutup Serial Monitor / Arduino IDE).", f"Galat: {e}", "#c0392b")
            self.buttons(("Coba lagi", self.do_connect, True))
            return
        self.say("Sambungkan jam", "Menunggu jam selesai menyala... diamkan tangan.", "⏳ menyambung...")
        self.buttons()
        self.connect_deadline = time.monotonic() + 10
        self.root.after(200, self.wait_boot)

    def wait_boot(self):
        if self.boot.ready:
            n = self.boot.ok_count()
            side = "KANAN" if self.boot.side == "R" else "KIRI"
            self.link.set_csv(True)
            self.build_steps()
            missing = [C.PART_ID[C.PARTS[i]] for i, ok in self.boot.slot_ok.items() if not ok]
            msg = f"Jam {side} tersambung. Sensor terdeteksi: {n} dari 6."
            if missing:
                msg += f"\nTidak terdeteksi (menurut urutan firmware sekarang): {', '.join(missing)}"
            self.idx = 1
            self.say("Tersambung", msg, "✓ siap" if n == 6 else "⚠ ada sensor yang tidak terdeteksi",
                     "#1a7f37" if n == 6 else "#b9770e")
            self.buttons(("Lanjut", self.show, True))
            return
        if time.monotonic() > self.connect_deadline:
            self.say("Sambungkan jam", "Jam tidak mengirim log boot. Cabut-colok kabel USB lalu coba lagi.",
                     "✗ tidak ada jawaban", "#c0392b")
            self.buttons(("Coba lagi", self.do_connect, True))
            return
        self.root.after(200, self.wait_boot)

    def step_gyro(self):
        self.cal_result = None
        if hasattr(self, "gyro_send_at"):   # "Batal": stop the automatic retries
            del self.gyro_send_at
        if self.gyro_ok_once:
            self.say("Kalibrasi gyro", "Kalibrasi gyro sudah berhasil otomatis saat jam menyala.", "✓ OK", "#1a7f37")
            self.buttons(("Lanjut", self.next, True), ("Ulangi kalibrasi", self.do_gyro, False))
            return
        self.say("Kalibrasi gyro", "Klik Mulai, lalu LEPASKAN mouse dan letakkan tangan (memakai glove) di meja.\n"
                 "Diam saja; alat mencoba terus sampai berhasil, tidak perlu klik lagi.")
        self.buttons(("Mulai", self.do_gyro, True), ("Lewati", self.skip, False))

    def do_gyro(self):
        # countdown first (the click moves the hand that holds the mouse), then keep retrying until the hand
        # is still: the user only has to put the hand down and wait
        self.cal_result = None
        self.buttons(("Batal", self.step_gyro, False))
        self.gyro_send_at = time.monotonic() + self.TIMING["gyro"]
        self.gyro_sent = False
        self.gyro_tries = 0
        self.gyro_give_up = self.gyro_send_at + 30
        self.root.after(50, self.wait_gyro)

    def wait_gyro(self):
        if self.steps[self.idx][0] != "gyro" or not hasattr(self, "gyro_send_at"):
            return
        now = time.monotonic()
        if not self.gyro_sent:
            left = self.gyro_send_at - now
            if left > 0:
                self.status.configure(text=f"Lepaskan mouse, letakkan tangan diam... {left:.0f}", fg="#123")
                self.root.after(100, self.wait_gyro)
                return
            self.cal_result = None
            self.link.send("g")
            self.gyro_sent = True
            self.gyro_tries += 1
            self.gyro_deadline = now + 4
            self.status.configure(text=f"⏳ mengukur... tetap diam (percobaan {self.gyro_tries})", fg="#123")
        if self.cal_result == "OK":
            del self.gyro_send_at
            self.say("Kalibrasi gyro", "Kalibrasi gyro berhasil.", "✓ OK", "#1a7f37")
            self.buttons(("Lanjut", self.next, True))
            return
        if self.cal_result or now > self.gyro_deadline:
            if now < self.gyro_give_up:   # try again right away
                self.status.configure(text=f"Masih terdeteksi gerak, mencoba lagi... (percobaan {self.gyro_tries})",
                                      fg="#b9770e")
                self.gyro_sent, self.gyro_send_at = False, now + 0.3
                self.root.after(100, self.wait_gyro)
                return
            del self.gyro_send_at
            self.say("Kalibrasi gyro", "Selama 30 detik tangan selalu terdeteksi bergerak. Lepas glove dan letakkan di "
                     "meja, lalu coba lagi. (Boleh dilewati: jam tetap mengkalibrasi sendiri setiap tangan diam.)",
                     f"✗ {self.cal_result or 'tidak ada jawaban'}", "#c0392b")
            self.buttons(("Coba lagi", self.do_gyro, True), ("Lewati", self.skip, False))
            return
        self.root.after(100, self.wait_gyro)

    # ------------------------------------------------------------ accelerometer calibration
    def set_raw(self, on: bool):
        if on != self.raw_on:
            self.link.send("r")
            self.raw_on = on

    def step_accpose(self, k):
        k = int(k)
        title, text = C.ACC_POSES[k]
        self.say(f"Accel {k + 1} dari {len(C.ACC_POSES)}: {title}",
                 text + "\nKlik Rekam, lepaskan mouse, lalu tahan diam. Alat merekam otomatis begitu tangan diam 1 detik.")
        self.buttons(("Rekam", lambda: self.acc_capture(k), True))

    def acc_capture(self, k):
        self.set_raw(True)
        self.buttons(("Batal", lambda: self.step_accpose(k), False))
        self.acc_k = k
        self.acc_start = time.monotonic() + self.TIMING.get("acc", 2.0)
        self.acc_give_up = self.acc_start + 15
        self.raw_capturing = False
        self.root.after(50, self.acc_tick)

    def acc_tick(self):
        if not self.steps[self.idx][0].startswith("accpose") or not hasattr(self, "acc_start"):
            return
        now = time.monotonic()
        if now < self.acc_start:
            self.status.configure(text=f"Siapkan pose... {self.acc_start - now:.0f}", fg="#123")
            self.root.after(100, self.acc_tick)
            return
        if not self.raw_capturing:
            self.raw_buf, self.raw_capturing = [], True
        mean = C.still_mean(self.raw_buf)
        if mean is not None:
            self.raw_capturing = False
            del self.acc_start
            self.acc_means[self.acc_k] = mean
            self.say(self.title.cget("text"), "Pose terekam.", "✓ OK", "#1a7f37")
            self.buttons(("Lanjut", self.next, True), ("Ulangi", lambda: self.step_accpose(self.acc_k), False))
            return
        if now > self.acc_give_up:
            self.raw_capturing = False
            del self.acc_start
            self.say(self.title.cget("text"), "Tangan belum terdeteksi diam selama 15 detik. Tahan pose lebih tenang "
                     "(boleh sandarkan siku di meja), lalu ulangi.", "✗ belum diam", "#c0392b")
            self.buttons(("Ulangi", lambda: self.acc_capture(self.acc_k), True))
            return
        self.status.configure(text="● tahan diam...", fg="#c0392b")
        self.root.after(100, self.acc_tick)

    def step_accfit(self):
        self.set_raw(False)
        n_pose = len(C.ACC_POSES)
        if len(self.acc_means) < n_pose:
            self.say("Kalibrasi accel", "Ada pose yang belum terekam.", "✗", "#c0392b")
            self.buttons(("Ulangi pose", self.redo_acc, True))
            return
        self.acc_fits = {}
        lines, any_ok = [], False
        for slot in range(6):
            if not self.boot.slot_ok.get(slot, True):
                continue
            fit = C.fit_accel(np.stack([self.acc_means[k][slot] for k in range(n_pose)]))
            self.acc_fits[slot] = fit
            ch = self.boot.slot_channel.get(slot)
            name = C.PART_ID[C.PARTS[slot]]
            if fit["ok"]:
                any_ok = True
                lines.append(f"✓ {name} (ch{ch}): galat {fit['rms_before']:.2f} → {fit['rms_after']:.2f} m/s²")
            else:
                lines.append(f"✗ {name} (ch{ch}): {'; '.join(fit['notes'])}")
        self.say("Kalibrasi accel", "\n".join(lines) + "\n\nGalat = selisih |percepatan| dari gravitasi saat diam.",
                 "Siap disimpan ke jam" if any_ok else "✗ belum bisa disimpan", "#123" if any_ok else "#c0392b")
        btns = [("Simpan ke jam", self.acc_save, True)] if any_ok else []
        self.buttons(*btns, ("Ulangi pose", self.redo_acc, not any_ok))

    def redo_acc(self):
        self.acc_means = {}
        self.mark(self.idx, "○", "#123")
        self.idx = [k for k, _ in self.steps].index("accpose:0")
        self.show()

    def acc_save(self):
        self.acc_saved, self.acc_saved_failed = set(), []
        self.acc_expect = set()
        for slot, fit in self.acc_fits.items():
            if fit["ok"]:
                ch = self.boot.slot_channel[slot]
                self.link.send(C.acc_cal_command(ch, fit))
                self.acc_expect.add(ch)
        self.buttons()
        self.status.configure(text="⏳ menyimpan...", fg="#123")
        self.acc_deadline = time.monotonic() + 3
        self.root.after(100, self.acc_wait_saved)

    def acc_wait_saved(self):
        if self.acc_expect <= self.acc_saved or time.monotonic() > self.acc_deadline:
            missing = self.acc_expect - self.acc_saved
            if missing or self.acc_saved_failed:
                self.status.configure(text=f"✗ gagal menyimpan channel {sorted(missing)} {self.acc_saved_failed}",
                                      fg="#c0392b")
                self.buttons(("Coba simpan lagi", self.acc_save, True))
                return
            self.say("Kalibrasi accel", "Tersimpan di jam. Sekarang tahan tangan DIAM di posisi apa saja, lalu klik Periksa.",
                     "✓ tersimpan", "#1a7f37")
            self.buttons(("Periksa", self.acc_verify_start, True), ("Lewati", self.next, False))
            return
        self.root.after(100, self.acc_wait_saved)

    def acc_verify_start(self):
        self.axis_read = {}
        self.link.send("a")
        self.buttons()
        self.acc_deadline = time.monotonic() + 2
        self.root.after(200, self.acc_verify_done)

    def acc_verify_done(self):
        if len(self.axis_read) < self.boot.ok_count() and time.monotonic() < self.acc_deadline:
            self.root.after(100, self.acc_verify_done)
            return
        self.acc_verify = {p: float(np.linalg.norm(v)) for p, v in self.axis_read.items()}
        bad = [p for p, n in self.acc_verify.items() if abs(n - C.GRAVITY) > 0.3]
        lines = [f"{'✓' if abs(n - C.GRAVITY) <= 0.3 else '✗'} {C.PART_ID[p]}: |a| = {n:.2f} m/s²"
                 for p, n in self.acc_verify.items()]
        self.say("Kalibrasi accel", "Sesudah kalibrasi, saat diam semua sensor seharusnya ±9,81:\n" + "\n".join(lines),
                 "✓ OK" if not bad else "⚠ ada yang meleset: tahan lebih diam lalu Periksa lagi",
                 "#1a7f37" if not bad else "#b9770e")
        self.buttons(("Lanjut", self.next, True), ("Periksa lagi", self.acc_verify_start, False))

    def step_finger(self, part):
        self.say(f"Goyang {C.PART_ID[part].upper()}",
                 f"Tangan diam di meja. Klik Mulai, lalu tekuk-luruskan {C.PART_ID[part].upper()} saja "
                 f"berulang-ulang selama 4 detik. Jari lain dan telapak tetap diam.")
        self.buttons(("Mulai", lambda: self.capture(*self.TIMING["finger"], lambda fr: self.finger_done(part, fr)), True))

    def finger_done(self, part, frames):
        motion = C.motion_per_slot(frames)
        exclude = {s for p, s in self.part_slot.items() if p != part}
        slot, ratio = C.pick_moving_slot(motion, exclude)
        info = {"motion_deg": [round(float(m), 1) for m in motion], "slot": slot, "ratio": round(float(ratio), 2)}
        self.finger_info[part] = info
        if slot is None:
            self.say(f"Goyang {C.PART_ID[part].upper()}", "Tidak ada sensor yang bergerak jelas. Pastikan jari "
                     "ditekuk cukup jauh, lalu ulangi.", "✗ belum terdeteksi", "#c0392b")
            self.buttons(("Ulangi", lambda: self.step_finger(part), True))
            return
        ch = self.boot.slot_channel.get(slot)
        clear = ratio >= 1.5
        self.part_slot[part] = slot
        if clear:
            self.say(f"Goyang {C.PART_ID[part].upper()}", f"Sensor {C.PART_ID[part]} ada di channel {ch}.",
                     f"✓ channel {ch}", "#1a7f37")
            self.buttons(("Lanjut", self.next, True), ("Ulangi", lambda: self.step_finger(part), False))
        else:
            self.say(f"Goyang {C.PART_ID[part].upper()}", f"Paling banyak bergerak: channel {ch}, tetapi sensor lain "
                     f"ikut bergerak (beda {ratio:.1f}x). Sebaiknya ulangi dengan jari lain lebih diam.",
                     "⚠ kurang jelas", "#b9770e")
            self.buttons(("Ulangi", lambda: self.step_finger(part), True), ("Terima", self.next, False))

    def step_pose(self, which):
        right = self.boot.side == "R"
        title, text = POSES[which]
        text = text.format(side_txt="sisi JEMPOL" if right else "sisi KELINGKING", face="KIRI" if right else "KANAN")
        self.say(title, text)
        self.buttons(("Rekam", lambda: self.capture(*self.TIMING["pose"], lambda fr: self.pose_done(which, fr)), True))

    def pose_done(self, which, frames):
        self.ups[which] = C.mean_up(frames)
        self.say(POSES[which][0], "Pose terekam.", "✓ OK", "#1a7f37")
        self.buttons(("Lanjut", self.next, True), ("Ulangi", lambda: self.step_pose(which), False))

    def assigned_slots(self) -> dict[str, int]:
        ps = dict(self.part_slot)
        left = [i for i in range(6) if i not in ps.values()]
        if "palm" not in ps and len(left) == 1:
            ps["palm"] = left[0]
        return ps

    def axis_results(self) -> dict[int, dict]:
        res = {}
        for i in range(6):
            if all(i in self.ups.get(p, {}) for p in "AB"):
                res[i] = C.derive_axis_map(self.ups["A"][i], self.ups["B"][i], self.ups.get("C", {}).get(i))
        return res

    def step_axis(self):
        ps = self.assigned_slots()
        res = self.axis_results()
        lines, warn = [], False
        for part in C.PARTS:
            slot = ps.get(part)
            r = res.get(slot) if slot is not None else None
            if r is None or not r["ok"]:
                lines.append(f"✗ {C.PART_ID[part]}: {'; '.join(r['notes']) if r else 'tidak terukur'}")
                warn = True
                continue
            codes = C.compose(r["codes"], self.boot.slot_map.get(slot, (1, 2, 3)))
            same = codes == self.boot.slot_map.get(slot, (1, 2, 3))
            note = "" if not r["notes"] else "  (" + "; ".join(r["notes"]) + ")"
            if r["notes"] and part != "thumb":
                warn = True
            lines.append(f"{'✓' if same else '↻'} {C.PART_ID[part]}: "
                         f"{'arah sudah benar' if same else 'perlu diubah ke ' + ' '.join(C.code_text(c) for c in codes)}{note}")
        self.say("Hasil arah sensor", "\n".join(lines) + "\n\n↻ = akan diperbaiki di config.h oleh Claude "
                 "(tidak perlu memasang ulang sensor).", "⚠ ada pose yang sebaiknya diulang" if warn else "✓ terukur",
                 "#b9770e" if warn else "#1a7f37")
        self.buttons(("Lanjut", self.next, True), ("Ulangi pose", self.redo_poses, False))

    def redo_poses(self):
        self.mark(self.idx, "○", "#123")
        self.idx = [k for k, _ in self.steps].index("pose:A")
        self.show()

    def step_button(self):
        self.btn_seen = []
        self.say("Tombol", "Tekan tombol B1 sekali (sebentar).", "⏳ menunggu B1...")
        self.buttons(("Lewati", self.skip, False))
        self.root.after(100, self.wait_button)

    def wait_button(self):
        if self.steps[self.idx][0] != "button":
            return
        if "B1 tekan" in self.btn_seen and "B2 tahan" in self.btn_seen:
            self.answers["button"] = "ok"
            self.say("Tombol", "Kedua tombol terbaca dengan benar.", "✓ OK", "#1a7f37")
            self.buttons(("Lanjut", self.next, True))
            return
        if "B1 tekan" in self.btn_seen:
            self.say("Tombol", "B1 terbaca. Sekarang TAHAN tombol B2 sekitar 2 detik.", "⏳ menunggu B2 ditahan...")
        self.root.after(100, self.wait_button)

    def step_oled(self):
        self.link.send("d")
        self.say("Layar OLED", "Lihat layar jam.\nApakah tertulis \"Tes layar Signova kanan\" dan \"B1: YA  B2: BUKAN\"?")
        self.buttons(("Ya, terlihat", lambda: self.answer("oled", "ok"), True),
                     ("Tidak / acak", lambda: self.answer("oled", "tidak"), False))

    def step_audio(self):
        self.say("Suara (DFPlayer)", "Perlu kartu SD berisi folder MP3 dengan file 0001.mp3.\nKlik Putar, lalu dengarkan.")
        self.buttons(("Putar", self.play, True), ("Tidak ada kartu SD, lewati", self.skip, False))

    def play(self):
        self.link.send("k")
        self.say("Suara (DFPlayer)", "Apakah terdengar suara?")
        self.buttons(("Ya", lambda: self.answer("audio", "ok"), True), ("Tidak", lambda: self.answer("audio", "tidak"), False),
                     ("Putar lagi", self.play, False))

    def answer(self, key, val):
        self.answers[key] = val
        if val == "ok":
            self.next()
        else:
            self.mark(self.idx, "✗", "#c0392b")
            self.idx += 1
            self.show()

    def step_done(self):
        path = self.save()
        shown = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        self.say("Selesai", f"Hasil sudah disimpan:\n{shown}\n\nCukup bilang ke Claude: \"sudah\". "
                 f"Claude akan membaca hasilnya, memperbaiki config.h, dan mem-flash ulang.", "✓ selesai", "#1a7f37")
        self.buttons(("Tutup", self.quit, True))

    # ------------------------------------------------------------ capture
    def capture(self, countdown, seconds, done):
        self.cap_done = done
        self.countdown_until = time.monotonic() + countdown
        self.cap_seconds = seconds
        self.capturing = False
        self.buttons()
        self.root.after(50, self.capture_tick)

    def capture_tick(self):
        now = time.monotonic()
        if not self.capturing:
            left = self.countdown_until - now
            if left > 0:
                self.status.configure(text=f"Siap-siap... {left:.0f}", fg="#123")
                self.root.after(100, self.capture_tick)
                return
            self.capturing, self.cap_frames, self.cap_until = True, [], now + self.cap_seconds
        left = self.cap_until - now
        if left > 0:
            self.status.configure(text=f"● MEREKAM... {left:.1f} s", fg="#c0392b")
            self.root.after(100, self.capture_tick)
            return
        self.capturing = False
        frames = self.cap_frames
        if len(frames) < self.cap_seconds * 25:
            self.status.configure(text=f"✗ data terlalu sedikit ({len(frames)} frame). Kabel longgar?", fg="#c0392b")
            self.buttons(("Ulangi", self.show, True))
            return
        self.cap_done(frames)

    # ------------------------------------------------------------ serial polling
    def poll(self):
        if self.link is not None:
            while True:
                try:
                    _, line = self.link.lines.get_nowait()
                except queue.Empty:
                    break
                f = parse_serial_line(line)
                if f is not None:
                    if self.capturing:
                        self.cap_frames.append(f)
                    continue
                raw = C.parse_raw_line(line)
                if raw is not None:
                    if self.raw_capturing:
                        self.raw_buf.append(raw)
                    continue
                if line.startswith("[ACC] tersimpan ch"):
                    self.acc_saved.add(int(line.rsplit("ch", 1)[1]))
                elif line.startswith("[ACC] GAGAL"):
                    self.acc_saved_failed.append(line[6:])
                ax = C.parse_axis_line(line)
                if ax is not None:
                    self.axis_read[ax[0]] = ax[1]
                self.boot.feed(line)
                if line.startswith("[CAL] hasil kalibrasi gyro:"):
                    self.cal_result = "OK" if ": OK" in line else line.split(":", 1)[1].split("(")[0].strip()
                    self.gyro_ok_once |= self.cal_result == "OK"
                if line.startswith("[BTN]"):
                    self.btn_seen.append(line[6:].strip())
                if line.strip():
                    self.log_lines = (self.log_lines + [line])[-4:]
                    self.log.configure(text="\n".join(self.log_lines))
            if not self.link.alive:
                self.status.configure(text="✗ kabel USB terputus", fg="#c0392b")
        self.root.after(50, self.poll)

    # ------------------------------------------------------------ result
    def save(self) -> Path:
        ps = self.assigned_slots() if self.mode == "full" else {p: i for i, p in enumerate(C.PARTS)}
        snippet, data = C.config_snippet(ps, self.boot, self.axis_results())
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        side = {"R": "kanan", "L": "kiri"}.get(self.boot.side, "jam") + ("_accel" if self.mode == "accel" else "")
        result = {
            "side": self.boot.side, "time": stamp, "fusion": self.boot.fusion,
            "boot_slot_channel": self.boot.slot_channel, "boot_slot_ok": self.boot.slot_ok,
            "boot_slot_map": {k: list(v) for k, v in self.boot.slot_map.items()},
            "gyro_cal": self.cal_result, "fingers": self.finger_info, "part_slot": ps,
            "up_vectors": {p: {k: [round(float(x), 4) for x in v] for k, v in d.items()} for p, d in self.ups.items()},
            "parts": data, "answers": self.answers, "config_snippet": snippet,
            "acc_cal": {str(self.boot.slot_channel.get(sl)): {"part": C.PARTS[sl], **fit,
                                                              "saved": self.boot.slot_channel.get(sl) in self.acc_saved}
                        for sl, fit in self.acc_fits.items()},
            "acc_verify_norm": self.acc_verify,
        }
        path = OUT_DIR / f"{side}_{stamp}.json"
        path.write_text(json.dumps(result, indent=2, default=str))
        path.with_suffix(".txt").write_text(snippet + "\n")
        self.saved = path
        return path

    def quit(self):
        if self.link is not None:
            self.link.close()
        self.root.destroy()


# ---------------------------------------------------------------- simulated watch for --demo / tests
class DemoLink:
    """Fake watch: shuffled channels and odd sensor mountings; reacts to the wizard's instructions via
    `pose` / `wiggle` attributes (the demo sets them from the step being shown)."""

    CHANNELS = (7, 2, 3, 4, 5, 6)
    TRUE_PART = ("palm", "index", "thumb", "middle", "pinky", "ring")      # what is really on each slot
    MOUNT = ((1, 2, 3), (-1, 2, -3), (2, -1, 3), (1, 2, 3), (1, -3, 2), (1, 2, 3))   # contract <- chip codes

    def __init__(self, side="R"):
        from signova.rotations import matrix_to_quat
        self.lines: queue.Queue = queue.Queue()
        self.alive, self.csv_on, self.side = True, False, side
        self.pose, self.wiggle = "A", None
        self.cal_fail_next = 0
        self.raw_on, self.acc_pose = False, 0
        rng = np.random.default_rng(3)
        self.acc_off = rng.normal(0, 0.35, (6, 3))                 # like the real watch: offsets of a few tenths
        self.acc_scale = 1 + rng.normal(0, 0.04, (6, 3))           # and scale errors of a few %
        self.acc_cal: dict[int, tuple] = {}
        self._mq = []
        for codes in self.MOUNT:
            R = np.zeros((3, 3))
            for i, c in enumerate(codes):
                R[abs(c) - 1, i] = 1 if c > 0 else -1
            self._mq.append(matrix_to_quat(R))
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _emit(self, s):
        self.lines.put((time.monotonic(), s))

    def _run(self):
        from signova.rotations import quat_conj, quat_from_rotvec, quat_mul
        time.sleep(0.3)
        self._emit(f"[BOOT] Signova watch {'KANAN' if self.side == 'R' else 'KIRI'}, fw 1.0, fusi Mahony")
        for i, p in enumerate(C.PARTS):
            self._emit(f"[IMU] {p:<6} TCA ch{self.CHANNELS[i]}: OK (WHO_AM_I 0x68) map +X+Y+Z")
        self._emit('[BLE] iklan sebagai "Signova-R"')
        self._emit("[CAL] hasil kalibrasi gyro: OK (sensor 0x3F)")
        pose_rot = {"A": np.zeros(3), "B": np.array([0, np.pi / 2, 0]), "C": np.array([np.pi / 2, 0, 0])}
        seq, t0, tick = 0, time.monotonic(), 0
        while not self._stop.is_set():
            time.sleep(0.02)
            tick += 1
            if self.raw_on and tick % 2 == 0:
                acc = self.raw_acc()
                self._emit("A," + ",".join(f"{v:.3f}" for v in acc.reshape(-1)) + "," + ",".join(["0.010"] * 6))
            if not self.csv_on:
                continue
            t = time.monotonic() - t0
            base = quat_from_rotvec(pose_rot.get(self.pose, np.zeros(3)))
            qs = []
            for i in range(6):
                q = base
                if self.wiggle is not None and self.TRUE_PART[i] == self.wiggle:
                    q = quat_mul(q, quat_from_rotvec(np.array([0, 0.7 * np.sin(2 * np.pi * 1.5 * t), 0])))
                q = quat_mul(q, quat_conj(self._mq[i]))          # chip orientation = contract * map^-1
                qs.append(q)
            vals = np.concatenate(qs)
            self._emit(f"{seq}," + ",".join(f"{v:.4f}" for v in vals) + ",0.000,0.000,0.000,0.00,0.00,9.81")
            seq = (seq + 1) & 0xFFFF

    ACC_HAND = (np.zeros(3), np.array([np.pi, 0, 0]), np.array([np.pi / 2, 0, 0]), np.array([-np.pi / 2, 0, 0]),
                np.array([0, -np.pi / 2, 0]), np.array([0, np.pi / 2, 0]))

    def true_acc_chip(self) -> np.ndarray:
        from signova.rotations import quat_conj, quat_from_rotvec, quat_mul
        hand = quat_from_rotvec(self.ACC_HAND[self.acc_pose])
        return np.stack([C.up_in_body(quat_mul(hand, quat_conj(self._mq[i]))) * C.GRAVITY for i in range(6)])

    def raw_acc(self) -> np.ndarray:
        return self.true_acc_chip() / self.acc_scale + self.acc_off

    def send(self, s):
        if s.startswith("K "):
            p = s.split()
            ch = int(p[1])
            slot = self.CHANNELS.index(ch)
            self.acc_cal[slot] = (np.array([float(x) for x in p[2:5]]), np.array([float(x) for x in p[5:8]]))
            self._emit(f"[ACC] tersimpan ch{ch}")
            return
        if s == "r":
            self.raw_on = not self.raw_on
            return
        if s == "a":
            raw = self.raw_acc()
            for i, part in enumerate(C.PARTS):
                o, sc = self.acc_cal.get(i, (np.zeros(3), np.ones(3)))
                v = (raw[i] - o) * sc
                self._emit(f"  {part:<6} : X {v[0]:+6.2f}  Y {v[1]:+6.2f}  Z {v[2]:+6.2f}   -> atas = +Z")
            return
        if s == "s":
            self.csv_on = not self.csv_on
        elif s == "g":
            if self.cal_fail_next > 0:
                self.cal_fail_next -= 1
                msg = "[CAL] hasil kalibrasi gyro: tangan bergerak (sensor 0x3F)"
            else:
                msg = "[CAL] hasil kalibrasi gyro: OK (sensor 0x3F)"
            threading.Timer(0.5, lambda: self._emit(msg)).start()

    def set_csv(self, on):
        if on != self.csv_on:
            self.send("s")

    def close(self):
        self._stop.set()


def attach_demo(app: App, demo: DemoLink, root: tk.Tk) -> None:
    """The demo hand follows the instructions on screen."""
    def follow():
        kind = app.steps[app.idx][0] if app.idx < len(app.steps) else ""
        demo.wiggle = kind.split(":")[1] if kind.startswith("finger:") and app.capturing else None
        if kind.startswith("pose:"):
            demo.pose = kind.split(":")[1]
        if kind.startswith("accpose:"):
            demo.acc_pose = int(kind.split(":")[1])
        if kind == "button" and not app.btn_seen:
            demo._emit("[BTN] B1 tekan")
            demo._emit("[BTN] B2 tahan")
        root.after(50, follow)
    follow()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="port serial (bawaan: deteksi otomatis)")
    ap.add_argument("--demo", action="store_true", help="jam tiruan (tanpa hardware)")
    ap.add_argument("--accel", action="store_true", help="hanya kalibrasi accelerometer (6 pose)")
    args = ap.parse_args(argv)
    mode = "accel" if args.accel else "full"
    root = tk.Tk()
    if args.demo:
        demo = DemoLink()
        app = App(root, lambda: demo, "DEMO (jam tiruan)", mode)
        attach_demo(app, demo, root)
    else:
        port = args.port or C.find_port()
        app = App(root, lambda: C.SerialLink(port or C.find_port() or "/dev/ttyACM0"), port or "belum ditemukan", mode)
    root.mainloop()
    if app.saved:
        print(f"Hasil: {app.saved}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
