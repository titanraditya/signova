"""Phase 3 data pipeline: virtual-IMU CSV clips -> fixed-length (64, F) model windows.

* Classes: the 32 WL-BISINDO glosses + `idle`. The active sign span of a clip
  (`t_sign_start`..`t_sign_end` in `_manifest.csv`) is the word example; the parts before / after it
  (hand rising from / dropping to rest), when at least `IDLE_MIN_S` long, are `idle` examples.
* Clips with manifest `quality == "bad"` are dropped.
* Window: the span is slerped (quaternions) / linearly interpolated (gyro, acc) onto `NUM_FRAMES`
  equally spaced samples. Training: span jitter + `augment.augment` (Phase 2) on the 50 Hz crop
  first, then resampled.
* Features per frame (27 or 30, CLAUDE.md): q_palm(4) + q_rel thumb..pinky (20) + gyro_palm(3)
  [+ acc_palm(3)], every quaternion with w >= 0.
* Split per signer: one test signer held out, validation = stratified `val_frac` of the clips of the
  other signers.
"""

from __future__ import annotations

import pickle
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from scipy.spatial.transform import Slerp

from signova import augment as aug
from signova import rotations as rot
from signova import wl_bisindo as wl

NUM_FRAMES = 64
FS = 50.0
WL_CLASSES = list(wl.GLOSSES) + ["idle"]
CLASSES = list(WL_CLASSES)          # active class list (see `set_classes`), idle always last
IDLE_CLASS = len(CLASSES) - 1
IDLE_MIN_S = 0.2        # shorter rest / transition parts are not used as idle examples
SPAN_JITTER_S = 0.1     # training: each end of a word span moves by up to this much
MIN_SPAN_S = 0.2
FEATURE_SETS = (27, 30)
SIGNERS = [f"signer{i}" for i in range(5)]

# "BISINDO 40 Kata" (Kaggle, one signer `kata40`): extra training data (approved 2026-12-07: only the
# good part). Words whose sign form differs from the WL variant are left out; words shared with WL map
# onto the WL gloss (`gloss_wl` in its manifest). Every 5th sample of each word is a fixed hold-out.
KATA40_DIR = "data/virtual_40kata"
KATA40_EXCLUDE = ("Apa", "Bagaimana", "Dimana", "Terima Kasih")


def set_classes(classes) -> None:
    """Switch the module-wide class list (e.g. to a checkpoint's `classes`). Idle must be last."""
    global CLASSES, IDLE_CLASS
    classes = list(classes)
    if classes[-1] != "idle" or len(set(classes)) != len(classes):
        raise ValueError("classes must be unique with 'idle' last")
    CLASSES[:] = classes
    IDLE_CLASS = len(CLASSES) - 1


def manifest_glosses(m: pd.DataFrame) -> pd.Series:
    """Gloss per manifest row: WL `gloss`, else `gloss_wl` (40 Kata word shared with WL), else `word`."""
    if "gloss" in m:
        return m["gloss"]
    g = m["word"].astype(str)
    if "gloss_wl" in m:
        g = m["gloss_wl"].where(m["gloss_wl"].notna() & (m["gloss_wl"].astype(str) != ""), g)
    return g.astype(str)


def combined_classes(extra_dirs=(KATA40_DIR,), exclude_words=KATA40_EXCLUDE) -> list[str]:
    """WL glosses (same indices as before) + new words of the extra datasets (sorted) + idle."""
    new = set()
    for d in extra_dirs:
        m = pd.read_csv(Path(d) / "_manifest.csv")
        keep = ~m["word"].isin(exclude_words) if "word" in m else np.ones(len(m), bool)
        new |= set(manifest_glosses(m)[keep])
    return list(wl.GLOSSES) + sorted(new - set(wl.GLOSSES)) + ["idle"]


def is_holdout(clip_name: str) -> bool:
    """Fixed test clips of a single-signer extra dataset (`<Word>__NNN`, NNN % 5 == 0)."""
    if "__" not in clip_name:
        return False
    num = clip_name.rsplit("__", 1)[1]
    return num.isdigit() and int(num) % 5 == 0


def feature_names(n_features: int) -> list[str]:
    _check_n(n_features)
    names = [f"{s}_{c}" for s in rot.SENSORS for c in "wxyz"] + ["gyro_x", "gyro_y", "gyro_z"]
    return names + (["acc_x", "acc_y", "acc_z"] if n_features == 30 else [])


def _check_n(n_features):
    if n_features not in FEATURE_SETS:
        raise ValueError(f"n_features must be one of {FEATURE_SETS}, got {n_features}")


