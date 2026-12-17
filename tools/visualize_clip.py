"""Plot per-finger bend angles of virtual-IMU clips together with video frames.

For each clip:
  * top: video frames at a few instants with the dominant hand's landmarks drawn;
  * middle: flexion (bend toward the palm, about the sensor Y axis) per finger,
    50 Hz CSV output as lines, raw per-video-frame values (no smoothing) as dots;
  * bottom: total rotation angle of each finger's q_rel (includes abduction/twist)
    and of the palm relative to its first frame.

Usage:
    python tools/visualize_clip.py signer3_label7_sample1 signer3_label9_sample1 ...
    python tools/visualize_clip.py            # three default example clips
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from signova import rotations as rot  # noqa: E402
from signova.virtual_imu import HAND_SLOT, LANDMARK_SOURCE, _q_ref, clip_span, hand_points, sign_span  # noqa: E402
from signova.sharpness import blurry_mask  # noqa: E402
from signova.wl_bisindo import parse_clip_name  # noqa: E402

DEFAULT_CLIPS = ["signer3_label10_sample1", "signer3_label7_sample1", "signer3_label9_sample1"]
COLORS = {"thumb": "#d62728", "index": "#1f77b4", "middle": "#2ca02c", "ring": "#9467bd", "pinky": "#ff7f0e"}
HAND_EDGES = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11),
              (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (0, 17), (17, 18), (18, 19), (19, 20)]
SENSOR_SEGMENTS = {f: seg[:2] for f, seg in rot.FINGER_SEGMENTS.items()}


def read_frames(video: Path, times: np.ndarray) -> list[np.ndarray]:
    cap = cv2.VideoCapture(str(video))
    frames, want, k = [], list(times), 0
    while want:
        ok, fr = cap.read()
        if not ok:
            break
        t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
        if t + 1e-3 >= want[0]:
            frames.append(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
            want.pop(0)
        k += 1
    cap.release()
    return frames


def draw_hand(ax, img, lm_img):
    h, w = img.shape[:2]
    pts = lm_img[:, :2] * [w, h]
    x0, y0 = pts.min(0) - 0.12 * w * 0.25
    x1, y1 = pts.max(0) + 0.12 * w * 0.25
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half = max(x1 - x0, y1 - y0) / 2
    ax.imshow(img)
    for a, b in HAND_EDGES:
        ax.plot(*pts[[a, b]].T, color="white", lw=1)
    for f, (a, b) in SENSOR_SEGMENTS.items():
        ax.plot(*pts[[a, b]].T, color=COLORS[f], lw=3)
    ax.set_xlim(cx - half, cx + half)
    ax.set_ylim(cy + half, cy - half)


def plot_clip(stem: str, virtual_dir: Path, cache_dir: Path, video_dir: Path, out_dir: Path, hand: str,
              source: str = LANDMARK_SOURCE) -> Path:
    info = parse_clip_name(stem)
    df = pd.read_csv(virtual_dir / f"{stem}.csv")
    d = np.load(cache_dir / f"{stem}.npz")
    slot = HAND_SLOT[hand]
    t_start, t_end = clip_span(virtual_dir, stem, d["t"][d["present"][slot]])
    valid = d["present"][slot] & (d["t"] >= t_start - 1e-9) & (d["t"] <= t_end + 1e-9)
    t_valid = d["t"][valid]
    t0 = t_start

    # raw per-frame values (no smoothing, no resampling)
    lm_cam = hand_points(d, source)[slot][valid]
    if hand == "left":
        lm_cam = rot.mirror_x(lm_cam)
    q_palm_raw, q_rel_raw = rot.hand_quats(rot.camera_to_world(lm_cam))
    q_rel_raw = rot.apply_calibration(q_rel_raw, _q_ref())

    t = df["t"].to_numpy()
    q = {s: df[[f"{s}_{c}" for c in "wxyz"]].to_numpy() for s in rot.SENSORS}

    n_frames = 5
    pick_t = np.linspace(t_valid[0], t_valid[-1], n_frames + 2)[1:-1]
    pick_idx = [int(np.argmin(np.abs(d["t"] - pt))) for pt in pick_t]
    imgs = read_frames(video_dir / f"{stem}.mp4", d["t"][pick_idx])

    fig = plt.figure(figsize=(13, 9.5))
    gs = fig.add_gridspec(3, n_frames, height_ratios=[1.1, 1.4, 1.0], hspace=0.35)
    for k, (fi, img) in enumerate(zip(pick_idx, imgs)):
        ax = fig.add_subplot(gs[0, k])
        if d["present"][slot][fi]:
            draw_hand(ax, img, d["image"][slot][fi])
        else:
            ax.imshow(img)
            ax.text(0.5, 0.5, "hand not detected", transform=ax.transAxes, ha="center", color="red")
        tf = d['t'][fi] - t0
        sp = sign_span(virtual_dir, stem)
        outside = sp is not None and not (sp[0] <= tf <= sp[1])
        ax.set_title(f"t={tf:.2f}s" + (" (transition)" if outside else ""), fontsize=9,
                     color="grey" if outside else "k")
        ax.axis("off")

    ax_f = fig.add_subplot(gs[1, :])
    ax_a = fig.add_subplot(gs[2, :], sharex=ax_f)
    blur = (blurry_mask(d["sharpness"][slot], d["present"][slot]) if "sharpness" in d.files
            else np.zeros(len(d["t"]), bool))[valid]
    for f in rot.FINGERS:
        ax_f.plot(t, rot.flexion_deg(q[f]), color=COLORS[f], lw=2, label=f)
        fr = rot.flexion_deg(q_rel_raw[f])
        ax_f.plot((t_valid - t0)[~blur], fr[~blur], ".", color=COLORS[f], ms=4, alpha=0.5)
        ax_f.plot((t_valid - t0)[blur], fr[blur], "x", color="grey", ms=4, alpha=0.6)
        ax_a.plot(t, np.rad2deg(rot.quat_angle(q[f])), color=COLORS[f], lw=1.5)
    q_palm0 = rot.quat_mul(rot.quat_inv(q["palm"][0]), q["palm"])
    ax_a.plot(t, np.rad2deg(rot.quat_angle(q_palm0)), color="k", lw=1.5, ls="--", label="palm vs. first frame")
    for pt in d["t"][pick_idx] - t0:
        ax_f.axvline(pt, color="grey", lw=0.8, ls=":")
        ax_a.axvline(pt, color="grey", lw=0.8, ls=":")
    span = sign_span(virtual_dir, stem)
    if span is not None:
        for ax in (ax_f, ax_a):
            ax.axvspan(t[0], span[0], color="grey", alpha=0.2, lw=0)
            ax.axvspan(span[1], t[-1], color="grey", alpha=0.2, lw=0)
        ax_f.text(0.995, 0.97, "grey = raise / lower (not the sign)", transform=ax_f.transAxes,
                  ha="right", va="top", fontsize=8, color="grey")
    ax_f.axhline(0, color="k", lw=0.5)
    ax_f.set_ylabel("flexion (deg)\n+ = toward palm")
    ax_f.legend(ncol=5, fontsize=9, loc="upper left")
    ax_f.grid(alpha=0.3)
    ax_a.set_ylabel("total rotation (deg)")
    ax_a.set_xlabel("t (s) — lines: 50 Hz CSV, dots: raw per video frame, grey x: blurred (fingers interpolated)")
    ax_a.legend(fontsize=9, loc="upper left")
    ax_a.grid(alpha=0.3)

    det = valid.mean()
    fig.suptitle(f"{stem}  —  '{info['gloss']}'  ({hand} hand, {source} landmarks, detected {det:.0%} of frames)", fontsize=12)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{stem}.png"
    fig.savefig(out, dpi=110, bbox_inches="tight")
    plt.close(fig)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clips", nargs="*", default=DEFAULT_CLIPS)
    ap.add_argument("--virtual", type=Path, default=ROOT / "data/virtual")
    ap.add_argument("--cache", type=Path, default=ROOT / "data/cache/landmarks_wilor")
    ap.add_argument("--videos", type=Path, default=ROOT / "data/raw/wl_bisindo")
    ap.add_argument("--out", type=Path, default=ROOT / "reports/phase1")
    ap.add_argument("--source", choices=["image", "world"], default=LANDMARK_SOURCE)
    args = ap.parse_args(argv)

    dom_file = args.virtual / "_dominant_hand.json"
    dominant = json.loads(dom_file.read_text()) if dom_file.exists() else {}
    for stem in args.clips:
        hand = dominant.get(parse_clip_name(stem)["signer"], {}).get("hand", "right")
        print(plot_clip(stem, args.virtual, args.cache, args.videos, args.out, hand, args.source))


if __name__ == "__main__":
    main()
