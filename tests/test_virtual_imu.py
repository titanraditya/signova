"""Tests for smoothing / resampling / clip conversion in signova.virtual_imu."""

import numpy as np
import pandas as pd
from scipy.spatial.transform import Rotation

from signova import rotations as rot
from signova import virtual_imu as vi

RNG = np.random.default_rng(0)


def test_one_euro_constant_signal_unchanged():
    t = np.cumsum(RNG.uniform(0.03, 0.036, 60))
    x = np.ones((60, 21, 3)) * 0.123
    np.testing.assert_allclose(vi.one_euro(t, x), x, atol=1e-12)


def _jitter_ratio(freq_hz, seeds=range(20)):
    """Mean of std(filtered - clean) / std(noisy - clean) for a 5 cm sine + 3 mm noise at 30 fps."""
    t = np.arange(90) / 30.0
    clean = 0.05 * np.sin(2 * np.pi * freq_hz * t)
    ratios = []
    for s in seeds:
        noisy = clean + np.random.default_rng(s).normal(scale=0.003, size=t.shape)
        ratios.append(np.std(vi.one_euro(t, noisy) - clean) / np.std(noisy - clean))
    return np.mean(ratios)


def test_one_euro_reduces_jitter_on_slow_motion():
    assert _jitter_ratio(0.0) < 0.6
    assert _jitter_ratio(0.3) < 0.7


def test_one_euro_does_not_degrade_fast_motion():
    assert _jitter_ratio(2.0) < 1.2


def test_one_euro_zero_phase_has_no_lag():
    t = np.arange(90) / 30.0
    clean = 0.05 * np.sin(2 * np.pi * 1.0 * t)
    out = vi.one_euro(t, clean)
    lag = np.argmax(np.correlate(out, clean, "full")) - (len(t) - 1)
    assert lag == 0


def test_slerp_resample_constant_rate_rotation():
    omega = np.deg2rad(90.0)  # rad/s about a fixed axis
    axis = np.array([0.3, -0.5, 0.8]) / np.linalg.norm([0.3, -0.5, 0.8])
    t_src = np.cumsum(np.r_[0.0, RNG.uniform(0.030, 0.037, 59)])
    q_src = rot.rot_to_quat(Rotation.from_rotvec(np.outer(omega * t_src, axis)))
    t_out = vi.grid_50hz(t_src[0], t_src[-1])
    assert np.allclose(np.diff(t_out), 0.02)
    q_out = vi.resample_quats(t_src, q_src, t_out)
    want = rot.rot_to_quat(Rotation.from_rotvec(np.outer(omega * t_out, axis)))
    err = rot.quat_angle(rot.quat_mul(rot.quat_inv(want), q_out))
    assert err.max() < 1e-9


def test_resample_handles_sign_flips_in_input():
    t_src = np.arange(10) * 0.033
    q = rot.rot_to_quat(Rotation.from_euler("y", np.linspace(0, 60, 10)[:, None], degrees=True))
    q[1::2] *= -1  # same rotations, alternating sign
    q_out = vi.resample_quats(t_src, q, vi.grid_50hz(0, t_src[-1]))
    ang = np.rad2deg(rot.quat_angle(q_out))
    assert np.all(np.diff(ang) >= -1e-9)  # monotonic, no detour through the long way


def test_clip_to_frame_schema_and_identity():
    """A static flat right hand in the camera frame -> identity rows in the CSV schema."""
    lm_cam = rot.world_to_camera(rot.synthetic_flat_hand())
    n = 45
    t = np.arange(n) / 30.0
    world = np.zeros((2, n, 21, 3))
    world[0] = lm_cam
    present = np.zeros((2, n), bool)
    present[0] = True
    present[0, 10:14] = False  # missed detections are bridged
    df = vi.clip_to_frame(t, world, present, hand="right", label="Makan", signer="signer1")
    assert list(df.columns) == vi.CSV_COLUMNS
    assert np.allclose(np.diff(df["t"]), 0.02)
    assert (df["source"] == "virtual").all() and (df["label"] == "Makan").all()
    q = df[[c for c in vi.CSV_COLUMNS if c[-2:] in ("_w", "_x", "_y", "_z") and not c.startswith(("gyro", "acc"))]]
    ident = np.tile([1.0, 0, 0, 0], 6)
    np.testing.assert_allclose(q.to_numpy(), np.tile(ident, (len(df), 1)), atol=1e-9)
    assert np.allclose(df[["gyro_x", "gyro_y", "gyro_z"]].to_numpy(), 0)  # static hand


