"""Quaternion helpers, hand frame builder and calibration (see CLAUDE.md design contract).

Conventions
-----------
* Quaternions are (w, x, y, z) everywhere in this package and in CSV files.
  scipy uses (x, y, z, w): always convert through `wxyz_to_xyzw` / `xyzw_to_wxyz`
  or `quat_to_rot` / `rot_to_quat`.
* A frame is a 3x3 matrix whose columns are the sensor X, Y, Z axes expressed in
  the world frame, i.e. the rotation sensor -> world. Its quaternion is the
  sensor orientation.
* World frame W (gravity aligned, signer centred): X = forward (away from the
  signer, toward the camera), Y = signer's left, Z = up. In the calibration pose
  (right hand flat, palm down, fingers forward) the palm frame is the identity.
* Landmark arrays have shape (..., 21, 3) using MediaPipe hand indices.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
from scipy.spatial.transform import Rotation

FINGERS = ("thumb", "index", "middle", "ring", "pinky")
SENSORS = ("palm",) + FINGERS

# finger -> (segment start, segment end, start of the proximal neighbour segment)
FINGER_SEGMENTS = {
    "thumb": (2, 3, 1),
    "index": (6, 7, 5),
    "middle": (10, 11, 9),
    "ring": (14, 15, 13),
    "pinky": (18, 19, 17),
}

# Below this |palm_Z x finger_X| the contract frame is blended into the fallback.
_BLEND_SIN = 0.5
_FALLBACK_HINGE_WEIGHT = 0.1
_EPS = 1e-12

IDENTITY = np.array([1.0, 0.0, 0.0, 0.0])

# --------------------------------------------------------------------------- #
# Quaternion order & basic algebra (w, x, y, z)
# --------------------------------------------------------------------------- #


def wxyz_to_xyzw(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, float)
    return np.concatenate([q[..., 1:], q[..., :1]], axis=-1)


def xyzw_to_wxyz(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, float)
    return np.concatenate([q[..., 3:], q[..., :3]], axis=-1)


def quat_to_rot(q: np.ndarray) -> Rotation:
    return Rotation.from_quat(wxyz_to_xyzw(q))


def rot_to_quat(r: Rotation) -> np.ndarray:
    return xyzw_to_wxyz(r.as_quat())


def matrix_to_quat(m: np.ndarray) -> np.ndarray:
    """(..., 3, 3) rotation matrices -> (..., 4) quaternions."""
    m = np.asarray(m, float)
    flat = m.reshape(-1, 3, 3)
    q = rot_to_quat(Rotation.from_matrix(flat))
    return q.reshape(m.shape[:-2] + (4,))


def quat_to_matrix(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, float)
    m = quat_to_rot(q.reshape(-1, 4)).as_matrix()
    return m.reshape(q.shape[:-1] + (3, 3))


def quat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Hamilton product a ⊗ b (broadcasting)."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    aw, ax, ay, az = np.moveaxis(a, -1, 0)
    bw, bx, by, bz = np.moveaxis(b, -1, 0)
    return np.stack([
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    ], axis=-1)


def quat_conj(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, float)
    return q * np.array([1.0, -1.0, -1.0, -1.0])


def quat_inv(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, float)
    return quat_conj(q) / np.sum(q * q, axis=-1, keepdims=True)


def quat_normalize(q: np.ndarray) -> np.ndarray:
    q = np.asarray(q, float)
    return q / np.linalg.norm(q, axis=-1, keepdims=True)


def quat_angle(q: np.ndarray) -> np.ndarray:
    """Rotation angle in radians, in [0, pi]."""
    q = quat_normalize(q)
    return 2.0 * np.arccos(np.clip(np.abs(q[..., 0]), 0.0, 1.0))


def quat_from_rotvec(rv: np.ndarray) -> np.ndarray:
    """(..., 3) rotation vectors (axis * angle, rad) -> (..., 4) unit quaternions."""
    rv = np.asarray(rv, float)
    ang = np.linalg.norm(rv, axis=-1, keepdims=True)
    half = 0.5 * ang
    # sin(half)/ang -> 1/2 as ang -> 0
    k = np.where(ang > 1e-8, np.sin(half) / np.where(ang > 1e-8, ang, 1.0), 0.5 - ang ** 2 / 48.0)
    return np.concatenate([np.cos(half), k * rv], axis=-1)


def quat_to_rotvec(q: np.ndarray) -> np.ndarray:
    """(..., 4) quaternions -> (..., 3) rotation vectors, angle in [0, pi] (q and -q agree)."""
    q = enforce_w_positive(quat_normalize(q))
    v = q[..., 1:]
    s = np.linalg.norm(v, axis=-1, keepdims=True)
    ang = 2.0 * np.arctan2(s, q[..., :1])
    k = np.where(s > 1e-8, ang / np.where(s > 1e-8, s, 1.0), 2.0 / q[..., :1])
    return k * v


def body_angular_velocity(t: np.ndarray, q: np.ndarray) -> np.ndarray:
    """(T,) times, (T, 4) sensor->world orientations -> (T, 3) angular velocity [rad/s] in the
    sensor frame, ω = 2·vec(q⁻¹ ⊗ dq/dt) (what a body-mounted gyro measures).

    Central difference on the rotation group: ω_i = log(q_{i-1}⁻¹ ⊗ q_{i+1}) / (t_{i+1} - t_{i-1}),
    one-sided at the ends; exact for a constant body rate, works with uneven timestamps."""
    t = np.asarray(t, float)
    q = enforce_continuity(quat_normalize(q))
    n = len(q)
    if n < 2:
        return np.zeros((n, 3))
    i = np.arange(n)
    lo, hi = np.maximum(i - 1, 0), np.minimum(i + 1, n - 1)
    dq = quat_mul(quat_conj(q[lo]), q[hi])
    return quat_to_rotvec(dq) / (t[hi] - t[lo])[:, None]


def enforce_continuity(q: np.ndarray) -> np.ndarray:
    """(T, 4): flip q_t when dot(q_t, q_{t-1}) < 0 so the sequence has no sign jumps."""
    q = np.array(q, float, copy=True)
    for t in range(1, len(q)):
        if np.dot(q[t], q[t - 1]) < 0:
            q[t] = -q[t]
    return q


def enforce_w_positive(q: np.ndarray) -> np.ndarray:
    """Model-feature convention: w >= 0."""
    q = np.asarray(q, float)
    return np.where(q[..., :1] < 0, -q, q)


# --------------------------------------------------------------------------- #
# Coordinate frames
# --------------------------------------------------------------------------- #

# MediaPipe world landmarks: x = image right, y = image down, z = away from camera.
# For a signer facing a non-mirrored camera: forward = -z, left = +x, up = -y.
CAM_TO_WORLD = np.array([
    [0.0, 0.0, -1.0],
    [1.0, 0.0, 0.0],
    [0.0, -1.0, 0.0],
])


def camera_to_world(lm_cam: np.ndarray) -> np.ndarray:
    return np.asarray(lm_cam, float) @ CAM_TO_WORLD.T


def world_to_camera(lm_world: np.ndarray) -> np.ndarray:
    return np.asarray(lm_world, float) @ CAM_TO_WORLD


def mirror_x(lm_cam: np.ndarray) -> np.ndarray:
    """Mirror camera-frame landmarks horizontally (turns a left hand into a right hand)."""
    return np.asarray(lm_cam, float) * np.array([-1.0, 1.0, 1.0])


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), _EPS)


def _dot(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.sum(a * b, axis=-1, keepdims=True)


def palm_frame(lm: np.ndarray) -> np.ndarray:
    """(..., 21, 3) -> (..., 3, 3) palm frame of a right hand.

    X = wrist(0) -> midpoint(index MCP 5, pinky MCP 17); Z = back-of-hand normal; Y = Z x X.
    """
    lm = np.asarray(lm, float)
    p0, p5, p17 = lm[..., 0, :], lm[..., 5, :], lm[..., 17, :]
    x = _unit(0.5 * (p5 + p17) - p0)
    n = np.cross(p17 - p0, p5 - p0)  # points out of the back of a right hand
    z = _unit(n - _dot(n, x) * x)
    y = np.cross(z, x)
    return np.stack([x, y, z], axis=-1)


def _smoothstep(u: np.ndarray) -> np.ndarray:
    u = np.clip(u, 0.0, 1.0)
    return u * u * (3.0 - 2.0 * u)


def _finger_frame(lm, R_palm, finger, hinge_ref_palm):
    """Hybrid finger frame.

    Contract: X = bone direction, Z = palm normal projected perpendicular to X,
    Y = Z x X (equivalently Y ∝ Z_palm x X). That is undefined when the bone is
    parallel to the palm normal and flips sign past it. Here:
      * Y_a = Z_palm x X  (the contract hinge), oriented toward the finger's
        reference hinge so it does not flip past the palm normal;
      * Y_b = proximal bone x X (hinge from the bend plane) plus a small share of
        the projected reference hinge, used when |Z_palm x X| < 0.5;
      * Y = smooth blend, re-orthogonalised to X; Z = X x Y.
    Away from the singular zone this equals the contract frame exactly.
    """
    a, b, prox = FINGER_SEGMENTS[finger]
    pa, pb, pp = lm[..., a, :], lm[..., b, :], lm[..., prox, :]
    x = _unit(pb - pa)
    z_palm = R_palm[..., :, 2]
    h = R_palm @ hinge_ref_palm  # reference hinge in world
    h_proj = h - _dot(h, x) * x

    y_a = np.cross(z_palm, x)
    s = np.linalg.norm(y_a, axis=-1, keepdims=True)
    y_a = np.where(_dot(y_a, h) < 0, -y_a, y_a)

    y_b = np.cross(_unit(pa - pp), x)
    y_b = np.where(_dot(y_b, h) < 0, -y_b, y_b)
    y_b = y_b + _FALLBACK_HINGE_WEIGHT * h_proj

    alpha = _smoothstep(1.0 - s / _BLEND_SIN)
    y = (1.0 - alpha) * _unit(y_a) + alpha * _unit(y_b)
    y = _unit(y - _dot(y, x) * x)
    z = np.cross(x, y)
    return np.stack([x, y, z], axis=-1)


def finger_frames(lm: np.ndarray, R_palm: np.ndarray | None = None) -> dict[str, np.ndarray]:
    lm = np.asarray(lm, float)
    if R_palm is None:
        R_palm = palm_frame(lm)
    refs = _hinge_refs()
    return {f: _finger_frame(lm, R_palm, f, refs[f]) for f in FINGERS}


def hand_quats(lm: np.ndarray) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Landmarks -> (q_palm, {finger: q_rel_raw}) with q_rel = q_palm⁻¹ ⊗ q_finger (uncalibrated)."""
    lm = np.asarray(lm, float)
    R_palm = palm_frame(lm)
    q_palm = matrix_to_quat(R_palm)
    q_rel = {}
    for f, R_f in finger_frames(lm, R_palm).items():
        q_rel[f] = matrix_to_quat(np.swapaxes(R_palm, -1, -2) @ R_f)
    return q_palm, q_rel


