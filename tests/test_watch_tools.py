"""Watch tools: protocol decoder (checked against the firmware's own C++ structs), pose calibration,
sequence tracking, the BLE tool's link logic, and tools/watch_serial.py end-to-end against the
firmware simulation (firmware/signova_watch/tests/sim) over a pseudo-terminal."""

from __future__ import annotations

import asyncio
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from signova import watch as W
from signova.rotations import FINGERS, quat_from_rotvec, quat_mul

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware" / "signova_watch"
sys.path.insert(0, str(ROOT / "tools"))

needs_gxx = pytest.mark.skipif(shutil.which("g++") is None, reason="g++ tidak ada")


def rotz(deg):
    return quat_from_rotvec(np.array([0, 0, np.deg2rad(deg)]))


def roty(deg):
    return quat_from_rotvec(np.array([0, np.deg2rad(deg), 0]))


def rotx(deg):
    return quat_from_rotvec(np.array([np.deg2rad(deg), 0, 0]))


# ---------------------------------------------------------------- protocol vs firmware structs
GOLDEN_CPP = r"""
#include "protocol.h"
#include "quat_math.h"
#include <cstdio>
static void hex(const char* tag, const void* p, size_t n) {
  printf("%s ", tag);
  for (size_t i = 0; i < n; i++) printf("%02x", ((const unsigned char*)p)[i]);
  printf("\n");
}
int main() {
  proto::FramePkt f{};
  f.type = proto::PKT_FRAME; f.flags = 0x09; f.seq = 0xBEEF; f.t_us = 0x12345678u;
  for (int i = 0; i < 6; i++) for (int j = 0; j < 4; j++) f.q[i][j] = sq::qToI16((i * 4 + j - 10) / 20.0f);
  f.gyro[0] = sq::toI16(-3.5f, proto::GYRO_UNITS); f.gyro[1] = sq::toI16(0.25f, proto::GYRO_UNITS);
  f.gyro[2] = sq::toI16(12.0f, proto::GYRO_UNITS);
  f.acc[0] = sq::toI16(9.81f, proto::ACC_UNITS); f.acc[1] = sq::toI16(-78.4f, proto::ACC_UNITS);
  f.acc[2] = sq::toI16(0.05f, proto::ACC_UNITS);
  f.ok_mask = 0x2F;
  hex("F", &f, sizeof(f));
  proto::StatusPayload s{1, 0, 0x3F, 0x0B, 247, 0, 123, 4567, 8, 9};
  unsigned char sb[2 + sizeof(s)] = {proto::EV_STATUS, 7};
  memcpy(sb + 2, &s, sizeof(s)); hex("S", sb, sizeof(sb));
  proto::HelloPayload h{1, 1, 1, 0, 0, 6, 50, 7, 500, 100, 8, 73};
  unsigned char hb[2 + sizeof(h)] = {proto::EV_HELLO, 3};
  memcpy(hb + 2, &h, sizeof(h)); hex("H", hb, sizeof(hb));
  printf("U %s %s %s %s\n", SIGNOVA_SVC_UUID, SIGNOVA_CMD_UUID, SIGNOVA_FRAME_UUID, SIGNOVA_EVENT_UUID);
  printf("C %d %d %d %d %d %d %d %d %d %d %d\n", proto::CMD_HELLO, proto::CMD_PING, proto::CMD_GET_STATUS,
         proto::CMD_STREAM_START, proto::CMD_STREAM_STOP, proto::CMD_GYRO_CAL, proto::CMD_SET_TIME,
         proto::CMD_DISPLAY_TEXT, proto::CMD_PLAY, proto::CMD_AUDIO_STOP, proto::CMD_SET_VOLUME);
}
"""


@pytest.fixture(scope="module")
def golden(tmp_path_factory):
    if shutil.which("g++") is None:
        pytest.skip("g++ tidak ada")
    d = tmp_path_factory.mktemp("golden")
    (d / "g.cpp").write_text(GOLDEN_CPP)
    subprocess.run(["g++", "-std=c++17", f"-I{FW}", str(d / "g.cpp"), "-o", str(d / "g")], check=True)
    out = subprocess.run([str(d / "g")], check=True, capture_output=True, text=True).stdout
    return {line[0]: line[2:].strip() for line in out.splitlines()}


