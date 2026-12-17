"""Reference sheet of the new words of the combined word model (from "BISINDO 40 Kata").

    .venv/bin/python tools/word_reference_sheet.py [--words all|new|shared]

One cell per word: 4 frames spread over the active sign span of one good clip (quality ok, best hand
detection), with the right-hand wrist path of the whole span (yellow, dot = now) and the left-hand path
(magenta) when the left hand takes part. The 4 frames are spread between the first and last frame of the
span in which the right wrist is raised (image y < RAISED_Y): some clips start with the hands down, so their
span still holds the rise. Header: word, "2 tangan" when the left hand is raised in at least half of the
span frames (mean over the word's clips; a hanging left hand does not count). The word model reads the
right hand only.
Output: reports/kata40/acuan_kata_baru.jpg (or acuan_kata_<words>.jpg).
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw/40_kata"
CACHE = ROOT / "data/cache/landmarks_40kata"
VIRTUAL = ROOT / "data/virtual_40kata"
OUT = ROOT / "reports/kata40"
EXCLUDE = ("Apa", "Bagaimana", "Dimana", "Terima Kasih")   # = signova.dataset.KATA40_EXCLUDE

FW, FH = 240, 180          # frame size in the sheet
N_FRAMES = 4
HEAD = 30
COLS = 2
TWO_HANDS = 0.5
SOME_LEFT = 0.3           # 0.3-0.5: left hand joins part of the time
RAISED_Y = 0.8            # wrist below this (normalised image y, 1 = bottom) = hand down / resting
YELLOW, MAGENTA = (0, 255, 255), (255, 0, 255)


def video_path(word: str, sample) -> Path:
    return RAW / word / f"BISINDO_{word}_{int(sample):03d}.mp4"


def pick_clip(rows: pd.DataFrame) -> pd.Series:
    ok = rows[rows.quality == "ok"]
    ok = ok if len(ok) else rows
    return ok.sort_values(["detect_right", "detect_left"], ascending=False).iloc[0]


def sign_window(r) -> tuple:
    """(cache, span t0, t1 in video time, raised t0, t1, fraction of span frames with raised left hand)."""
    d = np.load(CACHE / f"{r['clip']}.npz")
    # manifest sign span is CSV time; CSV time 0 = first detected frame (t_start, video time)
    t0 = float(r.t_start) + float(r.t_sign_start)
    t1 = float(r.t_start) + float(r.t_sign_end)
    t = d["t"]
    sel = (t >= t0) & (t <= t1)
    up_r = sel & d["present"][0].astype(bool) & (d["image"][0][:, 0, 1] < RAISED_Y)
    up_l = sel & d["present"][1].astype(bool) & (d["image"][1][:, 0, 1] < RAISED_Y)
    a, b = (t[up_r][0], t[up_r][-1]) if up_r.sum() >= 2 else (t0, t1)
    return d, t0, t1, a, b, float(up_l.sum() / max(sel.sum(), 1))


def read_frames(path: Path, times) -> list:
    cap = cv2.VideoCapture(str(path))
    out = []
    for t in times:
        cap.set(cv2.CAP_PROP_POS_MSEC, 1000.0 * t)
        ok, fr = cap.read()
        out.append(fr if ok else None)
    cap.release()
    return out


def hand_path(d, slot: int, t0: float, t1: float, W: int, H: int):
    """Wrist pixel positions of one hand inside [t0, t1] (detected frames only)."""
    t = d["t"]
    sel = (t >= t0) & (t <= t1) & d["present"][slot].astype(bool)
    return t[sel], (d["image"][slot][sel][:, 0, :2] * [W, H]).astype(int)


def draw_path(img, ts, pts, now: float, col):
    if len(pts) < 2:
        return
    cv2.polylines(img, [pts.reshape(-1, 1, 2)], False, col, 1, cv2.LINE_AA)
    k = int(np.argmin(np.abs(ts - now)))
    if abs(ts[k] - now) < 0.1:
        cv2.circle(img, tuple(pts[k]), 4, col, -1, cv2.LINE_AA)


def cell(word: str, r: pd.Series, left_up: float, mirror: bool = False) -> np.ndarray:
    two_hands = left_up >= SOME_LEFT
    d, t0, t1, a, b, _ = sign_window(r)
    times = a + (b - a) * np.linspace(0.08, 0.92, N_FRAMES)
    frames = read_frames(video_path(word, r["sample"]), times)
    H, W = next(f for f in frames if f is not None).shape[:2]
    paths = [(YELLOW, *hand_path(d, 0, t0, t1, W, H))]
    if two_hands:
        paths.append((MAGENTA, *hand_path(d, 1, t0, t1, W, H)))
    tiles = []
    for i, (fr, t) in enumerate(zip(frames, times)):
        fr = np.zeros((H, W, 3), np.uint8) if fr is None else fr
        for col, ts, pts in paths:
            draw_path(fr, ts, pts, t, col)
        fr = cv2.resize(fr, (FW, FH), interpolation=cv2.INTER_AREA)
        if mirror:
            fr = cv2.flip(fr, 1)
        cv2.putText(fr, f"{i + 1}", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(fr, f"{i + 1}", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        tiles.append(fr)
    body = np.hstack(tiles)
    head = np.full((HEAD, body.shape[1], 3), (60, 140, 60) if not two_hands else (150, 90, 40), np.uint8)
    if SOME_LEFT <= left_up < TWO_HANDS:
        head[:] = (150, 120, 60)
    cv2.putText(head, word, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
    note = ("2 tangan (model baca kanan saja)" if left_up >= TWO_HANDS else
            "kiri kadang ikut (model baca kanan saja)" if two_hands else "1 tangan")
    cv2.putText(head, note, (body.shape[1] - 9 * len(note) - 8, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                (255, 255, 255), 1, cv2.LINE_AA)
    return np.vstack([head, body])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--words", choices=["new", "shared", "all"], default="new",
                    help="new = 31 words not in WL, shared = 5 words with the WL sign form, all = both")
    ap.add_argument("--mirror", action="store_true",
                    help="flip left-right, like the mirrored webcam view: the signer's right hand on the right")
    a = ap.parse_args(argv)
    man = pd.read_csv(VIRTUAL / "_manifest.csv")
    man = man[~man.word.isin(EXCLUDE)]
    shared = man.gloss_wl.notna() & (man.gloss_wl.astype(str) != "")
    man = {"new": man[~shared], "shared": man[shared], "all": man}[a.words]
    man = man[man.quality != "bad"].copy()
    man["left_up"] = [sign_window(r)[5] for _, r in man.iterrows()]
    left = man.groupby("word").left_up.mean()
    cells = []
    for word, rows in man.groupby("word", sort=True):
        cells.append(cell(word, pick_clip(rows), float(left[word]), a.mirror))
        print(f"{word:15s} kiri terangkat {left[word]:.2f}  ({pick_clip(rows)['clip']})")
    gap = 10
    ch, cw = cells[0].shape[:2]
    cells += [np.full_like(cells[0], 255)] * (-len(cells) % COLS)
    rows_img = []
    for i in range(0, len(cells), COLS):
        parts = []
        for c in cells[i:i + COLS]:
            parts += [c, np.full((ch, gap, 3), 255, np.uint8)]
        rows_img += [np.hstack(parts[:-1]), np.full((gap, COLS * cw + (COLS - 1) * gap, 3), 255, np.uint8)]
    grid = np.vstack(rows_img[:-1])
    title = np.full((70, grid.shape[1], 3), 255, np.uint8)
    cv2.putText(title, f"Acuan kata BISINDO 40 Kata ({a.words}: {len(man.word.unique())} kata) - urutan 1-4 = "
                "awal sampai akhir isyarat", (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 2, cv2.LINE_AA)
    cv2.putText(title, "Garis kuning = jalur pergelangan kanan (titik = posisi saat itu), ungu = tangan kiri. "
                "Hijau = 1 tangan, biru = 2 tangan. " + ("MIRROR (seperti cermin / webcam): tangan kanan peraga di KANAN gambar."
                if a.mirror else "Tidak di-mirror: tangan kanan peraga tampil di kiri gambar."),
                (10, 56), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (60, 60, 60), 1, cv2.LINE_AA)
    sheet = np.vstack([title, np.full((6, grid.shape[1], 3), 255, np.uint8), grid,
                       np.full((10, grid.shape[1], 3), 255, np.uint8)])
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / (("acuan_kata_baru" if a.words == "new" else f"acuan_kata_{a.words}")
                  + ("_mirror" if a.mirror else "") + ".jpg")
    cv2.imwrite(str(path), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
    print(path, sheet.shape)


if __name__ == "__main__":
    main()