# --------------------------------------------------------------------------- #
# Calibration (option (a): one synthetic flat-hand template for all signers)
# --------------------------------------------------------------------------- #


def synthetic_flat_hand() -> np.ndarray:
    """Canonical right hand in the calibration pose, world frame W, metres.

    Palm down, fingers straight forward (+X), thumb toward +Y lying roughly in
    the palm plane. Proportions approximate an adult hand.
    """
    lm = np.zeros((21, 3))
    lm[0] = [0.0, 0.0, 0.0]
    # thumb: CMC, MCP, IP, tip (≈38° from the forward axis, slightly below the palm)
    lm[1] = [0.025, 0.020, -0.010]
    lm[2] = [0.050, 0.040, -0.012]
    lm[3] = [0.072, 0.057, -0.012]
    lm[4] = [0.090, 0.071, -0.012]
    mcp_y = {"index": 0.025, "middle": 0.008, "ring": -0.009, "pinky": -0.025}
    mcp_x = {"index": 0.085, "middle": 0.088, "ring": 0.083, "pinky": 0.075}
    bones = {  # proximal, middle, distal phalanx lengths
        "index": (0.040, 0.024, 0.020),
        "middle": (0.045, 0.028, 0.022),
        "ring": (0.042, 0.026, 0.021),
        "pinky": (0.032, 0.020, 0.019),
    }
    first = {"index": 5, "middle": 9, "ring": 13, "pinky": 17}
    for f, i in first.items():
        x = mcp_x[f]
        lm[i] = [x, mcp_y[f], 0.0]
        for k, length in enumerate(bones[f], start=1):
            x += length
            lm[i + k] = [x, mcp_y[f], 0.0]
    return lm


