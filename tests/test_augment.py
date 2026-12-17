"""Phase 2: domain randomisation of virtual IMU clips (signova/augment.py)."""

import numpy as np

from signova import augment as aug
from signova import rotations as rot

FS = 50.0


def _clip(n=100, w=(0.4, -0.8, 1.2), bend_deg=40.0):
    """Palm spinning at a constant body rate; index..pinky bent `bend_deg` about Y; thumb at rest."""
    t = np.arange(n) / FS
    q = np.zeros((n, 6, 4))
    q[:, 0] = rot.quat_from_rotvec(t[:, None] * np.asarray(w))
    q[:, 1] = rot.IDENTITY
    q[:, 2:] = rot.quat_from_rotvec([0, np.deg2rad(bend_deg), 0])
    gyro = np.tile(np.asarray(w, float), (n, 1))
    return t, q, gyro


def _angle_between(a, b):
    return np.rad2deg(rot.quat_angle(rot.quat_mul(rot.quat_inv(a), b)))


def test_off_config_is_identity():
    t, q, g = _clip()
    t2, q2, g2, _ = aug.augment(t, q, g, np.random.default_rng(0), aug.AugmentConfig.off())
    assert np.allclose(t2, t) and np.allclose(g2, g)
    assert np.allclose(np.abs(np.sum(q2 * q, axis=-1)), 1, atol=1e-9)


def test_same_seed_same_result_and_unit_quaternions():
    t, q, g = _clip()
    a = aug.augment(t, q, g, np.random.default_rng(7))
    b = aug.augment(t, q, g, np.random.default_rng(7))
    for x, y in zip(a, b):
        assert np.array_equal(x, y)
    assert np.allclose(np.linalg.norm(a[1], axis=-1), 1, atol=1e-9)
    assert (np.sum(a[1][1:] * a[1][:-1], axis=-1) >= 0).all()  # sign continuity per sensor


def test_random_rotations_bounded():
    r = aug.random_rotations(np.random.default_rng(0), 15.0, 2000)
    ang = np.rad2deg(rot.quat_angle(r))
    assert ang.max() <= 15.0 + 1e-9 and ang.mean() > 5.0


def test_mounting_offset_cancels_for_calibration_pose_fingers():
    """Calibration on the glove absorbs a finger sensor's mounting offset in the flat pose
    (q_rel = identity stays identity), but a bent finger is seen in a tilted frame."""
    t, q, g = _clip()
    mount = aug.random_rotations(np.random.default_rng(1), 15.0, 6)
    q2, g2, _ = aug.apply_mounting(q, g, mount)
    assert np.allclose(_angle_between(q2[:, 1], q[:, 1]), 0, atol=1e-9)      # thumb at rest
    bend = np.rad2deg(rot.quat_angle(q2[:, 2]))
    assert np.allclose(bend, 40.0, atol=1e-6)                                # same bend angle...
    assert not np.allclose(q2[:, 2], q[:, 2], atol=1e-3)                     # ...about a tilted axis
    # palm: q ⊗ δ, and the gyro is re-expressed in the tilted sensor frame (same magnitude)
    assert np.allclose(_angle_between(q[:, 0], q2[:, 0]), np.rad2deg(rot.quat_angle(mount[0])))
    assert np.allclose(np.linalg.norm(g2, axis=1), np.linalg.norm(g, axis=1))
    assert np.allclose(g2, (rot.quat_to_matrix(mount[0]).T @ g.T).T)


def test_mounted_gyro_matches_mounted_orientation():
    """The re-expressed gyro is exactly the body rate of the mounted palm quaternion."""
    t, q, g = _clip()
    mount = aug.random_rotations(np.random.default_rng(2), 15.0, 6)
    q2, g2, _ = aug.apply_mounting(q, g, mount)
    assert np.allclose(rot.body_angular_velocity(t, q2[:, 0]), g2, atol=1e-9)


def test_calibration_error_is_left_offset_on_fingers_only():
    t, q, g = _clip()
    eps = aug.random_rotations(np.random.default_rng(3), 8.0, 5)
    q2 = aug.apply_calibration_error(q, eps)
    assert np.allclose(q2[:, 0], q[:, 0])
    assert np.allclose(_angle_between(q2[:, 1], q[:, 1]), np.rad2deg(rot.quat_angle(eps[0])))