# --------------------------------------------------------------------------- #
# Clips
# --------------------------------------------------------------------------- #


@dataclass
class Clip:
    name: str
    signer: str
    label: int
    t: np.ndarray       # (T,) s, starts at 0
    q: np.ndarray       # (T, 6, 4) palm (world) + calibrated q_rel thumb..pinky
    gyro: np.ndarray    # (T, 3) rad/s
    acc: np.ndarray     # (T, 3) m/s²
    sign_span: tuple    # (t0, t1) active sign span, CSV time
    quality: str = "ok"


def load_clips(virtual_dir="data/virtual", qualities=("ok", "warn"), cache: str | Path | None = "auto",
               exclude_words=()) -> list[Clip]:
    """Read every clip listed in `_manifest.csv` with an accepted quality. The parsed clips are cached
    as a pickle (invalidated when the manifest or the class list changes).

    A WL manifest carries `label_id` / `signer`; an extra dataset (40 Kata) has `word` (+ `gloss_wl`):
    its label is the gloss' index in the active `CLASSES`, its signer comes from the CSV, and rows whose
    `word` is in `exclude_words` are skipped."""
    virtual_dir = Path(virtual_dir)
    manifest = virtual_dir / "_manifest.csv"
    if cache == "auto":
        cache = virtual_dir.parent / "cache" / f"phase3_{virtual_dir.name}.pkl"
    stamp = manifest.stat().st_mtime_ns
    with open(manifest) as f:
        by_gloss = "label_id" not in f.readline().strip().split(",")
    if by_gloss:   # labels depend on the class list -> part of the cache key
        stamp = (stamp, tuple(CLASSES), tuple(sorted(exclude_words)))
    clips = None
    if cache is not None and Path(cache).exists():
        with open(cache, "rb") as f:
            saved = pickle.load(f)
        if saved.get("stamp") == stamp:
            clips = saved["clips"]
    if clips is None:
        m = pd.read_csv(manifest)
        if "label_id" not in m:
            m = m[~m["word"].isin(exclude_words)].copy()
            g = manifest_glosses(m)
            missing = sorted(set(g) - set(CLASSES))
            if missing:
                raise ValueError(f"glosses not in CLASSES: {missing} (call set_classes first)")
            m["label_id"] = [CLASSES.index(x) for x in g]
        clips = []
        for r in m.itertuples(index=False):
            df = pd.read_csv(virtual_dir / f"{r.clip}.csv")
            signer = getattr(r, "signer", None) or str(df["signer"].iloc[0])
            t, q, gyro, acc = aug.clip_arrays(df)
            t_end = float(t[-1])
            s0 = float(r.t_sign_start) if np.isfinite(r.t_sign_start) else 0.0
            s1 = float(r.t_sign_end) if np.isfinite(r.t_sign_end) else t_end
            clips.append(Clip(r.clip, signer, int(r.label_id), t, q, gyro, np.nan_to_num(acc),
                              (max(0.0, s0), min(t_end, s1)), r.quality))
        if cache is not None:
            Path(cache).parent.mkdir(parents=True, exist_ok=True)
            with open(cache, "wb") as f:
                pickle.dump({"stamp": stamp, "clips": clips}, f)
    return [c for c in clips if c.quality in qualities]


def idle_spans(clip: Clip, min_s: float = IDLE_MIN_S) -> list[tuple]:
    """Parts of the clip outside the active sign span that are at least `min_s` long."""
    t_end = float(clip.t[-1])
    s0, s1 = clip.sign_span
    out = []
    if s0 - 0.0 >= min_s - 1e-9:
        out.append((0.0, float(s0)))
    if t_end - s1 >= min_s - 1e-9:
        out.append((float(s1), t_end))
    return out


@dataclass(frozen=True)
class Item:
    clip: int      # index into the clip list
    cls: int       # class index (IDLE_CLASS for idle)
    span: tuple    # (t0, t1)


def build_items(clips: list[Clip], clip_idx=None, idle_min_s: float = IDLE_MIN_S, idle: bool = True) -> list[Item]:
    idx = range(len(clips)) if clip_idx is None else clip_idx
    items = []
    for i in idx:
        c = clips[i]
        items.append(Item(i, c.label, tuple(c.sign_span)))
        if idle:
            items += [Item(i, IDLE_CLASS, sp) for sp in idle_spans(c, idle_min_s)]
    return items