def test_frame_decoder_matches_firmware_struct(golden):
    f = W.decode_frame(bytes.fromhex(golden["F"]))
    assert (f.seq, f.t_us, f.flags, f.ok_mask) == (0xBEEF, 0x12345678, 0x09, 0x2F)
    expect_q = np.array([(k - 10) / 20 for k in range(24)]).reshape(6, 4)
    np.testing.assert_allclose(f.q, expect_q, atol=1 / 16384)
    np.testing.assert_allclose(f.gyro, [-3.5, 0.25, 12.0], atol=1 / 500)
    np.testing.assert_allclose(f.acc, [9.81, -78.4, 0.05], atol=0.01)
    assert f.ok(0) and not f.ok(4)


def test_event_decoder_matches_firmware_struct(golden):
    s = W.decode_event(bytes.fromhex(golden["S"]))
    assert s["name"] == "STATUS" and s["side"] == "R" and s["ok_mask"] == 0x3F
    assert s["streaming"] and s["bias_ok"] and not s["calibrating"] and s["time_set"]
    assert (s["mtu"], s["uptime_s"], s["frames_sent"], s["notify_fail"], s["sample_overrun"]) == (247, 123, 4567, 8, 9)
    h = W.decode_event(bytes.fromhex(golden["H"]))
    assert h["name"] == "HELLO" and h["side"] == "R" and h["rate_hz"] == 50 and h["caps"] == 7
    assert (h["gyro_units"], h["acc_units"], h["acc_fs_g"], h["min_mtu"]) == (500, 100, 8, 73)


def test_uuids_and_command_codes_match_firmware(golden):
    assert golden["U"].split() == [W.SVC_UUID, W.CMD_UUID, W.FRAME_UUID, W.EVENT_UUID]
    assert [int(x) for x in golden["C"].split()] == [
        W.CMD_HELLO, W.CMD_PING, W.CMD_GET_STATUS, W.CMD_STREAM_START, W.CMD_STREAM_STOP, W.CMD_GYRO_CAL,
        W.CMD_SET_TIME, W.CMD_DISPLAY_TEXT, W.CMD_PLAY, W.CMD_AUDIO_STOP, W.CMD_SET_VOLUME]


def test_command_payloads():
    assert W.play_payload([3, 260], append=True) == bytes([1, 2, 3, 0, 4, 1])
    assert W.display_text_payload("Makan?", prompt=True) == b"\x01Makan?"
    assert len(W.display_text_payload("x" * 300)) == 121
    assert struct.unpack("<Ih", W.set_time_payload(1765700000, 420)) == (1765700000, 420)
    assert W.encode_cmd(W.CMD_PING, 300) == bytes([2, 44])


# ---------------------------------------------------------------- serial line, sequence
def test_parse_serial_line():
    q = np.tile([1.0, 0, 0, 0], 6)
    q[16:20] = 0   # ring invalid
    line = "17," + ",".join(f"{v:.4f}" for v in q) + ",0.100,-0.200,0.300,0.12,0.00,9.81"
    f = W.parse_serial_line(line)
    assert f.seq == 17 and f.ok_mask == 0b101111
    np.testing.assert_allclose(f.acc, [0.12, 0, 9.81])
    assert W.parse_serial_line("[IMU] palm   TCA ch0: OK") is None
    assert W.parse_serial_line("1,2,3") is None


def test_seq_tracker_loss_and_wrap():
    t = W.SeqTracker()
    for s in [65533, 65534, 65535, 0, 3, 4]:
        t.update(s)
    assert t.received == 6 and t.lost == 2 and t.resets == 0
    t.update(4)   # duplicate -> counted as restart, not loss
    t.update(100)
    assert t.resets == 1 and t.lost == 2 + 95


# ---------------------------------------------------------------- pose calibration
def make_frame(q6, acc=(0, 0, W.GRAVITY), gyro=(0, 0, 0), seq=0, ok=0x3F):
    return W.Frame(seq=seq, t_us=seq * 20000, flags=1, q=np.array(q6, float), gyro=np.array(gyro, float),
                   acc=np.array(acc, float), ok_mask=ok)


