"""Tests for the rotation math in signova.rotations (Phase 1 contract)."""

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from signova import rotations as rot

FINGERS = rot.FINGERS
RNG = np.random.default_rng(0)


def axis_angle_quat(axis, deg):
    """Expected quaternion (w, x, y, z) for a rotation of `deg` about `axis`."""
    axis = np.asarray(axis, float) / np.linalg.norm(axis)
    h = np.deg2rad(deg) / 2
    return np.concatenate([[np.cos(h)], np.sin(h) * axis])


def assert_quat_close(q, expected, atol=1e-9):
    """Compare quaternions up to the q / -q double cover."""
    q, expected = np.asarray(q), np.asarray(expected)
    assert min(np.abs(q - expected).max(), np.abs(q + expected).max()) < atol, (q, expected)


def rotate_points(lm, idx, pivot, axis, deg):
    """Rotate landmarks `idx` about `pivot` (landmark index) around a world axis."""
    out = lm.copy()
    R = Rotation.from_rotvec(np.deg2rad(deg) * np.asarray(axis, float) / np.linalg.norm(axis))
    out[idx] = R.apply(lm[idx] - lm[pivot]) + lm[pivot]
    return out


def calibrated(lm):
    q_ref = rot.calibration_offsets(rot.synthetic_flat_hand())
    q_palm, q_rel = rot.hand_quats(lm)
    return q_palm, rot.apply_calibration(q_rel, q_ref)


# --------------------------------------------------------------------------- #
# Quaternion order conversion
# --------------------------------------------------------------------------- #

def test_order_conversion_roundtrip():
    q = RNG.normal(size=(50, 4))
    q /= np.linalg.norm(q, axis=1, keepdims=True)
    np.testing.assert_array_equal(rot.xyzw_to_wxyz(rot.wxyz_to_xyzw(q)), q)
    # wxyz -> scipy Rotation -> wxyz keeps the same rotation
    back = rot.rot_to_quat(rot.quat_to_rot(q))
    for a, b in zip(q, back):
        assert_quat_close(a, b, 1e-12)


def test_order_matches_scipy_convention():
    # 90 deg about +Z: scipy gives (x,y,z,w) = (0,0,s,c)
    q_xyzw = Rotation.from_euler("z", 90, degrees=True).as_quat()
    q = rot.xyzw_to_wxyz(q_xyzw)
    assert_quat_close(q, axis_angle_quat([0, 0, 1], 90))
    assert q[0] == pytest.approx(np.cos(np.pi / 4))


def test_quat_mul_matches_scipy():
    a, b = Rotation.random(20, random_state=1), Rotation.random(20, random_state=2)
    got = rot.quat_mul(rot.rot_to_quat(a), rot.rot_to_quat(b))
    want = rot.rot_to_quat(a * b)
    for g, w in zip(got, want):
        assert_quat_close(g, w, 1e-12)


def test_sign_continuity_and_w_positive():
    q = np.tile(axis_angle_quat([1, 0, 0], 30), (6, 1))
    q[[1, 3, 4]] *= -1
    cont = rot.enforce_continuity(q)
    assert np.all(np.einsum("ij,ij->i", cont[1:], cont[:-1]) > 0)
    pos = rot.enforce_w_positive(-q)
    assert np.all(pos[:, 0] >= 0)


# --------------------------------------------------------------------------- #
# Calibration pose -> identity
# --------------------------------------------------------------------------- #

def test_flat_hand_is_identity():
    q_palm, q_rel = calibrated(rot.synthetic_flat_hand())
    assert_quat_close(q_palm, [1, 0, 0, 0])
    for f in FINGERS:
        assert_quat_close(q_rel[f], [1, 0, 0, 0])


def test_flat_hand_any_global_orientation_is_identity():
    lm = rot.synthetic_flat_hand()
    for G in Rotation.random(10, random_state=3):
        q_palm, q_rel = calibrated(G.apply(lm))
        assert_quat_close(q_palm, rot.rot_to_quat(G))
        for f in FINGERS:
            assert_quat_close(q_rel[f], [1, 0, 0, 0])