def test_yaw_drift_palm_heading_and_relative_finger_drift():
    """Palm: world yaw ψ(t) about up. Finger: relative drift Δ(t) between the finger's and the
    palm's DMP yaw; with a flat palm and a straight index it is a pure rotation by Δ about up."""
    n = 50
    t = np.arange(n) / FS
    q = np.zeros((n, 6, 4))
    q[:] = rot.IDENTITY
    psi = np.deg2rad(5.0) * t
    delta = np.zeros((n, 5))
    delta[:, 1] = np.deg2rad(10.0) + np.deg2rad(2.0) * t     # index: offset + 2°/s
    q2 = aug.apply_yaw_drift(q, psi, delta)
    assert np.allclose(rot.quat_to_rotvec(q2[:, 0]), np.c_[0 * t, 0 * t, psi], atol=1e-12)
    assert np.allclose(rot.quat_to_rotvec(q2[:, 2]), np.c_[0 * t, 0 * t, delta[:, 1]], atol=1e-12)
    assert np.allclose(q2[:, 3:], q[:, 3:])                    # no drift -> unchanged


def test_yaw_drift_on_tilted_palm_is_about_world_up():
    """Palm pitched 90° (fingers up): relative world-yaw drift shows up about the palm's X axis."""
    q = np.zeros((1, 6, 4))
    q[:] = rot.IDENTITY
    q[:, 0] = rot.quat_from_rotvec([0, -np.pi / 2, 0])          # sensor X -> world up
    assert np.allclose(rot.quat_to_matrix(q[0, 0])[:, 0], [0, 0, 1], atol=1e-12)
    delta = np.zeros((1, 5))
    delta[0, 2] = 0.3                                          # middle finger
    q2 = aug.apply_yaw_drift(q, np.zeros(1), delta)
    assert np.allclose(rot.quat_to_rotvec(q2[0, 3]), [0.3, 0, 0], atol=1e-12)


def test_time_warp_uniform_speed_scales_duration_and_gyro():
    t, q, g = _clip(n=101)
    t2, q2, g2, _ = aug.time_warp(t, q, g, speed=1.25)
    assert abs(t2[-1] - t[-1] / 1.25) < 1 / FS
    assert np.allclose(np.diff(t2), 1 / FS)
    assert np.allclose(g2, g[0] * 1.25, atol=1e-9)
    assert np.allclose(rot.body_angular_velocity(t2, q2[:, 0]), g2, atol=1e-6)
    assert np.allclose(np.abs(np.sum(q2[0] * q[0], axis=-1)), 1)  # same start pose


def test_time_warp_local_variation_keeps_endpoints_and_monotonic():
    t, q, g = _clip(n=101)
    t2, q2, g2, _ = aug.time_warp(t, q, g, speed=1.0, warp=0.2, phase=0.7)
    assert abs(t2[-1] - t[-1]) < 1 / FS
    s = np.linalg.norm(g2, axis=1) / np.linalg.norm(g[0])        # instantaneous speed factor
    assert 0.79 <= s.min() and s.max() <= 1.21 and s.max() - s.min() > 0.2
    assert np.allclose(rot.body_angular_velocity(t2, q2[:, 0])[2:-2], g2[2:-2], rtol=0.02)


def test_gyro_bias_drift_noise_bounds():
    t, q, g = _clip(n=500)
    cfg = aug.AugmentConfig.off()
    cfg.gyro_bias, cfg.gyro_drift, cfg.gyro_noise = 0.05, 0.01, 0.02
    _, _, g2, _ = aug.augment(t, q, g, np.random.default_rng(4), cfg)
    err = g2 - g
    assert np.all(np.abs(err.mean(0)) < 0.05 + 0.01 * t[-1] + 0.01)
    trend = np.array([np.polyval(np.polyfit(t, err[:, k], 1), t) for k in range(3)]).T
    resid = err - trend
    assert np.allclose(resid.std(0), 0.02, rtol=0.2)


