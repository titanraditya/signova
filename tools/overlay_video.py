"""Slow-motion review video: hand skeleton + bend angles + moving cursor on the plot.

Layout per output frame:
  [ full video frame | zoomed dominant hand with skeleton ]
  [ flexion-per-finger plot with a cursor at the current time ]
Undetected frames are marked "TIDAK TERDETEKSI" (red), second-pass detections
"DETEKSI ULANG" (yellow), detections trimmed from the CSV "DIPANGKAS" (orange).

Usage:
    python tools/overlay_video.py signer1_label9_sample1 [more clips] [--speed 0.25]
"""

from __future__ import annotations

import argparse
import json
import subprocess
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
from signova.virtual_imu import HAND_SLOT, LANDMARK_SOURCE, clip_span, hand_points, sign_span  # noqa: E402
from signova.sharpness import blurry_mask  # noqa: E402
from signova.wl_bisindo import parse_clip_name  # noqa: E402

COLORS = {"thumb": "#d62728", "index": "#1f77b4", "middle": "#2ca02c", "ring": "#9467bd", "pinky": "#ff7f0e"}
BGR = {f: tuple(int(c[i:i + 2], 16) for i in (5, 3, 1)) for f, c in COLORS.items()}
HAND_EDGES = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11),
              (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (0, 17), (17, 18), (18, 19), (19, 20)]
SENSOR_SEGMENTS = {f: seg[:2] for f, seg in rot.FINGER_SEGMENTS.items()}
TOP_H = 540
PLOT_W, PLOT_H = 1500, 360


def render_plot(t, flex, t_raw, flex_raw, span=None):
    """Static plot image (BGR) plus a function mapping time -> pixel x."""
    dpi = 100
    fig, ax = plt.subplots(figsize=(PLOT_W / dpi, PLOT_H / dpi), dpi=dpi)
    for f in rot.FINGERS:
        ax.plot(t, flex[f], color=COLORS[f], lw=2, label=f)
        ax.plot(t_raw, flex_raw[f], ".", color=COLORS[f], ms=3, alpha=0.5)
    if span is not None:
        ax.axvspan(t[0], span[0], color="grey", alpha=0.2, lw=0)
        ax.axvspan(span[1], t[-1], color="grey", alpha=0.2, lw=0)
    ax.axhline(0, color="k", lw=0.5)
    ax.set_xlim(t[0], t[-1])
    ax.set_ylabel("flexion (deg)")
    ax.set_xlabel("t (s) since first detection — lines: 50 Hz CSV, dots: raw")
    ax.legend(ncol=5, fontsize=9, loc="upper left")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.canvas.draw()
    img = np.asarray(fig.canvas.buffer_rgba())[..., :3]
    img = cv2.cvtColor(cv2.resize(img, (PLOT_W, PLOT_H)), cv2.COLOR_RGB2BGR)
    (x0, _), (x1, _) = ax.transData.transform([(t[0], 0), (t[-1], 0)])
    bbox = ax.get_window_extent()
    y_top = int(fig.bbox.height - bbox.y1)
    y_bot = int(fig.bbox.height - bbox.y0)
    plt.close(fig)
    return img, (lambda tt: int(round(x0 + (tt - t[0]) / (t[-1] - t[0]) * (x1 - x0)))), (y_top, y_bot)


def draw_skeleton(img, pts, thick=1):
    for a, b in HAND_EDGES:
        cv2.line(img, tuple(pts[a]), tuple(pts[b]), (255, 255, 255), thick, cv2.LINE_AA)
    for f, (a, b) in SENSOR_SEGMENTS.items():
        cv2.line(img, tuple(pts[a]), tuple(pts[b]), BGR[f], thick * 3, cv2.LINE_AA)


def put(img, text, org, color=(255, 255, 255), scale=0.7, thick=2):
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 3, cv2.LINE_AA)
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


