"""Hand landmarks from WiLoR (YOLO hand detector + MANO regression), same cache format as landmarks.py.

Runs in the separate env `.venv-wilor` (torch<=2.5, numpy<2, ultralytics 8.1, chumpy):
    .venv-wilor/bin/python -m signova.wilor_landmarks --only signer4_label14_sample10 ...

Cache keys (per clip .npz), slot 0 = signer's right hand, slot 1 = left:
  t        (N,)          frame timestamps [s]
  world    (2,N,21,3)    MANO 3D joints, metres, camera axes (x right, y down, z away), wrist-centred
  image    (2,N,21,3)    x/W, y/H of the projected joints; z = depth offset in pixels / W
                         (same convention as MediaPipe image landmarks)
  wrist_cam (2,N,3)      wrist position in the camera frame [m] (x right, y down, z away), from
                         WiLoR's perspective camera (focal = 5000/256 x max(W, H) px, an assumed
                         value). Depth z scales linearly with the focal length while x/y do not
                         depend on it, so z can be rescaled later: z' = z * f_real / focal_px
                         (default ~37500 px for 1920 wide -> z ~ 34 m; a phone lens ~1500 px -> ~1.4 m)
  present  (2,N) bool,  score (2,N) detector confidence,  width, height, focal_px
Joint order is OpenPose = MediaPipe (0 wrist, 1-4 thumb, 5-8 index, ... 17-20 pinky).
Use `virtual_imu --source world` on these caches (MANO joints are already metric and consistent).
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
WILOR_DIR = ROOT / "models" / "wilor"  # pretrained_models/{wilor_final.ckpt, detector.pt, MANO_RIGHT.pkl, ...}


def _fast_gaussian(image, sigma, channel_axis=None, preserve_range=False, **_):
    """OpenCV stand-in for skimage.filters.gaussian as wilor-mini calls it (whole frame, once per
    hand): same result (border 'nearest' = BORDER_REPLICATE), ~10x faster (4 vs 40 ms at 720p)."""
    import cv2
    return cv2.GaussianBlur(np.asarray(image, np.float32), (0, 0), float(np.ravel([sigma])[0]),
                            borderType=cv2.BORDER_REPLICATE)


def make_pipeline(device="cuda", fast_blur: bool = False):
    """`fast_blur`: replace wilor-mini's skimage blur with OpenCV (real-time use; offline caches were
    made with the original)."""
    import torch
    import wilor_mini.pipelines.wilor_hand_pose3d_estimation_pipeline as wp
    from wilor_mini.pipelines.wilor_hand_pose3d_estimation_pipeline import WiLorHandPose3dEstimationPipeline

    if fast_blur:
        wp.gaussian = _fast_gaussian

    mano = WILOR_DIR / "pretrained_models" / "MANO_RIGHT.pkl"
    if not mano.exists():  # never let wilor-mini fetch the unofficial copy from HuggingFace
        raise SystemExit(f"missing {mano}: download MANO_RIGHT.pkl from https://mano.is.tue.mpg.de "
                         "(free registration, non-commercial licence) and put it there")
    dtype = torch.float16 if device == "cuda" else torch.float32
    return WiLorHandPose3dEstimationPipeline(device=torch.device(device), dtype=dtype, verbose=False,
                                             wilor_pretrained_dir=str(WILOR_DIR))


def _pick(boxes, prev_centre):
    """Choose one box (x0,y0,x1,y1,conf): nearest to the previous centre if known, else most confident."""
    if prev_centre is None or len(boxes) == 1:
        return max(boxes, key=lambda b: b[4])
    return min(boxes, key=lambda b: np.hypot((b[0] + b[2]) / 2 - prev_centre[0], (b[1] + b[3]) / 2 - prev_centre[1]))


def detect_frame(rgb, pipe, hand_conf: float = 0.3, prev=None, hands=(0, 1)):
    """WiLoR on one RGB image. `prev` ([centre|None]*2, updated in place) picks the box nearest
    to the previous frame's when several of one handedness are found. `hands`: slots to run the
    (expensive, ~20 ms per hand) pose model on, e.g. (0,) = right hand only.

    Returns (world (2,21,3), image (2,21,3), present (2,), score (2,), wrist_cam (2,3), focal|None),
    slot 0 = right hand, 1 = left (see the module docstring for conventions).
    """
    if prev is None:
        prev = [None, None]
    h, w = rgb.shape[:2]
    wf = np.zeros((2, 21, 3), np.float32)
    wcf = np.full((2, 3), np.nan, np.float32)
    imf = np.zeros((2, 21, 3), np.float32)
    pf = np.zeros(2, bool)
    sf = np.zeros(2, np.float32)
    focal = None

    det = pipe.hand_detector(rgb, conf=hand_conf, verbose=False)[0]
    data = det.boxes.data.cpu().numpy() if len(det) else np.zeros((0, 6))
    chosen, rights, slots = [], [], []
    for slot, cls in ((0, 1.0), (1, 0.0)):  # YOLO class 1 = right hand
        if slot not in hands:
            continue
        cand = [b for b in data if b[5] == cls]
        if cand:
            b = _pick(cand, prev[slot])
            chosen.append(b)
            rights.append(cls)
            slots.append(slot)
    if chosen:
        boxes = np.array(chosen)
        res = pipe.predict_with_bboxes(rgb, boxes[:, :4].astype(np.float32), np.array(rights))
        for slot, b, r in zip(slots, boxes, res):
            p = r["wilor_preds"]
            kp3 = p["pred_keypoints_3d"][0]          # (21,3) camera axes, MANO units = metres
            kp2 = p["pred_keypoints_2d"][0]          # (21,2) pixels
            cam_t = p["pred_cam_t_full"][0]
            cam_z = cam_t[2]
            f = p["scaled_focal_length"]
            focal = float(f)
            wcf[slot] = kp3[0] + cam_t
            wf[slot] = kp3 - kp3[0]
            imf[slot, :, 0] = kp2[:, 0] / w
            imf[slot, :, 1] = kp2[:, 1] / h
            imf[slot, :, 2] = (kp3[:, 2] - kp3[0, 2]) * f / (cam_z + kp3[0, 2]) / w
            pf[slot] = True
            sf[slot] = b[4]
            prev[slot] = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    return wf, imf, pf, sf, wcf, focal


def extract_video(video_path: Path, pipe, hand_conf: float = 0.3) -> dict:
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    ts, world, image, present, score, wrist = [], [], [], [], [], []
    focal = np.nan
    prev = [None, None]
    w = h = 0
    k = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        ms = cap.get(cv2.CAP_PROP_POS_MSEC)
        if not np.isfinite(ms) or ms <= 0 and k > 0:
            ms = k * 1000.0 / fps
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        wf, imf, pf, sf, wcf, f = detect_frame(rgb, pipe, hand_conf, prev)
        if f is not None:
            focal = f
        ts.append(ms / 1000.0)
        world.append(wf)
        image.append(imf)
        present.append(pf)
        score.append(sf)
        wrist.append(wcf)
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
        "wrist_cam": np.stack(wrist, axis=1),
        "width": w,
        "height": h,
        "focal_px": focal,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--videos", type=Path, default=ROOT / "data/raw/wl_bisindo")
    ap.add_argument("--out", type=Path, default=ROOT / "data/cache/landmarks_wilor")
    ap.add_argument("--hand-conf", type=float, default=0.3)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args(argv)

    videos = sorted(args.videos.glob("*.mp4"))
    if args.only:
        keep = set(args.only)
        videos = [v for v in videos if v.stem in keep]
    args.out.mkdir(parents=True, exist_ok=True)
    pipe = make_pipeline()
    t0 = time.time()
    n_frames = 0
    for n, v in enumerate(videos, 1):
        dst = args.out / f"{v.stem}.npz"
        if dst.exists() and not args.overwrite and "wrist_cam" in np.load(dst).files:
            continue  # done with the current format (older caches without wrist_cam are redone)
        d = extract_video(v, pipe, args.hand_conf)
        tmp = dst.with_name(dst.stem + ".tmp.npz")
        np.savez_compressed(tmp, **d)
        os.replace(tmp, dst)
        n_frames += len(d["t"])
        el = time.time() - t0
        print(f"[{n}/{len(videos)}] {v.stem:28s} right {d['present'][0].mean():5.0%}  "
              f"{n_frames / el:5.1f} fps", flush=True)


if __name__ == "__main__":
    main()
