"""BISINDO alphabet from CAPSI: virtual IMU per letter + hold-pose separability report.

Input : WiLoR caches in data/cache/landmarks_capsi/<L>.npz (wilor_landmarks + sharpness),
        videos in data/raw/capsi/videos/<L>.mp4.
Output: data/virtual_capsi/letters/<L>_<hand>.csv  (CSV schema of CLAUDE.md, signer=capsi)
        data/virtual_capsi/letters/_manifest.csv
        reports/capsi_letters/  hold_poses.csv, distance_*.csv/png, nearest.csv,
                                flexion.png, hold_frames.jpg

The "hold" of a letter is the 0.4 s window inside the active sign span where the right-hand
fingers and palm move least. Letters are compared by the geodesic angle between their mean
hold quaternions (right hand only = what the current glove sees).

Run: .venv/bin/python tools/capsi_letters.py
"""

from __future__ import annotations

import argparse
import string
import sys
from pathlib import Path

import cv2
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from signova import rotations as rot  # noqa: E402
from signova.sharpness import blurry_mask  # noqa: E402
from signova.virtual_imu import HAND_SLOT, clip_to_frame, hand_points, rescale_depth  # noqa: E402
LETTERS = list(string.ascii_uppercase)
HOLD_S = 0.4
FS = 50
# visual reading of the CAPSI videos (CLAUDE.md, "Jalur tambahan: huruf")
ONE_HANDED = set("CEIJLORUVZ")


def quats(df: pd.DataFrame, name: str) -> np.ndarray:
    return df[[f"{name}_{c}" for c in "wxyz"]].to_numpy()


def mean_quat(q: np.ndarray) -> np.ndarray:
    q = rot.enforce_continuity(q)
    m = q.sum(axis=0)
    return m / np.linalg.norm(m)


def ang(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.degrees(rot.quat_angle(rot.quat_mul(rot.quat_inv(a), b))))


def find_hold(df: pd.DataFrame, t0: float, t1: float) -> tuple[int, int]:
    """Indices [i, i+w) of the calmest HOLD_S window within [t0, t1] (CSV time)."""
    names = ["palm"] + list(rot.FINGERS)
    speed = np.zeros(len(df) - 1)
    for n in names:
        q = quats(df, n)
        speed += np.degrees(rot.quat_angle(rot.quat_mul(rot.quat_inv(q[:-1]), q[1:])))
    w = int(HOLD_S * FS)
    t = df["t"].to_numpy()
    lo, hi = np.searchsorted(t, t0), np.searchsorted(t, t1)
    if hi - lo <= w:
        lo, hi = 0, len(df) - 1
    csum = np.concatenate([[0], np.cumsum(speed)])
    starts = np.arange(lo, max(lo + 1, hi - w))
    cost = csum[np.minimum(starts + w, len(speed))] - csum[starts]
    i = int(starts[np.argmin(cost)])
    return i, i + w


