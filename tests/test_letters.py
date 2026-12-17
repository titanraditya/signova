"""Letter (static hand pose) features and pose-level glove augmentation."""

import numpy as np
import pytest

from signova import letters as lt
from signova import rotations as rot

I = np.array([1.0, 0, 0, 0])


def rv(*v):
    return rot.quat_from_rotvec(np.deg2rad(np.array(v, float)))


def test_down_vector_flat_palm():
    # calibration pose: palm sensor frame = world frame -> gravity points along -Z
    np.testing.assert_allclose(lt.down_in_palm(I[None]), [[0, 0, -1]], atol=1e-12)


def test_down_vector_is_yaw_invariant():
    q = rot.quat_mul(rv(0, 30, 0), rv(20, 0, 0))  # some tilt
    yawed = rot.quat_mul(rv(0, 0, 73), q)           # extra heading about world up
    np.testing.assert_allclose(lt.down_in_palm(q[None]), lt.down_in_palm(yawed[None]), atol=1e-12)


def test_down_vector_pitch_fingers_down():
    # rotate the palm +90 deg about world Y (pitch): sensor X (fingers) now points down (-Z world)
    d = lt.down_in_palm(rv(0, 90, 0)[None])[0]
    np.testing.assert_allclose(d, [1, 0, 0], atol=1e-12)


def test_features_shape_and_sign():
    q = np.tile(I, (4, 6, 1))
    q[1, 2] = -rv(0, 60, 0)          # negative-w representation of an index bend
    f = lt.pose_features(q)
    assert f.shape == (4, lt.N_FEATURES) == (4, 23)
    fing = f[:, :20].reshape(4, 5, 4)
    assert (fing[..., 0] >= 0).all()
    np.testing.assert_allclose(fing[1, 1], rv(0, 60, 0), atol=1e-12)


def test_mounting_offset_cancels_in_flat_pose():
    # calibration cancels a finger mounting offset when q_rel = identity, not when bent
    rng = np.random.default_rng(0)
    q = np.tile(I, (2, 6, 1))
    q[1, 1:] = rv(0, 80, 0)
    cfg = lt.PoseAugmentConfig(mount_deg=15, calib_deg=0, yaw_offset_deg=0, noise_deg=0, wilor_deg=0)
    out = lt.augment_poses(q, rng, cfg)
    np.testing.assert_allclose(np.abs(np.sum(out[0, 1:] * I, axis=-1)), 1.0, atol=1e-9)
    assert np.min(np.abs(np.sum(out[1, 1:] * q[1, 1:], axis=-1))) < 0.9999


def test_zero_augmentation_is_identity():
    rng = np.random.default_rng(1)
    q = rot.quat_from_rotvec(rng.normal(0, 0.5, (5, 6, 3)))
    cfg = lt.PoseAugmentConfig(mount_deg=0, calib_deg=0, yaw_offset_deg=0, noise_deg=0, wilor_deg=0)
    out = lt.augment_poses(q, rng, cfg)
    np.testing.assert_allclose(np.abs(np.sum(out * q, axis=-1)), 1.0, atol=1e-12)


def test_augmentation_angles_bounded():
    rng = np.random.default_rng(2)
    q = np.tile(I, (500, 6, 1))
    cfg = lt.PoseAugmentConfig(mount_deg=0, calib_deg=8, yaw_offset_deg=0, noise_deg=0, wilor_deg=0)
    out = lt.augment_poses(q, rng, cfg)
    ang = np.degrees(rot.quat_angle(out[:, 1:]))
    assert ang.max() <= 8 + 1e-6 and ang.max() > 5


@pytest.mark.parametrize("letter_set", ["one10", "all26"])
def test_class_lists(letter_set):
    cls = lt.class_names(letter_set)
    assert cls[-1] == "idle"
    assert len(cls) == (11 if letter_set == "one10" else 27)


# --------------------------------------------------------------------------- #
# Two-hand features
# --------------------------------------------------------------------------- #

def _two(n, left=True, hanging=False):
    q = np.tile(np.array([1.0, 0, 0, 0]), (n, 12, 1))
    if not left:
        q[:, 6:] = 0.0
    elif hanging:  # left palm pitched so its x-axis (towards the fingers) points straight down
        q[:, 6] = rot.quat_from_rotvec(np.array([0, np.pi / 2, 0]))
    return q


def test_two_hand_features_layout():
    f = lt.features(_two(3))
    assert f.shape == (3, lt.N_FEATURES_TWO)
    np.testing.assert_allclose(f[:, :23], f[:, 23:46])        # same pose both hands -> same blocks
    assert (f[:, -1] == 1).all()


def test_absent_or_hanging_left_is_inactive():
    for q in (_two(2, left=False), _two(2, hanging=True)):
        f = lt.features(q)
        assert (f[:, 23:] == 0).all()
    assert lt.left_present(_two(1, hanging=True)).all()
    assert not lt.left_active(_two(1, hanging=True)).any()


def test_augment_keeps_absent_left_absent():
    rng = np.random.default_rng(0)
    q = np.concatenate([_two(4, left=False), _two(4)])
    a = lt.augment_any(q, rng)
    assert (a[:4, 6:] == 0).all()
    assert np.allclose(np.linalg.norm(a[4:], axis=-1), 1)
    assert not np.allclose(a[4:, 6:], q[4:, 6:])
