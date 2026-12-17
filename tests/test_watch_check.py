"""Guided watch check: axis-map derivation, sensor-order detection, boot parsing, and the GUI wizard
end-to-end against its simulated watch (shuffled channels, odd sensor mountings)."""

from __future__ import annotations

import itertools
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from signova import watch_check as C
from signova.rotations import matrix_to_quat, quat_conj, quat_from_rotvec, quat_mul

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

POSE = {"A": np.zeros(3), "B": np.array([0, np.pi / 2, 0]), "C": np.array([np.pi / 2, 0, 0])}


def map_quat(codes):
    R = np.zeros((3, 3))
    for i, c in enumerate(codes):
        R[abs(c) - 1, i] = 1 if c > 0 else -1
    return matrix_to_quat(R)


def proper_maps():
    for perm in itertools.permutations((1, 2, 3)):
        for signs in itertools.product((1, -1), repeat=3):
            codes = tuple(s * p for s, p in zip(signs, perm))
            if C.det_codes(codes) == 1:
                yield codes


def test_all_24_mountings_recovered_from_three_poses():
    maps = list(proper_maps())
    assert len(maps) == 24
    rng = np.random.default_rng(1)
    for codes in maps:
        ups = {}
        for k, rv in POSE.items():
            wobble = quat_from_rotvec(rng.normal(0, 0.08, 3))          # pose held ~5 deg off
            q_contract = quat_mul(quat_from_rotvec(rv), wobble)
            q_chip = quat_mul(q_contract, quat_conj(map_quat(codes)))   # what an identity-map firmware reports
            ups[k] = C.up_in_body(q_chip)
        r = C.derive_axis_map(ups["A"], ups["B"], ups["C"])
        assert r["ok"] and r["codes"] == codes and r["check_c"], (codes, r)


def test_compose_with_current_firmware_map():
    current = (-1, 2, -3)     # firmware already flips X and Z
    true = (2, -1, 3)         # contract <- chip
    # derived (contract <- current body): current body axis j = current[j] (chip) => find d with compose(d, current) == true
    d = []
    for c in true:
        j = [abs(x) for x in current].index(abs(c))
        d.append((1 if (c > 0) == (current[j] > 0) else -1) * (j + 1))
    assert C.compose(tuple(d), current) == true


def test_bad_poses_reported():
    r = C.derive_axis_map(np.array([0, 0, 1.0]), np.array([0, 0, -1.0]), None)
    assert not r["ok"]
    # A held ~45 deg off; C answers +Y while the derived Y is -Y (X = -X chip, Z = +Z chip)
    r = C.derive_axis_map(np.array([0.7, 0, 0.71]), np.array([1.0, 0, 0]), np.array([0, 1.0, 0]))
    assert r["ok"] and any("pose A" in n for n in r["notes"]) and r["check_c"] is False


def test_pick_moving_slot():
    slot, ratio = C.pick_moving_slot(np.array([3, 150, 20, 5, 4, 2.0]), exclude=set())
    assert slot == 1 and ratio > 7
    slot, _ = C.pick_moving_slot(np.array([3, 150, 20, 5, 4, 2.0]), exclude={1})
    assert slot == 2
    assert C.pick_moving_slot(np.array([3, 8, 5, 5, 4, 2.0]), exclude=set())[0] is None   # nothing really moved


