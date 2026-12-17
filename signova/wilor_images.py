"""WiLoR hand joints for a folder of still images (one .npz for the whole set).

Runs in `.venv-wilor`:
    .venv-wilor/bin/python -m signova.wilor_images --root data/raw/bisindo_alphabet_agungmrf/images \
        --out data/cache/alphabet_agungmrf_wilor.npz --skip flip rotate augmented_image copy " c.jpg" " cop"

Output keys (N images; slot 0 = right hand, 1 = left; conventions as in wilor_landmarks):
  path (N,) str relative to --root, world (N,2,21,3), image (N,2,21,3), present (N,2), score (N,2),
  wrist_cam (N,2,3), width (N,), height (N,), focal_px (N,)
Resumable: images already in an existing --out are not redone.
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import numpy as np

from signova.wilor_landmarks import detect_frame, make_pipeline

EXTS = {".jpg", ".jpeg", ".png"}


def list_images(root: Path, skip: list[str]) -> list[str]:
    out = []
    for p in sorted(root.rglob("*")):
        if p.suffix.lower() in EXTS and not any(s.lower() in p.name.lower() for s in skip):
            out.append(str(p.relative_to(root)))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--skip", nargs="*", default=[], help="skip files whose name contains any of these")
    ap.add_argument("--hand-conf", type=float, default=0.3)
    ap.add_argument("--save-every", type=int, default=200)
    args = ap.parse_args(argv)
    import cv2

    paths = list_images(args.root, args.skip)
    done: dict[str, dict] = {}
    if args.out.exists():
        d = np.load(args.out, allow_pickle=False)
        for i, p in enumerate(d["path"]):
            done[str(p)] = {k: d[k][i] for k in d.files if k != "path"}
    todo = [p for p in paths if p not in done]
    print(f"{len(paths)} images, {len(done)} cached, {len(todo)} to do", flush=True)

    def save():
        keep = [p for p in paths if p in done]
        arr = {k: np.stack([done[p][k] for p in keep]) for k in next(iter(done.values()))}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        tmp = args.out.with_name(args.out.stem + ".tmp.npz")
        np.savez_compressed(tmp, path=np.array(keep), **arr)
        os.replace(tmp, args.out)

    pipe = make_pipeline() if todo else None
    t0 = time.time()
    for n, p in enumerate(todo, 1):
        bgr = cv2.imread(str(args.root / p))
        if bgr is None:
            print(f"  unreadable: {p}", flush=True)
            continue
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        wf, imf, pf, sf, wcf, f = detect_frame(rgb, pipe, args.hand_conf)
        done[p] = {"world": wf, "image": imf, "present": pf, "score": sf, "wrist_cam": wcf,
                   "width": np.int32(rgb.shape[1]), "height": np.int32(rgb.shape[0]),
                   "focal_px": np.float32(np.nan if f is None else f)}
        if n % args.save_every == 0 or n == len(todo):
            save()
            print(f"[{n}/{len(todo)}] {n / (time.time() - t0):.1f} img/s", flush=True)
    if done and not todo:
        save()


if __name__ == "__main__":
    main()