# --------------------------------------------------------------------------- #
# Bending fingers
# --------------------------------------------------------------------------- #

FLEX_AXIS = [0, 1, 0]  # palm Y (thumb side): +rotation brings the finger toward the palm


@pytest.mark.parametrize("finger,pip,tail", [
    ("index", 6, [7, 8]), ("middle", 10, [11, 12]),
    ("ring", 14, [15, 16]), ("pinky", 18, [19, 20]),
])
@pytest.mark.parametrize("deg", [30, 60, 90, 110])
def test_pip_flexion(finger, pip, tail, deg):
    lm = rotate_points(rot.synthetic_flat_hand(), tail, pip, FLEX_AXIS, deg)
    _, q_rel = calibrated(lm)
    assert_quat_close(q_rel[finger], axis_angle_quat(FLEX_AXIS, deg))
    for other in FINGERS:
        if other != finger:
            assert_quat_close(q_rel[other], [1, 0, 0, 0])


@pytest.mark.parametrize("deg", [45, 90])
def test_mcp_flexion_straight_finger(deg):
    # whole index finger bent at the MCP: segment 6->7 points straight down at 90 deg
    lm = rotate_points(rot.synthetic_flat_hand(), [6, 7, 8], 5, FLEX_AXIS, deg)
    _, q_rel = calibrated(lm)
    assert_quat_close(q_rel["index"], axis_angle_quat(FLEX_AXIS, deg))


def test_mcp_plus_pip_reaching_90():
    # MCP 60 + PIP 30: middle phalanx exactly along the palm normal (contract singularity)
    lm = rotate_points(rot.synthetic_flat_hand(), [6, 7, 8], 5, FLEX_AXIS, 60)
    lm = rotate_points(lm, [7, 8], 6, FLEX_AXIS, 30)
    _, q_rel = calibrated(lm)
    assert_quat_close(q_rel["index"], axis_angle_quat(FLEX_AXIS, 90))


def test_flexion_under_global_rotation():
    lm = rotate_points(rot.synthetic_flat_hand(), [7, 8], 6, FLEX_AXIS, 90)
    for G in Rotation.random(10, random_state=4):
        _, q_rel = calibrated(G.apply(lm))
        assert_quat_close(q_rel["index"], axis_angle_quat(FLEX_AXIS, 90))


def test_abduction_about_z():
    lm = rotate_points(rot.synthetic_flat_hand(), [6, 7, 8], 5, [0, 0, 1], 15)
    _, q_rel = calibrated(lm)
    assert_quat_close(q_rel["index"], axis_angle_quat([0, 0, 1], 15))


def test_abduction_then_flexion():
    # anatomical MCP order: abduct about palm Z, then flex about the abducted hinge
    lm = rotate_points(rot.synthetic_flat_hand(), [6, 7, 8], 5, [0, 0, 1], 15)
    hinge = Rotation.from_euler("z", 15, degrees=True).apply(FLEX_AXIS)
    lm = rotate_points(lm, [6, 7, 8], 5, hinge, 40)
    _, q_rel = calibrated(lm)
    want = rot.rot_to_quat(Rotation.from_euler("ZY", [15, 40], degrees=True))
    assert_quat_close(q_rel["index"], want)


def test_thumb_flexion_in_its_own_frame():
    lm0 = rot.synthetic_flat_hand()
    R0 = rot.finger_frames(lm0, rot.palm_frame(lm0))["thumb"]
    hinge_world = R0[:, 1]  # thumb Y axis at calibration
    lm = rotate_points(lm0, [3, 4], 2, hinge_world, 50)
    _, q_rel = calibrated(lm)
    assert_quat_close(q_rel["thumb"], axis_angle_quat([0, 1, 0], 50))


def test_flexion_sweep_is_continuous():
    # sweep MCP 0..100 with PIP 0..100: no jumps around the singular region
    prev = None
    for k in np.linspace(0, 100, 201):
        lm = rotate_points(rot.synthetic_flat_hand(), [6, 7, 8], 5, FLEX_AXIS, k)
        lm = rotate_points(lm, [7, 8], 6, FLEX_AXIS, k)
        _, q_rel = calibrated(lm)
        q = q_rel["index"]
        assert_quat_close(q, axis_angle_quat(FLEX_AXIS, 2 * k))
        if prev is not None:
            assert rot.quat_angle(rot.quat_mul(rot.quat_inv(prev), q)) < np.deg2rad(2)
        prev = q