def test_boot_info_parsing():
    b = C.BootInfo()
    for line in ["[BOOT] Signova watch KANAN, fw 1.0, fusi Mahony",
                 "[IMU] palm   TCA ch7: OK (WHO_AM_I 0x68) map +X+Y+Z",
                 "[IMU] thumb  TCA ch2: TIDAK ADA (WHO_AM_I 0x00) map -X+Y-Z",
                 "[IMU] index  TCA ch3: OK (WHO_AM_I 0x68)",          # older firmware: no map
                 '[BLE] iklan sebagai "Signova-R"']:
        b.feed(line)
    assert b.side == "R" and b.ready and b.slot_channel == {0: 7, 1: 2, 2: 3}
    assert b.slot_ok == {0: True, 1: False, 2: True} and b.slot_map == {0: (1, 2, 3), 1: (-1, 2, -3)}


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="perlu layar (DISPLAY)")
def test_gui_wizard_end_to_end_with_demo_watch(tmp_path, monkeypatch):
    import tkinter as tk
    import watch_check_gui as G
    monkeypatch.setattr(G, "OUT_DIR", tmp_path)
    monkeypatch.setattr(G.App, "TIMING", {"finger": (0.1, 0.8), "pose": (0.1, 0.5), "gyro": 0.2, "acc": 0.2})
    root = tk.Tk()
    root.withdraw()
    demo = G.DemoLink()
    app = G.App(root, lambda: demo, "DEMO")
    G.attach_demo(app, demo, root)

    def pump(cond, timeout=8.0):
        t = time.monotonic() + timeout
        while time.monotonic() < t:
            root.update()
            if cond():
                return
            time.sleep(0.01)
        raise AssertionError(f"timeout; title={app.title.cget('text')} status={app.status.cget('text')}")

    def click(label):
        for b in app.btns.winfo_children():
            if b.cget("text").startswith(label):
                b.invoke()
                return
        raise AssertionError(f"tombol {label!r} tidak ada: {[b.cget('text') for b in app.btns.winfo_children()]}")

    def has_button(label):
        return any(b.cget("text").startswith(label) for b in app.btns.winfo_children())

    try:
        click("Sambungkan")
        pump(lambda: app.title.cget("text") == "Tersambung")
        click("Lanjut")                                    # -> gyro step: power-on calibration already OK
        assert "sudah berhasil" in app.text.cget("text")
        demo.cal_fail_next = 2                             # hand still moving for the first two attempts
        click("Ulangi kalibrasi")                          # countdown, then 'g', automatic retries
        pump(lambda: app.status.cget("text") == "✓ OK" and has_button("Lanjut"), timeout=15)
        assert app.gyro_tries == 3
        click("Lanjut")
        for k in range(6):                                 # accelerometer poses (full wizard)
            click("Rekam")
            pump(lambda: has_button("Lanjut"))
            click("Lanjut")
        click("Simpan ke jam")
        pump(lambda: has_button("Periksa"))
        click("Lewati")
        for part in G.FINGER_STEPS:
            assert app.steps[app.idx][0] == f"finger:{part}"
            click("Mulai")
            pump(lambda: has_button("Lanjut") or has_button("Ulangi"))
            assert "✓ channel" in app.status.cget("text"), app.status.cget("text")
            click("Lanjut")
        for k in "ABC":
            click("Rekam")
            pump(lambda: has_button("Lanjut"))
            click("Lanjut")
        assert app.steps[app.idx][0] == "axis"
        click("Lanjut")
        pump(lambda: has_button("Lanjut"))                 # buttons step (demo presses both)
        click("Lanjut")
        click("Ya")                                        # OLED
        click("Putar")
        click("Ya")                                        # audio
        assert app.steps[app.idx][0] == "done"
        saved = json.loads(app.saved.read_text())
    finally:
        demo.close()
        root.destroy()

    # truth from the demo watch: what is really on each slot, and its mounting
    truth_ch = {part: G.DemoLink.CHANNELS[i] for i, part in enumerate(G.DemoLink.TRUE_PART)}
    truth_map = {part: G.DemoLink.MOUNT[i] for i, part in enumerate(G.DemoLink.TRUE_PART)}
    for part in C.PARTS:
        assert saved["parts"][part]["channel"] == truth_ch[part], part
        assert tuple(saved["parts"][part]["axis_map"]) == truth_map[part], part
    assert "SENSOR_TCA_CH[proto::N_SENSORS] = {7, 3, 2, 4, 6, 5};" in saved["config_snippet"]
    assert saved["answers"] == {"button": "ok", "oled": "ok", "audio": "ok"}


# ---------------------------------------------------------------- accelerometer calibration
def test_fit_accel_recovers_offset_and_scale():
    rng = np.random.default_rng(5)
    true_off, true_sc = np.array([0.4, -0.6, 0.25]), np.array([1.05, 0.93, 1.02])
    dirs = [np.array(d, float) for d in ([0, 0, 1], [0, 0, -1], [0, 1, 0], [0, -1, 0], [1, 0, 0], [-1, 0, 0])]
    # hand poses are never exact: tilt each a little
    means = []
    for d in dirs:
        d = d + rng.normal(0, 0.08, 3)
        a = C.GRAVITY * d / np.linalg.norm(d)
        means.append(a / true_sc + true_off + rng.normal(0, 0.01, 3))
    fit = C.fit_accel(np.array(means))
    assert fit["ok"], fit
    np.testing.assert_allclose(fit["offset"], true_off, atol=0.03)
    np.testing.assert_allclose(fit["scale"], true_sc, atol=0.005)
    assert fit["rms_before"] > 0.3 and fit["rms_after"] < 0.05


