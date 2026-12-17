"""Phase 2: virtual linear acceleration of the wrist (gravity-free), in the palm sensor frame."""

import numpy as np

from signova import rotations as rot
from signova import virtual_imu as vi


def _static_hand_clip(n, yaw=0.0):
    flat = rot.synthetic_flat_hand()
    R = rot.quat_to_matrix(rot.quat_from_rotvec([0, 0, yaw]))
    world = np.zeros((2, n, 21, 3))
    world[0] = rot.world_to_camera(flat @ R.T)
    present = np.zeros((2, n), bool)
    present[0] = True
    return world, present


def _circle_wrist(t, r=0.1, f=1.0):
    """Wrist circling in the horizontal plane (world X forward / Y left), camera-frame metres."""
    w = 2 * np.pi * f
    p_world = np.c_[r * np.cos(w * t), r * np.sin(w * t), 0 * t] + [0, 0, 1.2]
    a_world = np.c_[-r * w ** 2 * np.cos(w * t), -r * w ** 2 * np.sin(w * t), 0 * t]
    return rot.world_to_camera(p_world), a_world


def test_rescale_depth_only_changes_z():
    w = np.array([[0.1, -0.2, 30.0], [np.nan, np.nan, np.nan]])
    out = vi.rescale_depth(w, focal_px=37500.0, f_real=1500.0)
    assert np.allclose(out[0], [0.1, -0.2, 1.2]) and np.isnan(out[1]).all()


def test_linear_acc_circle_flat_palm():
    fps, n = 30.0, 120
    t = np.arange(n) / fps
    world, present = _static_hand_clip(n)
    pos, _ = _circle_wrist(t)
    df = vi.clip_to_frame(t, world, present, "right", "x", "s", wrist_pos=pos)
    acc = df[["acc_x", "acc_y", "acc_z"]].to_numpy()
    tt = df["t"].to_numpy()
    _, a_true = _circle_wrist(tt)
    mid = slice(25, -25)
    # flat palm: sensor axes = world axes. Forward (x) is low-passed harder (depth is noisy).
    assert np.abs(acc[mid, 1] - a_true[mid, 1]).max() < 0.08 * 3.95
    assert np.abs(acc[mid, 0] - a_true[mid, 0]).max() < 0.25 * 3.95
    assert np.abs(acc[mid, 2]).max() < 0.05


def test_linear_acc_is_expressed_in_palm_frame():
    """Palm yawed +90° (fingers point left): world-left acceleration appears on sensor +X."""
    fps, n = 30.0, 120
    t = np.arange(n) / fps
    world, present = _static_hand_clip(n, yaw=np.pi / 2)
    r, w = 0.1, 2 * np.pi
    p_world = np.c_[0 * t, r * np.sin(w * t), 0 * t] + [0, 0, 1.2]
    df = vi.clip_to_frame(t, world, present, "right", "x", "s", wrist_pos=rot.world_to_camera(p_world))
    acc = df[["acc_x", "acc_y", "acc_z"]].to_numpy()[25:-25]
    a_left = -r * w ** 2 * np.sin(w * df["t"].to_numpy()[25:-25])
    assert np.abs(acc[:, 0] - a_left).max() < 0.08 * 3.95
    assert np.abs(acc[:, 1]).max() < 0.1 and np.abs(acc[:, 2]).max() < 0.05


def test_acc_nan_without_wrist_position():
    t = np.arange(30) / 30.0
    world, present = _static_hand_clip(30)
    df = vi.clip_to_frame(t, world, present, "right", "x", "s")
    assert df[["acc_x", "acc_y", "acc_z"]].isna().all().all()
    assert list(df.columns)[-6:] == ["gyro_x", "gyro_y", "gyro_z", "acc_x", "acc_y", "acc_z"]