def process(cache_dir: Path, out_dir: Path) -> tuple[pd.DataFrame, dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, holds = [], {}
    for L in LETTERS:
        d = np.load(cache_dir / f"{L}.npz")
        pts = hand_points(d, "world")
        for hand in ("right", "left"):
            slot = HAND_SLOT[hand]
            fok = ~blurry_mask(d["sharpness"][slot], d["present"][slot]) if "sharpness" in d.files else None
            df, info = clip_to_frame(
                d["t"], pts, d["present"], hand, L, "capsi", return_info=True,
                wrist_y=d["image"][slot][:, 0, 1], finger_ok=fok,
                wrist_pos=rescale_depth(d["wrist_cam"][slot], float(d["focal_px"])))
            row = {"letter": L, "hand": hand, "detect_ratio": float(d["present"][slot].mean()), **info}
            if df is not None:
                df.to_csv(out_dir / f"{L}_{hand}.csv", index=False, float_format="%.6f")
                i, j = find_hold(df, info["t_sign_start"], info["t_sign_end"])
                t_hold = (df["t"].iloc[i] + df["t"].iloc[j - 1]) / 2
                # was this hand detected (in the video) during the right hand's hold?
                row.update(t_hold_csv=t_hold, t_hold_video=info["t_start"] + t_hold)
                holds[(L, hand)] = {n: mean_quat(quats(df.iloc[i:j], n)) for n in ["palm", *rot.FINGERS]}
                holds[(L, hand)]["t_video"] = info["t_start"] + t_hold
            rows.append(row)
    man = pd.DataFrame(rows)
    # left-hand presence around the right-hand hold time (two-handed letters)
    for L in LETTERS:
        if (L, "right") not in holds:
            continue
        d = np.load(cache_dir / f"{L}.npz")
        tv = holds[(L, "right")]["t_video"]
        near = np.abs(d["t"] - tv) <= HOLD_S
        man.loc[(man.letter == L) & (man.hand == "right"), "left_present_at_hold"] = float(d["present"][1][near].mean())
    man.to_csv(out_dir / "_manifest.csv", index=False)
    return man, holds


def distance_matrix(holds: dict, names: list[str]) -> pd.DataFrame:
    D = np.zeros((26, 26))
    for a, La in enumerate(LETTERS):
        for b, Lb in enumerate(LETTERS):
            ha, hb = holds.get((La, "right")), holds.get((Lb, "right"))
            if ha is None or hb is None:
                D[a, b] = np.nan
                continue
            D[a, b] = np.sqrt(np.mean([ang(ha[n], hb[n]) ** 2 for n in names]))
    return pd.DataFrame(D, index=LETTERS, columns=LETTERS)


def plot_matrix(D: pd.DataFrame, title: str, path: Path):
    fig, ax = plt.subplots(figsize=(9, 8))
    im = ax.imshow(D.to_numpy(), cmap="viridis_r", vmin=0)
    ax.set_xticks(range(26), LETTERS)
    ax.set_yticks(range(26), LETTERS)
    for k, L in enumerate(LETTERS):
        c = "black" if L in ONE_HANDED else "tab:red"
        ax.get_xticklabels()[k].set_color(c)
        ax.get_yticklabels()[k].set_color(c)
    fig.colorbar(im, ax=ax, label="RMS angle (deg)")
    ax.set_title(title + "\n(red = two-handed letter)")
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def hold_frames(holds: dict, video_dir: Path, cache_dir: Path, path: Path):
    tiles = []
    for L in LETTERS:
        h = holds.get((L, "right"))
        cap = cv2.VideoCapture(str(video_dir / f"{L}.mp4"))
        tv = h["t_video"] if h else 0.0
        d = np.load(cache_dir / f"{L}.npz")
        k = int(np.argmin(np.abs(d["t"] - tv)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, k)
        ok, img = cap.read()
        cap.release()
        if not ok:
            img = np.zeros((360, 640, 3), np.uint8)
        H, W = img.shape[:2]
        for s, col in ((0, (0, 255, 255)), (1, (255, 0, 255))):
            if d["present"][s][k]:
                for x, y in d["image"][s][k][:, :2]:
                    cv2.circle(img, (int(x * W), int(y * H)), max(2, W // 300), col, -1)
        img = cv2.resize(img[int(0.1 * H):, int(0.2 * W):int(0.8 * W)], (240, 216))
        cv2.putText(img, L, (6, 28), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
        tiles.append(img)
    tiles += [np.zeros_like(tiles[0])] * (28 - len(tiles))
    grid = np.vstack([np.hstack(tiles[r * 7:(r + 1) * 7]) for r in range(4)])
    cv2.imwrite(str(path), grid)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=ROOT / "data/cache/landmarks_capsi")
    ap.add_argument("--videos", type=Path, default=ROOT / "data/raw/capsi/videos")
    ap.add_argument("--out", type=Path, default=ROOT / "data/virtual_capsi/letters")
    ap.add_argument("--report", type=Path, default=ROOT / "reports/capsi_letters")
    args = ap.parse_args(argv)
    args.report.mkdir(parents=True, exist_ok=True)

    man, holds = process(args.cache, args.out)

    # hold pose summary: flexion per finger + palm orientation
    rec = []
    for L in LETTERS:
        h = holds.get((L, "right"))
        if h is None:
            continue
        r = {"letter": L, "hands": 1 if L in ONE_HANDED else 2}
        for f in rot.FINGERS:
            r[f"flex_{f}"] = round(float(rot.flexion_deg(h[f])), 1)
        rec.append(r)
    poses = pd.DataFrame(rec)
    poses.to_csv(args.report / "hold_poses.csv", index=False)

    D_f = distance_matrix(holds, list(rot.FINGERS))
    D_fp = distance_matrix(holds, ["palm", *rot.FINGERS])
    D_f.round(1).to_csv(args.report / "distance_fingers.csv")
    D_fp.round(1).to_csv(args.report / "distance_fingers_palm.csv")
    plot_matrix(D_f, "Right-hand hold pose distance: fingers only", args.report / "distance_fingers.png")
    plot_matrix(D_fp, "Right-hand hold pose distance: fingers + palm orientation",
                args.report / "distance_fingers_palm.png")

    nn = []
    for L in LETTERS:
        for name, D in (("fingers", D_f), ("fingers_palm", D_fp)):
            s = D.loc[L].drop(L).dropna()
            if len(s):
                nn.append({"letter": L, "features": name, "nearest": s.idxmin(), "deg": round(s.min(), 1)})
    nn = pd.DataFrame(nn)
    nn.to_csv(args.report / "nearest.csv", index=False)

    fig, ax = plt.subplots(figsize=(12, 4))
    x = np.arange(len(poses))
    for k, f in enumerate(rot.FINGERS):
        ax.bar(x + (k - 2) * 0.16, poses[f"flex_{f}"], 0.16, label=f)
    ax.set_xticks(x, poses["letter"])
    ax.set_ylabel("flexion at hold (deg)")
    ax.legend(ncol=5)
    ax.set_title("CAPSI letters: right-hand finger flexion during the hold")
    fig.tight_layout()
    fig.savefig(args.report / "flexion.png", dpi=120)
    plt.close(fig)

    hold_frames(holds, args.videos, args.cache, args.report / "hold_frames.jpg")

    r = man[man.hand == "right"]
    print(r[["letter", "detect_ratio", "quality", "n_blurry", "t_hold_video", "left_present_at_hold"]]
          .round(2).to_string(index=False))
    print(poses.to_string(index=False))
    print(nn.pivot(index="letter", columns="features", values=["nearest", "deg"]).to_string())


if __name__ == "__main__":
    main()