def test_fit_accel_refuses_poor_coverage():
    means = np.array([[0, 0, 9.8], [0, 0.5, 9.7], [0.3, 0, 9.8], [0, 0, 9.81], [0.1, 0.1, 9.8], [0, 0, 9.79]])
    fit = C.fit_accel(means)
    assert not fit["ok"] and "kurang lengkap" in fit["notes"][0] and fit["scale"] == [1.0, 1.0, 1.0]


def test_raw_and_axis_line_parsing():
    acc, g = C.parse_raw_line("A," + ",".join(str(x) for x in range(18)) + ",0.01,0.02,0.03,0.04,0.05,0.06")
    assert acc.shape == (6, 3) and acc[5, 2] == 17 and g[5] == 0.06
    assert C.parse_raw_line("A,1,2") is None and C.parse_raw_line("[RAW] ON") is None
    part, v = C.parse_axis_line("  middle : X  -1.17  Y  +2.66  Z  -9.47   -> atas = -Z")
    assert part == "middle" and np.allclose(v, [-1.17, 2.66, -9.47])
    assert C.acc_cal_command(2, {"offset": [0.1, -0.2, 0.3], "scale": [1.01, 0.99, 1.0]}) == \
        "K 2 0.1000 -0.2000 0.3000 1.01000 0.99000 1.00000\n"


def test_still_mean_needs_quiet_window():
    quiet = [(np.ones((6, 3)), np.full(6, 0.02))] * 30
    assert np.allclose(C.still_mean(quiet), 1.0)
    moving = quiet[:-5] + [(np.ones((6, 3)), np.full(6, 0.5))] * 5
    assert C.still_mean(moving) is None and C.still_mean(quiet[:10]) is None


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="perlu layar (DISPLAY)")
def test_gui_accel_calibration_with_demo_watch(tmp_path, monkeypatch):
    import tkinter as tk
    import watch_check_gui as G
    monkeypatch.setattr(G, "OUT_DIR", tmp_path)
    monkeypatch.setattr(G.App, "TIMING", {"finger": (0.1, 0.8), "pose": (0.1, 0.5), "gyro": 0.2, "acc": 0.2})
    root = tk.Tk()
    root.withdraw()
    demo = G.DemoLink()
    app = G.App(root, lambda: demo, "DEMO", mode="accel")
    G.attach_demo(app, demo, root)

    def pump(cond, timeout=8.0):
        t = time.monotonic() + timeout
        while time.monotonic() < t:
            root.update()
            if cond():
                return
            time.sleep(0.01)
        raise AssertionError(f"timeout; title={app.title.cget('text')} status={app.status.cget('text')}")

    def click(label):
        for b in app.btns.winfo_children():
            if b.cget("text").startswith(label):
                b.invoke()
                return
        raise AssertionError(f"{label!r} not in {[b.cget('text') for b in app.btns.winfo_children()]}")

    def has(label):
        return any(b.cget("text").startswith(label) for b in app.btns.winfo_children())

    try:
        click("Sambungkan")
        pump(lambda: app.title.cget("text") == "Tersambung")
        click("Lanjut")
        for k in range(6):
            assert app.steps[app.idx][0] == f"accpose:{k}"
            click("Rekam")
            pump(lambda: has("Lanjut"))
            click("Lanjut")
        assert app.steps[app.idx][0] == "accfit"
        assert app.text.cget("text").count("✓") == 6, app.text.cget("text")
        click("Simpan ke jam")
        pump(lambda: has("Periksa"))
        click("Periksa")
        pump(lambda: has("Lanjut"))
        assert app.status.cget("text") == "✓ OK", app.text.cget("text")
        click("Lanjut")
        assert app.steps[app.idx][0] == "done"
        saved = json.loads(app.saved.read_text())
    finally:
        demo.close()
        root.destroy()
    assert app.saved.name.startswith("kanan_accel_")
    for ch, r in saved["acc_cal"].items():
        slot = G.DemoLink.CHANNELS.index(int(ch))
        assert r["saved"] and r["rms_after"] < 0.05
        np.testing.assert_allclose(r["offset"], demo.acc_off[slot], atol=0.03)
        np.testing.assert_allclose(r["scale"], demo.acc_scale[slot], atol=0.005)
    assert all(abs(n - C.GRAVITY) < 0.05 for n in saved["acc_verify_norm"].values())