def split_by_signer(clips: list[Clip], test_signer: str, val_frac: float = 0.15, seed: int = 0):
    """-> (train, val, test) clip indices. Test = every clip of `test_signer`; val = `val_frac` of
    each (signer, label) group of the remaining signers (at least one clip stays in training)."""
    rng = np.random.default_rng(seed)
    test = [i for i, c in enumerate(clips) if c.signer == test_signer]
    groups: dict = {}
    for i, c in enumerate(clips):
        if c.signer != test_signer:
            groups.setdefault((c.signer, c.label), []).append(i)
    train, val = [], []
    for key in sorted(groups):
        g = rng.permutation(groups[key]).tolist()
        kf = val_frac * len(g)   # stochastic rounding: val share is val_frac on average
        k = min(int(np.floor(kf)) + int(rng.random() < kf - np.floor(kf)), len(g) - 1)
        val += g[:k]
        train += g[k:]
    return sorted(train), sorted(val), test


# --------------------------------------------------------------------------- #
# Windows
# --------------------------------------------------------------------------- #


def resample_window(t, q, gyro, acc, t0: float, t1: float, n: int = NUM_FRAMES):
    """Slerp quaternions, linearly interpolate gyro / acc onto n equally spaced times in [t0, t1]
    (clamped to the clip). Returns (q (n, 6, 4), gyro (n, 3), acc (n, 3))."""
    t = np.asarray(t, float)
    tt = np.clip(np.linspace(t0, t1, n), t[0], t[-1])
    q_out = np.empty((n, q.shape[1], 4))
    for i in range(q.shape[1]):
        qi = rot.enforce_continuity(rot.quat_normalize(q[:, i]))
        q_out[:, i] = rot.enforce_continuity(rot.rot_to_quat(Slerp(t, rot.quat_to_rot(qi))(tt)))
    g = np.stack([np.interp(tt, t, gyro[:, k]) for k in range(3)], axis=1)
    a = np.stack([np.interp(tt, t, acc[:, k]) for k in range(3)], axis=1)
    return q_out, g, a


def features(q, gyro, acc, n_features: int) -> np.ndarray:
    """(n, 6, 4), (n, 3), (n, 3) -> (n, n_features) float32, quaternions with w >= 0."""
    _check_n(n_features)
    q = rot.enforce_w_positive(rot.quat_normalize(q))
    parts = [q.reshape(len(q), -1), gyro] + ([acc] if n_features == 30 else [])
    return np.concatenate(parts, axis=1).astype(np.float32)


def sample_window(clip: Clip, span, n_features: int, rng=None, augment: bool = False,
                  jitter_s: float = 0.0, cfg: aug.AugmentConfig | None = None, n: int = NUM_FRAMES) -> np.ndarray:
    """One (n, n_features) model window for `span` of `clip`; with `augment`, the span ends are
    jittered by up to `jitter_s` and the 50 Hz crop goes through `augment.augment` first."""
    t0, t1 = span
    if not augment:
        return features(*resample_window(clip.t, clip.q, clip.gyro, clip.acc, t0, t1, n), n_features)
    t_end = float(clip.t[-1])
    if jitter_s:
        t0 = t0 + rng.uniform(-jitter_s, jitter_s)
        t1 = t1 + rng.uniform(-jitter_s, jitter_s)
        t0, t1 = max(0.0, t0), min(t_end, t1)
        if t1 - t0 < MIN_SPAN_S:
            t0, t1 = span
    m = max(2, int(round((t1 - t0) * FS)) + 1)
    q, g, a = resample_window(clip.t, clip.q, clip.gyro, clip.acc, t0, t1, m)
    tc, q, g, a = aug.augment(np.linspace(0.0, t1 - t0, m), q, g, rng, cfg, acc=a)
    return features(*resample_window(tc, q, g, a, tc[0], tc[-1], n), n_features)


# --------------------------------------------------------------------------- #
# Torch dataset
# --------------------------------------------------------------------------- #


def _bank_worker(job):
    clip, items, n_versions, seed, cfg = job
    out = np.empty((len(items), n_versions, NUM_FRAMES, 30), np.float16)
    for r, (cls, span, key) in enumerate(items):
        rng = np.random.default_rng([seed, *key])
        jit = SPAN_JITTER_S if cls != IDLE_CLASS else 0.0
        for v in range(n_versions):
            out[r, v] = sample_window(clip, span, 30, rng=rng, augment=True, jitter_s=jit, cfg=cfg)
    return out


def _item_key(clip: Clip, it: Item):
    if "__" in clip.name:   # extra dataset clip `<Word>__NNN`: stable key from the name
        import zlib
        return (1000, zlib.crc32(clip.name.encode()), int(round(it.span[0] * 1e4)))
    m = wl.parse_clip_name(clip.name)
    return (int(m["signer"][6:]), m["label_id"], m["sample"], int(round(it.span[0] * 1e4)))