def test_quat_noise_level():
    t, q, g = _clip(n=2000)
    cfg = aug.AugmentConfig.off()
    cfg.quat_noise_deg = 2.0
    _, q2, _, _ = aug.augment(t, q, g, np.random.default_rng(5), cfg)
    ang = _angle_between(q, q2)                                  # chi(3) with sigma 2°: rms = 2·√3
    assert np.allclose(np.sqrt((ang ** 2).mean()), 2.0 * np.sqrt(3), rtol=0.1)


def test_frame_drop_holds_previous_sample():
    t, q, g = _clip(n=300)
    keep = np.ones(300, bool)
    keep[[5, 6, 50, 299]] = False
    q2, g2 = aug.drop_frames(q, g, keep)
    assert np.array_equal(q2[6], q[4]) and np.array_equal(g2[50], g[49]) and np.array_equal(q2[299], q[298])
    assert np.array_equal(q2[keep], q[keep])
    cfg = aug.AugmentConfig.off()
    cfg.drop_rate = 0.1
    _, q3, _, _ = aug.augment(t, q, g, np.random.default_rng(6), cfg)
    held = np.all(q3[1:] == q3[:-1], axis=(1, 2)).mean()
    assert 0 < held <= 0.15


def test_frame_round_trip():
    t, q, g = _clip(n=10)
    df = aug.to_frame(t, q, g, label="Saya", signer="signer1", source="virtual")
    t2, q2, g2, a2 = aug.clip_arrays(df)
    assert np.allclose(t2, t) and np.allclose(q2, q) and np.allclose(g2, g) and np.isnan(a2).all()
    assert list(df.columns)[:4] == ["t", "label", "signer", "source"]


def test_default_augment_on_real_clip_is_plausible():
    """Defaults keep a clip recognisable: finger bends move by at most ~mount + calib + drift."""
    t, q, g = _clip(n=150)
    errs = []
    for s in range(30):
        _, q2, _, _ = aug.augment(t, q, g, np.random.default_rng(100 + s), aug.AugmentConfig(
            speed_range=(1, 1), warp=0, drop_rate=0))
        errs.append(_angle_between(q[:, 2:], q2[:, 2:]).max())
    assert max(errs) < 45 and np.median(errs) > 3


def _acc(n, a=(1.0, -2.0, 0.5)):
    return np.tile(np.asarray(a, float), (n, 1))


def test_acc_off_identity_and_round_trip():
    t, q, g = _clip()
    acc = _acc(len(t))
    out = aug.augment(t, q, g, np.random.default_rng(0), aug.AugmentConfig.off(), acc=acc)
    assert np.allclose(out[3], acc)
    df = aug.to_frame(t, q, g, label="Saya", signer="signer1", acc=acc)
    assert np.allclose(aug.clip_arrays(df)[3], acc)


def test_acc_rotates_with_palm_mounting_like_gyro():
    t, q, g = _clip()
    acc = _acc(len(t))
    mount = aug.random_rotations(np.random.default_rng(1), 15.0, 6)
    _, g2, a2 = aug.apply_mounting(q, g, mount, acc)
    R = rot.quat_to_matrix(mount[0])
    assert np.allclose(a2, (R.T @ acc.T).T) and np.allclose(g2, (R.T @ g.T).T)


def test_time_warp_scales_acc_by_speed_squared():
    t, q, g = _clip(n=101)
    _, _, _, a2 = aug.time_warp(t, q, g, speed=1.25, acc=_acc(len(t)))
    assert np.allclose(a2, _acc(len(a2)) * 1.25 ** 2)


def test_acc_scale_bias_noise_bounds():
    t, q, g = _clip(n=500)
    acc = _acc(len(t))
    cfg = aug.AugmentConfig.off()
    cfg.acc_scale, cfg.acc_bias, cfg.acc_noise = 0.2, 0.3, 0.5
    _, _, _, a2 = aug.augment(t, q, g, np.random.default_rng(9), cfg, acc=acc)
    ratio = a2.mean(0) / acc[0]
    assert np.all(np.abs(a2.mean(0) - acc[0]) <= 0.2 * np.abs(acc[0]) + 0.3 + 0.1)
    assert np.allclose((a2 - a2.mean(0)).std(0), 0.5, rtol=0.15)
    assert np.isfinite(ratio).all()


def test_augment_without_acc_returns_none():
    t, q, g = _clip()
    assert aug.augment(t, q, g, np.random.default_rng(0))[3] is None