def test_left_dominant_clip_is_mirrored():
    left_world = rot.synthetic_flat_hand() * np.array([1, -1, 1])
    lm_cam = rot.world_to_camera(left_world)
    n = 30
    world = np.zeros((2, n, 21, 3))
    world[1] = lm_cam
    present = np.zeros((2, n), bool)
    present[1] = True
    df = vi.clip_to_frame(np.arange(n) / 30.0, world, present, hand="left", label="x", signer="s")
    np.testing.assert_allclose(df[["palm_w", "index_w", "thumb_w"]].to_numpy(), 1.0, atol=1e-9)


def test_image_landmarks_path_flat_hand_identity_and_bend():
    """Synthetic hand -> normalised image coords (orthographic, anisotropic W/H) -> identity / 60 deg."""
    W, H, n = 1920, 1080, 30
    flat = rot.synthetic_flat_hand()
    bent = flat.copy()
    R = Rotation.from_rotvec([0, np.deg2rad(60), 0])
    bent[[7, 8]] = R.apply(flat[[7, 8]] - flat[6]) + flat[6]
    present = np.zeros((2, n), bool)
    present[0] = True
    for lm, want_index in [(flat, [1, 0, 0, 0]), (bent, [np.cos(np.pi / 6), 0, np.sin(np.pi / 6), 0])]:
        cam_px = rot.world_to_camera(lm) * 4000.0 + [900, 500, 0]  # pixels, hand somewhere in frame
        image = np.zeros((2, n, 21, 3))
        image[0] = cam_px / [W, H, W]
        d = {"image": image, "width": W, "height": H, "present": present}
        pts = vi.hand_points(d, "image")
        assert np.median(np.linalg.norm(pts[0, :, 9] - pts[0, :, 0], axis=-1)) == pytest_approx(0.09)
        df = vi.clip_to_frame(np.arange(n) / 30, pts, present, "right", "x", "s")
        np.testing.assert_allclose(df[["palm_w", "palm_x", "palm_y", "palm_z"]].iloc[0], [1, 0, 0, 0], atol=1e-9)
        np.testing.assert_allclose(df[["index_w", "index_x", "index_y", "index_z"]].iloc[0], want_index, atol=1e-9)


def pytest_approx(x):
    import pytest
    return pytest.approx(x, rel=1e-9)


def test_too_few_frames_returns_none():
    world = np.zeros((2, 20, 21, 3))
    present = np.zeros((2, 20), bool)
    present[0, :3] = True
    assert vi.clip_to_frame(np.arange(20) / 30, world, present, "right", "x", "s") is None


def test_csv_quaternions_continuous():
    # hand rotating 300 deg about up: q crosses w=0 but CSV keeps continuity
    n = 60
    t = np.arange(n) / 30.0
    base = rot.synthetic_flat_hand()
    frames = np.stack([Rotation.from_euler("z", a, degrees=True).apply(base)
                       for a in np.linspace(0, 300, n)])
    world = np.zeros((2, n, 21, 3))
    world[0] = rot.world_to_camera(frames)
    present = np.zeros((2, n), bool)
    present[0] = True
    df = vi.clip_to_frame(t, world, present, "right", "x", "s")
    q = df[["palm_w", "palm_x", "palm_y", "palm_z"]].to_numpy()
    assert np.all(np.einsum("ij,ij->i", q[1:], q[:-1]) > 0)
    assert isinstance(df, pd.DataFrame)


def _clip(frames_world, present_mask=None, fps=30.0):
    n = len(frames_world)
    world = np.zeros((2, n, 21, 3))
    world[0] = rot.world_to_camera(np.asarray(frames_world))
    present = np.zeros((2, n), bool)
    present[0] = True if present_mask is None else present_mask
    return np.arange(n) / fps, world, present


