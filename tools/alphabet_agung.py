"""Quality report for the agungmrf BISINDO alphabet photos (WiLoR joints -> finger quaternions).

Input : data/cache/alphabet_agungmrf_wilor.npz (signova.wilor_images on the original photos),
        CAPSI letter templates (tools/capsi_letters.py output).
Output: data/virtual_letters/agungmrf_poses.csv  one row per photo: letter, source, hand used,
          mirrored flag, person cluster, q_palm + calibrated q_rel (w,x,y,z) per finger
        reports/alphabet_agungmrf/ summary.csv, capsi_match.png, people_*.jpg

Hand used per photo: right hand if detected (+ the left hand as left_* columns, mirrored to a
right hand, when both are detected); for one-handed letters with only a left hand the
photo is taken as mirrored (or a left-handed signer) and the left hand is mirrored to a right one.

Run: .venv/bin/python tools/alphabet_agung.py
"""

from __future__ import annotations

import argparse
import re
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
from signova.virtual_imu import _q_ref  # noqa: E402

LETTERS = list(string.ascii_uppercase)
ONE_HANDED = set("CEIJLORUVZ")
NAMES = ["palm", *rot.FINGERS]


def source_of(name: str, letter: str) -> str:
    if re.fullmatch(r"image_\d+\.jpe?g", name, re.I):
        return "multi"          # many different people, upper body
    if name.startswith("IMG") and letter == "O":
        return "multi"          # O has no image_N set; its IMG photos are several people
    return "closeup"            # hand close-ups of one person (body/wall/IMG/image-...)


def hand_quats_one(world_cam: np.ndarray, mirror: bool) -> dict[str, np.ndarray]:
    lm = rot.mirror_x(world_cam) if mirror else world_cam
    q_palm, q_rel = rot.hand_quats(rot.camera_to_world(lm)[None])
    q_rel = rot.apply_calibration(q_rel, _q_ref())
    out = {"palm": q_palm[0], **{f: q_rel[f][0] for f in rot.FINGERS}}
    return {k: rot.enforce_w_positive(v[None])[0] for k, v in out.items()}


def mean_quat(q: np.ndarray) -> np.ndarray:
    """Mean of unordered quaternions: signs aligned to the first one (q and -q are the same rotation)."""
    q = np.asarray(q, float)
    q = q * np.where(q @ q[0] < 0, -1.0, 1.0)[:, None]
    for _ in range(3):  # re-align to the running mean
        m = q.sum(0)
        m /= np.linalg.norm(m)
        q = q * np.where(q @ m < 0, -1.0, 1.0)[:, None]
    m = q.sum(0)
    return m / np.linalg.norm(m)


def ang(a, b):
    return np.degrees(rot.quat_angle(rot.quat_mul(rot.quat_inv(a), b)))


def capsi_templates(letters_dir: Path) -> dict[str, dict[str, np.ndarray]]:
    man = pd.read_csv(letters_dir / "_manifest.csv").query("hand == 'right'").set_index("letter")
    out = {}
    for L in LETTERS:
        if L not in man.index or not np.isfinite(man.at[L, "t_hold_csv"]):
            continue
        df = pd.read_csv(letters_dir / f"{L}_right.csv")
        w = df[(df.t - man.at[L, "t_hold_csv"]).abs() <= 0.2]
        out[L] = {}
        for n in NAMES:
            q = rot.enforce_continuity(w[[f"{n}_{c}" for c in "wxyz"]].to_numpy())
            m = q.sum(0)
            out[L][n] = m / np.linalg.norm(m)
    return out


def appearance(img: np.ndarray, boxes: list[tuple[int, int, int, int]]) -> np.ndarray:
    """Clothing/background descriptor with the hands masked out: HSV histogram + 4x4 colour grid."""
    small = cv2.resize(img, (128, 128))
    mask = np.ones((128, 128), np.uint8)
    sy, sx = 128 / img.shape[0], 128 / img.shape[1]
    for x0, y0, x1, y1 in boxes:
        mask[max(0, int(y0 * sy)):int(y1 * sy), max(0, int(x0 * sx)):int(x1 * sx)] = 0
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1, 2], mask, [12, 4, 4], [0, 180, 0, 256, 0, 256]).ravel()
    h /= h.sum() + 1e-9
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32) / 255
    grid = []
    for r in range(4):
        for c in range(4):
            m = mask[r * 32:(r + 1) * 32, c * 32:(c + 1) * 32].astype(bool)
            cell = lab[r * 32:(r + 1) * 32, c * 32:(c + 1) * 32][m]
            grid.append(cell.mean(0) if len(cell) else lab.reshape(-1, 3).mean(0))
    return np.concatenate([np.sqrt(h), 0.5 * np.ravel(grid)])


