"""Fine-tune the letter model on glove recordings (Phase 5, letters first).

    .venv/bin/python -m signova.letters_finetune                    # right watch: one10 (10 one-hand letters)
    .venv/bin/python -m signova.letters_finetune --set two26        # both watches: all 26 letters
    .venv/bin/python -m signova.letters_finetune --no-final         # evaluation only

two26 uses every glove clip: clips recorded with the right watch only count as "left hand absent", which is what
a one-hand letter is for the two-hand model.

Data: glove hold windows from data/glove/letters (tools/recorder.py; `glove_data.load_letter_glove`: mean pose of
every still 0.3 s window, as the runtime classifies) + the original training data (photo poses + WL idle frames,
`letters.build_dataset`), mixed in at `--virtual-mix` of each epoch so the model keeps what it learned there.

Evaluation (held-out glove data): folds = recording sessions (>= 2 sessions), else the clips of each letter dealt
round-robin into 3 folds (same session -> optimistic). Compared:
  base      the current model, unchanged
  finetune  base weights + normalisation, lr 1e-4 (optionally first layer frozen)
  scratch   same data mix, random initialisation, lr 1e-3
Scores per hold window and per clip (majority of its windows).

Outputs (old models are never touched): models/letters_glove/mlp_<set>_ft_<stamp>.pt + copy mlp_<set>_ft.pt
(same checkpoint format as models/letters, loads in realtime.LetterModel); reports/letters_glove/<stamp>/.
"""

from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from signova import glove_data as gd
from signova import letters as lt

ROOT = Path(__file__).resolve().parent.parent

# glove poses are real sensor data already: only small extra errors (re-mounting, calibration, drift, noise)
GLOVE_AUG = lt.PoseAugmentConfig(mount_deg=6.0, calib_deg=5.0, yaw_offset_deg=6.0, noise_deg=1.0, wilor_deg=0.0)


@dataclass
class FTConfig:
    epochs: int = 60
    lr: float = 1e-4
    weight_decay: float = 1e-3
    per_class: int = 300           # glove draws per class per epoch
    virtual_mix: float = 0.3       # share of each epoch from the original training data
    batch: int = 256
    label_smoothing: float = 0.05
    freeze_first: bool = False
    left_rest_p: float = 0.5       # two26: share of one-hand glove windows given a real resting left hand


def load_base(path: Path):
    from signova.realtime import _torch_load
    ck = _torch_load(path)
    model = lt.make_mlp(len(ck["mean"]), len(ck["classes"]), hidden=ck.get("hidden", 128))
    model.load_state_dict(ck["state_dict"])
    model.eval()
    return ck, model


def _draw(y, n_cls, per_class, rng, idle_factor=1.0):
    idx = []
    for c in range(n_cls):
        pool = np.where(y == c)[0]
        if len(pool):
            k = int(per_class * (idle_factor if c == n_cls - 1 else 1))
            idx.append(rng.choice(pool, k, replace=True))
    return np.concatenate(idx) if idx else np.zeros(0, int)


def with_left_rest(q: np.ndarray, y: np.ndarray, one_hand, pool: np.ndarray, p: float, rng) -> np.ndarray:
    """Copy of two-hand poses q (N, 12, 4) where windows of a one-hand letter recorded WITHOUT a left hand get, with
    probability p, a real resting left hand from `pool` (P, 6, 4). With two watches the left hand is always seen,
    and resting on the lap / table it counts as active (not hanging): without this the model reads one-hand letters
    as two-hand ones (2026-12-16: one-hand letters 100% -> 42% with the user's resting left hand)."""
    out = q.copy()
    if not len(pool) or q.shape[1] != 12:
        return out
    cand = np.isin(y, list(one_hand)) & np.all(q[:, 6:] == 0.0, axis=(1, 2))
    pick = cand & (rng.random(len(y)) < p)
    out[pick, 6:] = pool[rng.integers(0, len(pool), pick.sum())]
    return out


def left_rest_pool(q: np.ndarray, labels) -> np.ndarray:
    """Resting left-hand poses = left hand of glove idle windows that recorded one (two watches)."""
    m = (np.asarray(labels) == "idle") & ~np.all(q[:, 6:] == 0.0, axis=(1, 2)) if q.shape[1] == 12 else np.zeros(len(q), bool)
    return q[m, 6:] if m.any() else np.zeros((0, 6, 4))