@lru_cache(maxsize=1)
def _hinge_refs_cached() -> tuple:
    lm = synthetic_flat_hand()
    R_palm = palm_frame(lm)
    y_palm = np.array([0.0, 1.0, 0.0])
    refs = []
    for f in FINGERS:
        # In the template every segment lies near the palm plane, so the contract frame is
        # well defined; orient it with palm Y and express its Y axis in palm coordinates.
        R_f = _finger_frame(lm, R_palm, f, y_palm)
        refs.append(R_palm.T @ R_f[:, 1])
    return tuple(map(tuple, refs))


def _hinge_refs() -> dict[str, np.ndarray]:
    return {f: np.array(r) for f, r in zip(FINGERS, _hinge_refs_cached())}


def calibration_offsets(template: np.ndarray) -> dict[str, np.ndarray]:
    """q_ref per finger: raw q_rel of the calibration pose."""
    _, q_rel = hand_quats(template)
    return q_rel


def apply_calibration(q_rel: dict[str, np.ndarray], q_ref: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """q_rel_cal = q_ref⁻¹ ⊗ q_rel  → identity in the calibration pose."""
    return {f: quat_normalize(quat_mul(quat_inv(q_ref[f]), q_rel[f])) for f in FINGERS}


def flexion_deg(q_rel: np.ndarray) -> np.ndarray:
    """Signed bend of the sensor X axis toward the palm (rotation about local Y), degrees."""
    x = quat_to_matrix(q_rel)[..., :, 0]
    return np.rad2deg(np.arctan2(-x[..., 2], x[..., 0]))
