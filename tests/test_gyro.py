"""Phase 2: virtual gyro = body-frame angular velocity of the palm, w = 2 * vec(q^-1 ⊗ dq/dt)."""

import numpy as np
import pytest

from signova import rotations as rot
from signova import virtual_imu as vi


def _exp(rv):
    return rot.quat_from_rotvec(rv)


def test_rotvec_round_trip():
    rng = np.random.default_rng(0)
    rv = rng.normal(size=(50, 3))
    rv *= (np.pi * 0.95 / np.maximum(np.linalg.norm(rv, axis=1), np.pi * 0.95))[:, None]
    q = rot.quat_from_rotvec(rv)
    assert np.allclose(np.linalg.norm(q, axis=1), 1)
    assert np.allclose(rot.quat_to_rotvec(q), rv, atol=1e-9)
    assert np.allclose(rot.quat_to_rotvec(-q), rv, atol=1e-9)  # q and -q are the same rotation


def test_gyro_constant_body_rate():
    """q(t) = q0 ⊗ exp(w t): body rate is exactly w (sensor frame), including the clip ends."""
    w = np.array([0.7, -1.3, 2.1])
    q0 = rot.quat_from_rotvec([0.3, 1.0, -0.4])
    t = np.arange(60) / 50.0
    q = rot.quat_mul(q0, _exp(t[:, None] * w))
    assert np.allclose(rot.body_angular_velocity(t, q), w, atol=1e-9)


def test_gyro_constant_world_rate_is_seen_in_sensor_frame():
    """q(t) = exp(W t) ⊗ q0 (spin about a fixed world axis): body rate = R0^T W."""
    W = np.array([0.0, 0.0, 1.5])  # yaw about world up
    q0 = rot.quat_from_rotvec([np.pi / 2, 0, 0])  # sensor rolled 90° about X: its Y axis points up
    t = np.arange(40) / 50.0
    q = rot.quat_mul(_exp(t[:, None] * W), q0)
    expected = rot.quat_to_matrix(q0).T @ W
    assert np.allclose(expected, [0, 1.5, 0], atol=1e-12)
    assert np.allclose(rot.body_angular_velocity(t, q), expected, atol=1e-9)


def test_gyro_ignores_quaternion_sign_and_uneven_timestamps():
    w = np.array([-2.0, 0.5, 0.0])
    t = np.cumsum(np.r_[0, np.random.default_rng(1).uniform(0.025, 0.045, 40)])
    q = _exp(t[:, None] * w)
    q[::3] *= -1
    assert np.allclose(rot.body_angular_velocity(t, q), w, atol=1e-9)


def test_gyro_zero_for_static_and_short_input():
    q = np.tile(rot.quat_from_rotvec([0.2, 0.1, 0.3]), (5, 1))
    assert np.allclose(rot.body_angular_velocity(np.arange(5) / 50, q), 0)
    assert rot.body_angular_velocity(np.zeros(1), q[:1]).shape == (1, 3)


def test_clip_to_frame_writes_palm_gyro():
    """Flat hand turning at a constant 1 rad/s about world up -> CSV gyro ≈ (0, 0, 1) rad/s."""
    rate, fps, n = 1.0, 30.0, 60
    t = np.arange(n) / fps
    flat = rot.synthetic_flat_hand()
    R = rot.quat_to_matrix(_exp(t[:, None] * [0, 0, rate]))       # (n,3,3) world rotations
    lm_world = np.einsum("nij,kj->nki", R, flat)
    world = np.zeros((2, n, 21, 3))
    world[0] = rot.world_to_camera(lm_world)
    present = np.zeros((2, n), bool)
    present[0] = True
    df = vi.clip_to_frame(t, world, present, "right", "x", "s")
    g = df[["gyro_x", "gyro_y", "gyro_z"]].to_numpy()
    assert np.isfinite(g).all()
    mid = g[10:-10]
    assert np.allclose(mid, [0, 0, rate], atol=0.03)
    assert g.dtype == float


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_gyro_axis_matches_contract_axes(axis):
    """A rotation about the sensor's own X/Y/Z axis shows up on gyro_x/y/z only."""
    w = np.zeros(3)
    w[axis] = 1.0
    t = np.arange(20) / 50.0
    g = rot.body_angular_velocity(t, _exp(t[:, None] * w))
    assert np.allclose(g, w, atol=1e-9)
