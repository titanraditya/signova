"""BISINDO letters as static hand poses: features, glove-like pose augmentation, MLP training.

A pose is q (6, 4) in `rotations.SENSORS` order: q[0] = palm orientation in world W,
q[1:] = calibrated q_rel thumb..pinky (same quantities as the CSV schema / a glove frame).

Features (23): q_rel of the 5 fingers with w >= 0 (20) + the gravity direction ("down") in the
palm sensor frame (3). The palm's heading is left out on purpose: an MPU6050 without
magnetometer drifts in yaw, while the tilt w.r.t. gravity is observable from the accelerometer.

Data (`build_dataset`):
  letters  data/virtual_letters/agungmrf_poses.csv (photos -> WiLoR, tools/alphabet_agung.py);
           folds by person cluster p01..p36; close-ups of the one extra person always train;
           O photos (no person ids) are spread over the folds at random.
  idle     "not a letter": still-ish frames (|gyro| < IDLE_MAX_GYRO) of WL-BISINDO virtual clips
           (word handshapes, hand rising/lowering); fold = WL signer index.

Two-hand set `two26` (all 26 letters + idle, right AND left hand): a sample is q (12, 4) = right
pose (6) + left pose (6), the left hand mirrored to a right one (as a mirror-built left glove would
report it); an absent left hand is stored as zero quaternions. Features (47) = right 23 + left 23
+ left-active flag; the left hand counts as active only when present and not hanging down (fingers
within ~45 deg of straight down = resting; a glove cannot "lose" the hand, so the same rule will tell
a resting left glove from a signing one). Left feature block is zero when inactive.

Training (`--loso` style cross-validation over 5 person folds, then a final model on all data):
    .venv/bin/python -m signova.letters --set one10
    .venv/bin/python -m signova.letters --set all26
    .venv/bin/python -m signova.letters --set two26
Outputs: models/letters/mlp_<set>.pt (+ cv_results.csv), reports/letters/<set>/*.png|csv
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from signova import rotations as rot

ROOT = Path(__file__).resolve().parent.parent
ONE_HANDED = list("CEIJLORUVZ")
ALL = [chr(c) for c in range(ord("A"), ord("Z") + 1)]
N_FEATURES = 23          # one hand
N_FEATURES_TWO = 2 * N_FEATURES + 1
LEFT_HANGING_COS = 0.7   # left palm x-axis (towards the fingers) this close to "down" -> resting
LETTER_SETS = ("one10", "all26", "two26")
IDLE_MAX_GYRO = 1.5      # rad/s: runtime only classifies when the hand is (nearly) still
N_FOLDS = 5


def class_names(letter_set: str) -> list[str]:
    return (ONE_HANDED if letter_set == "one10" else ALL) + ["idle"]


def two_handed(letter_set: str) -> bool:
    return letter_set == "two26"


# --------------------------------------------------------------------------- #
# Features
# --------------------------------------------------------------------------- #


def down_in_palm(q_palm: np.ndarray) -> np.ndarray:
    """(N, 4) palm orientation in W -> (N, 3) unit gravity direction in the palm sensor frame."""
    R = rot.quat_to_matrix(q_palm)                    # columns = sensor axes in W
    return np.einsum("nji,j->ni", R, np.array([0.0, 0.0, -1.0]))


def pose_features(q: np.ndarray) -> np.ndarray:
    """(N, 6, 4) poses -> (N, 23) features."""
    q = rot.quat_normalize(np.asarray(q, float))
    fing = q[:, 1:] * np.where(q[:, 1:, :1] < 0, -1.0, 1.0)
    return np.concatenate([fing.reshape(len(q), 20), down_in_palm(q[:, 0])], axis=1)


def left_present(q: np.ndarray) -> np.ndarray:
    """(N, 12, 4) two-hand poses -> (N,) bool, left hand stored (non-zero quaternions)."""
    return np.linalg.norm(np.asarray(q)[:, 6], axis=-1) > 0.5


def left_active(q: np.ndarray) -> np.ndarray:
    """Left hand present and not hanging down (see module doc)."""
    act = left_present(q)
    if act.any():
        act[act] = down_in_palm(rot.quat_normalize(q[act, 6]))[:, 0] < LEFT_HANGING_COS
    return act


def features(q: np.ndarray) -> np.ndarray:
    """(N, 6, 4) -> (N, 23) one hand; (N, 12, 4) -> (N, 47) two hands."""
    q = np.asarray(q, float)
    if q.shape[1] == 6:
        return pose_features(q)
    act = left_active(q)
    fl = np.zeros((len(q), N_FEATURES))
    if act.any():
        fl[act] = pose_features(q[act, 6:])
    return np.concatenate([pose_features(q[:, :6]), fl, act[:, None].astype(float)], axis=1)


# --------------------------------------------------------------------------- #
# Pose-level augmentation (per-sample versions of augment.py's glove effects)
# --------------------------------------------------------------------------- #


@dataclass
class PoseAugmentConfig:
    mount_deg: float = 15.0       # sensor mounting offset per sensor (palm tilt + fingers)
    calib_deg: float = 8.0        # calibration-pose error per finger
    yaw_offset_deg: float = 10.0  # finger-vs-palm yaw drift since calibration
    noise_deg: float = 1.0        # sensor orientation noise, sigma per axis
    wilor_deg: float = 6.0        # extra per-finger pose error of the photo pipeline, sigma per axis


def _rand_rot(rng, max_deg, shape):
    axis = rng.normal(size=shape + (3,))
    axis /= np.linalg.norm(axis, axis=-1, keepdims=True)
    ang = np.deg2rad(rng.uniform(0.0, max_deg, size=shape + (1,)))
    return rot.quat_from_rotvec(axis * ang)


def _yaw(a):
    a = np.asarray(a, float)
    return rot.quat_from_rotvec(np.stack([np.zeros_like(a), np.zeros_like(a), a], -1))


def augment_poses(q: np.ndarray, rng: np.random.Generator, cfg: PoseAugmentConfig | None = None) -> np.ndarray:
    """Independent random glove-like errors for each pose in (N, 6, 4) (see augment.py)."""
    cfg = cfg or PoseAugmentConfig()
    q = np.array(q, float, copy=True)
    n = len(q)
    if cfg.yaw_offset_deg:
        from signova.augment import _q_ref
        ref = _q_ref()                                                  # (5, 4)
        a = rot.quat_mul(q[:, :1], ref[None])                           # (N, 5, 4)
        d = _yaw(np.deg2rad(rng.uniform(-cfg.yaw_offset_deg, cfg.yaw_offset_deg, (n, 5))))
        err = rot.quat_mul(rot.quat_mul(rot.quat_inv(a), d), a)
        q[:, 1:] = rot.quat_mul(err, q[:, 1:])
    if cfg.calib_deg:
        eps = _rand_rot(rng, cfg.calib_deg, (n, 5))
        q[:, 1:] = rot.quat_mul(rot.quat_inv(eps), q[:, 1:])
    if cfg.mount_deg:
        m = _rand_rot(rng, cfg.mount_deg, (n, 6))
        q[:, 0] = rot.quat_mul(q[:, 0], m[:, 0])
        q[:, 1:] = rot.quat_mul(rot.quat_mul(rot.quat_inv(m[:, 1:]), q[:, 1:]), m[:, 1:])
    if cfg.wilor_deg:
        q[:, 1:] = rot.quat_mul(q[:, 1:], rot.quat_from_rotvec(rng.normal(0, np.deg2rad(cfg.wilor_deg), (n, 5, 3))))
    if cfg.noise_deg:
        q = rot.quat_mul(q, rot.quat_from_rotvec(rng.normal(0, np.deg2rad(cfg.noise_deg), (n, 6, 3))))
    return rot.quat_normalize(q)


def augment_any(q: np.ndarray, rng: np.random.Generator, cfg: PoseAugmentConfig | None = None) -> np.ndarray:
    """`augment_poses` for one-hand (N, 6, 4) or two-hand (N, 12, 4) poses (hands independent,
    an absent left hand stays absent)."""
    if q.shape[1] == 6:
        return augment_poses(q, rng, cfg)
    out = np.array(q, float, copy=True)
    out[:, :6] = augment_poses(q[:, :6], rng, cfg)
    m = left_present(q)
    if m.any():
        out[m, 6:] = augment_poses(q[m, 6:], rng, cfg)
    return out


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #


def _quats(df: pd.DataFrame, prefix: str = "") -> np.ndarray:
    return np.stack([df[[f"{prefix}{s}_{c}" for c in "wxyz"]].to_numpy() for s in rot.SENSORS], axis=1)


def _quats_two(df: pd.DataFrame) -> np.ndarray:
    """Right + left (zeros where the photo has no left hand) -> (N, 12, 4)."""
    left = np.nan_to_num(_quats(df, "left_"), nan=0.0) if "left_palm_w" in df else np.zeros((len(df), 6, 4))
    return np.concatenate([_quats(df), left], axis=1)


def load_letter_photos(path: Path, letter_set: str, seed: int = 0) -> pd.DataFrame:
    df = pd.read_csv(path)
    df = df[(df.hand_used.fillna("") != "") & df.letter.isin(class_names(letter_set)[:-1])].copy()
    rng = np.random.default_rng(seed)
    persons = sorted(p for p in df.person.unique() if str(p).startswith("p"))
    # balanced person folds (sizes differ): greedy by photo count
    sizes = df[df.person.isin(persons)].person.value_counts()
    load, fold_of = np.zeros(N_FOLDS), {}
    for p in sizes.index:
        k = int(np.argmin(load))
        fold_of[p] = k
        load[k] += sizes[p]
    df["fold"] = df.person.map(fold_of)
    df.loc[df.person == "closeup", "fold"] = -1                       # always train
    o = df.person == "o_img"
    df.loc[o, "fold"] = rng.integers(0, N_FOLDS, o.sum())
    df["fold"] = df.fold.astype(int)
    return df


def load_idle_frames(virtual_dir: Path, per_clip: int = 6, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Still-ish frames of WL-BISINDO virtual clips -> (q (M, 6, 4), fold (M,) = signer index)."""
    man = pd.read_csv(virtual_dir / "_manifest.csv")
    man = man[man.quality != "bad"]
    rng = np.random.default_rng(seed)
    qs, folds = [], []
    for _, r in man.iterrows():
        df = pd.read_csv(virtual_dir / f"{r['clip']}.csv")
        still = np.linalg.norm(df[["gyro_x", "gyro_y", "gyro_z"]].to_numpy(), axis=1) < IDLE_MAX_GYRO
        idx = np.where(still)[0]
        if not len(idx):
            continue
        pick = rng.choice(idx, min(per_clip, len(idx)), replace=False)
        qs.append(_quats(df.iloc[pick]))
        folds.append(np.full(len(pick), int(str(r.signer).replace("signer", "")) % N_FOLDS))
    return np.concatenate(qs), np.concatenate(folds)