def _bent(deg):
    lm = rot.synthetic_flat_hand()
    R = Rotation.from_rotvec([0, np.deg2rad(deg), 0])
    lm[[7, 8]] = R.apply(lm[[7, 8]] - lm[6]) + lm[6]
    return lm


def test_single_frame_spike_is_removed():
    frames = [_bent(10)] * 40
    frames[20] = _bent(130)  # one-frame landmark glitch
    t, world, present = _clip(frames)
    df, info = vi.clip_to_frame(t, world, present, "right", "x", "s", return_info=True)
    assert info["n_spikes"] == 1
    flex = rot.flexion_deg(df[["index_w", "index_x", "index_y", "index_z"]].to_numpy())
    assert np.abs(flex - 10).max() < 1.0


def test_isolated_edge_blips_are_trimmed():
    n = 60
    mask = np.zeros(n, bool)
    mask[2:4] = True      # 2-frame blip, then a long gap
    mask[20:55] = True    # the sign
    t, world, present = _clip([rot.synthetic_flat_hand()] * n, mask)
    df, info = vi.clip_to_frame(t, world, present, "right", "x", "s", return_info=True)
    assert info["t_start"] == pytest_approx(20 / 30.0)
    assert info["max_gap_s"] < 0.05 and info["n_long_gaps"] == 0
    assert len(df) == int((54 - 20) / 30.0 * 50) + 1


def test_ambiguous_palm_flip_across_gap_is_flagged():
    n = 40
    frames = [Rotation.from_euler("x", 0 if i < 20 else 170, degrees=True).apply(rot.synthetic_flat_hand())
              for i in range(n)]
    mask = np.ones(n, bool)
    mask[19:21] = False
    t, world, present = _clip(frames, mask)
    _, info = vi.clip_to_frame(t, world, present, "right", "x", "s", return_info=True)
    assert info["n_ambiguous_flips"] == 1
    assert info["quality"] == "warn"


def _wrist_track(fps=30.0):
    """Rise from rest (y 0.9 -> 0.6 in 0.3 s), sign with a mid-sign drop to 0.8, hold, lower to rest."""
    seg = [np.linspace(0.9, 0.6, 10), np.full(10, 0.6), np.linspace(0.6, 0.8, 6), np.full(12, 0.8),
           np.linspace(0.8, 0.95, 6)]
    y = np.concatenate(seg)
    return np.arange(len(y)) / fps, y


def test_active_span_trims_raise_and_lower_but_keeps_mid_sign_drop():
    t, y = _wrist_track()
    ts, te = vi.active_span(t, y)
    assert 0.2 <= ts <= 0.4          # after the raise (ends at 0.30 s)
    assert 1.25 <= te <= 1.42        # mid-way down the lowering (1.27-1.47 s)
    assert ts < 26 / 30 and te > 20 / 30  # the drop at 0.67-0.83 s stays inside


def test_active_span_keeps_slow_descent_inside_sign():
    """Sign that itself moves down slowly (0.35 -> 0.5 at ~0.56 h/s), then a fast drop to rest (~2 h/s)."""
    fps = 30.0
    y = np.concatenate([np.linspace(0.9, 0.35, 8), np.full(10, 0.35), np.linspace(0.35, 0.5, 9)[1:],
                        np.linspace(0.5, 0.9, 7)[1:]])
    t = np.arange(len(y)) / fps
    ts, te = vi.active_span(t, y)
    assert te >= t[23]          # most of the slow descent (frames 18-25) stays in the sign
    assert te <= t[27]          # the fast drop (frames 26-31) is cut


def test_active_span_no_trim_when_hand_already_up():
    t = np.arange(40) / 30.0
    y = 0.6 + 0.01 * np.sin(t * 6)
    assert vi.active_span(t, y) == (t[0], t[-1])


def test_active_span_trim_is_capped():
    t = np.arange(30) / 30.0
    y = np.linspace(0.95, 0.3, 30)   # rising the whole clip
    ts, te = vi.active_span(t, y)
    assert ts <= 0.35 * t[-1] + 1e-9 and te == t[-1]


