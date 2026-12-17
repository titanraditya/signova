"""Landmark cache (.npz) -> calibrated relative quaternions -> 50 Hz CSV (virtual IMU).

gyro_x/y/z = palm angular velocity in the palm sensor frame [rad/s] (Phase 2).
acc_x/y/z  = linear (gravity-free) wrist acceleration in the palm sensor frame [m/s²] (Phase 2).

Usage:
    python -m signova.virtual_imu   # reads data/cache/landmarks_wilor, writes data/virtual
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt
from scipy.spatial.transform import Slerp

from signova import rotations as rot
from signova.sharpness import blurry_mask
from signova.wl_bisindo import parse_clip_name

FS = 50.0
MIN_VALID_FRAMES = 8

CSV_COLUMNS = (
    ["t", "label", "signer", "source"]
    + [f"{s}_{c}" for s in rot.SENSORS for c in "wxyz"]
    + ["gyro_x", "gyro_y", "gyro_z", "acc_x", "acc_y", "acc_z"]
)

# Linear acceleration from the WiLoR wrist position (`wrist_cam`). WiLoR assumes a huge focal length;
# its depth scales with it, x/y do not. WL-BISINDO is phone video (1920 px wide, ~65° HFOV).
ACC_FOCAL_PX = 1500.0
ACC_CUTOFF_HZ = (1.5, 5.0, 5.0)  # zero-phase low-pass per world axis (forward, left, up): the
                                 # forward axis is camera depth, ~7x noisier than the image-plane axes

_Q_REF = None


def _q_ref():
    global _Q_REF
    if _Q_REF is None:
        _Q_REF = rot.calibration_offsets(rot.synthetic_flat_hand())
    return _Q_REF


# --------------------------------------------------------------------------- #
# Smoothing
# --------------------------------------------------------------------------- #


def _alpha(cutoff, dt):
    tau = 1.0 / (2 * np.pi * cutoff)
    return 1.0 / (1.0 + tau / dt)


ONE_EURO = {"min_cutoff": 3.0, "beta": 30.0, "d_cutoff": 3.0}


def one_euro(t: np.ndarray, x: np.ndarray, zero_phase: bool = True, **params) -> np.ndarray:
    """One-Euro filter along axis 0 with irregular timestamps `t` (s).

    Offline clips are filtered forward then backward (zero phase, no lag).
    Defaults (`ONE_EURO`) are tuned for hand-centred world landmarks in metres;
    the cutoff is per element and grows with that element's speed.
    """
    p = {**ONE_EURO, **params}
    out = _one_euro_pass(t, x, **p)
    if zero_phase and len(t) > 1:
        t = np.asarray(t, float)
        out = _one_euro_pass(t[-1] - t[::-1], out[::-1], **p)[::-1]
    return out


def _one_euro_pass(t, x, min_cutoff, beta, d_cutoff):
    t = np.asarray(t, float)
    x = np.asarray(x, float)
    out = np.empty_like(x)
    out[0] = x[0]
    dx_prev = np.zeros_like(x[0])
    for i in range(1, len(x)):
        dt = max(t[i] - t[i - 1], 1e-4)
        dx = (x[i] - out[i - 1]) / dt
        a_d = _alpha(d_cutoff, dt)
        dx_hat = a_d * dx + (1 - a_d) * dx_prev
        cutoff = min_cutoff + beta * np.abs(dx_hat)
        a = _alpha(cutoff, dt)
        out[i] = a * x[i] + (1 - a) * out[i - 1]
        dx_prev = dx_hat
    return out


def smooth_segments(t, lm, max_gap=0.2, **kw):
    """Run the One-Euro filter separately on runs split by gaps longer than `max_gap` s."""
    out = np.empty_like(lm)
    breaks = np.where(np.diff(t) > max_gap)[0] + 1
    for seg in np.split(np.arange(len(t)), breaks):
        out[seg] = one_euro(t[seg], lm[seg], **kw)
    return out


# --------------------------------------------------------------------------- #
# Resampling
# --------------------------------------------------------------------------- #


def rescale_depth(wrist_cam, focal_px, f_real=ACC_FOCAL_PX):
    """Camera-frame positions computed with focal `focal_px` -> as if seen with `f_real` (z only)."""
    w = np.array(wrist_cam, float, copy=True)
    w[..., 2] *= f_real / focal_px
    return w


def linear_acc(t_src, pos_world, t_out, q_palm_out, cutoff=ACC_CUTOFF_HZ):
    """(T,3) gravity-free acceleration [m/s²] in the palm sensor frame on the 50 Hz grid `t_out`.

    Positions (world axes) are linearly interpolated onto the grid (gaps bridged), low-passed with
    a zero-phase 2nd-order Butterworth per axis, differentiated twice, then rotated a_s = Rᵀ a_w."""
    p = np.stack([np.interp(t_out, t_src, pos_world[:, k]) for k in range(3)], axis=1)
    if len(p) > 12:
        for k, fc in enumerate(cutoff):
            b, a = butter(2, min(fc / (FS / 2), 0.99))
            p[:, k] = filtfilt(b, a, p[:, k])
    dt = 1.0 / FS
    a_w = np.gradient(np.gradient(p, dt, axis=0), dt, axis=0)
    R = rot.quat_to_matrix(q_palm_out)
    return np.einsum("tji,tj->ti", R, a_w)


def grid_50hz(t0: float, t1: float) -> np.ndarray:
    n = int(np.floor((t1 - t0) * FS + 1e-9)) + 1
    return t0 + np.arange(n) / FS


def resample_quats(t_src: np.ndarray, q_src: np.ndarray, t_out: np.ndarray) -> np.ndarray:
    """Slerp (w,x,y,z) quaternions onto `t_out` (clamped to the source range)."""
    q_src = rot.enforce_continuity(rot.quat_normalize(q_src))
    slerp = Slerp(t_src, rot.quat_to_rot(q_src))
    q = rot.rot_to_quat(slerp(np.clip(t_out, t_src[0], t_src[-1])))
    return rot.enforce_continuity(q)


# --------------------------------------------------------------------------- #
# Clip conversion
# --------------------------------------------------------------------------- #

HAND_SLOT = {"right": 0, "left": 1}
LANDMARK_SOURCE = "world"  # WiLoR MANO joints (approved 2026-11-30); MediaPipe caches used "image"
HAND_LENGTH_M = 0.09  # wrist(0) -> middle MCP(9) used to give image landmarks metric scale


def image_to_metric(image, width, height, present=None):
    """(..., N, 21, 3) normalised image landmarks -> hand-centred, roughly metric camera coords.

    x, y are scaled to pixels and z by the width (MediaPipe: z uses roughly the scale of x).
    Each frame is centred on its landmark mean; one scale per hand track makes the median
    wrist -> middle-MCP length HAND_LENGTH_M, so One-Euro parameters tuned in metres apply.
    Axes stay camera axes (x right, y down, z away), the same as world landmarks.
    """
    p = np.asarray(image, float) * np.array([width, height, width], float)
    p = p - p.mean(axis=-2, keepdims=True)
    length = np.linalg.norm(p[..., 9, :] - p[..., 0, :], axis=-1)  # (..., N)
    mask = np.ones(length.shape, bool) if present is None else np.asarray(present, bool)
    out = np.zeros_like(p)
    for idx in np.ndindex(length.shape[:-1]):
        ok = mask[idx] & (length[idx] > 0)
        if ok.any():
            out[idx] = p[idx] * (HAND_LENGTH_M / np.median(length[idx][ok]))
    return out


def hand_points(d, source: str = LANDMARK_SOURCE) -> np.ndarray:
    """Camera-frame 3D landmarks (2, N, 21, 3) from a landmark cache, by source."""
    if source == "world":
        return np.asarray(d["world"], float)
    if source == "image":
        return image_to_metric(d["image"], int(d["width"]), int(d["height"]), d["present"])
    raise ValueError(source)


MAX_GAP_S = 0.15         # gaps longer than this are "long" (interpolated but flagged)
MIN_SEGMENT_FRAMES = 4   # detection runs shorter than this, isolated by long gaps, are dropped
SPIKE_DEG = 45.0         # one-frame jump away from and back to the neighbours
AMBIGUOUS_FLIP_DEG = 150.0
PALM_MAX_DPS = 1500.0    # palm step faster than this between detections is not physical (glitch edge)
PALM_GLITCH_FRAMES = 4   # runs this short between such steps (or a step and the clip edge) are dropped
BAD_COVERAGE = 0.5
BAD_MAX_GAP_S = 0.3


def _angle_deg(a, b):
    return np.degrees(rot.quat_angle(rot.quat_mul(rot.quat_inv(a), b)))


def find_spikes(q_list) -> np.ndarray:
    """Frames where any sensor jumps > SPIKE_DEG away from both neighbours while the
    neighbours agree with each other (a one-frame landmark glitch)."""
    n = len(q_list[0])
    spike = np.zeros(n, bool)
    for q in q_list:
        if n < 3:
            break
        a = _angle_deg(q[:-2], q[1:-1])
        b = _angle_deg(q[1:-1], q[2:])
        c = _angle_deg(q[:-2], q[2:])
        m = np.minimum(a, b)
        spike[1:-1] |= (m > SPIKE_DEG) & (c < 0.5 * m)
    return spike


def find_palm_glitches(t, q_palm, max_dps=PALM_MAX_DPS, max_frames=PALM_GLITCH_FRAMES) -> np.ndarray:
    """Frames inside short runs (<= max_frames) cut off by impossible palm steps (> max_dps):
    WiLoR occasionally flips the palm for a few (mostly motion-blurred) frames. The longest run
    is always kept; dropped frames are bridged by slerp like missed detections."""
    t = np.asarray(t, float)
    n = len(q_palm)
    bad = np.zeros(n, bool)
    if n < 3:
        return bad
    dt = np.maximum(np.diff(t), 1e-6)
    rate = _angle_deg(q_palm[:-1], q_palm[1:]) / dt
    cuts = np.r_[0, np.where(rate > max_dps)[0] + 1, n]
    runs = list(zip(cuts[:-1], cuts[1:]))
    longest = max(e - s for s, e in runs)
    for s, e in runs:
        if e - s <= max_frames and e - s < longest:
            bad[s:e] = True
    return bad


def select_frames(tv: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """Drop short detection runs isolated by long gaps (edge blips). Returns updated mask."""
    keep = keep.copy()
    idx = np.where(keep)[0]
    if len(idx) == 0:
        return keep
    breaks = np.where(np.diff(tv[idx]) > MAX_GAP_S)[0] + 1
    segs = np.split(idx, breaks)
    if any(len(s) >= MIN_SEGMENT_FRAMES for s in segs):
        for s in segs:
            if len(s) < MIN_SEGMENT_FRAMES:
                keep[s] = False
    return keep


SIGN_V_MIN = 0.4      # wrist vertical speed [image heights / s] that counts as raising / lowering
SIGN_MAX_TRIM = 0.35  # never mark more than this fraction of the kept span as raise / lower
SIGN_LEAD_FRAMES = 3  # a raise (lower) must start within this many frames of the clip start (end)
SIGN_V_FAST = 0.7     # within the final downward run, the lowering to rest starts where the wrist first
                      # moves down faster than this; slower descent before it is still the sign
                      # (e.g. Berangkat's forward wave). Checked frame by frame: signer3 Tuli/Berangkat,
                      # signer1 Saya end within +-1-2 frames (2026-12-01).


def active_span(t, wrist_y, v_min=SIGN_V_MIN, max_frac=SIGN_MAX_TRIM, lead=SIGN_LEAD_FRAMES,
                v_fast=SIGN_V_FAST):
    """(t_sign_start, t_sign_end): the kept span minus the initial raise from rest and the final
    lowering, detected from the wrist's image height (y down, normalised by frame height).

    Only a fast vertical move touching the clip edge is cut, so a downward move inside the
    sign (followed by a hold) stays in. Each side is capped at `max_frac` of the span.
    The whole initial raise is cut; the final downward run is cut only from its first frame faster
    than `v_fast` (a sign can itself move down slowly before the hand drops to rest).
    """
    t = np.asarray(t, float)
    y = np.asarray(wrist_y, float)
    n = len(t)
    if n < 4:
        return float(t[0]), float(t[-1])
    ys = np.convolve(np.pad(y, 1, mode="edge"), np.ones(3) / 3, mode="valid")
    rate = np.gradient(ys, t)
    cap = max_frac * (t[-1] - t[0])

    ts, te = t[0], t[-1]
    rising = np.where(rate[:lead] < -v_min)[0]
    if len(rising):
        i = rising[0]
        while i < n and rate[i] < -v_min:
            i += 1
        ts = min(t[min(i, n - 1)], t[0] + cap)
    lowering = np.where(rate[n - lead:] > v_min)[0]
    if len(lowering):
        j = n - lead + lowering[-1]
        while j >= 0 and rate[j] > v_min:
            j -= 1
        j = max(j, 0)
        fast = rate[j:] > v_fast
        if fast.any():
            j += int(np.argmax(fast))
        te = max(t[j], t[-1] - cap)
    if te <= ts:
        return float(t[0]), float(t[-1])
    return float(ts), float(te)


def clip_to_frame(t, points, present, hand, label, signer, smooth=True, return_info=False, wrist_y=None,
                  finger_ok=None, wrist_pos=None):
    """Convert one clip's landmarks to a CSV-schema DataFrame (None if too few detections).

    t: (N,) seconds; points: (2, N, 21, 3) camera-frame 3D landmarks (see `hand_points`)
    with slot 0 = signer's right hand, 1 = left; present: (2, N) bool; hand: dominant hand.

    Steps: drop one-frame spikes -> drop palm glitches -> drop short isolated runs -> One-Euro -> frames/q_rel ->
    slerp to 50 Hz over the kept span. With `return_info`, also returns quality stats and,
    from `wrist_y` ((N,) normalised image height of the dominant wrist), the active sign span
    `t_sign_start` / `t_sign_end` in CSV time (whole span when `wrist_y` is None).

    `finger_ok` ((N,) bool, e.g. not motion-blurred): frames where it is False keep their palm
    orientation, but finger rotations there are slerped from the other frames instead.

    `wrist_pos` ((N, 3) camera-frame metres of the dominant wrist, depth already rescaled with
    `rescale_depth`) fills acc_x/y/z; without it they are NaN.
    """
    slot = HAND_SLOT[hand]
    t = np.asarray(t, float)
    valid = np.asarray(present[slot], bool)
    info = {"n_detected": int(valid.sum()), "n_spikes": 0, "t_start": np.nan, "t_end": np.nan,
            "coverage": 0.0, "max_gap_s": np.nan, "n_long_gaps": 0, "n_ambiguous_flips": 0,
            "quality": "bad", "t_sign_start": np.nan, "t_sign_end": np.nan, "n_blurry": 0,
            "n_palm_glitches": 0}

    def done(df):
        return (df, info) if return_info else df

    if valid.sum() < MIN_VALID_FRAMES:
        return done(None)
    idx = np.where(valid)[0]
    lm_cam = np.asarray(points[slot], float)[idx]
    if hand == "left":
        lm_cam = rot.mirror_x(lm_cam)
    lm_all = rot.camera_to_world(lm_cam)

    qp_raw, qr_raw = rot.hand_quats(lm_all)
    spikes = find_spikes([qp_raw] + [qr_raw[f] for f in rot.FINGERS])
    info["n_spikes"] = int(spikes.sum())
    ok = ~spikes
    glitch = np.zeros(len(idx), bool)
    glitch[ok] = find_palm_glitches(t[idx][ok], qp_raw[ok])
    info["n_palm_glitches"] = int(glitch.sum())
    keep = select_frames(t[idx], ok & ~glitch)
    if keep.sum() < MIN_VALID_FRAMES:
        return done(None)
    idx, lm, qp_k = idx[keep], lm_all[keep], qp_raw[keep]
    tv = t[idx]

    span = (t >= tv[0] - 1e-9) & (t <= tv[-1] + 1e-9)
    gaps = np.diff(tv)
    frame_dt = np.median(np.diff(t)) if len(t) > 1 else 1 / 30
    missing_gap = gaps > 1.5 * frame_dt
    flips = _angle_deg(qp_k[:-1], qp_k[1:]) >= AMBIGUOUS_FLIP_DEG
    info.update(t_start=float(tv[0]), t_end=float(tv[-1]), coverage=float(len(idx) / span.sum()),
                max_gap_s=float(gaps.max()) if len(gaps) else 0.0,
                n_long_gaps=int((gaps > MAX_GAP_S).sum()),
                n_ambiguous_flips=int((missing_gap & flips).sum()))
    if info["coverage"] < BAD_COVERAGE or info["max_gap_s"] > BAD_MAX_GAP_S:
        info["quality"] = "bad"
    elif info["n_long_gaps"] or info["n_ambiguous_flips"]:
        info["quality"] = "warn"
    else:
        info["quality"] = "ok"

    if wrist_y is None:
        ts, te = tv[0], tv[-1]
    else:
        ts, te = active_span(tv, np.asarray(wrist_y, float)[idx])
    info.update(t_sign_start=round(ts - tv[0], 4), t_sign_end=round(te - tv[0], 4))

    fok = np.ones(len(idx), bool) if finger_ok is None else np.asarray(finger_ok, bool)[idx]
    info["n_blurry"] = int((~fok).sum())

    lm_s = smooth_segments(tv, lm) if smooth else lm
    q_palm, q_rel = rot.hand_quats(lm_s)
    t_fing = tv
    if not fok.all() and fok.sum() >= MIN_SEGMENT_FRAMES:
        lm_f = smooth_segments(tv[fok], lm[fok]) if smooth else lm[fok]
        _, q_rel = rot.hand_quats(lm_f)
        t_fing = tv[fok]
    q_rel = rot.apply_calibration(q_rel, _q_ref())

    t_out = grid_50hz(tv[0], tv[-1])
    cols = {"t": np.round(t_out - t_out[0], 4), "label": label, "signer": signer, "source": "virtual"}
    for name, q, tq in [("palm", q_palm, tv)] + [(f, q_rel[f], t_fing) for f in rot.FINGERS]:
        qr = resample_quats(tq, q, t_out)
        if qr[0, 0] < 0:
            qr = -qr  # start with w >= 0, keep continuity afterwards
        for k, c in enumerate("wxyz"):
            cols[f"{name}_{c}"] = qr[:, k]
        if name == "palm":
            q_palm_out = qr
    # gyro_palm: body-frame angular velocity of the (smoothed) palm at the video timestamps,
    # linearly interpolated onto the 50 Hz grid (slerp-resampled quats would give a staircase)
    w_src = rot.body_angular_velocity(tv, q_palm)
    for k, c in enumerate(("gyro_x", "gyro_y", "gyro_z")):
        cols[c] = np.interp(t_out, tv, w_src[:, k])
    acc = np.full((len(t_out), 3), np.nan)
    if wrist_pos is not None:
        pos = np.asarray(wrist_pos, float)[idx]
        if hand == "left":
            pos = rot.mirror_x(pos)
        acc = linear_acc(tv, rot.camera_to_world(pos), t_out, q_palm_out)
    for k, c in enumerate(("acc_x", "acc_y", "acc_z")):
        cols[c] = acc[:, k]
    return done(pd.DataFrame(cols)[CSV_COLUMNS])


def clip_span(virtual_dir: Path, stem: str, t_detected: np.ndarray) -> tuple[float, float]:
    """(t_start, t_end) of the kept span from the manifest; falls back to all detections."""
    m = Path(virtual_dir) / "_manifest.csv"
    if m.exists():
        row = pd.read_csv(m).set_index("clip")
        if stem in row.index and "t_start" in row.columns and np.isfinite(row.at[stem, "t_start"]):
            return float(row.at[stem, "t_start"]), float(row.at[stem, "t_end"])
    return float(t_detected[0]), float(t_detected[-1])


def sign_span(virtual_dir: Path, stem: str) -> tuple[float, float] | None:
    """(t_sign_start, t_sign_end) in CSV time from the manifest, or None if not recorded."""
    m = Path(virtual_dir) / "_manifest.csv"
    if m.exists():
        row = pd.read_csv(m).set_index("clip")
        if stem in row.index and "t_sign_start" in row.columns and np.isfinite(row.at[stem, "t_sign_start"]):
            return float(row.at[stem, "t_sign_start"]), float(row.at[stem, "t_sign_end"])
    return None


# --------------------------------------------------------------------------- #
# Dominant hand
# --------------------------------------------------------------------------- #


def motion_energy(image, present):
    """Per hand: path length of the wrist in normalised image coords over detected frames."""
    out = []
    for s in (0, 1):
        idx = np.where(present[s])[0]
        if len(idx) < 2:
            out.append(0.0)
            continue
        w = image[s, idx, 0, :2]
        out.append(float(np.linalg.norm(np.diff(w, axis=0), axis=1).sum()))
    return out


def choose_dominant(caches: list[Path]) -> dict[str, dict]:
    """Majority vote per signer of the hand that moves more (and is detected)."""
    votes: dict[str, Counter] = {}
    for p in caches:
        d = np.load(p)
        e = motion_energy(d["image"], d["present"])
        signer = parse_clip_name(p.stem)["signer"]
        votes.setdefault(signer, Counter())["right" if e[0] >= e[1] else "left"] += 1
    return {s: {"hand": c.most_common(1)[0][0], "votes": dict(c)} for s, c in votes.items()}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=Path("data/cache/landmarks_wilor"))
    ap.add_argument("--out", type=Path, default=Path("data/virtual"))
    ap.add_argument("--hand", choices=["auto", "right", "left"], default="auto")
    ap.add_argument("--source", choices=["image", "world"], default=LANDMARK_SOURCE)
    ap.add_argument("--only", nargs="*", help="process only these clip stems")
    ap.add_argument("--no-blur", action="store_true", help="ignore cached sharpness (no finger interpolation)")
    args = ap.parse_args(argv)

    caches = sorted(c for c in args.cache.glob("*.npz") if not c.name.endswith(".tmp.npz"))
    if args.only:
        caches = [c for c in caches if c.stem in set(args.only)]
    if not caches:
        raise SystemExit(f"no .npz in {args.cache}; run signova.landmarks first")
    args.out.mkdir(parents=True, exist_ok=True)

    dominant = choose_dominant(caches)
    print("dominant hand per signer:", json.dumps(dominant, indent=1))

    rows = []
    for p in caches:
        info = parse_clip_name(p.stem)
        d = np.load(p)
        hand = dominant[info["signer"]]["hand"] if args.hand == "auto" else args.hand
        slot = HAND_SLOT[hand]
        finger_ok = None
        if "sharpness" in d.files and not args.no_blur:
            finger_ok = ~blurry_mask(d["sharpness"][slot], d["present"][slot])
        df, q = clip_to_frame(d["t"], hand_points(d, args.source), d["present"], hand, info["gloss"],
                              info["signer"], return_info=True, wrist_y=d["image"][slot][:, 0, 1],
                              wrist_pos=(rescale_depth(d["wrist_cam"][slot], float(d["focal_px"]))
                                         if "wrist_cam" in d.files else None),
                              finger_ok=finger_ok)
        status = "ok" if df is not None else "too_few_detections"
        if df is not None:
            df.to_csv(args.out / f"{p.stem}.csv", index=False, float_format="%.6f")
        rows.append({
            "clip": p.stem, "signer": info["signer"], "label_id": info["label_id"],
            "gloss": info["gloss"], "hand": hand, "n_frames": len(d["t"]),
            "detect_ratio": float(d["present"][slot].mean()),
            "n_redetected": int(d["redetected"][slot].sum()) if "redetected" in d else 0,
            "n_out": 0 if df is None else len(df), "status": status, **q,
        })
    manifest = pd.DataFrame(rows)
    manifest.to_csv(args.out / "_manifest.csv", index=False)
    (args.out / "_dominant_hand.json").write_text(json.dumps(dominant, indent=1))
    print(manifest.groupby("signer")[["detect_ratio", "coverage"]].mean().round(3))
    print(pd.crosstab(manifest["signer"], manifest["quality"]))


if __name__ == "__main__":
    main()
