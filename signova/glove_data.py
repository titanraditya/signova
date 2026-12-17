"""Glove word recordings (Phase 4 recorder -> Phase 5 fine-tune data).

Layout (`data/glove/`, nothing outside it is touched):
    raw/<session>.csv            every watch frame of the session, watch_serial format (t_pc + firmware columns,
                                 t_pc = stream time from the sequence number) -> replayable, re-processable
    raw/<session>.json           person, side, calibrations (stream time), trial log
    words/<session>_NNN.csv      one trial, contract CSV schema (source=glove, calibrated q_rel, acc without g)
    words/_manifest.csv          one row per clip, read by `dataset.load_clips` (by-gloss manifest: `word`)

The sign span of a clip (`t_sign_start` / `t_sign_end`) is found with the same motion segmentation the real-time
word recogniser uses (`realtime.WordRecognizer`), so training sees what the runtime will cut out.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import numpy as np
import pandas as pd

from signova import augment as aug
from signova import rotations as rot

GLOVE_DIR = Path(__file__).resolve().parents[1] / "data/glove"
MANIFEST_COLUMNS = ["clip", "word", "signer", "session", "n_frames", "duration_s", "t_sign_start", "t_sign_end",
                    "n_segments", "n_lost", "n_partial", "quality"]


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower() or "x"


class _SpanProbe:
    """Stand-in word model for the segmenter: always confident, the event carries the segment bounds."""
    classes = ["x", "idle"]

    def __call__(self, q, g, a):
        return np.tile([1.0, 0.0], (len(q), 1))


def motion_segments(frames) -> list[tuple[float, float]]:
    """Segments the real-time word segmenter would cut from these frames (realtime.Frame list)."""
    from signova.realtime import WordRecognizer
    wr = WordRecognizer(_SpanProbe(), threshold=0.0, max_s=1e9)
    out = []
    for f in frames:
        if (ev := wr.update(f)) is not None:
            out.append((ev.t_start, ev.t_end))
    if (ev := wr.flush()) is not None:
        out.append((ev.t_start, ev.t_end))
    return out


def sign_span(frames, word: str) -> tuple[float, float, int, str]:
    """(t0, t1, n_segments, quality) in the frames' time. A sign with pauses gives several segments: the span
    covers first start .. last end (warn). No motion: bad. Idle clips span the whole clip."""
    t_first, t_last = frames[0].t, frames[-1].t
    if word == "idle":
        return t_first, t_last, 0, "ok"
    seg = motion_segments(frames)
    if not seg:
        return t_first, t_last, 0, "bad"
    t0, t1 = max(t_first, seg[0][0]), min(t_last, seg[-1][1])
    q = "ok" if len(seg) == 1 else "warn"
    if t0 - t_first < 0.1 or t_last - t1 < 0.1:   # motion running into the clip edge: started / stopped too late
        q = "warn"
    return t0, t1, len(seg), q


def frames_to_arrays(frames):
    """realtime.Frame list -> t (from 0), q (T, 6, 4) sign-continuous, gyro, acc."""
    t = np.array([f.t for f in frames]) - frames[0].t
    q = np.stack([f.q for f in frames]).copy()
    for i in range(1, len(q)):                        # continuity per sensor (CLAUDE.md)
        flip = np.einsum("sk,sk->s", q[i], q[i - 1]) < 0
        q[i, flip] *= -1
    return t, q, np.stack([f.gyro for f in frames]), np.stack([f.acc for f in frames])


def save_clip(frames, word: str, person: str, session: str, index: int, n_lost: int = 0, n_partial: int = 0,
              root: Path = GLOVE_DIR) -> dict:
    """Write words/<session>_NNN.csv + append its manifest row; returns the row."""
    d = root / "words"
    d.mkdir(parents=True, exist_ok=True)
    name = f"{session}_{index:03d}"
    t, q, g, a = frames_to_arrays(frames)
    aug.to_frame(t, q, g, word, person, source="glove", acc=a).to_csv(d / f"{name}.csv", index=False)
    s0, s1, nseg, quality = sign_span(frames, word)
    row = {"clip": name, "word": word, "signer": person, "session": session, "n_frames": len(t),
           "duration_s": round(float(t[-1]), 3), "t_sign_start": round(s0 - frames[0].t, 4),
           "t_sign_end": round(s1 - frames[0].t, 4), "n_segments": nseg, "n_lost": n_lost,
           "n_partial": n_partial, "quality": quality}
    append_manifest(row, d / "_manifest.csv")
    return row


def append_manifest(row: dict, path: Path) -> None:
    new = not path.exists()
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=MANIFEST_COLUMNS)
        if new:
            w.writeheader()
        w.writerow(row)


def drop_clip(name: str, root: Path = GLOVE_DIR) -> None:
    """Undo: remove a clip file and its manifest row."""
    d = root / "words"
    (d / f"{name}.csv").unlink(missing_ok=True)
    path = d / "_manifest.csv"
    if path.exists():
        with open(path, newline="") as fh:
            rows = [r for r in csv.DictReader(fh) if r["clip"] != name]
        with open(path, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=MANIFEST_COLUMNS)
            w.writeheader()
            w.writerows(rows)


def raw_line(t: float, wf) -> str:
    """One watch frame in watch_serial --out format (replayable with --replay)."""
    vals = [f"{t:.4f}", str(wf.seq)] + [f"{v:.5f}" for v in wf.q.reshape(-1)] \
        + [f"{v:.5f}" for v in wf.gyro] + [f"{v:.4f}" for v in wf.acc]
    return ",".join(vals)


def make_targets(words, reps: int, rng, idle: int = 0) -> list[str]:
    """Shuffled blocks (each word once per block, no word twice in a row); `idle` trials spread evenly."""
    out: list[str] = []
    for _ in range(reps):
        block = list(rng.permutation(words))
        if out and len(block) > 1 and block[0] == out[-1]:
            block[0], block[1] = block[1], block[0]
        out += block
    for k in range(idle):
        out.insert(round((k + 0.5) * len(out) / idle) + k, "idle")
    return out


# --------------------------------------------------------------------------- letters (static poses)
LETTER_MANIFEST_COLUMNS = ["clip", "letter", "signer", "session", "n_frames", "duration_s", "t_hold_start",
                           "t_hold_end", "still_s", "n_lost", "n_partial", "quality", "left_frac", "left_rest"]

# Where the LEFT hand rests while the right hand signs a one-hand letter / during idle (two watches). With both
# watches on, a resting left hand is seen (only "hanging" counts as absent), and right-only recordings never show
# it: one-hand letters fell from 100% to 42% (2026-12-16). Each repetition gets the next position.
LEFT_REST_POSES = [
    ("pangkuan", "tangan kiri istirahat di PANGKUAN / paha"),
    ("meja", "tangan kiri istirahat di MEJA, santai"),
    ("perut", "tangan kiri santai di depan PERUT"),
    ("gantung", "tangan kiri MENGGANTUNG di samping badan"),
]


def left_rest_plan(targets, two_hands: bool = True) -> list[str]:
    """Per trial the left-hand rest position key ("" = none asked): one-hand letters and idle trials cycle through
    LEFT_REST_POSES (each item starts at a different position, so every position meets every letter)."""
    if not two_hands:
        return [""] * len(targets)
    from signova.letters import ONE_HANDED
    keys = [k for k, _ in LEFT_REST_POSES]
    seen: dict[str, int] = {}
    out = []
    for t in targets:
        if t == "idle" or t in ONE_HANDED:
            k = seen.get(t, 0)
            seen[t] = k + 1
            out.append(keys[(k + sum(map(ord, t))) % len(keys)])
        else:
            out.append("")
    return out
MIN_HOLD_S = 0.5


def still_mask(frames, palm_still: float = 1.0, finger_still_dps: float = 90.0) -> np.ndarray:
    """Per frame: hand still by the real-time letter recogniser's rule (palm gyro, finger speed over 0.1 s)."""
    from signova.realtime import MotionMeter
    m = MotionMeter()
    out = []
    for f in frames:
        palm, fing = m.update(f)
        out.append(f.present and palm < palm_still and fing < finger_still_dps)
    return np.array(out, bool)