def build_dataset(letter_set: str, photos: Path, virtual_dir: Path, seed: int = 0) -> dict:
    cls = class_names(letter_set)
    ph = load_letter_photos(photos, letter_set, seed)
    q_idle, f_idle = load_idle_frames(virtual_dir, seed=seed)
    if two_handed(letter_set):
        qp = _quats_two(ph)
        need_left = ~ph.letter.isin(ONE_HANDED).to_numpy()
        keep = ~need_left | left_present(qp)          # two-handed letter photos need both hands
        ph, qp = ph[keep], qp[keep]
        # idle: half of the frames get an active left hand (from photos of the same fold, so a
        # test fold never sees training people), so "left hand raised" alone never means a letter
        rng = np.random.default_rng(seed + 7)
        ql_idle = np.zeros_like(q_idle)
        pool_q = qp[left_present(qp) & (ph.fold.to_numpy() >= 0)]
        pool_f = ph.fold.to_numpy()[left_present(qp) & (ph.fold.to_numpy() >= 0)]
        for k in np.unique(f_idle):
            idx = np.where((f_idle == k) & (rng.random(len(f_idle)) < 0.5))[0]
            src = np.where(pool_f == k)[0]
            if len(idx) and len(src):
                ql_idle[idx] = pool_q[rng.choice(src, len(idx)), 6:]
        q = np.concatenate([qp, np.concatenate([q_idle, ql_idle], axis=1)])
    else:
        q = np.concatenate([_quats(ph), q_idle])
    y = np.concatenate([ph.letter.map(cls.index).to_numpy(), np.full(len(q_idle), len(cls) - 1)])
    fold = np.concatenate([ph.fold.to_numpy(), f_idle])
    # idle frames grouped per WL signer, so a validation split never takes all of them
    group = np.concatenate([ph.person.astype(str).to_numpy(), np.char.add("wl_signer", f_idle.astype(str))])
    return {"q": q, "y": y.astype(int), "fold": fold.astype(int), "group": group, "classes": cls}