def test_pose_calibration_removes_yaw_and_mounting():
    rng = np.random.default_rng(0)
    yaw = 73.0                                                  # arbitrary watch heading
    mount = {f: quat_from_rotvec(rng.normal(0, 0.12, 3)) for f in FINGERS}   # ~7 deg mounting error per finger
    def hand(palm_q, bends):
        out = [palm_q]
        for f in FINGERS:
            out.append(quat_mul(quat_mul(palm_q, roty(bends[f])), mount[f]))
        return out
    flat = quat_mul(rotz(yaw), np.array([1.0, 0, 0, 0]))
    cal_frames = [make_frame(hand(flat, dict.fromkeys(FINGERS, 0.0)), seq=i) for i in range(20)]
    cal = W.PoseCalibration.from_frames(cal_frames)
    # after calibration: palm tilted 30 deg (roll), fingers bent
    bends = dict(zip(FINGERS, [20.0, 85.0, 60.0, 40.0, 10.0]))
    palm = quat_mul(rotz(yaw), rotx(30))
    up_body = np.array([0, np.sin(np.deg2rad(30)), np.cos(np.deg2rad(30))])   # R^T ez for rotx(30)
    f = make_frame(hand(palm, bends), acc=W.GRAVITY * up_body + np.array([1.0, 0, 0]))
    flex = cal.flexion(f)
    for k, v in bends.items():
        assert abs(flex[k] - v) < 5.0, (k, flex[k], v)   # residue of the ~7 deg mounting error (one-pose calibration)
    out = cal.apply(f)
    np.testing.assert_allclose(np.abs(out["q_palm"]), np.abs(rotx(30)), atol=1e-6)   # heading removed, tilt kept
    np.testing.assert_allclose(out["acc_lin"], [1.0, 0, 0], atol=1e-6)
    assert cal.contract_row(f).shape == (30,)
    # calibration pose itself -> identity everywhere
    out0 = cal.apply(cal_frames[0])
    for k in FINGERS:
        assert abs(abs(out0[k][0]) - 1) < 1e-9


def test_pose_calibration_aligns_sensor_headings():
    """Each sensor's fusion has its own arbitrary heading. After a flat calibration, turning the hand (thumb side
    up) must not create a fake bend; a real bend must still be measured (real-glove bug 2026-12-14)."""
    for mount_sd, tol in ((0.0, 0.5), (0.1, 5.0)):   # exact without mounting error; ~6 deg mounting -> few deg
        _check_heading_alignment(mount_sd, tol)


def _check_heading_alignment(mount_sd, tol):
    rng = np.random.default_rng(1)
    heading = {k: rotz(rng.uniform(-180, 180)) for k in ("palm",) + FINGERS}        # per-sensor world yaw offsets
    mount = {f: quat_from_rotvec(rng.normal(0, mount_sd, 3)) for f in FINGERS}
    def est(palm_true, bends):
        out = [quat_mul(heading["palm"], palm_true)]
        for f in FINGERS:
            out.append(quat_mul(heading[f], quat_mul(quat_mul(palm_true, roty(bends[f])), mount[f])))
        return out
    straight = dict.fromkeys(FINGERS, 0.0)
    cal = W.PoseCalibration.from_frames([make_frame(est(np.array([1.0, 0, 0, 0]), straight))] * 10)
    for roll in (90.0, -90.0, 180.0):                     # thumb side up / little finger up / palm up
        flex = cal.flexion(make_frame(est(rotx(roll), straight)))
        assert all(abs(v) < tol for v in flex.values()), (roll, flex)
    bends = dict(zip(FINGERS, [30.0, 80.0, 90.0, 70.0, 50.0]))
    flex = cal.flexion(make_frame(est(quat_mul(rotz(40), rotx(90)), bends)))  # turned AND bent
    for k, v in bends.items():
        assert abs(flex[k] - v) < tol + 1.0, (k, flex[k], v)


