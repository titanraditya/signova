"""Complete A–Z BISINDO alphabet reference sheet from the CAPSI letter videos.

Each tile = the video frame at the hold (from data/virtual_capsi/letters/_manifest.csv), cropped to
the union of both detected hands with margin. Moving letters (J, Z): the sharpest frame
in the active sign span (the motion itself is too blurred to show in stills). Tiles are marked "1 tangan" (in the one-handed letter model) or "2 tangan".

    .venv/bin/python tools/letter_reference_sheet.py   -> reports/capsi_letters/acuan_huruf_lengkap.jpg
"""

from __future__ import annotations

import string
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
VIDEOS = ROOT / "data/raw/capsi/videos"
CACHE = ROOT / "data/cache/landmarks_capsi"
MANIFEST = ROOT / "data/virtual_capsi/letters/_manifest.csv"
OUT = ROOT / "reports/capsi_letters/acuan_huruf_lengkap.jpg"
ONE_HANDED = set("CEIJLORUVZ")
MOVING = set("JZ")
TILE = 300
HEAD = 40


def frame_at(L: str, t: float):
    d = np.load(CACHE / f"{L}.npz")
    k = int(np.argmin(np.abs(d["t"] - t)))
    cap = cv2.VideoCapture(str(VIDEOS / f"{L}.mp4"))
    cap.set(cv2.CAP_PROP_POS_FRAMES, k)
    ok, img = cap.read()
    cap.release()
    pts = [d["image"][s][k][:, :2] for s in (0, 1) if d["present"][s][k]]
    return (img if ok else None), (np.concatenate(pts) if pts else None)


def crop_square(img, pts, size, margin=0.35, min_frac=0.38):
    H, W = img.shape[:2]
    if pts is None:
        x0, x1, y0, y1 = 0.2 * W, 0.8 * W, 0.15 * H, 0.95 * H
    else:
        x0, y0 = pts.min(0) * (W, H)
        x1, y1 = pts.max(0) * (W, H)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    side = max(x1 - x0, y1 - y0) * (1 + 2 * margin)
    side = min(max(side, min_frac * H), H, W)
    cx = np.clip(cx, side / 2, W - side / 2)
    cy = np.clip(cy, side / 2, H - side / 2)
    a, b = int(cx - side / 2), int(cy - side / 2)
    return cv2.resize(img[b:b + int(side), a:a + int(side)], (size, size), interpolation=cv2.INTER_AREA)


def tile(L: str, row) -> np.ndarray:
    off = row.t_hold_video - row.t_hold_csv          # CSV time -> video time
    body = np.zeros((TILE, TILE, 3), np.uint8)
    t = row.t_hold_video
    if L in MOVING:   # the hold is short and blurry around it: take the sharpest frame in the sign span
        d = np.load(CACHE / f"{L}.npz")
        sh = np.nan_to_num(d["sharpness"][0], nan=-1.0)
        inside = (d["t"] >= row.t_sign_start + off) & (d["t"] <= row.t_sign_end + off)
        t = float(d["t"][np.argmax(np.where(inside, sh, -1.0))])
    img, pts = frame_at(L, t)
    if img is not None:
        body = crop_square(img, pts, TILE)
    head = np.zeros((HEAD, TILE, 3), np.uint8)
    one = L in ONE_HANDED
    head[:] = (60, 110, 0) if one else (90, 60, 30)
    cv2.putText(head, L, (8, 31), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2)
    tag = ("1 tangan" if one else "2 tangan") + (", gerak: lihat video" if L in MOVING else "")
    cv2.putText(head, tag, (48, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    return np.vstack([head, body])


def main():
    man = pd.read_csv(MANIFEST)
    man = man[man.hand == "right"].set_index("letter")
    tiles = [tile(L, man.loc[L]) for L in string.ascii_uppercase]
    cols = 6
    blank = np.full_like(tiles[0], 255)
    tiles += [blank] * (-len(tiles) % cols)
    rows = [np.hstack([np.pad(t, ((3, 3), (3, 3), (0, 0)), constant_values=255) for t in tiles[r:r + cols]])
            for r in range(0, len(tiles), cols)]
    grid = np.vstack(rows)
    # legend in the empty cells of the last row
    y = grid.shape[0] - TILE - HEAD + 20
    x = 2 * (TILE + 6) + 20
    for i, (txt, col) in enumerate([
        ("Abjad BISINDO (peraga CAPSI UNS)", (0, 0, 0)),
        ("hijau = 1 tangan (model huruf sekarang)", (0, 110, 60)),
        ("biru  = 2 tangan (perlu glove kiri)", (140, 80, 30)),
        ("J, Z bergerak: lihat video CAPSI J.mp4 / Z.mp4", (0, 0, 0)),
        ("Tangan dominan kanan, video tidak dicermin:", (0, 0, 0)),
        ("tangan kanan peraga tampak di KIRI gambar.", (0, 0, 0))]):
        cv2.putText(grid, txt, (x, y + 34 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.75, col, 2 if i == 0 else 1)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(OUT), grid, [cv2.IMWRITE_JPEG_QUALITY, 92])
    print(OUT, grid.shape)


if __name__ == "__main__":
    main()