def test_clip_to_frame_reports_sign_span():
    t, y = _wrist_track()
    n = len(t)
    world = np.zeros((2, n, 21, 3))
    world[0] = rot.world_to_camera(rot.synthetic_flat_hand())
    present = np.zeros((2, n), bool)
    present[0] = True
    df, info = vi.clip_to_frame(t, world, present, "right", "x", "s", return_info=True, wrist_y=y)
    assert 0.2 <= info["t_sign_start"] <= 0.4 and 1.25 <= info["t_sign_end"] <= 1.42
    _, info = vi.clip_to_frame(t, world, present, "right", "x", "s", return_info=True)
    assert info["t_sign_start"] == 0 and abs(info["t_sign_end"] - t[-1]) < 1e-3


def test_blurry_mask_relative_to_clip():
    from signova.sharpness import blurry_mask
    sharp = np.array([200, 220, 10, 12, 180, np.nan, 190, 30, 250.0])
    present = ~np.isnan(sharp)
    m = blurry_mask(sharp, present, dilate=0)
    assert m.tolist() == [False, False, True, True, False, False, False, True, False]
    m = blurry_mask(sharp, present, dilate=1)  # neighbours too, absent frames never
    assert m.tolist() == [False, True, True, True, True, False, True, True, True]


def test_blurry_frames_fingers_interpolated_palm_kept():
    """Blurred frames report a wrong fist; fingers must follow the sharp neighbours, palm its own path."""
    n = 40
    t = np.arange(n) / 30.0
    roll = np.linspace(0, 90, n)  # palm turns 90 deg about forward
    frames = []
    for i in range(n):
        lm = _bent(130) if 15 <= i < 20 else _bent(10)
        frames.append(Rotation.from_euler("x", roll[i], degrees=True).apply(lm))
    _, world, present = _clip(frames)
    finger_ok = np.ones(n, bool)
    finger_ok[15:20] = False
    df, info = vi.clip_to_frame(t, world, present, "right", "x", "s", return_info=True, finger_ok=finger_ok)
    flex = rot.flexion_deg(df[["index_w", "index_x", "index_y", "index_z"]].to_numpy())
    assert np.abs(flex - 10).max() < 2.0
    assert info["n_blurry"] == 5
    # without the mask the fist leaks into the CSV; the palm track is the same either way
    df2 = vi.clip_to_frame(t, world, present, "right", "x", "s")
    palm_cols = ["palm_w", "palm_x", "palm_y", "palm_z"]
    np.testing.assert_allclose(df[palm_cols].to_numpy(), df2[palm_cols].to_numpy(), atol=1e-12)
    assert np.rad2deg(rot.quat_angle(df[palm_cols].to_numpy()[-1])) == pytest_approx_abs(90, 3)
    assert rot.flexion_deg(df2[["index_w", "index_x", "index_y", "index_z"]].to_numpy()).max() > 60


def pytest_approx_abs(x, tol):
    import pytest
    return pytest.approx(x, abs=tol)


def _spin(n, dps, fps=30.0):
    t = np.arange(n) / fps
    return t, rot.quat_from_rotvec(np.c_[np.deg2rad(dps) * t, 0 * t, 0 * t])


def test_palm_glitch_interior_and_edge_runs_are_found():
    t, q = _spin(40, 200.0)
    flip = rot.quat_from_rotvec([0, 0, np.deg2rad(150)])
    q[20:23] = rot.quat_mul(flip, q[20:23])          # 3-frame palm flip inside the clip
    q[38:] = rot.quat_mul(flip, q[38:])              # 2-frame flip at the end
    bad = vi.find_palm_glitches(t, q)
    assert bad[20:23].all() and bad[38:].all()
    assert bad.sum() == 5


def test_palm_glitch_keeps_fast_but_possible_rotation():
    t, q = _spin(40, 900.0)                          # 30°/frame at 30 fps: fast, physically possible
    assert not vi.find_palm_glitches(t, q).any()


def test_palm_glitch_ignores_long_runs():
    t, q = _spin(40, 100.0)
    q[20:] = rot.quat_mul(rot.quat_from_rotvec([0, 0, 2.5]), q[20:])  # one jump, both sides long
    assert not vi.find_palm_glitches(t, q).any()