def test_drift_tracking_bounds_heading_drift():
    """A finger whose heading drifts 1 deg/s (uncorrected gyro bias): without tracking the sideways error grows to
    ~60 deg in a minute; with tracking (palm level) it stays a few degrees and real bends are still measured."""
    dt = 0.02
    def run(tau):
        cal = W.PoseCalibration.from_frames([make_frame([[1.0, 0, 0, 0]] * 6)] * 10)
        cal.drift_tau = tau
        worst_side, last_flex = 0.0, None
        for k in range(3000):                                       # 60 s
            t = k * dt
            palm = quat_mul(rotz(10 * np.sin(0.3 * t)), rotx(15 * np.sin(0.2 * t)))   # roughly level, moving
            bend = 40 + 30 * np.sin(0.8 * t)
            q6 = [palm] + [quat_mul(palm, roty(bend))] * 5
            q6[2] = quat_mul(rotz(1.0 * t), q6[2])                   # index heading drifts 1 deg/s (world Z)
            f = make_frame(q6, seq=k)
            cal.track(f, dt)
            xr = quat_to_matrix_np(cal.apply(f)["index"])[:, 0]
            if t > 20:
                worst_side = max(worst_side, abs(np.degrees(np.arctan2(xr[1], xr[0]))))
            last_flex = (cal.flexion(f)["index"], bend)
        return worst_side, last_flex
    side_off, _ = run(0.0)
    side_on, (flex, bend) = run(5.0)
    assert side_off > 40 and side_on < 10, (side_off, side_on)   # steady lag ~ rate x tau = 5 deg + bent phases
    assert abs(flex - bend) < 6, (flex, bend)


def test_drift_tracking_off_when_palm_not_level():
    cal = W.PoseCalibration.from_frames([make_frame([[1.0, 0, 0, 0]] * 6)] * 10)
    before = {k: v.copy() for k, v in cal.finger_yaw.items()}
    palm = rotx(90)                                                  # thumb side up: world Z = hinge axis
    q6 = [palm] + [quat_mul(palm, roty(60))] * 5
    for k in range(500):
        cal.track(make_frame(q6, seq=k), 0.02)
    for k, v in before.items():
        np.testing.assert_allclose(cal.finger_yaw[k], v)


def _folded_finger_drift(mode, palm_base, seconds=60.0):
    """Ring finger folded 100-140 deg (as in most letters) with its heading drifting 0.5 deg/s; returns the worst
    hinge error (deg, after 20 s) and the last bend error."""
    dt = 0.02
    cal = W.PoseCalibration.from_frames([make_frame([[1.0, 0, 0, 0]] * 6)] * 10)
    cal.drift_mode = mode
    worst, flex_err = 0.0, None
    for k in range(int(seconds / dt)):
        t = k * dt
        palm = quat_mul(palm_base, quat_mul(rotz(10 * np.sin(0.3 * t)), rotx(10 * np.sin(0.2 * t))))
        bend = 120 + 20 * np.sin(0.8 * t)
        q6 = [palm] + [quat_mul(palm, roty(bend))] * 5
        q6[4] = quat_mul(rotz(0.5 * t), q6[4])                     # ring heading drifts (world Z)
        f = make_frame(q6, seq=k)
        cal.track(f, dt)
        yr = quat_to_matrix_np(cal.apply(f)["ring"])[:, 1]
        if t > 20:
            worst = max(worst, np.degrees(np.arccos(np.clip(yr[1], -1, 1))))
        flex_err = abs(cal.flexion(f)["ring"] - bend)
    return worst, flex_err


def test_hinge_tracking_corrects_folded_fingers():
    """Real sessions (2026-12-17): ring / pinky, folded in most letters, drifted up to 100+ deg in one session
    because the X-axis tracker needs a straight finger. The hinge tracker keeps them in place - palm level and
    palm vertical (facing forward) - and leaves the bend itself alone."""
    for palm_base in (np.array([1.0, 0, 0, 0]), roty(-90)):       # level / fingers up, palm facing forward
        old, _ = _folded_finger_drift("level", palm_base)
        new, flex_err = _folded_finger_drift("hinge", palm_base)
        assert old > 15 and new < 6, (old, new)
        assert flex_err < 3, flex_err


