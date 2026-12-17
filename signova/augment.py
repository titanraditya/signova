"""Domain randomisation of virtual IMU clips: make video-derived data look like a real glove.

A clip is (t (T,), q (T, 6, 4), gyro (T, 3)) with q in `rotations.SENSORS` order:
q[:, 0] = palm orientation in world W, q[:, 1:] = calibrated q_rel of thumb..pinky (CSV columns).

What a real glove does differently, and how each effect enters (derivation for the fingers:
measured raw q_rel = δp⁻¹ q_palm⁻¹ Rz(Δ) q_finger δf, calibrated with the start pose whose raw
q_rel is δp⁻¹ q_ref ε δf):
  * sensor mounting offset δ (per sensor, ≤ `mount_deg`):
        palm  q_p ⊗ δp,  gyro re-expressed in the tilted frame  R(δp)ᵀ ω
        finger δf⁻¹ ⊗ q ⊗ δf   (calibration cancels it in the flat pose, not when bent)
  * imperfect calibration pose ε (per finger, ≤ `calib_deg`):  ε⁻¹ ⊗ q
  * yaw drift (MPU6050 DMP has no magnetometer, every sensor drifts about world up on its own):
        palm  Rz(ψ(t)) ⊗ q_p,  ψ = heading offset (≤ `heading_deg`) + rate·t (≤ `yaw_drift_dps`)
        finger q_ref⁻¹ q_p⁻¹ Rz(Δ(t)) q_p q_ref ⊗ q,  Δ = drift since calibration
               (≤ `yaw_offset_deg`) + relative rate·t (≤ `yaw_drift_dps`)
  * orientation noise (σ `quat_noise_deg` per axis), gyro bias (≤ `gyro_bias`), linear gyro bias
    drift (≤ `gyro_drift` per s) and white noise (σ `gyro_noise`), all per axis
  * time warp: global speed in `speed_range` and a smooth ±`warp` local speed change;
    quaternions are slerped, the gyro is scaled by the local speed
  * frame drop (BLE / serial loss): up to `drop_rate` of frames repeat the previous sample
  * linear acceleration (optional (T, 3), palm sensor frame, gravity removed): rotated by the palm
    mounting offset like the gyro, per-axis scale 1 ± `acc_scale` (video depth / hand-size scale is
    uncertain), bias ≤ `acc_bias` (gravity left over from tilt errors), noise σ `acc_noise`;
    time warp scales it by speed² (the small τ'' term of the local warp is ignored)

Order: time warp -> yaw drift -> calibration error -> mounting -> noise -> gyro errors -> drop.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from functools import lru_cache

import numpy as np
import pandas as pd
from scipy.spatial.transform import Slerp

from signova import rotations as rot
from signova.virtual_imu import CSV_COLUMNS

FS = 50.0
N_SENSORS = len(rot.SENSORS)


@dataclass
class AugmentConfig:
    speed_range: tuple = (0.8, 1.25)  # global playback speed (>1 = faster, shorter clip)
    warp: float = 0.15                # local speed variation, fraction (smooth, one cycle)
    mount_deg: float = 15.0           # sensor mounting offset, max angle per sensor
    calib_deg: float = 8.0            # calibration-pose error, max angle per finger
    heading_deg: float = 20.0         # palm heading (yaw) offset vs. "forward"
    yaw_offset_deg: float = 10.0      # finger-vs-palm yaw drift accumulated since calibration
    yaw_drift_dps: float = 1.0        # yaw drift rate during the clip, deg/s (per sensor)
    quat_noise_deg: float = 1.0       # orientation noise, sigma per axis, deg
    gyro_noise: float = 0.02          # rad/s, sigma per axis
    gyro_bias: float = 0.03           # rad/s, max per axis (residual after start-up calibration)
    gyro_drift: float = 0.005         # rad/s per s, max per axis
    drop_rate: float = 0.05           # max fraction of dropped frames (sample-and-hold)
    acc_scale: float = 0.2            # per-axis acceleration scale error, fraction
    acc_bias: float = 0.3             # m/s², max per axis (gravity residual from tilt error)
    acc_noise: float = 0.3            # m/s², sigma per axis

    @classmethod
    def off(cls) -> "AugmentConfig":
        """All effects disabled (identity), for tests or to switch effects on one by one."""
        return cls(**{f.name: (1.0, 1.0) if f.name == "speed_range" else 0.0 for f in fields(cls)})


# --------------------------------------------------------------------------- #
# Clip <-> arrays
# --------------------------------------------------------------------------- #


def clip_arrays(df: pd.DataFrame):
    """CSV DataFrame -> (t, q (T, 6, 4), gyro (T, 3), acc (T, 3); NaN acc if the columns are absent)."""
    t = df["t"].to_numpy(float)
    q = np.stack([df[[f"{s}_{c}" for c in "wxyz"]].to_numpy(float) for s in rot.SENSORS], axis=1)
    gyro = df[["gyro_x", "gyro_y", "gyro_z"]].to_numpy(float)
    acc_cols = ["acc_x", "acc_y", "acc_z"]
    acc = df[acc_cols].to_numpy(float) if set(acc_cols) <= set(df.columns) else np.full((len(t), 3), np.nan)
    return t, q, gyro, acc


def to_frame(t, q, gyro, label, signer, source="virtual", acc=None) -> pd.DataFrame:
    cols = {"t": np.round(np.asarray(t, float), 4), "label": label, "signer": signer, "source": source}
    for i, s in enumerate(rot.SENSORS):
        for k, c in enumerate("wxyz"):
            cols[f"{s}_{c}"] = q[:, i, k]
    acc = np.full((len(t), 3), np.nan) if acc is None else acc
    for k, c in enumerate("xyz"):
        cols[f"gyro_{c}"] = gyro[:, k]
        cols[f"acc_{c}"] = acc[:, k]
    return pd.DataFrame(cols)[CSV_COLUMNS]


# --------------------------------------------------------------------------- #
# Building blocks (deterministic given their random draws)
# --------------------------------------------------------------------------- #


def random_rotations(rng: np.random.Generator, max_deg: float, n: int) -> np.ndarray:
    """(n, 4) rotations about uniformly random axes, angle uniform in [0, max_deg]."""
    axis = rng.normal(size=(n, 3))
    axis /= np.linalg.norm(axis, axis=1, keepdims=True)
    ang = np.deg2rad(rng.uniform(0.0, max_deg, size=(n, 1)))
    return rot.quat_from_rotvec(axis * ang)


def yaw_quat(angle) -> np.ndarray:
    """(...,) angles [rad] -> (..., 4) rotations about world up (Z)."""
    a = np.asarray(angle, float)
    return rot.quat_from_rotvec(np.stack([np.zeros_like(a), np.zeros_like(a), a], axis=-1))


@lru_cache(maxsize=1)
def _q_ref_tuple():
    ref = rot.calibration_offsets(rot.synthetic_flat_hand())
    return tuple(tuple(ref[f]) for f in rot.FINGERS)


def _q_ref() -> np.ndarray:
    """(5, 4) raw q_rel of the calibration template, thumb..pinky."""
    return np.array(_q_ref_tuple())


def time_warp(t, q, gyro, speed: float = 1.0, warp: float = 0.0, phase: float = 0.0, acc=None):
    """Replay the clip on a new 50 Hz grid. Source time τ(u) = D·(u + c·(sin(2πu+φ) - sin φ)/2π),
    u ∈ [0, 1] over the new duration D/speed, so the local speed is speed·(1 + c·cos(2πu+φ))."""
    t = np.asarray(t, float)
    D = t[-1] - t[0]
    if D <= 0 or (speed == 1.0 and warp == 0.0):
        return t.copy(), q.copy(), gyro.copy(), None if acc is None else acc.copy()
    n = int(np.floor(D / speed * FS + 1e-9)) + 1
    t_new = np.arange(n) / FS
    u = t_new / (D / speed)
    tau = t[0] + D * (u + warp * (np.sin(2 * np.pi * u + phase) - np.sin(phase)) / (2 * np.pi))
    tau = np.clip(tau, t[0], t[-1])
    rate = speed * (1.0 + warp * np.cos(2 * np.pi * u + phase))  # dτ/dt_new

    q_new = np.empty((n,) + q.shape[1:])
    for i in range(q.shape[1]):
        qi = rot.enforce_continuity(rot.quat_normalize(q[:, i]))
        q_new[:, i] = rot.rot_to_quat(Slerp(t, rot.quat_to_rot(qi))(tau))
    g_new = np.stack([np.interp(tau, t, gyro[:, k]) for k in range(3)], axis=1) * rate[:, None]
    a_new = None
    if acc is not None:
        a_new = np.stack([np.interp(tau, t, acc[:, k]) for k in range(3)], axis=1) * rate[:, None] ** 2
    return t_new + t[0], q_new, g_new, a_new


def apply_yaw_drift(q, palm_yaw, finger_delta):
    """palm_yaw (T,) rad: palm world-yaw error; finger_delta (T, 5) rad: each finger sensor's yaw
    drift relative to the palm's since calibration (see module docstring)."""
    q = np.array(q, float, copy=True)
    qp = q[:, 0].copy()
    q[:, 0] = rot.quat_mul(yaw_quat(palm_yaw), qp)
    ref = _q_ref()
    for j in range(5):
        d = finger_delta[:, j]
        if not np.any(d):
            continue
        a = rot.quat_mul(qp, ref[j])                       # palm ⊗ q_ref: raw finger frame at rest
        err = rot.quat_mul(rot.quat_mul(rot.quat_inv(a), yaw_quat(d)), a)
        q[:, 1 + j] = rot.quat_mul(err, q[:, 1 + j])
    return q