# --------------------------------------------------------------------------- #
# Model & training
# --------------------------------------------------------------------------- #


def make_mlp(n_in: int, n_out: int, hidden: int = 128, dropout: float = 0.2):
    import torch.nn as nn
    return nn.Sequential(nn.Linear(n_in, hidden), nn.ReLU(), nn.Dropout(dropout),
                         nn.Linear(hidden, hidden), nn.ReLU(), nn.Dropout(dropout),
                         nn.Linear(hidden, n_out))


@dataclass
class TrainConfig:
    epochs: int = 300
    patience: int = 40
    lr: float = 1e-3
    weight_decay: float = 1e-3
    per_class: int = 300          # samples per letter class per epoch (with replacement)
    idle_factor: float = 3.0      # idle draws per epoch = idle_factor * per_class
    batch: int = 256
    label_smoothing: float = 0.05
    val_frac: float = 0.15


def _balanced_epoch(y, n_cls, rng, cfg: TrainConfig):
    idx = []
    for c in range(n_cls):
        pool = np.where(y == c)[0]
        if len(pool):
            k = int(cfg.per_class * (cfg.idle_factor if c == n_cls - 1 else 1))
            idx.append(rng.choice(pool, k, replace=True))
    idx = np.concatenate(idx)
    rng.shuffle(idx)
    return idx