def test_hinge_tracking_off_when_palm_y_vertical():
    cal = W.PoseCalibration.from_frames([make_frame([[1.0, 0, 0, 0]] * 6)] * 10)
    cal.drift_mode = "hinge"
    before = {k: v.copy() for k, v in cal.finger_yaw.items()}
    palm = rotx(90)                                                  # thumb side up: world Z = hinge axis
    q6 = [palm] + [quat_mul(palm, quat_mul(rotz(20), roty(60)))] * 5
    for k in range(500):
        cal.track(make_frame(q6, seq=k), 0.02)
    for k, v in before.items():
        np.testing.assert_allclose(cal.finger_yaw[k], v)


def quat_to_matrix_np(q):
    from signova.rotations import quat_to_matrix
    return quat_to_matrix(q)


def test_calibration_needs_all_sensors():
    with pytest.raises(ValueError):
        W.PoseCalibration.from_frames([make_frame([[1, 0, 0, 0]] * 6, ok=0x1F)])


def test_monitor_counts_and_calibrates():
    mon = W.GloveMonitor("R")
    flat = [[1.0, 0, 0, 0]] * 6
    mon.start_calibration(0.5)
    for i in range(100):
        seq = i if i < 60 else i + 3   # 3 frames lost
        mon.on_frame(make_frame(flat, seq=seq), i * 0.02)
    assert mon.cal is not None and "OK" in mon.cal_message
    assert mon.seq.lost == 3 and mon.seq.received == 100
    assert "tekuk" in mon.status_line() and "frame" in mon.summary()


# ---------------------------------------------------------------- BLE tool logic (no radio)
class FakeClient:
    def __init__(self, link):
        self.link, self.writes = link, []

    async def write_gatt_char(self, uuid, data, response=None):
        self.writes.append(bytes(data))
        cmd, seq = data[0], data[1]
        if cmd != W.CMD_PING:   # the watch answers every command except PING with an ACK
            self.link.on_event_bytes(bytes([W.EV_ACK, seq, cmd, 0]))


def test_ble_link_events_clock_and_commands(tmp_path):
    import watch_ble as B
    rec = B.Recorder(str(tmp_path / "r.csv"))
    link = B.WatchLink("R", time.monotonic(), rec)
    link.client = FakeClient(link)
    link.on_event_bytes(bytes([W.EV_AUDIO, 2, 3, 1, 0, 6]))
    assert link.events[-1]["reason_text"].startswith("file tidak ada") and link.events[-1]["track"] == 1
    link.on_event_bytes(bytes([W.EV_AUDIO, 3, 2, 1, 0]))          # old firmware: no reason byte
    assert link.events[-1]["reason"] == 0
    link.on_event_bytes(bytes([W.EV_BUTTON, 1, 2, 2]))
    assert link.events[-1]["name"] == "BUTTON" and link.events[-1]["kind"] == "tahan"
    # clock mapping: watch micros 5.0 s answered when the laptop was at 100.0 +- 0.01 s
    link._ping_sent[9] = 99.99
    link.on_event_bytes(bytes([W.EV_PONG, 9]) + struct.pack("<I", 5_000_000), t=100.01)
    assert abs(link.clock.offset - 95.0) < 1e-9
    assert abs(link.clock.to_pc(6_000_000) - 101.0) < 1e-9
    # frames go to the monitor and the recorder (with the mapped watch time)
    q = np.zeros(24, int); q[::4] = 16384
    for i in range(3):
        pkt = struct.pack("<BBHI24h3h3hBB", 0x10, 1, i, 6_000_000 + 20000 * i, *q, 0, 0, 0, 0, 0, 981, 0x3F, 0)
        link.on_frame_bytes(pkt, t=101.0 + 0.02 * i)
    rec.close()
    rows = (tmp_path / "r.csv").read_text().splitlines()
    assert len(rows) == 4 and rows[1].startswith("R,101.00000,101.00000,0,1,63,1.00000")
    # interactive commands -> right payloads
    async def go():
        await B.handle("p 3 4", {"R": link}, asyncio.Event())
        await B.handle("y Apakah MAKAN?", {"R": link}, asyncio.Event())
        await B.handle("v 21", {"R": link}, asyncio.Event())
    asyncio.run(go())
    w = link.client.writes
    assert w[0][0] == W.CMD_PLAY and w[0][2:] == W.play_payload([3, 4])
    assert w[1][0] == W.CMD_DISPLAY_TEXT and w[1][2:] == b"\x01Apakah MAKAN?"
    assert w[2] == bytes([W.CMD_SET_VOLUME, w[2][1], 21])


