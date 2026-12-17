"""Tests for ROI geometry and coordinate mapping in signova.redetect."""

import numpy as np

from signova import redetect as rd
from signova import virtual_imu as vi
from signova import rotations as rot


def test_crop_to_full_roundtrip():
    W, H = 1920, 1080
    roi = rd.Roi(x0=700, y0=300, size=400)
    full = np.random.default_rng(0).uniform([0.4, 0.3, -0.05], [0.55, 0.6, 0.05], size=(21, 3))
    crop = rd.full_to_crop(full, roi, W, H)
    back = rd.crop_to_full(crop, roi, W, H)
    np.testing.assert_allclose(back, full, atol=1e-12)


def test_crop_mapping_preserves_3d_shape():
    """Pixel-space 3D shape (x*W, y*H, z*W) must be identical whether measured in the crop or the frame."""
    W, H = 1920, 1080
    roi = rd.Roi(x0=650, y0=250, size=360)
    cam_px = rot.world_to_camera(rot.synthetic_flat_hand()) * 3000 + [850, 420, 0]
    full = cam_px / [W, H, W]
    crop = rd.full_to_crop(full, roi, W, H)
    crop_px = crop * [roi.size, roi.size, roi.size]
    np.testing.assert_allclose(crop_px - crop_px.mean(0), cam_px - cam_px.mean(0), atol=1e-9)
    p = vi.image_to_metric(rd.crop_to_full(crop, roi, W, H)[None, None], W, H)[0, 0]
    _, q = rot.hand_quats(rot.camera_to_world(p))
    q = rot.apply_calibration(q, rot.calibration_offsets(rot.synthetic_flat_hand()))
    for f in rot.FINGERS:
        np.testing.assert_allclose(np.abs(q[f][0]), 1.0, atol=1e-9)


def test_roi_from_neighbours_is_square_covers_both_and_clamped():
    W, H = 1920, 1080
    a = np.array([[0.40, 0.40], [0.45, 0.50]])
    b = np.array([[0.50, 0.42], [0.55, 0.52]])
    roi = rd.roi_from_points([a, b], W, H, expand=1.5, min_size=200)
    pts = np.vstack([a, b]) * [W, H]
    assert roi.x0 <= pts[:, 0].min() and roi.x0 + roi.size >= pts[:, 0].max()
    assert roi.y0 <= pts[:, 1].min() and roi.y0 + roi.size >= pts[:, 1].max()
    assert roi.size >= 200
    edge = rd.roi_from_points([np.array([[0.99, 0.99]])], W, H, expand=1.5, min_size=300)
    assert edge.size == 300 and edge.x0 + edge.size >= W - 1


def test_gaps_to_fill_includes_interior_and_bounded_edges():
    present = np.array([0, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 0], bool)
    idx = rd.frames_to_fill(present, edge_frames=2)
    assert idx.tolist() == [1, 2, 5, 6, 8, 9]


def test_frames_to_fill_short_interior_gaps_only():
    present = np.array([0, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0, 1, 0], bool)
    idx = rd.frames_to_fill(present, edge_frames=0, max_gap_frames=3)
    assert idx.tolist() == [2, 4, 5]  # 4-frame gap (7..10) and edges skipped


def _bend(lm, deg, finger_tail=(7, 8), pivot=6):
    from scipy.spatial.transform import Rotation
    out = lm.copy()
    R = Rotation.from_rotvec([0, np.deg2rad(deg), 0])
    out[list(finger_tail)] = R.apply(lm[list(finger_tail)] - lm[pivot]) + lm[pivot]
    return out


def test_neighbour_consistency_accepts_inbetween_and_rejects_outlier():
    flat = rot.synthetic_flat_hand()
    prev, nxt = _bend(flat, 20), _bend(flat, 60)
    assert rd.consistent_with_neighbours(prev, _bend(flat, 40), nxt)
    assert not rd.consistent_with_neighbours(prev, _bend(flat, 150), nxt)
    # palm turning over across the gap: an in-between palm is fine, a palm going the other way is not
    from scipy.spatial.transform import Rotation
    roll = lambda a: Rotation.from_euler("x", a, degrees=True).apply(flat)  # noqa: E731
    assert rd.consistent_with_neighbours(roll(0), roll(80), roll(160))
    assert not rd.consistent_with_neighbours(roll(0), roll(-100), roll(160))