def train_model(q, y, n_cls, rng, cfg: TrainConfig, aug: PoseAugmentConfig, groups=None, log=None):
    """Train on (q, y) with on-the-fly augmentation; early stopping on a person-held-out val split."""
    import torch
    import torch.nn.functional as F

    # validation split by group (person), so early stopping does not reward memorising people
    groups = np.asarray(groups) if groups is not None else np.arange(len(y)).astype(str)
    ug = np.array(sorted(set(groups)))
    for _ in range(100):  # every class must keep training samples
        val_g = set(rng.choice(ug, max(1, int(round(cfg.val_frac * len(ug)))), replace=False))
        val = np.array([g in val_g for g in groups])
        if val.any() and set(y[~val]) == set(y):
            break
    else:
        val = rng.random(len(y)) < cfg.val_frac
    tr = ~val
    feats_tr0 = features(q[tr])
    mean, std = feats_tr0.mean(0), feats_tr0.std(0) + 1e-6
    q_val = augment_any(q[val], np.random.default_rng(123), aug)
    x_val = torch.tensor((features(q_val) - mean) / std, dtype=torch.float32)
    y_val = torch.tensor(y[val])

    model = make_mlp(feats_tr0.shape[1], n_cls)
    opt = torch.optim.AdamW(model.parameters(), lr=cfg.lr, weight_decay=cfg.weight_decay)
    best, best_state, bad = -1.0, None, 0
    qt, yt = q[tr], y[tr]
    for ep in range(cfg.epochs):
        model.train()
        idx = _balanced_epoch(yt, n_cls, rng, cfg)
        x = torch.tensor((features(augment_any(qt[idx], rng, aug)) - mean) / std, dtype=torch.float32)
        yy = torch.tensor(yt[idx])
        for s in range(0, len(idx), cfg.batch):
            opt.zero_grad()
            loss = F.cross_entropy(model(x[s:s + cfg.batch]), yy[s:s + cfg.batch],
                                   label_smoothing=cfg.label_smoothing)
            loss.backward()
            opt.step()
        model.eval()
        with torch.no_grad():
            pred = model(x_val).argmax(1)
        # balanced accuracy on validation (idle is plentiful)
        accs = [(pred[y_val == c] == c).float().mean().item() for c in range(n_cls) if (y_val == c).any()]
        acc = float(np.mean(accs))
        if acc > best + 1e-4:
            best, bad = acc, 0
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
        if log and ep % 25 == 0:
            log(f"    epoch {ep:3d} loss {loss.item():.3f} val bal-acc {acc:.3f}")
        if bad >= cfg.patience:
            break
    model.load_state_dict(best_state)
    model.eval()
    return model, mean, std, best


