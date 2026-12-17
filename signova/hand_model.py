"""Hand skeleton (21 MediaPipe-style points) from the glove's calibrated quaternions, for the live 3D view.

Measured: the palm orientation q_palm (world W: X forward, Y left, Z up; yaw from the pose calibration) and,
per finger, the calibrated relative rotation q_rel of ONE segment (index..pinky: middle phalanx; thumb:
proximal phalanx). The other joints of a finger are estimated with the natural flexion coupling: the
proximal segment gets ~1/2 of the rotation and the distal ~1.3x (rotation vector scaled). The wrist is drawn
at the origin (IMUs do not measure position).
"""

from __future__ import annotations

import numpy as np

from signova.rotations import FINGERS, quat_from_rotvec, quat_to_matrix, quat_to_rotvec, synthetic_flat_hand

# finger -> point indices (base .. tip) and which bone carries the sensor
CHAINS = {
    "thumb": (1, 2, 3, 4),
    "index": (5, 6, 7, 8),
    "middle": (9, 10, 11, 12),
    "ring": (13, 14, 15, 16),
    "pinky": (17, 18, 19, 20),
}
# fraction of the measured rotation applied to each bone of the chain (sensor bone = 1.0)
COUPLING = {
    "thumb": (0.4, 1.0, 1.3),      # metacarpal, proximal (sensor), distal
    "index": (0.5, 1.0, 1.3),      # proximal, middle (sensor), distal
    "middle": (0.5, 1.0, 1.3),
    "ring": (0.5, 1.0, 1.3),
    "pinky": (0.5, 1.0, 1.3),
}


def template(side: str = "R") -> np.ndarray:
    """Flat hand in the calibration pose (W frame, metres). Left hand = mirror image (thumb toward -Y)."""
    lm = synthetic_flat_hand()
    if side == "L":
        lm = lm * np.array([1.0, -1.0, 1.0])
    return lm


def _scaled(q: np.ndarray, k: float) -> np.ndarray:
    return quat_to_matrix(quat_from_rotvec(quat_to_rotvec(q) * k))


def hand_points(q_palm: np.ndarray, q_rel: dict[str, np.ndarray], side: str = "R") -> np.ndarray:
    """21 points in W. q_palm: (4,) palm in W; q_rel: finger -> calibrated relative quaternion (identity = flat)."""
    tpl = template(side)
    pts = tpl.copy()
    for f in FINGERS:
        chain = CHAINS[f]
        q = q_rel.get(f)
        if q is None or not np.all(np.isfinite(q)):
            q = np.array([1.0, 0, 0, 0])
        for b in range(3):
            a, c = chain[b], chain[b + 1]
            R = _scaled(q, COUPLING[f][b])
            pts[c] = pts[a] + R @ (tpl[c] - tpl[a])
    Rp = quat_to_matrix(q_palm)
    return pts @ Rp.T