def augment_bank(clips, items, n_versions: int = 32, seed: int = 0, workers: int = 2, cfg=None,
                 cache: str | Path | None = None) -> np.ndarray:
    """Precomputed augmentation: (len(items), n_versions, NUM_FRAMES, 30) float16 windows (the 27
    feature set is the first 27 columns). Each item's versions depend only on (seed, item), so a
    bank built once serves every fold / configuration. Cached as .npy when `cache` is given."""
    if cache is not None and Path(cache).exists():
        bank = np.load(cache, mmap_mode="r")
        if bank.shape[:2] == (len(items), n_versions):
            return bank
    by_clip: dict = {}
    for row, it in enumerate(items):
        by_clip.setdefault(it.clip, []).append(row)
    jobs = [(clips[c], [(items[r].cls, items[r].span, _item_key(clips[c], items[r])) for r in rows],
             n_versions, seed, cfg) for c, rows in by_clip.items()]
    bank = np.empty((len(items), n_versions, NUM_FRAMES, 30), np.float16)
    if workers > 1:
        import multiprocessing as mp
        with mp.get_context("fork").Pool(workers) as pool:
            res = pool.imap(_bank_worker, jobs, chunksize=8)
            for rows, out in zip(by_clip.values(), res):
                bank[rows] = out
    else:
        for rows, job in zip(by_clip.values(), jobs):
            bank[rows] = _bank_worker(job)
    if cache is not None:
        Path(cache).parent.mkdir(parents=True, exist_ok=True)
        np.save(cache, bank)
    return bank


class WindowDataset(torch.utils.data.Dataset):
    """Items -> (x (NUM_FRAMES, F) normalised float32, class index). Augmented windows come from a
    precomputed `bank` (rows aligned with `items`, one random version per access) or, without a
    bank, are drawn fresh on every access; un-augmented ones are precomputed."""

    def __init__(self, clips, items, n_features, mean=None, std=None, augment=False,
                 jitter_s=SPAN_JITTER_S, cfg=None, bank=None):
        self.clips, self.items, self.n_features = clips, list(items), n_features
        self.augment, self.jitter_s, self.cfg, self.bank = augment, jitter_s, cfg, bank
        self.mean = np.zeros(n_features, np.float32) if mean is None else np.asarray(mean, np.float32)
        self.std = np.ones(n_features, np.float32) if std is None else np.asarray(std, np.float32)
        self._fixed = None if augment else np.stack([self._window(it, None) for it in self.items]) \
            if self.items else np.zeros((0, NUM_FRAMES, n_features), np.float32)
        self._rng, self._rng_seed = None, None

    def _window(self, it: Item, rng):
        jit = self.jitter_s if it.cls != IDLE_CLASS else 0.0
        return sample_window(self.clips[it.clip], it.span, self.n_features, rng=rng,
                             augment=self.augment, jitter_s=jit, cfg=self.cfg)

    def _get_rng(self):
        s = torch.initial_seed()   # differs per DataLoader worker / epoch
        if self._rng_seed != s:
            self._rng, self._rng_seed = np.random.default_rng(s % 2 ** 63), s
        return self._rng

    @property
    def labels(self) -> np.ndarray:
        return np.array([it.cls for it in self.items], int)

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        if self._fixed is not None:
            x = self._fixed[i]
        elif self.bank is not None:
            x = np.asarray(self.bank[i, self._get_rng().integers(self.bank.shape[1]), :, :self.n_features],
                           np.float32)
        else:
            x = self._window(self.items[i], self._get_rng())
        return torch.from_numpy((x - self.mean) / self.std), self.items[i].cls


def norm_stats(clips, items, n_features):
    """Per-channel mean / std over un-augmented windows."""
    x = np.concatenate([sample_window(clips[it.clip], it.span, n_features) for it in items])
    return x.mean(0).astype(np.float32), np.maximum(x.std(0), 1e-3).astype(np.float32)


def balanced_sampler(labels, idle_weight: float = 3.0, num_samples: int | None = None, generator=None):
    """Sample every class equally often (signer0 lacks labels 12–31, idle is plentiful), idle
    `idle_weight` times as often as one word. One epoch = as many draws as there are word items."""
    labels = np.asarray(labels)
    counts = np.bincount(labels, minlength=len(CLASSES)).astype(float)
    w = 1.0 / counts[labels]
    w[labels == IDLE_CLASS] *= idle_weight
    if num_samples is None:
        num_samples = int(np.sum(labels != IDLE_CLASS))
    return torch.utils.data.WeightedRandomSampler(torch.as_tensor(w, dtype=torch.double), num_samples,
                                                  replacement=True, generator=generator)