def fit(model, mean, std, qg, yg, qv, yv, n_cls, cfg: FTConfig, rng, log=None, one_hand=(), left_pool=None):
    """Train `model` in place on glove (qg, yg) + original data (qv, yv) with fixed normalisation.
    `left_pool`: resting left hands mixed into one-hand glove windows (`with_left_rest`, p = cfg.left_rest_p)."""
    import torch
    import torch.nn.functional as F
    if cfg.freeze_first:
        for p in model[0].parameters():
            p.requires_grad = False
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=cfg.lr,
                            weight_decay=cfg.weight_decay)
    vaug = lt.PoseAugmentConfig()
    n_v = int(round(cfg.per_class * cfg.virtual_mix / max(1e-6, 1 - cfg.virtual_mix)))
    for ep in range(cfg.epochs):
        model.train()
        ig = _draw(yg, n_cls, cfg.per_class, rng)
        iv = _draw(yv, n_cls, n_v, rng, idle_factor=3.0) if n_v else np.zeros(0, int)
        qgi = qg[ig] if left_pool is None else with_left_rest(qg[ig], yg[ig], one_hand, left_pool, cfg.left_rest_p, rng)
        q = np.concatenate([lt.augment_any(qgi, rng, GLOVE_AUG)] +
                           ([lt.augment_any(qv[iv], rng, vaug)] if len(iv) else []))
        y = np.concatenate([yg[ig], yv[iv]])
        perm = rng.permutation(len(y))
        x = torch.tensor((lt.features(q[perm]) - mean) / std, dtype=torch.float32)
        yy = torch.tensor(y[perm])
        for s in range(0, len(yy), cfg.batch):
            opt.zero_grad()
            loss = F.cross_entropy(model(x[s:s + cfg.batch]), yy[s:s + cfg.batch], label_smoothing=cfg.label_smoothing)
            loss.backward()
            opt.step()
        if log and ep % 20 == 0:
            log(f"      epoch {ep:3d} loss {loss.item():.3f}")
    model.eval()
    for p in model.parameters():
        p.requires_grad = True
    return model


def make_folds(g: dict, min_sessions: int = 2, n_clip_folds: int = 3, mode: str = "auto") -> tuple[np.ndarray, str]:
    """auto: per session if >= min_sessions, else per clip. session / clip: forced. Per clip = the clips of each
    letter dealt round-robin into n_clip_folds (needed when the sessions hold different letters, e.g. a one-hand
    session + a two-hand session: per-session folds would test letters never seen in training)."""
    if mode not in ("auto", "session", "clip"):
        raise ValueError(f"folds mode {mode!r}")
    sessions = sorted(set(g["session"]))
    if mode == "session" or (mode == "auto" and len(sessions) >= min_sessions):
        return np.array([sessions.index(s) for s in g["session"]]), "per sesi"
    clip_fold = {}
    for lab in sorted(set(g["label"])):
        clips = sorted(set(g["clip"][g["label"] == lab]))
        for k, c in enumerate(clips):
            clip_fold[c] = k % n_clip_folds
    return np.array([clip_fold[c] for c in g["clip"]]), "per klip (satu sesi: optimistis)"