def apply_calibration_error(q, eps):
    """eps (5, 4): error of the calibration pose per finger -> ε⁻¹ ⊗ q_rel."""
    q = np.array(q, float, copy=True)
    q[:, 1:] = rot.quat_mul(rot.quat_inv(eps)[None], q[:, 1:])
    return q


def apply_mounting(q, gyro, mount, acc=None):
    """mount (6, 4): sensor mounting offsets (palm first). Returns (q, gyro, acc)."""
    q = np.array(q, float, copy=True)
    q[:, 0] = rot.quat_mul(q[:, 0], mount[0])
    q[:, 1:] = rot.quat_mul(rot.quat_mul(rot.quat_inv(mount[1:])[None], q[:, 1:]), mount[1:][None])
    R = rot.quat_to_matrix(mount[0])
    gyro = gyro @ R   # row vectors: (R^T ω)^T = ω^T R
    return q, gyro, None if acc is None else acc @ R


def _hold_index(keep):
    keep = np.asarray(keep, bool).copy()
    keep[0] = True
    return np.maximum.accumulate(np.where(keep, np.arange(len(keep)), 0))


def drop_frames(q, gyro, keep):
    """Frames where `keep` is False repeat the last kept sample (frame 0 is always kept)."""
    src = _hold_index(keep)
    return q[src], gyro[src]