def hold_span(frames) -> tuple[int, int]:
    """[i0, i1) of the longest still run."""
    s = still_mask(frames)
    best, i = (0, 0), 0
    while i < len(s):
        if s[i]:
            j = i
            while j < len(s) and s[j]:
                j += 1
            if j - i > best[1] - best[0]:
                best = (i, j)
            i = j
        else:
            i += 1
    return best


TWO_HAND_LETTERS = tuple("ABDFGHKMNPQSTWXY")   # letters.ALL minus letters.ONE_HANDED
LEFT_PREFIX = "left_"


def left_arrays(frames) -> np.ndarray | None:
    """(T, 6, 4) left poses (mirrored to a right hand, sign-continuous), NaN where absent; None if never present."""
    if all(f.q_left is None for f in frames):
        return None
    q = np.full((len(frames), 6, 4), np.nan)
    prev = None
    for i, f in enumerate(frames):
        if f.q_left is None:
            continue
        x = np.array(f.q_left, float)
        if prev is not None:
            x[np.einsum("sk,sk->s", x, prev) < 0] *= -1
        q[i] = prev = x
    return q


def save_letter_clip(frames, letter: str, person: str, session: str, index: int, n_lost: int = 0,
                     n_partial: int = 0, root: Path = GLOVE_DIR, left_rest: str = "") -> dict:
    """letters/<session>_NNN.csv (contract schema, label = letter or idle; with the left watch also `left_*`
    columns = left pose mirrored to a right hand) + manifest row. A two-hand letter needs the left hand during
    at least half of the hold, else the clip is `bad`."""
    d = root / "letters"
    d.mkdir(parents=True, exist_ok=True)
    name = f"{session}_{index:03d}"
    t, q, g, a = frames_to_arrays(frames)
    df = aug.to_frame(t, q, g, letter, person, source="glove", acc=a)
    ql = left_arrays(frames)
    if ql is not None:
        for i, sname in enumerate(rot.SENSORS):
            for k, c in enumerate("wxyz"):
                df[f"{LEFT_PREFIX}{sname}_{c}"] = ql[:, i, k]
    df.to_csv(d / f"{name}.csv", index=False)
    i0, i1 = hold_span(frames)
    still_s = (i1 - i0) / 50.0
    left_frac = 0.0 if ql is None or i1 <= i0 else float(np.isfinite(ql[i0:i1, 0, 0]).mean())
    quality = "ok" if letter == "idle" or still_s >= MIN_HOLD_S else "bad"
    if letter in TWO_HAND_LETTERS and left_frac < 0.5:
        quality = "bad"
    row = {"clip": name, "letter": letter, "signer": person, "session": session, "n_frames": len(t),
           "duration_s": round(float(t[-1]), 3), "t_hold_start": round(float(t[min(i0, len(t) - 1)]), 4),
           "t_hold_end": round(float(t[max(i1 - 1, 0)]), 4), "still_s": round(still_s, 3), "n_lost": n_lost,
           "n_partial": n_partial, "quality": quality, "left_frac": round(left_frac, 3), "left_rest": left_rest}
    _append(row, d / "_manifest.csv", LETTER_MANIFEST_COLUMNS)
    return row


