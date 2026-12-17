"""Per-frame sharpness of the hand region, to spot motion-blurred frames.

Hand pose estimators (WiLoR, MediaPipe) guess finger poses on blurred hands, often a
fist where the hand is open. The palm orientation is usually still fine, so blurred
frames keep the palm but their finger rotations are interpolated from sharp neighbours
(`virtual_imu.clip_to_frame(..., finger_ok=...)`).

Sharpness = variance of the Laplacian of the hand crop (bounding box of the 2D landmarks,
x1.2, resized to 128x128 grey). A frame is blurry when its sharpness is below
`BLUR_REL` x the clip's 75th percentile (relative, so lighting / resolution cancel out).

Usage (adds a `sharpness` (2, N) array to each cache .npz that lacks one):
    python -m signova.sharpness --cache data/cache/landmarks_wilor -j 4
"""

from __future__ import annotations

import argparse
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

BLUR_REL = 0.25
BLUR_DILATE = 1  # also distrust this many frames on each side of a blurred run (onset / offset)
CROP = 128


def crop_sharpness(frame, pts_px, expand=1.2) -> float:
    import cv2

    H, W = frame.shape[:2]
    lo, hi = pts_px.min(0), pts_px.max(0)
    c, r = (lo + hi) / 2, max(hi - lo) / 2 * expand
    x0, y0 = int(max(c[0] - r, 0)), int(max(c[1] - r, 0))
    x1, y1 = int(min(c[0] + r, W)), int(min(c[1] + r, H))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return np.nan
    g = cv2.cvtColor(cv2.resize(frame[y0:y1, x0:x1], (CROP, CROP)), cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def clip_sharpness(video: Path, d) -> np.ndarray:
    """(2, N) sharpness per slot and frame (NaN where the hand is absent)."""
    import cv2

    present = np.asarray(d["present"], bool)
    W, H = int(d["width"]), int(d["height"])
    pts = np.asarray(d["image"])[..., :2] * [W, H]
    out = np.full(present.shape, np.nan)
    cap = cv2.VideoCapture(str(video))
    for i in range(present.shape[1]):
        ok, fr = cap.read()
        if not ok:
            break
        for s in range(2):
            if present[s, i]:
                out[s, i] = crop_sharpness(fr, pts[s, i])
    cap.release()
    return out


def blurry_mask(sharp, present, rel: float = BLUR_REL, dilate: int = BLUR_DILATE) -> np.ndarray:
    """Present frames whose sharpness is below `rel` x the clip's 75th percentile,
    widened by `dilate` frames on each side (half-blurred onset / offset frames)."""
    sharp = np.asarray(sharp, float)
    present = np.asarray(present, bool) & np.isfinite(sharp)
    if present.sum() < 3:
        return np.zeros(len(sharp), bool)
    thr = rel * np.percentile(sharp[present], 75)
    m = present & (sharp < thr)
    out = m.copy()
    for k in range(1, dilate + 1):
        out[k:] |= m[:-k]
        out[:-k] |= m[k:]
    return out & present


def _worker(cache: str, video: str) -> str:
    d = dict(np.load(cache))
    d["sharpness"] = clip_sharpness(Path(video), d)
    tmp = cache[:-4] + ".tmp.npz"
    np.savez_compressed(tmp, **d)
    os.replace(tmp, cache)
    return Path(cache).stem


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=Path("data/cache/landmarks_wilor"))
    ap.add_argument("--videos", type=Path, default=Path("data/raw/wl_bisindo"))
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("-j", "--jobs", type=int, default=4)
    args = ap.parse_args(argv)

    caches = sorted(c for c in args.cache.glob("*.npz") if not c.name.endswith(".tmp.npz"))
    if args.only:
        caches = [c for c in caches if c.stem in set(args.only)]
    if not args.overwrite:
        caches = [c for c in caches if "sharpness" not in np.load(c).files]
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        futs = [ex.submit(_worker, str(c), str(args.videos / f"{c.stem}.mp4")) for c in caches]
        for n, f in enumerate(futs, 1):
            f.result()
            if n % 50 == 0 or n == len(futs):
                print(f"[{n}/{len(futs)}]", flush=True)


if __name__ == "__main__":
    main()
