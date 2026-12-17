"""Extract MediaPipe hand world landmarks from videos (Tasks API HandLandmarker).

One `.npz` per clip with both hands:
    t        (N,)          frame timestamps, seconds
    world    (2, N, 21, 3) world landmarks (metres, camera axes, hand-centred)
    image    (2, N, 21, 3) normalised image landmarks
    present  (2, N)        hand detected in that frame
    score    (2, N)        handedness score
    width, height          video size
Slot 0 = the signer's RIGHT hand, slot 1 = LEFT hand.

WL-BISINDO videos are not mirrored (verified: shirt print reads correctly), and
with this MediaPipe version the handedness label then matches the signer's real
hand ("Right" = signer's right, appearing on the image left). When two
detections get the same label, the one further to the image left is taken as
the signer's right hand.

Usage:
    python -m signova.landmarks --videos data/raw/wl_bisindo --out data/cache/landmarks -j 6
"""

from __future__ import annotations

import argparse
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np

DEFAULT_MODEL = Path(__file__).resolve().parent.parent / "models" / "hand_landmarker.task"
MP_LABEL_TO_SLOT = {"Right": 0, "Left": 1}  # verified on non-mirrored WL-BISINDO frames


def _make_landmarker(model_path: Path, min_conf: float):
    from mediapipe.tasks.python import BaseOptions, vision

    opts = vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(model_path)),
        running_mode=vision.RunningMode.VIDEO,
        num_hands=2,
        min_hand_detection_confidence=min_conf,
        min_hand_presence_confidence=min_conf,
        min_tracking_confidence=min_conf,
    )
    return vision.HandLandmarker.create_from_options(opts)


def _assign_slots(result) -> dict[int, int]:
    """Map detection index -> slot (0 right, 1 left)."""
    dets = []
    for i, cats in enumerate(result.handedness):
        label = cats[0].category_name
        wrist_x = result.hand_landmarks[i][0].x
        dets.append((i, MP_LABEL_TO_SLOT.get(label, 0), wrist_x))
    if len(dets) == 2 and dets[0][1] == dets[1][1]:
        # same label twice: signer's right hand appears on the image left
        a, b = sorted(dets, key=lambda d: d[2])
        return {a[0]: 0, b[0]: 1}
    out = {}
    for i, slot, _ in dets:
        if slot not in out.values():
            out[i] = slot
    return out


def extract_video(video_path: Path, model_path: Path = DEFAULT_MODEL, min_conf: float = 0.5) -> dict:
    import cv2
    import mediapipe as mp

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    ts, world, image, present, score = [], [], [], [], []
    last_ms = -1
    w = h = 0
    with _make_landmarker(model_path, min_conf) as lmk:
        k = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            h, w = frame.shape[:2]
            ms = cap.get(cv2.CAP_PROP_POS_MSEC)
            if not np.isfinite(ms) or ms <= 0 and k > 0:
                ms = k * 1000.0 / fps
            ms_int = max(int(round(ms)), last_ms + 1)  # strictly increasing for VIDEO mode
            last_ms = ms_int
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            res = lmk.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ms_int)

            wf = np.zeros((2, 21, 3), np.float32)
            imf = np.zeros((2, 21, 3), np.float32)
            pf = np.zeros(2, bool)
            sf = np.zeros(2, np.float32)
            for i, slot in _assign_slots(res).items():
                wf[slot] = [(p.x, p.y, p.z) for p in res.hand_world_landmarks[i]]
                imf[slot] = [(p.x, p.y, p.z) for p in res.hand_landmarks[i]]
                pf[slot] = True
                sf[slot] = res.handedness[i][0].score
            ts.append(ms / 1000.0)
            world.append(wf)
            image.append(imf)
            present.append(pf)
            score.append(sf)
            k += 1
    cap.release()
    if not ts:
        raise RuntimeError(f"no frames decoded from {video_path}")
    return {
        "t": np.asarray(ts, np.float64),
        "world": np.stack(world, axis=1),
        "image": np.stack(image, axis=1),
        "present": np.stack(present, axis=1),
        "score": np.stack(score, axis=1),
        "width": w,
        "height": h,
    }


def _worker(video: str, out_dir: str, model: str, min_conf: float) -> tuple[str, str]:
    out = Path(out_dir) / (Path(video).stem + ".npz")
    try:
        d = extract_video(Path(video), Path(model), min_conf)
        tmp = out.with_name(out.stem + ".tmp.npz")
        np.savez_compressed(tmp, **d)
        os.replace(tmp, out)
        p = d["present"].mean(axis=1)
        return video, f"ok N={len(d['t'])} right={p[0]:.2f} left={p[1]:.2f}"
    except Exception as e:  # keep going on bad files, report at the end
        return video, f"ERROR {e!r}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--videos", type=Path, default=Path("data/raw/wl_bisindo"))
    ap.add_argument("--out", type=Path, default=Path("data/cache/landmarks"))
    ap.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    ap.add_argument("--min-conf", type=float, default=0.5)
    ap.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--only", nargs="*", help="clip stems to process (default: all)")
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    videos = sorted(args.videos.glob("*.mp4"))
    if args.only:
        keep = set(args.only)
        videos = [v for v in videos if v.stem in keep]
    if not args.overwrite:
        videos = [v for v in videos if not (args.out / (v.stem + ".npz")).exists()]
    print(f"{len(videos)} videos to process with {args.jobs} workers")

    t0 = time.time()
    errors = []
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        futs = [ex.submit(_worker, str(v), str(args.out), str(args.model), args.min_conf) for v in videos]
        for n, fut in enumerate(as_completed(futs), 1):
            video, msg = fut.result()
            if msg.startswith("ERROR"):
                errors.append((video, msg))
            if n % 25 == 0 or n == len(futs) or msg.startswith("ERROR"):
                print(f"[{n}/{len(futs)} {time.time() - t0:.0f}s] {Path(video).name}: {msg}", flush=True)
    print(f"done in {time.time() - t0:.0f}s, {len(errors)} errors")
    for v, m in errors:
        print(" ", v, m)


if __name__ == "__main__":
    main()