def _append(row: dict, path: Path, columns) -> None:
    """Append a manifest row; a manifest written with fewer columns (older version) is rewritten first."""
    if path.exists():
        with open(path, newline="") as fh:
            header = next(csv.reader(fh), [])
        if header and header != list(columns):
            with open(path, newline="") as fh:
                rows = list(csv.DictReader(fh))
            with open(path, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=columns)
                w.writeheader()
                w.writerows(rows)
    new = not path.exists()
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        if new:
            w.writeheader()
        w.writerow(row)


def drop_letter_clip(name: str, root: Path = GLOVE_DIR) -> None:
    d = root / "letters"
    (d / f"{name}.csv").unlink(missing_ok=True)
    path = d / "_manifest.csv"
    if path.exists():
        with open(path, newline="") as fh:
            rows = [r for r in csv.DictReader(fh) if r["clip"] != name]
        with open(path, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=LETTER_MANIFEST_COLUMNS)
            w.writeheader()
            w.writerows(rows)


def hold_poses(q: np.ndarray, still: np.ndarray, win: int = 15, step: int = 5) -> np.ndarray:
    """Mean pose of every `win`-frame window (0.3 s, the runtime hold) that is entirely still, every `step`
    frames -> (M, 6, 4). The runtime classifies exactly such means."""
    from signova.realtime import _mean_quat
    out = []
    for s in range(0, len(q) - win + 1, step):
        if still[s:s + win].all():
            out.append([_mean_quat(q[s:s + win, k]) for k in range(q.shape[1])])
    return np.array(out).reshape(-1, q.shape[1], 4)


