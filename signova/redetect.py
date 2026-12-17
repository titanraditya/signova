"""Second-pass hand detection on frames where the dominant hand was lost.

Typical cause: the palm is turning over (edge-on, often motion-blurred) and the
full-frame detector drops it. For every missing frame inside the detected span
(plus a few frames at the edges) we crop a square ROI around the hand position
in the nearest detected frames, upscale it, and run HandLandmarker in IMAGE
mode with a lower confidence threshold. Accepted detections are mapped back to
full-frame normalised coordinates and merged into the cache; `redetected`
marks them.

Usage (reads data/cache/landmarks, writes data/cache/landmarks_redetect):
    python -m signova.redetect -j 3 [--only signer4_label10_sample1 ...]
"""

from __future__ import annotations

import argparse
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from signova.landmarks import DEFAULT_MODEL

ROI_INPUT = 384  # crop is resized to this before detection


@dataclass(frozen=True)
class Roi:
    x0: int
    y0: int
    size: int


def full_to_crop(lm: np.ndarray, roi: Roi, W: int, H: int) -> np.ndarray:
    """Full-frame normalised landmarks (x, y, z·) -> ROI-normalised."""
    lm = np.asarray(lm, float)
    out = np.empty_like(lm)
    out[..., 0] = (lm[..., 0] * W - roi.x0) / roi.size
    out[..., 1] = (lm[..., 1] * H - roi.y0) / roi.size
    out[..., 2] = lm[..., 2] * W / roi.size
    return out


def crop_to_full(lm: np.ndarray, roi: Roi, W: int, H: int) -> np.ndarray:
    """ROI-normalised landmarks -> full-frame normalised (z keeps MediaPipe's 'same scale as x')."""
    lm = np.asarray(lm, float)
    out = np.empty_like(lm)
    out[..., 0] = (lm[..., 0] * roi.size + roi.x0) / W
    out[..., 1] = (lm[..., 1] * roi.size + roi.y0) / H
    out[..., 2] = lm[..., 2] * roi.size / W
    return out


def roi_from_points(point_sets, W, H, expand=1.8, min_size=200) -> Roi:
    """Square ROI around normalised 2D points from one or more frames, clamped to the image."""
    pts = np.vstack([np.asarray(p)[:, :2] for p in point_sets]) * [W, H]
    lo, hi = pts.min(0), pts.max(0)
    centre = (lo + hi) / 2
    size = int(np.clip(max(hi - lo) * expand, min_size, min(W, H)))
    x0 = int(np.clip(round(centre[0] - size / 2), 0, W - size))
    y0 = int(np.clip(round(centre[1] - size / 2), 0, H - size))
    return Roi(x0, y0, size)


def frames_to_fill(present: np.ndarray, edge_frames: int = 0, max_gap_frames: int | None = 3) -> np.ndarray:
    """Missing frames to retry: interior gaps of at most `max_gap_frames` (None = any length),
    plus up to `edge_frames` before the first / after the last detection."""
    present = np.asarray(present, bool)
    det = np.where(present)[0]
    if len(det) == 0:
        return np.array([], int)
    out = list(range(max(0, det[0] - edge_frames), det[0]))
    for a, b in zip(det[:-1], det[1:]):
        gap = b - a - 1
        if gap > 0 and (max_gap_frames is None or gap <= max_gap_frames):
            out.extend(range(a + 1, b))
    out.extend(range(det[-1] + 1, min(len(present), det[-1] + 1 + edge_frames)))
    return np.array(out, int)


def consistent_with_neighbours(prev, x, nxt, palm_slack_deg=30.0, finger_max_deg=45.0) -> bool:
    """Accept a re-detected hand `x` (21x3, camera axes, any uniform scale) between two detections.

    Palm: x must lie (nearly) on the rotation path prev -> nxt:
        angle(prev, x) + angle(x, nxt) <= angle(prev, nxt) + palm_slack_deg.
    Fingers: each finger's q_rel must be within `finger_max_deg` of prev or nxt.
    """
    from signova import rotations as rot

    qs = [rot.hand_quats(rot.camera_to_world(lm)) for lm in (prev, x, nxt)]
    ang = lambda a, b: np.degrees(rot.quat_angle(rot.quat_mul(rot.quat_inv(a), b)))  # noqa: E731
    (pp, fp), (px, fx), (pn, fn) = qs
    if ang(pp, px) + ang(px, pn) > ang(pp, pn) + palm_slack_deg:
        return False
    return all(min(ang(fp[f], fx[f]), ang(fx[f], fn[f])) <= finger_max_deg for f in rot.FINGERS)


def _neighbours(present, i):
    det = np.where(present)[0]
    before = det[det < i]
    after = det[det > i]
    return (before[-1] if len(before) else None), (after[0] if len(after) else None)


def _make_image_landmarker(model_path, min_conf):
    from mediapipe.tasks.python import BaseOptions, vision

    opts = vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(model_path)),
        running_mode=vision.RunningMode.IMAGE,
        num_hands=2,
        min_hand_detection_confidence=min_conf,
        min_hand_presence_confidence=min_conf,
    )
    return vision.HandLandmarker.create_from_options(opts)


