"""3D hand skeleton from glove quaternions (signova/hand_model.py)."""

import numpy as np

from signova import hand_model as H
from signova.rotations import FINGERS, quat_from_rotvec, synthetic_flat_hand

I = np.array([1.0, 0, 0, 0])


def test_flat_pose_is_the_template():
    np.testing.assert_allclose(H.hand_points(I, {}), synthetic_flat_hand(), atol=1e-12)
    left = H.hand_points(I, {}, side="L")
    assert left[4, 1] < 0 < synthetic_flat_hand()[4, 1]      # left thumb toward -Y


def test_index_bent_90_points_down_and_bones_keep_length():
    q = quat_from_rotvec(np.array([0, np.pi / 2, 0]))          # flexion about the hinge (Y)
    p = H.hand_points(I, {"index": q})
    mid = p[7] - p[6]                                          # middle phalanx = the sensor bone
    np.testing.assert_allclose(mid / np.linalg.norm(mid), [0, 0, -1], atol=1e-9)
    prox = (p[6] - p[5]) / np.linalg.norm(p[6] - p[5])
    assert np.degrees(np.arccos(prox[0])) == np.float64(45.0) or abs(np.degrees(np.arccos(prox[0])) - 45) < 1e-6
    tpl = synthetic_flat_hand()
    for a, b in [(5, 6), (6, 7), (7, 8)]:
        assert abs(np.linalg.norm(p[b] - p[a]) - np.linalg.norm(tpl[b] - tpl[a])) < 1e-12
    np.testing.assert_allclose(p[9:], tpl[9:], atol=1e-12)    # other fingers untouched


def test_palm_rotation_moves_the_whole_hand():
    q_palm = quat_from_rotvec(np.array([0, 0, np.pi / 2]))     # turn left 90 deg: fingers point to +Y
    p = H.hand_points(q_palm, {})
    tip = p[12] / np.linalg.norm(p[12])
    assert tip[1] > 0.99


def test_hand3d_usb_source_against_firmware_simulation(tmp_path):
    """tools/watch_hand3d.py data path (USB) vs the firmware simulation over a pseudo-terminal:
    frames arrive, the pose calibration succeeds and the drawn index finger bends like the simulated one."""
    import os, queue, shutil, subprocess, sys, threading, time
    from pathlib import Path
    import pytest
    if shutil.which("g++") is None:
        pytest.skip("g++ tidak ada")
    root = Path(__file__).resolve().parents[1]
    fw = root / "firmware" / "signova_watch"
    sys.path.insert(0, str(root / "tools"))
    import watch_hand3d as V
    sim = tmp_path / "sim"
    srcs = ["imu.cpp", "imu_raw.cpp", "i2c_bus.cpp", "ble_link.cpp", "display.cpp", "audio_player.cpp", "acc_cal.cpp"]
    subprocess.run(["g++", "-std=c++17", "-O1", "-pthread", f"-I{fw / 'tests/sim/include'}", f"-I{fw}",
                    "-DSIGNOVA_SIDE=SIDE_RIGHT_WATCH", "-DFUSION_MODE=FUSION_MODE_MAHONY",
                    str(fw / "tests/sim/sim_main.cpp"), *[str(fw / s) for s in srcs], "-o", str(sim)], check=True)
    pty_file = tmp_path / "pty.txt"
    proc = subprocess.Popen([str(sim)], env={**os.environ, "SIM_PTY": str(pty_file)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if pty_file.exists() and pty_file.read_text().strip():
            break
        time.sleep(0.05)
    q, stop = queue.Queue(), threading.Event()
    threading.Thread(target=V.usb_source, args=(q, stop, pty_file.read_text().strip()), daemon=True).start()
    vw = V.Viewer("R", cal_delay=1.0, cal_seconds=1.2)
    max_index_drop, cal_msgs, t_end = 0.0, [], time.monotonic() + 12
    while time.monotonic() < t_end and proc.poll() is None:
        try:
            t, f = q.get(timeout=0.2)
        except queue.Empty:
            continue
        vw.feed(t, f)
        if vw.mon.cal is not None and t is not None:
            p = vw.points()
            mid = p[7] - p[6]                           # index middle phalanx in the hand's own frame?
            # compare with the palm: angle between index middle phalanx and the palm X axis
            from signova.rotations import quat_to_matrix
            palm_x = quat_to_matrix(vw.mon.cal.apply(f)["q_palm"])[:, 0]
            ang = np.degrees(np.arccos(np.clip(np.dot(mid, palm_x) / np.linalg.norm(mid), -1, 1)))
            max_index_drop = max(max_index_drop, ang)
        if "OK" in vw.msg:
            cal_msgs.append(vw.msg)
    stop.set()
    proc.wait(timeout=20)
    assert cal_msgs, "kalibrasi pose tidak pernah berhasil"
    assert abs(max_index_drop - 90) < 4, max_index_drop    # sim_main.cpp: index bends up to 90 deg


def test_web_viewer_serves_page_stream_and_calibration():
    import json, sys, threading, urllib.request
    from http.server import ThreadingHTTPServer
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import watch_hand_web as Wb
    from signova import watch as W
    st = Wb.State("R")
    st.viewer.cal_at, st.viewer.cal_seconds = 0.0, 0.1
    flat = np.tile([1.0, 0, 0, 0], (6, 1))
    for i in range(10):
        st.viewer.feed(i * 0.02, W.Frame(seq=i, t_us=0, flags=1, q=flat, gyro=np.zeros(3),
                                         acc=np.array([0, 0, 9.81]), ok_mask=0x3F))
    holder = {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Wb.make_handler(st, holder))
    holder["server"] = srv
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
        assert "EventSource" in page and "Kalibrasi" in page
        with urllib.request.urlopen(base + "/stream", timeout=5) as r:
            line = r.readline().decode()
        snap = json.loads(line[len("data: "):])
        assert snap["calibrated"] and len(snap["pts"]) == 21 and snap["flex"]["index"] == 0
        req = urllib.request.Request(base + "/cmd", data=b'{"c": "cal"}', method="POST")
        assert urllib.request.urlopen(req, timeout=5).status == 204
        assert "Kalibrasi ulang" in st.viewer.msg
    finally:
        st.stop.set()
        srv.shutdown()
