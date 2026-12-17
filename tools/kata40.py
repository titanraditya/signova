"""'BISINDO 40 Kata' (Kaggle anggiyohanespardede, MIT) -> WiLoR cache -> virtual IMU CSV -> word-model check.

Dataset: data/raw/40_kata/<Word>/BISINDO_<Word>_NNN.mp4, 40 words x 50 clips, 400x300 @ 30 fps.
Mostly one signer (two backgrounds: green screen / wall); Kapan and Terima Kasih by other people.

Steps (clip stem = <Word>__NNN, e.g. "Terima Kasih__005"):
  extract   (.venv-wilor) WiLoR + sharpness  -> data/cache/landmarks_40kata/<stem>.npz
  convert   (.venv)       clip_to_frame       -> data/virtual_40kata/<stem>.csv + _manifest.csv
  evaluate  (.venv)       Phase-3 word models (5 LOSO checkpoints averaged) on the words shared with
                          WL-BISINDO, active sign span -> reports/kata40/
  sheet     (.venv)       overlay contact sheet (hand joints on frames) -> reports/kata40/overlay_*.jpg

    .venv-wilor/bin/python tools/kata40.py extract --pilot
    .venv/bin/python tools/kata40.py convert
    .venv/bin/python tools/kata40.py evaluate
    .venv/bin/python tools/kata40.py sheet
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RAW = ROOT / "data/raw/40_kata"
CACHE = ROOT / "data/cache/landmarks_40kata"
VIRTUAL = ROOT / "data/virtual_40kata"
REPORT = ROOT / "reports/kata40"
SIGNER = "kata40"
# 40 Kata word -> WL-BISINDO gloss (same sign name)
SHARED = {"Apa": "Apa", "Bagaimana": "Bagaimana", "Belajar": "Belajar", "Dimana": "Di mana", "Kapan": "Kapan",
          "Makan": "Makan", "Saya": "Saya", "Siapa": "Siapa", "Terima Kasih": "Terima kasih"}
PILOT_NEW = ["Halo", "Minum", "Tidur", "Senang"]
PILOT_SAMPLES = ["005", "015", "030", "040"]


def all_videos() -> list[Path]:
    return sorted(RAW.glob("*/*.mp4"))


def stem_of(v: Path) -> str:
    return f"{v.parent.name}__{v.stem.rsplit('_', 1)[-1]}"


def pilot_videos() -> list[Path]:
    out = []
    for w in list(SHARED) + PILOT_NEW:
        for s in PILOT_SAMPLES:
            p = RAW / w / f"BISINDO_{w}_{s}.mp4"
            if p.exists():
                out.append(p)
    return out


def background(video: Path) -> str:
    """'green' screen or 'wall' (mean colour of the top-left corner of the first frame)."""
    import cv2
    cap = cv2.VideoCapture(str(video))
    ok, fr = cap.read()
    cap.release()
    b, g, r = fr[:40, :40].reshape(-1, 3).mean(0)
    return "green" if g > r + 30 and g > b + 30 else "wall"


def cmd_extract(args):
    from signova.sharpness import clip_sharpness
    from signova.wilor_landmarks import extract_video, make_pipeline
    vids = pilot_videos() if args.pilot else all_videos()
    CACHE.mkdir(parents=True, exist_ok=True)
    pipe = make_pipeline(fast_blur=True)   # identical joints, faster (see wilor_landmarks._fast_gaussian)
    t0, nf = time.time(), 0
    for n, v in enumerate(vids, 1):
        dst = CACHE / f"{stem_of(v)}.npz"
        if dst.exists():
            continue
        d = extract_video(v, pipe, args.hand_conf)
        d["sharpness"] = clip_sharpness(v, d)
        tmp = dst.with_name(dst.stem + ".tmp.npz")
        np.savez_compressed(tmp, **d)
        os.replace(tmp, dst)
        nf += len(d["t"])
        print(f"[{n}/{len(vids)}] {stem_of(v):24s} right {d['present'][0].mean():5.0%} "
              f"left {d['present'][1].mean():5.0%}  {nf / (time.time() - t0):5.1f} fps", flush=True)


def cmd_convert(args):
    import pandas as pd
    from signova.sharpness import blurry_mask
    from signova.virtual_imu import HAND_SLOT, clip_to_frame, hand_points, rescale_depth
    VIRTUAL.mkdir(parents=True, exist_ok=True)
    rows = []
    for c in sorted(CACHE.glob("*.npz")):
        if c.name.endswith(".tmp.npz"):
            continue
        word, sample = c.stem.split("__")
        d = np.load(c)
        hand = "right"
        slot = HAND_SLOT[hand]
        fok = ~blurry_mask(d["sharpness"][slot], d["present"][slot]) if "sharpness" in d.files else None
        df, info = clip_to_frame(d["t"], hand_points(d, "world"), d["present"], hand, word, SIGNER,
                                 return_info=True, wrist_y=d["image"][slot][:, 0, 1], finger_ok=fok,
                                 wrist_pos=rescale_depth(d["wrist_cam"][slot], float(d["focal_px"])))
        if df is not None:
            df.to_csv(VIRTUAL / f"{c.stem}.csv", index=False, float_format="%.6f")
        sh = d["sharpness"][slot]
        rows.append({"clip": c.stem, "word": word, "sample": sample, "gloss_wl": SHARED.get(word, ""),
                     "background": background(RAW / word / f"BISINDO_{word}_{sample}.mp4"),
                     "detect_right": float(d["present"][0].mean()), "detect_left": float(d["present"][1].mean()),
                     "status": "ok" if df is not None else "too_few_detections",
                     "hand_px": float(np.nanmedian(np.ptp(d["image"][slot][d["present"][slot]][:, :, 1], axis=1))
                                      * int(d["height"])) if d["present"][slot].any() else np.nan,
                     "sharp_median": float(np.nanmedian(sh)) if np.isfinite(sh).any() else np.nan, **info})
    man = pd.DataFrame(rows)
    man.to_csv(VIRTUAL / "_manifest.csv", index=False)
    print(man[["clip", "background", "detect_right", "detect_left", "hand_px", "quality", "n_blurry",
               "n_palm_glitches"]].to_string(index=False))
    print("\nquality:", man.quality.value_counts().to_dict())


def cmd_evaluate(args):
    import pandas as pd
    from signova.dataset import resample_window
    from signova.realtime import WordModel
    man = pd.read_csv(VIRTUAL / "_manifest.csv")
    man = man[(man.gloss_wl.fillna("") != "") & (man.status == "ok")]
    REPORT.mkdir(parents=True, exist_ok=True)
    rows = []
    for arch in args.arch:
        model = WordModel(sorted((ROOT / f"models/phase3/{arch}").glob("test_signer*.pt")))
        cls = model.classes
        for _, r in man.iterrows():
            df = pd.read_csv(VIRTUAL / f"{r['clip']}.csv")
            q = np.stack([df[[f"{s}_{c}" for c in "wxyz"]].to_numpy()
                          for s in ("palm", "thumb", "index", "middle", "ring", "pinky")], 1)
            g, a = df[["gyro_x", "gyro_y", "gyro_z"]].to_numpy(), df[["acc_x", "acc_y", "acc_z"]].to_numpy()
            qq, gg, aa = resample_window(df.t.to_numpy(), q, g, a, r.t_sign_start, r.t_sign_end)
            p = model(qq[None], gg[None], aa[None])[0]
            order = np.argsort(p)[::-1]
            rank = list(np.array(cls)[order]).index(r.gloss_wl) + 1
            rows.append({"arch": arch, "clip": r["clip"], "word": r.gloss_wl, "background": r.background,
                         "quality": r.quality, "pred": cls[order[0]], "conf": round(float(p[order[0]]), 3),
                         "rank": rank, "top3": " ".join(cls[k] for k in order[:3])})
    res = pd.DataFrame(rows)
    res.to_csv(REPORT / "evaluate_shared.csv", index=False)
    for arch, g in res.groupby("arch"):
        print(f"\n[{arch}] top-1 {(g['rank'] == 1).mean():.0%}  top-3 {(g['rank'] <= 3).mean():.0%}  "
              f"(n={len(g)}, ensemble of 5 LOSO models)")
        print(g.groupby("word").apply(lambda x: f"{(x['rank'] == 1).sum()}/{len(x)}  -> "
                                      + ", ".join(x.pred)).to_string())


def cmd_sheet(args):
    import cv2
    import pandas as pd
    man = pd.read_csv(VIRTUAL / "_manifest.csv")
    REPORT.mkdir(parents=True, exist_ok=True)
    pick = man.groupby("word").head(2)
    tiles = []
    for _, r in pick.iterrows():
        d = np.load(CACHE / f"{r['clip']}.npz")
        v = RAW / r.word / f"BISINDO_{r.word}_{r['sample']:03d}.mp4" if not isinstance(r["sample"], str) \
            else RAW / r.word / f"BISINDO_{r.word}_{r['sample']}.mp4"
        cap = cv2.VideoCapture(str(v))
        n = len(d["t"])
        for frac in (0.35, 0.55):
            k = int(frac * n)
            cap.set(cv2.CAP_PROP_POS_FRAMES, k)
            ok, fr = cap.read()
            if not ok:
                continue
            H, W = fr.shape[:2]
            for s, col in ((0, (0, 255, 255)), (1, (255, 0, 255))):
                if d["present"][s][k]:
                    pts = (d["image"][s][k][:, :2] * [W, H]).astype(int)
                    for a, b in ((0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (0, 9), (9, 10),
                                 (10, 11), (11, 12), (0, 13), (13, 14), (14, 15), (15, 16), (0, 17), (17, 18),
                                 (18, 19), (19, 20)):
                        cv2.line(fr, tuple(pts[a]), tuple(pts[b]), col, 1)
            cv2.putText(fr, f"{r.word} {r['sample']}", (4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
            tiles.append(fr)
        cap.release()
    per = 8
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % per)
    grid = np.vstack([np.hstack(tiles[i:i + per]) for i in range(0, len(tiles), per)])
    cv2.imwrite(str(REPORT / "overlay_pilot.jpg"), grid)
    print(REPORT / "overlay_pilot.jpg", grid.shape)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--pilot", action="store_true", help=f"only {len(SHARED) + len(PILOT_NEW)} words x 4 clips")
    e.add_argument("--hand-conf", type=float, default=0.3)
    sub.add_parser("convert")
    ev = sub.add_parser("evaluate")
    ev.add_argument("--arch", nargs="+", default=["cnn27", "cnn30"])
    sub.add_parser("sheet")
    args = ap.parse_args(argv)
    {"extract": cmd_extract, "convert": cmd_convert, "evaluate": cmd_evaluate, "sheet": cmd_sheet}[args.cmd](args)


if __name__ == "__main__":
    main()