def predict(model, q, mean, std, aug: PoseAugmentConfig | None = None, seed: int = 0) -> np.ndarray:
    """Class probabilities (N, C); with `aug`, the poses are first given glove-like errors."""
    import torch
    if aug is not None:
        q = augment_any(q, np.random.default_rng(seed), aug)
    x = torch.tensor((features(q) - mean) / std, dtype=torch.float32)
    with torch.no_grad():
        return torch.softmax(model(x), 1).numpy()


# --------------------------------------------------------------------------- #
# Cross-validation + final model
# --------------------------------------------------------------------------- #


def _plot_confusion(conf: pd.DataFrame, title: str, path: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    m = conf.to_numpy().astype(float)
    m = m / np.maximum(m.sum(1, keepdims=True), 1)
    n = len(conf)
    fig, ax = plt.subplots(figsize=(0.35 * n + 3, 0.35 * n + 2.5))
    ax.imshow(m, cmap="Blues", vmin=0, vmax=1)
    ax.set_xticks(range(n), conf.columns, rotation=90)
    ax.set_yticks(range(n), conf.index)
    if n <= 12:
        for i in range(n):
            for j in range(n):
                if m[i, j] >= 0.01:
                    ax.text(j, i, f"{m[i, j]:.2f}", ha="center", va="center", fontsize=7,
                            color="white" if m[i, j] > 0.5 else "black")
    ax.set_xlabel("predicted")
    ax.set_ylabel("true")
    ax.set_title(title, fontsize=9)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def summarize(y, p, classes) -> dict:
    idle = len(classes) - 1
    pred = p.argmax(1)
    let = y != idle
    return {
        "letter_acc": float((pred[let] == y[let]).mean()),          # among letter samples (any output)
        "letter_acc_no_idle": float((p[let][:, :idle].argmax(1) == y[let]).mean()),
        "letter_as_idle": float((pred[let] == idle).mean()),
        "idle_recall": float((pred[~let] == idle).mean()) if (~let).any() else np.nan,
        "idle_as_letter": float((pred[~let] != idle).mean()) if (~let).any() else np.nan,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", choices=LETTER_SETS, default="one10")
    ap.add_argument("--photos", type=Path, default=ROOT / "data/virtual_letters/agungmrf_poses.csv")
    ap.add_argument("--virtual", type=Path, default=ROOT / "data/virtual")
    ap.add_argument("--models", type=Path, default=ROOT / "models/letters")
    ap.add_argument("--reports", type=Path, default=ROOT / "reports/letters")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--threads", type=int, default=2, help="torch CPU threads (laptop runs hot)")
    ap.add_argument("--no-final", action="store_true", help="skip the final all-data model")
    args = ap.parse_args(argv)

    import torch
    torch.set_num_threads(args.threads)
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    cfg, aug = TrainConfig(), PoseAugmentConfig()
    rep = args.reports / args.set
    rep.mkdir(parents=True, exist_ok=True)
    args.models.mkdir(parents=True, exist_ok=True)

    d = build_dataset(args.set, args.photos, args.virtual, args.seed)
    cls, q, y, fold, group = d["classes"], d["q"], d["y"], d["fold"], d["group"]
    n_cls = len(cls)
    print(f"set {args.set}: {n_cls} classes, {len(y)} samples "
          f"({(y < n_cls - 1).sum()} letter photos, {(y == n_cls - 1).sum()} idle frames)")

    rows, all_y, all_p, all_pn = [], [], [], []
    for k in range(N_FOLDS):
        te, tr = fold == k, fold != k
        print(f"fold {k}: train {tr.sum()}, test {te.sum()} "
              f"(people {sorted(g for g in set(group[te]) if not g.startswith('wl_'))})", flush=True)
        model, mean, std, val = train_model(q[tr], y[tr], n_cls, rng, cfg, aug, groups=group[tr], log=print)
        p_clean = predict(model, q[te], mean, std)
        p_noisy = predict(model, q[te], mean, std, aug=aug, seed=1000 + k)
        for tag, p in (("clean", p_clean), ("glove_noise", p_noisy)):
            rows.append({"fold": k, "test": tag, "val_bal_acc": val, **summarize(y[te], p, cls)})
        all_y.append(y[te])
        all_p.append(p_clean)
        all_pn.append(p_noisy)
        print("   ", {k2: round(v, 3) for k2, v in rows[-2].items() if isinstance(v, float)})
        print("   ", {k2: round(v, 3) for k2, v in rows[-1].items() if isinstance(v, float)}, flush=True)
    res = pd.DataFrame(rows)
    res.to_csv(rep / "cv_results.csv", index=False)
    Y, P, PN = np.concatenate(all_y), np.concatenate(all_p), np.concatenate(all_pn)
    summary = {tag: summarize(Y, p, cls) for tag, p in (("clean", P), ("glove_noise", PN))}
    per_class = pd.DataFrame({
        "class": cls,
        "n_test": [int((Y == c).sum()) for c in range(n_cls)],
        "recall_clean": [float((P[Y == c].argmax(1) == c).mean()) for c in range(n_cls)],
        "recall_glove_noise": [float((PN[Y == c].argmax(1) == c).mean()) for c in range(n_cls)],
    }).round(3)
    per_class.to_csv(rep / "per_class.csv", index=False)
    for tag, p in (("clean", P), ("glove_noise", PN)):
        conf = pd.crosstab(pd.Series(np.array(cls)[Y], name="true"), pd.Series(np.array(cls)[p.argmax(1)], name="pred"))
        conf = conf.reindex(index=cls, columns=cls, fill_value=0)
        conf.to_csv(rep / f"confusion_{tag}.csv")
        s = summary[tag]
        _plot_confusion(conf, f"letters {args.set}, person-held-out 5-fold, {tag}\n"
                        f"letter acc {s['letter_acc']:.3f}, idle recall {s['idle_recall']:.3f}",
                        rep / f"confusion_{tag}.png")
    (rep / "summary.json").write_text(json.dumps(summary, indent=1))
    print("\nper class:\n" + per_class.to_string(index=False))
    print("summary:", json.dumps({t: {k: round(v, 3) for k, v in s.items()} for t, s in summary.items()}, indent=1))

    if not args.no_final:
        print("final model on all data ...", flush=True)
        model, mean, std, val = train_model(q, y, n_cls, rng, cfg, aug, groups=group, log=print)
        torch.save({"state_dict": model.state_dict(), "classes": cls, "mean": mean, "std": std,
                    "features": "q_rel thumb..pinky (w>=0, 20) + down vector in palm frame (3)"
                                + (" | same for the mirrored left hand (23, zero if inactive) + left-active flag"
                                   if two_handed(args.set) else ""),
                    "hands": 2 if two_handed(args.set) else 1,
                    "arch": "mlp", "hidden": 128, "train_cfg": asdict(cfg), "aug_cfg": asdict(aug),
                    "cv_summary": summary}, args.models / f"mlp_{args.set}.pt")
        print(f"saved {args.models / f'mlp_{args.set}.pt'}")


if __name__ == "__main__":
    main()