# --------------------------------------------------------------------------- #
# Full augmentation
# --------------------------------------------------------------------------- #


def augment(t, q, gyro, rng: np.random.Generator, cfg: AugmentConfig | None = None, acc=None):
    """Random glove-like version of one clip. Returns (t, q, gyro, acc) (acc None if not given);
    the length changes with the playback speed."""
    cfg = AugmentConfig() if cfg is None else cfg
    t, q, gyro = np.asarray(t, float), np.asarray(q, float), np.asarray(gyro, float)
    acc = None if acc is None else np.asarray(acc, float)

    speed = rng.uniform(*cfg.speed_range)
    t, q, gyro, acc = time_warp(t, q, gyro, speed, rng.uniform(-cfg.warp, cfg.warp),
                                rng.uniform(0, 2 * np.pi), acc)
    n = len(t)
    tt = t - t[0]

    if cfg.heading_deg or cfg.yaw_offset_deg or cfg.yaw_drift_dps:
        r = np.deg2rad(cfg.yaw_drift_dps)
        palm_yaw = np.deg2rad(rng.uniform(-cfg.heading_deg, cfg.heading_deg)) + rng.uniform(-r, r) * tt
        off = np.deg2rad(rng.uniform(-cfg.yaw_offset_deg, cfg.yaw_offset_deg, 5))
        delta = off[None] + rng.uniform(-r, r, 5)[None] * tt[:, None]
        q = apply_yaw_drift(q, palm_yaw, delta)
    if cfg.calib_deg:
        q = apply_calibration_error(q, random_rotations(rng, cfg.calib_deg, 5))
    if cfg.mount_deg:
        q, gyro, acc = apply_mounting(q, gyro, random_rotations(rng, cfg.mount_deg, N_SENSORS), acc)
    if cfg.quat_noise_deg:
        noise = rot.quat_from_rotvec(rng.normal(0.0, np.deg2rad(cfg.quat_noise_deg), (n, N_SENSORS, 3)))
        q = rot.quat_mul(q, noise)
    if cfg.gyro_bias or cfg.gyro_drift or cfg.gyro_noise:
        bias = rng.uniform(-cfg.gyro_bias, cfg.gyro_bias, 3)
        drift = rng.uniform(-cfg.gyro_drift, cfg.gyro_drift, 3)
        gyro = gyro + bias + drift * tt[:, None] + rng.normal(0.0, cfg.gyro_noise, (n, 3))
    if acc is not None and (cfg.acc_scale or cfg.acc_bias or cfg.acc_noise):
        acc = (acc * rng.uniform(1 - cfg.acc_scale, 1 + cfg.acc_scale, 3)
               + rng.uniform(-cfg.acc_bias, cfg.acc_bias, 3) + rng.normal(0.0, cfg.acc_noise, (n, 3)))
    if cfg.drop_rate:
        src = _hold_index(rng.random(n) >= rng.uniform(0.0, cfg.drop_rate))
        q, gyro = q[src], gyro[src]
        acc = None if acc is None else acc[src]

    q = rot.quat_normalize(q)
    for i in range(N_SENSORS):
        q[:, i] = rot.enforce_continuity(q[:, i])
    return t, q, gyro, acc