def test_clock_wrap():
    import watch_ble as B
    c = B.ClockMap()
    assert c.unwrap(2**32 - 1000) == pytest.approx((2**32 - 1000) / 1e6)
    assert c.unwrap(500) == pytest.approx((2**32 + 500) / 1e6)


# ---------------------------------------------------------------- plot renders headless
def test_plot_renders_headless(tmp_path):
    import matplotlib
    matplotlib.use("Agg")
    import watch_serial as S
    mon = W.GloveMonitor("USB")
    mon.start_calibration(0.1)
    for i in range(50):
        q6 = [[1.0, 0, 0, 0]] + [list(roty(min(90, i * 3))) for _ in FINGERS]
        mon.on_frame(make_frame(q6, seq=i, ok=0x3F if i < 40 else 0x2F), i * 0.02)
    fig, update = S.make_plot(mon, threading.Lock(), lambda: None, lambda: None, lambda: False)
    update()
    fig.savefig(tmp_path / "p.png")
    assert (tmp_path / "p.png").stat().st_size > 10_000


# ---------------------------------------------------------------- end to end: serial tool vs firmware sim
@needs_gxx
def test_serial_tool_against_firmware_simulation(tmp_path, capsys):
    import watch_serial as S
    sim = tmp_path / "sim"
    srcs = ["imu.cpp", "imu_raw.cpp", "i2c_bus.cpp", "ble_link.cpp", "display.cpp", "audio_player.cpp", "acc_cal.cpp"]
    subprocess.run(["g++", "-std=c++17", "-O1", "-pthread", f"-I{FW / 'tests/sim/include'}", f"-I{FW}",
                    "-DSIGNOVA_SIDE=SIDE_RIGHT_WATCH", "-DFUSION_MODE=FUSION_MODE_MAHONY",
                    str(FW / "tests/sim/sim_main.cpp"), *[str(FW / s) for s in srcs], "-o", str(sim)], check=True)
    pty_file = tmp_path / "pty.txt"
    proc = subprocess.Popen([str(sim)], env={**os.environ, "SIM_PTY": str(pty_file)},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for _ in range(100):
        if pty_file.exists() and pty_file.read_text().strip():
            break
        time.sleep(0.05)
    port = pty_file.read_text().strip()
    out_csv = tmp_path / "rec.csv"
    rc = S.main(["--port", port, "--no-plot", "--cal-delay", "1.0", "--cal-seconds", "1.2", "--out", str(out_csv),
                 "--duration", "30"])
    sim_out = proc.communicate(timeout=30)[0]
    text = capsys.readouterr().out
    assert rc == 0
    assert "kalibrasi pose OK" in text
    assert "hilang 0 (0.00%)" in text, text[-2000:]
    rng = text.split("rentang tekuk (derajat) sejak kalibrasi:")[1].splitlines()[0]
    got = {k: float(v.split("..")[1]) for k, v in (p.split() for p in rng.split("  ") if p.strip())}
    truth = {"thumb": 40, "index": 90, "middle": 70, "ring": 60, "pinky": 50}   # sim_main.cpp BEND_AMP
    for k, v in truth.items():
        assert abs(got[k] - v) < 3.0, (k, got[k], v)
    assert "0 GAGAL" in sim_out, sim_out[-3000:]
    rows = out_csv.read_text().splitlines()
    assert rows[0].startswith("t_pc,seq,palm_w") and len(rows) > 400


def test_mirror_frame_matches_mirrored_geometry():
    """A left hand that is the mirror image of a right hand (world & body reflected in Y) mirrors back exactly,
    with its gyro / acc consistent with the mirrored orientation."""
    from signova.rotations import quat_to_matrix
    rng = np.random.default_rng(3)
    M = np.diag([1.0, -1.0, 1.0])
    for _ in range(20):
        q = quat_from_rotvec(rng.normal(size=(6, 3)))
        R = quat_to_matrix(q)
        R_left = M @ R @ M                                   # left watch sensor frames (Y towards the pinky)
        w, a = rng.normal(size=3), rng.normal(size=3)
        fl = W.Frame(seq=1, t_us=0, flags=0, q=np.zeros((6, 4)), gyro=-M @ w, acc=M @ a, ok_mask=0x3F)
        from scipy.spatial.transform import Rotation
        xyzw = Rotation.from_matrix(R_left).as_quat()
        fl.q = np.concatenate([xyzw[:, 3:], xyzw[:, :3]], axis=1)
        back = W.mirror_frame(fl)
        assert np.allclose(quat_to_matrix(back.q), R, atol=1e-9)
        assert np.allclose(back.gyro, w) and np.allclose(back.acc, a)
    z = W.mirror_frame(W.Frame(seq=0, t_us=0, flags=0, q=np.zeros((6, 4)), gyro=np.zeros(3), acc=np.zeros(3), ok_mask=0))
    assert not z.q.any()


def test_mirror_frame_gyro_consistent_with_orientation():
    """Body rate from the mirrored quaternions equals the mirrored gyro (pseudovector sign)."""
    from signova.rotations import quat_mul, quat_conj
    q0 = quat_from_rotvec(np.array([0.3, -0.2, 0.5]))
    w = np.array([0.7, -0.4, 1.1])
    dt = 1e-4
    q1 = quat_mul(q0, quat_from_rotvec(w * dt))
    f0 = W.mirror_frame(W.Frame(0, 0, 0, np.tile(q0, (6, 1)), w, np.zeros(3), 0x3F))
    f1 = W.mirror_frame(W.Frame(1, 0, 0, np.tile(q1, (6, 1)), w, np.zeros(3), 0x3F))
    d = quat_mul(quat_conj(f0.q[0]), f1.q[0])
    w_est = 2 * d[1:] / dt * np.sign(d[0])
    assert np.allclose(w_est, f0.gyro, atol=1e-3)


# ---------------------------------------------------------------- calibration quality (2026-12-17)
def _cal_frames(tilt_deg=0.0, gyro=0.0, finger_wobble_deg=0.0, n=75):
    """n frames of a hand at rest, palm tilted about its x axis (acc in the palm sensor frame)."""
    a = np.deg2rad(tilt_deg)
    acc = W.GRAVITY * np.array([0.0, np.sin(a), np.cos(a)])
    out = []
    for k in range(n):
        wob = finger_wobble_deg * np.sin(2 * np.pi * k / 25)
        q6 = [rotx(tilt_deg)] + [quat_mul(rotx(tilt_deg), roty(wob)) for _ in FINGERS]
        out.append(make_frame(q6, acc=acc, gyro=(gyro, 0, 0), seq=k))
    return out


def test_calibration_quality_measures_tilt_and_motion():
    q = W.calibration_quality(_cal_frames(0.0))
    assert q["tilt_deg"] < 0.5 and q["gyro_max"] < 1e-9 and q["finger_motion_deg"] < 0.5
    q = W.calibration_quality(_cal_frames(30.0))
    assert abs(q["tilt_deg"] - 30.0) < 0.5
    assert W.calibration_quality(_cal_frames(0.0, gyro=1.0))["gyro_max"] == pytest.approx(1.0)
    assert W.calibration_quality(_cal_frames(0.0, finger_wobble_deg=20.0))["finger_motion_deg"] > 15.0


def _run_monitor(mon, frames):
    for k, f in enumerate(frames):
        mon.on_frame(f, k * 0.02)


def test_calibration_quality_ignores_single_twitches():
    frames = _cal_frames(0.0)
    frames[30].gyro = np.array([3.0, 0.0, 0.0])                      # one twitch of 3 rad/s
    frames[31].q[2] = quat_mul(frames[31].q[2], roty(40.0))           # one finger spike of 40 deg
    q = W.calibration_quality(frames)
    assert q["gyro_max"] < 1e-9 and q["finger_motion_deg"] < 1.0
    assert not W.calibration_problems(q, W.CAL_LIMITS)
    assert W.robust_max([]) == 0.0 and W.robust_max(range(1, 11)) == 9.0


def _run_monitor(mon, frames):
    for k, f in enumerate(frames):
        mon.on_frame(f, k * 0.02)


def test_monitor_keeps_searching_bad_calibration_only_with_limits():
    for frames, reason in ((_cal_frames(32.0, n=200), "miring"), (_cal_frames(0.0, gyro=1.0, n=200), "bergerak"),
                           (_cal_frames(0.0, finger_wobble_deg=20.0, n=200), "jari")):
        mon = W.GloveMonitor(cal_limits=W.CAL_LIMITS)
        mon.start_calibration(1.0)
        _run_monitor(mon, frames)
        assert mon.cal is None and mon.calibrating and reason in mon.cal_hint, mon.cal_hint
        assert mon.cal_quality is not None and mon.cal_rejected > 1
    for tilt in (8.0, 20.0):                                   # natural flat hand reads 9-20 deg: accepted
        mon = W.GloveMonitor(cal_limits=W.CAL_LIMITS)
        mon.start_calibration(1.0)
        _run_monitor(mon, _cal_frames(tilt))
        assert mon.cal is not None and "OK" in mon.cal_message
        assert mon.cal_quality["tilt_deg"] == pytest.approx(tilt, abs=0.5)
    legacy = W.GloveMonitor()                                  # tools without limits: first full window
    legacy.start_calibration(1.0)
    _run_monitor(legacy, _cal_frames(40.0))
    assert legacy.cal is not None


def test_monitor_takes_the_first_still_window():
    """Moving, then still: accepted about one window after the hand stops (no fixed retry rhythm)."""
    mon = W.GloveMonitor(cal_limits=W.CAL_LIMITS)
    mon.start_calibration(1.0)
    frames = _cal_frames(0.0, finger_wobble_deg=25.0, n=87) + _cal_frames(0.0, n=100)
    for k, f in enumerate(frames):
        mon.on_frame(f, k * 0.02)
        if mon.cal is not None:
            break
    assert mon.cal is not None and 87 + 40 <= k <= 87 + 50 + W.CAL_CHECK_EVERY


def test_monitor_calibration_timeout():
    mon = W.GloveMonitor(cal_limits=W.CAL_LIMITS)
    mon.start_calibration(1.0, timeout=2.0)
    _run_monitor(mon, _cal_frames(0.0, gyro=1.0, n=150))
    assert mon.cal is None and not mon.calibrating and "GAGAL" in mon.cal_message and "bergerak" in mon.cal_message


def test_glove_stream_waits_for_a_good_calibration():
    from signova import realtime as rt
    st = rt.GloveStream("R", cal_delay=0.2, cal_seconds=0.5)
    # tilted, then moving into the flat pose (the gyro sees the move), then flat
    frames = _cal_frames(30.0, n=150) + _cal_frames(15.0, gyro=1.5, n=15) + _cal_frames(5.0, n=150)
    for k, f in enumerate(frames):
        f.seq = k
        st.push(f)
        if k == 140:
            assert not st.ready and "miring" in st.msg         # tilted hand: still searching, says why
    assert st.ready and st.cal_version == 1 and st.mon.cal_quality["tilt_deg"] < 6.0


def test_glove_stream_recalibration_gives_up_after_timeout_and_keeps_old():
    from signova import realtime as rt
    st = rt.GloveStream("R", cal_delay=0.2, cal_seconds=0.5)
    n_bad = int(rt.GloveStream.CAL_RECAL_TIMEOUT_S / rt.DT) + 60
    frames = _cal_frames(0.0, n=60) + _cal_frames(0.0, finger_wobble_deg=25.0, n=n_bad)
    for k, f in enumerate(frames):
        f.seq = k
        if k == 60:
            assert st.ready and st.cal_version == 1
            st.recalibrate(0.1)                              # recalibrate while the fingers keep moving
        st.push(f)
    assert st.ready and st.cal_version == 1                  # old calibration still in use
    assert st.mon.cal_rejected > 1
    assert "LAMA" in st.msg and "jari" in st.msg