def test_contract_frame_flips_past_palm_normal_but_hybrid_does_not():
    # middle phalanx bent 120 deg: contract Y = Z_palm x X points to the pinky side (flip)
    lm = rotate_points(rot.synthetic_flat_hand(), [7, 8], 6, FLEX_AXIS, 120)
    R_palm = rot.palm_frame(lm)
    x = (lm[7] - lm[6]) / np.linalg.norm(lm[7] - lm[6])
    assert np.cross(R_palm[:, 2], x)[1] < 0
    assert rot.finger_frames(lm, R_palm)["index"][1, 1] > 0.99


def test_hybrid_equals_contract_away_from_singularity():
    """Where the contract frame is defined and has not flipped (bone >30 deg from the palm
    normal, hinge on the thumb side), the hybrid frame is exactly the contract frame."""
    base = rot.synthetic_flat_hand()
    checked = 0
    for _ in range(800):
        lm = rotate_points(base, [6, 7, 8], 5, [0, 0, 1], RNG.uniform(-25, 25))
        lm = rotate_points(lm, [6, 7, 8], 5, FLEX_AXIS, RNG.uniform(-20, 100))
        lm = rotate_points(lm, [7, 8], 6, FLEX_AXIS, RNG.uniform(0, 110))
        lm += RNG.normal(scale=0.002, size=lm.shape)
        R_palm = rot.palm_frame(lm)
        x = lm[7] - lm[6]
        x /= np.linalg.norm(x)
        y_contract = np.cross(R_palm[:, 2], x)
        if np.linalg.norm(y_contract) < 0.5 or y_contract @ R_palm[:, 1] < 0:
            continue
        z = R_palm[:, 2] - (R_palm[:, 2] @ x) * x
        z /= np.linalg.norm(z)
        contract = np.column_stack([x, np.cross(z, x), z])
        np.testing.assert_allclose(rot.finger_frames(lm, R_palm)["index"], contract, atol=1e-12)
        checked += 1
    assert checked > 100


# --------------------------------------------------------------------------- #
# Camera frame & mirroring
# --------------------------------------------------------------------------- #

def test_camera_to_world_calibration_pose():
    """Signer facing camera, right hand flat palm down, fingers toward the camera -> identity."""
    lm_cam = rot.world_to_camera(rot.synthetic_flat_hand())
    # sanity: fingers point toward camera (-z_cam), back of hand up (-y_cam), thumb image-right (+x_cam)
    assert lm_cam[12, 2] < lm_cam[0, 2]
    assert lm_cam[4, 0] > lm_cam[0, 0]
    q_palm, q_rel = calibrated(rot.camera_to_world(lm_cam))
    assert_quat_close(q_palm, [1, 0, 0, 0])
    for f in FINGERS:
        assert_quat_close(q_rel[f], [1, 0, 0, 0])


def test_mirrored_left_hand_becomes_right_hand():
    left = rot.synthetic_flat_hand() * np.array([1, -1, 1])  # thumb to the right: a left hand
    lm_cam = rot.world_to_camera(left)
    q_palm, q_rel = calibrated(rot.camera_to_world(rot.mirror_x(lm_cam)))
    assert_quat_close(q_palm, [1, 0, 0, 0])
    for f in FINGERS:
        assert_quat_close(q_rel[f], [1, 0, 0, 0])


def test_vectorized_over_time():
    frames = np.stack([
        rotate_points(rot.synthetic_flat_hand(), [7, 8], 6, FLEX_AXIS, d) for d in (0, 45, 90)
    ])
    q_palm, q_rel = calibrated(frames)
    assert q_palm.shape == (3, 4) and q_rel["index"].shape == (3, 4)
    for q, d in zip(q_rel["index"], (0, 45, 90)):
        assert_quat_close(q, axis_angle_quat(FLEX_AXIS, d))