def assign_people(F: np.ndarray, letters: np.ndarray, k: int, iters: int = 30, seed: int = 0) -> np.ndarray:
    """Group photos into k people, at most one photo per letter per person (constrained k-means)."""
    from scipy.optimize import linear_sum_assignment
    from sklearn.cluster import AgglomerativeClustering

    # init: centroids of the k biggest tight clusters
    lab = AgglomerativeClustering(n_clusters=None, distance_threshold=0.8, linkage="complete").fit_predict(F)
    big = pd.Series(lab).value_counts().index[:k]
    C = np.array([F[lab == c].mean(0) for c in big])
    if len(C) < k:
        rng = np.random.default_rng(seed)
        C = np.vstack([C, F[rng.choice(len(F), k - len(C), replace=False)]])
    out = np.zeros(len(F), int)
    for _ in range(iters):
        prev = out.copy()
        for L in np.unique(letters):
            idx = np.where(letters == L)[0]
            cost = np.linalg.norm(F[idx, None] - C[None], axis=-1)
            r, c = linear_sum_assignment(cost)
            out[idx[r]] = c
        C = np.array([F[out == j].mean(0) if (out == j).any() else C[j] for j in range(k)])
        if (out == prev).all():
            break
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=ROOT / "data/cache/alphabet_agungmrf_wilor.npz")
    ap.add_argument("--images", type=Path, default=ROOT / "data/raw/bisindo_alphabet_agungmrf/images")
    ap.add_argument("--capsi", type=Path, default=ROOT / "data/virtual_capsi/letters")
    ap.add_argument("--out", type=Path, default=ROOT / "data/virtual_letters/agungmrf_poses.csv")
    ap.add_argument("--report", type=Path, default=ROOT / "reports/alphabet_agungmrf")
    ap.add_argument("--people", type=int, default=36, help="number of people in the image_N photos")
    args = ap.parse_args(argv)
    args.report.mkdir(parents=True, exist_ok=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)

    d = np.load(args.cache)
    tmpl = capsi_templates(args.capsi)
    rows, feats = [], []
    for i, p in enumerate(d["path"]):
        p = str(p)
        split, L, name = Path(p).parts[-3], Path(p).parts[-2], Path(p).name
        right, left = bool(d["present"][i, 0]), bool(d["present"][i, 1])
        r = {"path": p, "split": split, "letter": L, "source": source_of(name, L),
             "right": right, "left": left, "hand_used": "", "mirrored": False}
        if right:
            q = hand_quats_one(d["world"][i, 0], mirror=False)
            r["hand_used"] = "right"
        elif left and L in ONE_HANDED:
            q = hand_quats_one(d["world"][i, 1], mirror=True)
            r.update(hand_used="left_mirrored", mirrored=True)
        else:
            q = None
        if q is not None:
            for n in NAMES:
                for k, c in enumerate("wxyz"):
                    r[f"{n}_{c}"] = q[n][k]
        if right and left:
            # second hand of a two-handed letter, mirrored to a right hand (= a mirror-built left glove)
            ql = hand_quats_one(d["world"][i, 1], mirror=True)
            for n in NAMES:
                for k, c in enumerate("wxyz"):
                    r[f"left_{n}_{c}"] = ql[n][k]
            if L in tmpl:
                dist = {T: np.sqrt(np.mean([ang(q[f], tmpl[T][f]) ** 2 for f in rot.FINGERS])) for T in tmpl}
                r["capsi_deg"] = dist[L]
                r["capsi_nearest"] = min(dist, key=dist.get)
                r["capsi_rank"] = sorted(dist, key=dist.get).index(L) + 1
        rows.append(r)
        # appearance descriptor (hands masked) for person clustering
        img = cv2.imread(str(args.images / p))
        W, H = img.shape[1], img.shape[0]
        boxes = []
        for s in (0, 1):
            if d["present"][i, s]:
                xy = d["image"][i, s][:, :2] * [W, H]
                (x0, y0), (x1, y1) = xy.min(0), xy.max(0)
                pad = 0.25 * max(x1 - x0, y1 - y0)
                boxes.append((int(x0 - pad), int(y0 - pad), int(x1 + pad), int(y1 + pad)))
        feats.append(appearance(img, boxes))
    df = pd.DataFrame(rows)
    feats = np.array(feats)

    # person grouping: the image_N photos look like K people photographed once per letter
    # (N runs 1..36). Constrained k-means: per letter, photos are matched one-to-one to the K
    # person centroids (Hungarian), centroids updated, repeated. O (IMG photos) stays separate.
    people = (df.source == "multi").to_numpy() & (df.letter != "O").to_numpy()
    df["person"] = np.where(df.source == "closeup", "closeup", "o_img")
    labels = assign_people(feats[people], df.letter[people].to_numpy(), args.people)
    df.loc[people, "person"] = [f"p{k + 1:02d}" for k in labels]
    multi = people
    df.to_csv(args.out, index=False, float_format="%.6f")

    # contact sheets, one row per cluster (letters shown on the thumbs)
    groups = list(pd.Series(df.loc[multi, "person"]).value_counts().index)
    per_page = 10
    for pg in range(0, len(groups), per_page):
        sheet = []
        for g in groups[pg:pg + per_page]:
            sub = df[df.person == g].head(14)
            row = []
            for _, s in sub.iterrows():
                im = cv2.resize(cv2.imread(str(args.images / s.path)), (110, 110))
                cv2.putText(im, s.letter, (3, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
                row.append(im)
            row += [np.zeros((110, 110, 3), np.uint8)] * (14 - len(row))
            lbl = np.zeros((110, 90, 3), np.uint8)
            cv2.putText(lbl, g, (4, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            cv2.putText(lbl, f"n={int((df.person == g).sum())}", (4, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        (200, 200, 200), 1)
            sheet.append(np.hstack([lbl] + row))
        cv2.imwrite(str(args.report / f"people_{pg // per_page + 1}.jpg"), np.vstack(sheet))

    # summary per letter
    ok = df.hand_used != ""
    summ = df.groupby("letter").agg(
        n=("path", "size"), n_multi=("source", lambda s: int((s == "multi").sum())),
        usable=("hand_used", lambda s: float((s != "").mean())),
        mirrored=("mirrored", "mean"),
        left_detected=("left", "mean"),
        capsi_top1=("capsi_rank", lambda s: float((s == 1).mean())),
        capsi_top3=("capsi_rank", lambda s: float((s <= 3).mean())),
        capsi_deg_median=("capsi_deg", "median"),
        n_people=("person", lambda s: int(s[s != "closeup"].nunique())),
    ).round(2)
    summ["hands"] = [1 if L in ONE_HANDED else 2 for L in summ.index]
    summ.to_csv(args.report / "summary.csv")

    m = df[ok & df.capsi_deg.notna()]
    fig, ax = plt.subplots(figsize=(12, 4))
    data = [m[m.letter == L].capsi_deg.to_numpy() for L in LETTERS]
    ax.boxplot(data, tick_labels=LETTERS, showfliers=False)
    ax.set_ylabel("RMS finger angle to CAPSI template (deg)")
    ax.set_title("agungmrf photos vs CAPSI letter template (right hand fingers)")
    fig.tight_layout()
    fig.savefig(args.report / "capsi_match.png", dpi=120)
    plt.close(fig)

    # leave-one-person-out nearest-centroid check (fingers, and fingers + palm)
    lopo = []
    P = df[ok & df.person.str.match(r"p\d+")]
    for feat_names, tag in ((list(rot.FINGERS), "fingers"), (NAMES, "fingers_palm")):
        Q = {n: P[[f"{n}_{c}" for c in "wxyz"]].to_numpy() for n in feat_names}
        for person in sorted(P.person.unique()):
            tr, te = (P.person != person).to_numpy(), (P.person == person).to_numpy()
            cents = {}
            for L in LETTERS:
                sel = tr & (P.letter == L).to_numpy()
                if sel.any():
                    cents[L] = {n: mean_quat(Q[n][sel]) for n in feat_names}
            for j in np.where(te)[0]:
                dist = {L: np.sqrt(np.mean([ang(Q[n][j], c[n]) ** 2 for n in feat_names])) for L, c in cents.items()}
                pred = min(dist, key=dist.get)
                lopo.append({"features": tag, "person": person, "letter": P.letter.iloc[j], "pred": pred})
    lopo = pd.DataFrame(lopo)
    lopo["correct"] = lopo.letter == lopo.pred
    lopo.to_csv(args.report / "lopo_nearest_centroid.csv", index=False)
    for tag, g in lopo.groupby("features"):
        one = g[g.letter.isin(ONE_HANDED)]
        print(f"LOPO nearest-centroid [{tag}]: all 26 = {g.correct.mean():.0%}, "
              f"one-handed 10 (pred among 26) = {one.correct.mean():.0%}")
        conf = pd.crosstab(g.letter, g.pred)
        fig, ax = plt.subplots(figsize=(9, 8))
        conf = conf.reindex(index=LETTERS, columns=LETTERS, fill_value=0)
        ax.imshow(conf.to_numpy() / np.maximum(conf.to_numpy().sum(1, keepdims=True), 1), cmap="Blues")
        ax.set_xticks(range(26), LETTERS)
        ax.set_yticks(range(26), LETTERS)
        ax.set_xlabel("predicted")
        ax.set_ylabel("true")
        ax.set_title(f"Leave-one-person-out nearest centroid ({tag}), acc {g.correct.mean():.0%}")
        fig.tight_layout()
        fig.savefig(args.report / f"lopo_confusion_{tag}.png", dpi=110)
        plt.close(fig)
    summ = summ.join(lopo[lopo.features == "fingers"].groupby("letter").correct.mean().rename("lopo_fingers").round(2))
    summ = summ.join(lopo[lopo.features == "fingers_palm"].groupby("letter").correct.mean()
                     .rename("lopo_fingers_palm").round(2))
    summ.to_csv(args.report / "summary.csv")

    print(summ.to_string())
    print(f"\nphotos {len(df)}, usable {ok.mean():.0%}, mirrored {df.mirrored.sum()}, "
          f"person clusters {len(groups)} (multi-person photos {multi.sum()})")
    print("template 1-NN accuracy on usable photos (vs CAPSI, fingers only):",
          f"{(m.capsi_rank == 1).mean():.0%}  one-handed: {(m[m.letter.isin(ONE_HANDED)].capsi_rank == 1).mean():.0%}")


if __name__ == "__main__":
    main()