def load_letter_glove(root: Path = GLOVE_DIR, letters=None, two_hands: bool = False,
                      sessions=None, exclude_sessions=None) -> dict:
    """Glove letter recordings -> hold-window poses: q (M, 6, 4), or with `two_hands` (M, 12, 4) = right + left
    (left mirrored, zeros where the left hand was absent / not recorded, as `letters` stores it); label, clip,
    session, signer. Letter clips: still windows inside the longest hold; idle clips: every still window.
    Stillness is judged on the right hand, as the real-time recogniser does.
    `sessions` keeps only those sessions, `exclude_sessions` drops sessions (e.g. a badly calibrated one)."""
    from signova.realtime import Frame, _mean_quat
    d = root / "letters"
    man = pd.read_csv(d / "_manifest.csv")
    man = man[man.quality != "bad"]
    if sessions is not None:
        man = man[man.session.isin(list(sessions))]
    if exclude_sessions:
        man = man[~man.session.isin(list(exclude_sessions))]
    if letters is not None:
        man = man[man.letter.isin(list(letters) + ["idle"])]
    nq = 12 if two_hands else 6
    qs, lab, clip, sess, signer = [], [], [], [], []
    for r in man.itertuples(index=False):
        df = pd.read_csv(d / f"{r.clip}.csv")
        t, q, g, a = aug.clip_arrays(df)
        frames = [Frame(t=t[i], q=q[i], gyro=g[i], acc=a[i]) for i in range(len(t))]
        still = still_mask(frames)
        if r.letter != "idle":
            i0, i1 = hold_span(frames)
            keep = np.zeros_like(still)
            keep[i0:i1] = True
            still &= keep
        p = hold_poses(q, still)
        if not len(p):
            continue
        if two_hands:
            ql = np.zeros((len(p), 6, 4))
            if f"{LEFT_PREFIX}palm_w" in df:
                left = np.stack([df[[f"{LEFT_PREFIX}{s}_{c}" for c in "wxyz"]].to_numpy(float) for s in rot.SENSORS], 1)
                k = 0
                for s0 in range(0, len(q) - 15 + 1, 5):          # same windows as hold_poses
                    if not still[s0:s0 + 15].all():
                        continue
                    w = left[s0:s0 + 15]
                    ok = np.isfinite(w[:, 0, 0])
                    if ok.sum() * 2 >= len(w):
                        ql[k] = [_mean_quat(w[ok, j]) for j in range(6)]
                    k += 1
            p = np.concatenate([p, ql], axis=1)
        qs.append(p)
        lab += [r.letter] * len(p)
        clip += [r.clip] * len(p)
        sess += [r.session] * len(p)
        signer += [r.signer] * len(p)
    if not qs:
        return {"q": np.zeros((0, nq, 4)), "label": np.array([]), "clip": np.array([]), "session": np.array([]),
                "signer": np.array([])}
    return {"q": np.concatenate(qs), "label": np.array(lab), "clip": np.array(clip), "session": np.array(sess),
            "signer": np.array(signer)}