def redetect_clip(video: Path, d: dict, slot: int = 0, model: Path = DEFAULT_MODEL,
                  min_conf: float = 0.3, edge_frames: int = 0, max_gap_frames: int | None = 3,
                  max_jump: float = 1.0) -> dict:
    """Return a copy of cache dict `d` with re-detected frames merged in for `slot`.

    A detection is accepted when its handedness matches `slot` (Right for 0), its wrist lies
    within `max_jump` ROI sizes of the ROI centre, and (when it has detections on both sides)
    it is consistent with them (`consistent_with_neighbours`).
    """
    import cv2
    import mediapipe as mp

    W, H = int(d["width"]), int(d["height"])
    present = d["present"][slot].copy()
    todo = frames_to_fill(present, edge_frames, max_gap_frames)
    out = {k: np.array(v, copy=True) for k, v in d.items()}
    out["redetected"] = np.zeros_like(d["present"])
    out["rejected"] = np.zeros_like(d["present"])
    if len(todo) == 0:
        return out

    want = set(todo.tolist())
    frames = {}
    cap = cv2.VideoCapture(str(video))
    i = 0
    while want and i <= todo[-1]:
        ok, fr = cap.read()
        if not ok:
            break
        if i in want:
            frames[i] = fr
            want.discard(i)
        i += 1
    cap.release()

    label = "Right" if slot == 0 else "Left"
    with _make_image_landmarker(model, min_conf) as lmk:
        for i in todo:
            if i not in frames:
                continue
            b, a = _neighbours(present, i)  # original detections only, not chained re-detections
            sets = [d["image"][slot][k] for k in (b, a) if k is not None]
            roi = roi_from_points(sets, W, H)
            crop = frames[i][roi.y0:roi.y0 + roi.size, roi.x0:roi.x0 + roi.size]
            crop = cv2.resize(crop, (ROI_INPUT, ROI_INPUT), interpolation=cv2.INTER_CUBIC)
            rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
            res = lmk.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
            best = None
            for k, cats in enumerate(res.handedness):
                if cats[0].category_name != label:
                    continue
                img = np.array([(p.x, p.y, p.z) for p in res.hand_landmarks[k]])
                dist = np.hypot(img[0, 0] - 0.5, img[0, 1] - 0.5)
                if dist <= max_jump and (best is None or cats[0].score > best[0]):
                    wl = np.array([(p.x, p.y, p.z) for p in res.hand_world_landmarks[k]])
                    best = (cats[0].score, img, wl)
            if best is None:
                continue
            score, img, wl = best
            img_full = crop_to_full(img, roi, W, H)
            if b is not None and a is not None:
                px = np.array([W, H, W], float)
                if not consistent_with_neighbours(d["image"][slot][b] * px, img_full * px,
                                                  d["image"][slot][a] * px):
                    out["rejected"][slot][i] = True
                    continue
            out["image"][slot][i] = img_full
            out["world"][slot][i] = wl
            out["present"][slot][i] = True
            out["score"][slot][i] = score
            out["redetected"][slot][i] = True
    return out


def _worker(video, cache, out_dir, model, min_conf):
    d = dict(np.load(cache))
    r = redetect_clip(Path(video), d, 0, Path(model), min_conf)
    dst = Path(out_dir) / Path(cache).name
    tmp = dst.with_name(dst.stem + ".tmp.npz")
    np.savez_compressed(tmp, **r)
    os.replace(tmp, dst)
    return (Path(cache).stem, float(d["present"][0].mean()), float(r["present"][0].mean()),
            int(r["redetected"][0].sum()), int(r["rejected"][0].sum()))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--videos", type=Path, default=Path("data/raw/wl_bisindo"))
    ap.add_argument("--cache", type=Path, default=Path("data/cache/landmarks"))
    ap.add_argument("--out", type=Path, default=Path("data/cache/landmarks_redetect"))
    ap.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    ap.add_argument("--min-conf", type=float, default=0.3)
    ap.add_argument("-j", "--jobs", type=int, default=3)
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    caches = sorted(args.cache.glob("*.npz"))
    if args.only:
        keep = set(args.only)
        caches = [c for c in caches if c.stem in keep]
    t0 = time.time()
    rows = []
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        futs = [ex.submit(_worker, str(args.videos / f"{c.stem}.mp4"), str(c), str(args.out),
                          str(args.model), args.min_conf) for c in caches]
        for n, f in enumerate(as_completed(futs), 1):
            rows.append(f.result())
            if n % 25 == 0 or n == len(futs):
                print(f"[{n}/{len(futs)} {time.time() - t0:.0f}s]", flush=True)
    rows.sort()
    if len(rows) <= 40:
        for stem, before, after, added, rejected in rows:
            print(f"{stem:28s} detect {before:5.0%} -> {after:5.0%}  (+{added}, rejected {rejected})")
    arr = np.array([r[1:] for r in rows], float)
    if len(arr):
        print(f"total: detect {arr[:, 0].mean():.1%} -> {arr[:, 1].mean():.1%}, "
              f"+{int(arr[:, 2].sum())} frames, {int(arr[:, 3].sum())} rejected as inconsistent")


if __name__ == "__main__":
    main()