def make_video(stem, virtual_dir, cache_dir, video_dir, out_dir, hand, speed, source=LANDMARK_SOURCE):
    info = parse_clip_name(stem)
    df = pd.read_csv(virtual_dir / f"{stem}.csv")
    d = np.load(cache_dir / f"{stem}.npz")
    slot = HAND_SLOT[hand]
    present = d["present"][slot]
    t_all = d["t"]
    t0, t_end = clip_span(virtual_dir, stem, t_all[present])
    in_span = present & (t_all >= t0 - 1e-9) & (t_all <= t_end + 1e-9)
    redet = d["redetected"][slot] if "redetected" in d else np.zeros_like(present)
    blur = (blurry_mask(d["sharpness"][slot], present) if "sharpness" in d.files
            else np.zeros_like(present))

    t = df["t"].to_numpy()
    flex = {f: rot.flexion_deg(df[[f"{f}_{c}" for c in "wxyz"]].to_numpy()) for f in rot.FINGERS}
    lm_cam = hand_points(d, source)[slot][in_span]
    if hand == "left":
        lm_cam = rot.mirror_x(lm_cam)
    _, q_raw = rot.hand_quats(rot.camera_to_world(lm_cam))
    q_raw = rot.apply_calibration(q_raw, rot.calibration_offsets(rot.synthetic_flat_hand()))
    flex_raw = {f: rot.flexion_deg(q_raw[f]) for f in rot.FINGERS}
    sign_sp = sign_span(virtual_dir, stem)
    plot_img, t_to_x, (py0, py1) = render_plot(t, flex, t_all[in_span] - t0, flex_raw, sign_sp)

    # fixed-size zoom box around the hand, following its (detected) centre
    W, H = int(d["width"]), int(d["height"])
    img_pts = d["image"][slot][:, :, :2] * [W, H]
    span = (img_pts[present].max(1) - img_pts[present].min(1)).max()
    box = int(np.clip(span * 1.6, 120, min(W, H)))
    centres = np.where(present[:, None], img_pts.mean(1), np.nan)
    for i in range(len(centres)):  # hold last known centre (or first) when undetected
        if np.isnan(centres[i, 0]):
            centres[i] = centres[i - 1] if i > 0 and not np.isnan(centres[i - 1, 0]) else np.nan
    first = centres[~np.isnan(centres[:, 0])][0]
    centres[np.isnan(centres[:, 0])] = first

    fps_in = len(t_all) / max(t_all[-1] - t_all[0], 1e-3) if len(t_all) > 1 else 30.0
    fps_out = max(fps_in * speed, 1.0)
    full_w = int(round(W * TOP_H / H))
    zoom_w = PLOT_W - full_w
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{stem}_overlay.mp4"
    ff = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
         "-s", f"{PLOT_W}x{TOP_H + PLOT_H}", "-r", f"{fps_out:.4f}", "-i", "-",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", str(out)],
        stdin=subprocess.PIPE)

    cap = cv2.VideoCapture(str(video_dir / f"{stem}.mp4"))
    i = 0
    while i < len(t_all):
        ok, frame = cap.read()
        if not ok:
            break
        det = bool(present[i])
        pts = img_pts[i].round().astype(int)
        canvas = np.zeros((TOP_H + PLOT_H, PLOT_W, 3), np.uint8)

        full = frame.copy()
        cx, cy = centres[i]
        x0, y0 = int(cx - box / 2), int(cy - box / 2)
        if det:
            draw_skeleton(full, pts, thick=max(1, W // 640))
        cv2.rectangle(full, (x0, y0), (x0 + box, y0 + box), (0, 255, 255), max(1, W // 480))
        canvas[:TOP_H, :full_w] = cv2.resize(full, (full_w, TOP_H))

        pad = cv2.copyMakeBorder(frame, box, box, box, box, cv2.BORDER_CONSTANT)
        crop = pad[y0 + box:y0 + 2 * box, x0 + box:x0 + 2 * box].copy()
        scale = TOP_H / box
        crop = cv2.resize(crop, (TOP_H, TOP_H))
        if det:
            draw_skeleton(crop, ((pts - [x0, y0]) * scale).round().astype(int), thick=2)
        zoom = np.zeros((TOP_H, zoom_w, 3), np.uint8)
        zoom[:, :TOP_H] = crop[:, :min(TOP_H, zoom_w)]

        tc = t_all[i] - t0
        put(zoom, f"t = {tc:+.2f} s   frame {i}", (10, 30))
        if redet[i]:
            put(zoom, "DETEKSI ULANG", (10, TOP_H - 20), (0, 255, 255), 0.8, 2)
        elif det and not in_span[i]:
            put(zoom, "DIPANGKAS", (10, TOP_H - 20), (0, 165, 255), 0.8, 2)
        elif blur[i]:
            put(zoom, "BURAM: jari diinterpolasi", (10, TOP_H - 20), (255, 0, 255), 0.8, 2)
        elif sign_sp is not None and in_span[i] and not (sign_sp[0] <= tc <= sign_sp[1]):
            put(zoom, "TRANSISI (naik/turun)", (10, TOP_H - 20), (200, 200, 200), 0.8, 2)
        if det:
            k = int(np.clip(np.searchsorted(t, tc), 0, len(t) - 1))
            for j, f in enumerate(rot.FINGERS):
                put(zoom, f"{f:6s} {flex[f][k]:6.0f} deg", (TOP_H + 10 if zoom_w > TOP_H + 150 else 10,
                                                            70 + 32 * j), BGR[f])
        else:
            put(zoom, "TIDAK TERDETEKSI", (10, TOP_H // 2), (0, 0, 255), 1.0, 3)
        canvas[:TOP_H, full_w:] = zoom

        canvas[TOP_H:] = plot_img
        if t[0] <= tc <= t[-1]:
            x = t_to_x(tc)
            cv2.line(canvas, (x, TOP_H + py0), (x, TOP_H + py1), (0, 0, 0) if det else (0, 0, 255), 2)
        put(canvas, f"{stem}  '{info['gloss']}'  {hand} hand  {source} lm  {speed:g}x", (10, TOP_H - 12), scale=0.6)
        ff.stdin.write(canvas.tobytes())
        i += 1
    cap.release()
    ff.stdin.close()
    ff.wait()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clips", nargs="+")
    ap.add_argument("--speed", type=float, default=0.25)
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
        print(make_video(stem, args.virtual, args.cache, args.videos, args.out, hand, args.speed, args.source))


if __name__ == "__main__":
    main()