def clip_scores(y, pred, clips) -> float:
    df = pd.DataFrame({"y": y, "p": pred, "clip": clips})
    maj = df.groupby("clip").agg(y=("y", "first"), p=("p", lambda s: s.value_counts().index[0]))
    return float((maj.y == maj.p).mean())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", choices=["one10", "two26"], default="one10",
                    help="one10 = right watch, 10 one-hand letters; two26 = both watches, 26 letters")
    ap.add_argument("--base", type=Path, default=None, help="default models/letters/mlp_<set>.pt")
    ap.add_argument("--glove", type=Path, default=gd.GLOVE_DIR)
    ap.add_argument("--photos", type=Path, default=ROOT / "data/virtual_letters/agungmrf_poses.csv")
    ap.add_argument("--virtual", type=Path, default=ROOT / "data/virtual")
    ap.add_argument("--models", type=Path, default=ROOT / "models/letters_glove")
    ap.add_argument("--reports", type=Path, default=ROOT / "reports/letters_glove")
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--scratch-epochs", type=int, default=150)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--virtual-mix", type=float, default=0.3)
    ap.add_argument("--freeze-first", action="store_true", help="freeze the first layer when fine-tuning")
    ap.add_argument("--no-scratch", action="store_true", help="skip the from-scratch comparison")
    ap.add_argument("--no-final", action="store_true", help="evaluation only, no model saved")
    ap.add_argument("--session", action="append", dest="sessions", default=None,
                    help="use only this recording session (repeatable), e.g. p01_20261216_222033")
    ap.add_argument("--exclude-session", action="append", default=[], help="leave this session out (repeatable)")
    ap.add_argument("--folds", choices=["auto", "session", "clip"], default="auto",
                    help="evaluation folds: auto (per session if >= 2 sessions), session, clip (same-session: optimistic)")
    ap.add_argument("--final", choices=["finetune", "scratch", "both"], default="finetune",
                    help="final model(s) to save: fine-tuned from the base (mlp_<set>_ft.pt) and/or trained from scratch on "
                         "the same data (mlp_<set>_scratch.pt)")
    ap.add_argument("--skip-eval", action="store_true", help="no cross-validation, only train and save the final model(s)")
    ap.add_argument("--no-left-rest", action="store_true",
                    help="two26: do not mix resting left hands into one-hand letters (old behaviour)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--threads", type=int, default=2, help="torch CPU threads (laptop runs hot)")
    args = ap.parse_args(argv)

    import torch
    torch.set_num_threads(args.threads)
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    args.base = args.base or ROOT / f"models/letters/mlp_{args.set}.pt"
    two = args.set == "two26"
    ck, _ = load_base(args.base)
    cls = list(ck["classes"])
    n_cls = len(cls)
    n_feat = lt.N_FEATURES_TWO if two else lt.N_FEATURES
    if len(ck["mean"]) != n_feat:
        raise SystemExit(f"base {args.base} tidak cocok dengan --set {args.set}")
    mean, std = np.asarray(ck["mean"]), np.asarray(ck["std"])

    g = gd.load_letter_glove(args.glove, letters=cls[:-1], two_hands=two, sessions=args.sessions,
                             exclude_sessions=args.exclude_session)
    if not len(g["label"]):
        raise SystemExit(f"tidak ada rekaman huruf di {args.glove / 'letters'} (rekam dulu: tools/recorder.py)")
    yg = np.array([cls.index(x) for x in g["label"]])
    qg = g["q"]
    n_clips = pd.Series(g["clip"]).groupby(g["label"]).nunique()
    print(f"glove: {len(yg)} jendela tahan dari {len(set(g['clip']))} klip, {len(set(g['session']))} sesi")
    if two:
        act = lt.left_active(qg)
        print(f"  tangan kiri aktif di {act.mean():.0%} jendela")
    print("  klip per kelas: " + ", ".join(f"{k} {v}" for k, v in n_clips.items()))
    missing = [c for c in cls if c not in n_clips.index]
    if missing:
        print(f"  BELUM direkam: {missing} (kelas ini hanya dari data lama)")

    d = lt.build_dataset(args.set, args.photos, args.virtual, args.seed)
    assert d["classes"] == cls
    qv, yv = d["q"], d["y"]
    print(f"data lama: {len(yv)} sampel (foto + idle WL), campuran {args.virtual_mix:.0%}")

    ft_cfg = FTConfig(epochs=args.epochs, lr=args.lr, virtual_mix=args.virtual_mix, freeze_first=args.freeze_first)
    sc_cfg = FTConfig(epochs=args.scratch_epochs, lr=1e-3, virtual_mix=args.virtual_mix)
    labels_g = np.asarray(g["label"])
    one_idx = [cls.index(c) for c in lt.ONE_HANDED if c in cls] if two else []
    use_rest = two and not args.no_left_rest
    if two:
        print(f"  tangan kiri istirahat (idle dua jam): {len(left_rest_pool(qg, labels_g))} jendela"
              + ("" if use_rest else " (tidak dipakai: --no-left-rest)"))
    fold, fold_kind = make_folds(g, mode=args.folds)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rep = args.reports / f"{args.set}_{stamp}"
    rep.mkdir(parents=True, exist_ok=True)
    methods = ["base", "finetune"] + ([] if args.no_scratch else ["scratch"])
    preds = {m: np.zeros((len(yg), n_cls)) for m in methods}
    # one-hand letters as two watches see them: recorded without a left hand -> test again with a real resting left
    # hand of the TEST fold's idle windows (the hard case the right-only recordings never show)
    rest_te = np.isin(yg, one_idx) & np.all(qg[:, 6:] == 0.0, axis=(1, 2)) if two else np.zeros(len(yg), bool)
    preds_rest = {m: np.full(len(yg), -1) for m in methods}
    print(f"evaluasi {fold_kind}: {len(set(fold))} lipatan" + (" (dilewati: --skip-eval)" if args.skip_eval else ""))
    for k in ([] if args.skip_eval else sorted(set(fold))):
        te, tr = fold == k, fold != k
        print(f"  lipatan {k}: latih {tr.sum()}, uji {te.sum()}", flush=True)
        pool_tr = left_rest_pool(qg[tr], labels_g[tr]) if use_rest else None
        pool_te = left_rest_pool(qg[te], labels_g[te])
        if not len(pool_te):
            pool_te = left_rest_pool(qg, labels_g)          # no idle in this fold: any (slight leak, rest only)
        rk = te & rest_te
        q_rest = with_left_rest(qg[rk], yg[rk], one_idx, pool_te, 1.0, np.random.default_rng(k)) if rk.any() else None
        _, base = load_base(args.base)
        preds["base"][te] = lt.predict(base, qg[te], mean, std)
        if q_rest is not None:                        # before fit(): it trains the base model in place
            preds_rest["base"][rk] = lt.predict(base, q_rest, mean, std).argmax(1)
        models_k = {}
        if not tr.any():
            preds["finetune"][te] = preds["base"][te]
        else:
            ft = fit(base, mean, std, qg[tr], yg[tr], qv, yv, n_cls, ft_cfg, rng, log=print, one_hand=one_idx, left_pool=pool_tr)
            preds["finetune"][te] = lt.predict(ft, qg[te], mean, std)
            models_k["finetune"] = (ft, mean, std)
            if "scratch" in methods:
                f_tr = lt.features(np.concatenate([qg[tr], qv]))
                m_s, s_s = f_tr.mean(0), f_tr.std(0) + 1e-6
                sc = fit(lt.make_mlp(n_feat, n_cls), m_s, s_s, qg[tr], yg[tr], qv, yv, n_cls, sc_cfg, rng,
                         one_hand=one_idx, left_pool=pool_tr)
                preds["scratch"][te] = lt.predict(sc, qg[te], m_s, s_s)
                models_k["scratch"] = (sc, m_s, s_s)
        if q_rest is not None:
            for m, (mdl, mu, sd) in models_k.items():
                preds_rest[m][rk] = lt.predict(mdl, q_rest, mu, sd).argmax(1)

    rows = []
    if not args.skip_eval:
        for m in methods:
            p = preds[m]
            s = lt.summarize(yg, p, cls)
            s["clip_acc"] = clip_scores(yg, p.argmax(1), g["clip"])
            if rest_te.any() and (preds_rest[m][rest_te] >= 0).all():
                s["one_hand_left_rest"] = float((preds_rest[m][rest_te] == yg[rest_te]).mean())
            rows.append({"method": m, **{k: round(v, 3) for k, v in s.items()}})
        res = pd.DataFrame(rows)
        res.to_csv(rep / "results.csv", index=False)
        # per held-out fold (= session with --folds session) and letter group, clip level: the honest view when the
        # sessions hold different letters (a fold without training examples of its letters shows up as such)
        groups = np.where(labels_g == "idle", "idle", np.where(np.isin(labels_g, lt.ONE_HANDED), "satu tangan", "dua tangan"))
        sess_arr = np.asarray(g["session"])
        ps_rows = []
        for k in sorted(set(fold)):
            te = fold == k
            name = ",".join(sorted(set(sess_arr[te]))) if fold_kind == "per sesi" else f"lipatan {k}"
            for grp in ("satu tangan", "dua tangan", "idle"):
                mk = te & (groups == grp)
                if not mk.any():
                    continue
                trained = bool(((fold != k) & (groups == grp)).any())
                r = {"uji": name, "kelompok": grp, "klip": len(set(np.asarray(g["clip"])[mk])), "ada_contoh_latih": trained}
                for m in methods:
                    r[m] = round(clip_scores(yg[mk], preds[m][mk].argmax(1), np.asarray(g["clip"])[mk]), 3)
                ps_rows.append(r)
        per_sess = pd.DataFrame(ps_rows)
        per_sess.to_csv(rep / "per_session.csv", index=False)
        per_class = pd.DataFrame({"class": cls, "n": [int((yg == c).sum()) for c in range(n_cls)],
                                  **{f"recall_{m}": [float((preds[m][yg == c].argmax(1) == c).mean()) if (yg == c).any()
                                                     else np.nan for c in range(n_cls)] for m in methods}}).round(3)
        per_class.to_csv(rep / "per_class.csv", index=False)
        for m in methods:
            conf = pd.crosstab(pd.Series(np.array(cls)[yg], name="true"),
                               pd.Series(np.array(cls)[preds[m].argmax(1)], name="pred"))
            conf = conf.reindex(index=cls, columns=cls, fill_value=0)
            lt._plot_confusion(conf, f"huruf glove, {m}, {fold_kind}\nakurasi huruf {res.set_index('method').loc[m, 'letter_acc']:.3f}",
                               rep / f"confusion_{m}.png")
        print("\nhasil (data glove yang tidak ikut dilatih):")
        print(res.to_string(index=False))
        print("\nper sesi uji & kelompok (akurasi per klip):\n" + per_sess.to_string(index=False))
        print("\nper kelas:\n" + per_class.to_string(index=False))
        if rest_te.any():
            lab_rest = np.array(cls)[yg[rest_te]]
            tab = pd.DataFrame({m: pd.Series(preds_rest[m][rest_te] == yg[rest_te]).groupby(lab_rest).mean()
                                for m in methods if (preds_rest[m][rest_te] >= 0).all()}).round(3)
            tab.to_csv(rep / "one_hand_left_rest.csv")
            print("\nhuruf satu tangan dengan tangan kiri ISTIRAHAT (dua jam):\n" + tab.T.to_string())
    meta = {"set": args.set, "base": str(args.base), "folds": fold_kind, "n_windows": int(len(yg)), "n_clips": int(len(set(g["clip"]))),
            "sessions": sorted(set(g["session"])), "excluded_sessions": args.exclude_session, "left_rest": bool(use_rest), "ft_cfg": asdict(ft_cfg), "results": rows}

    if not args.no_final:
        args.models.mkdir(parents=True, exist_ok=True)
        common = {"classes": cls, "features": ck.get("features"), "hands": 2 if two else 1, "arch": "mlp",
                  "hidden": ck.get("hidden", 128), "base": str(args.base), "glove_sessions": sorted(set(g["session"])),
                  "excluded_sessions": args.exclude_session, "eval": rows}
        pool_all = left_rest_pool(qg, labels_g) if use_rest else None
        saved = []
        if args.final in ("finetune", "both"):
            print("\nmodel akhir (fine-tune) dari semua data glove ...", flush=True)
            _, base = load_base(args.base)
            ft = fit(base, mean, std, qg, yg, qv, yv, n_cls, ft_cfg, rng, log=print, one_hand=one_idx, left_pool=pool_all)
            out = args.models / f"mlp_{args.set}_ft_{stamp}.pt"
            torch.save({"state_dict": ft.state_dict(), "mean": mean, "std": std, "ft_cfg": asdict(ft_cfg),
                        "method": "finetune", **common}, out)
            shutil.copy(out, args.models / f"mlp_{args.set}_ft.pt")
            saved.append((out, args.models / f"mlp_{args.set}_ft.pt"))
        if args.final in ("scratch", "both"):
            print("\nmodel akhir (dari nol) dari semua data glove ...", flush=True)
            f_all = lt.features(np.concatenate([qg, qv]))
            m_s, s_s = f_all.mean(0), f_all.std(0) + 1e-6
            sc = fit(lt.make_mlp(n_feat, n_cls), m_s, s_s, qg, yg, qv, yv, n_cls, sc_cfg, rng, log=print,
                     one_hand=one_idx, left_pool=pool_all)
            out = args.models / f"mlp_{args.set}_scratch_{stamp}.pt"
            torch.save({"state_dict": sc.state_dict(), "mean": m_s, "std": s_s, "ft_cfg": asdict(sc_cfg),
                        "method": "scratch", **common}, out)
            shutil.copy(out, args.models / f"mlp_{args.set}_scratch.pt")
            saved.append((out, args.models / f"mlp_{args.set}_scratch.pt"))
        meta["model"] = [str(o) for o, _ in saved]
        for o, c in saved:
            print(f"tersimpan {o} (+ salinan {c})")
    (rep / "summary.json").write_text(json.dumps(meta, indent=1, default=str))
    print(f"laporan: {rep}")


if __name__ == "__main__":
    main()
