"""Real-time recognition with a manual mode switch: letters (static poses) or words (motion).

Core (source-independent): a 50 Hz stream of `Frame`s (palm orientation in W + calibrated q_rel
of the 5 fingers + palm gyro + palm linear acc, the CSV-schema quantities) goes into
  * `LetterRecognizer`: waits until the hand is still for HOLD_S, classifies the mean pose with
    the letter MLP (signova.letters), emits once per hold (re-armed by movement);
  * `WordRecognizer`: segments motion (palm gyro + finger speed, hysteresis), classifies each
    segment with the Phase-3 word model on 64 resampled frames. Training used the active sign
    span (no hand raising / lowering), so a few trimmed sub-windows of the segment are tried and
    the most confident non-idle word wins (provisional, see CLAUDE.md "Fase 5" open question).

Sources:
  replay  glove stand-in: virtual CSV clips (+ glove-like augmentation) joined by rest gaps;
          the truth is known, so the run is scored (letters: CAPSI clips, a person the letter
          model never saw; words: WL-BISINDO clips of one signer with that signer's LOSO model)
  webcam  laptop camera -> WiLoR -> virtual IMU on the fly (run in .venv-wilor)
  glove   Signova watch, right hand (USB serial / BLE), calibrated flat pose at the start (run in .venv)

    .venv/bin/python -m signova.realtime replay --mode letter
    .venv/bin/python -m signova.realtime replay --mode word --signer signer3
    .venv-wilor/bin/python -m signova.realtime webcam            # keys: m mode, r reset, q quit
    .venv-wilor/bin/python -m signova.realtime test --person nama  # guided letter test session, scored
    .venv/bin/python -m signova.realtime glove [--ble] --mode word|letter|auto   # keys: m mode, c calibrate, q quit
    .venv/bin/python -m signova.realtime glove --ble --left ble                   # both watches, 26 letters
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from signova import rotations as rot

ROOT = Path(__file__).resolve().parent.parent
FS = 50.0
DT = 1.0 / FS


@dataclass
class Frame:
    t: float
    q: np.ndarray            # (6, 4) palm (world W) + calibrated q_rel thumb..pinky
    gyro: np.ndarray         # (3,) rad/s, palm sensor frame
    acc: np.ndarray          # (3,) m/s², palm sensor frame, gravity removed
    present: bool = True     # hand tracked (glove: always True)
    q_left: np.ndarray | None = None   # (6, 4) left hand mirrored to a right one, None = not available


@dataclass
class Event:
    t: float                 # time of the decision
    mode: str
    label: str
    conf: float
    t_start: float
    t_end: float
    hands: int = 1           # letters: 2 = the two-hand model saw an active left hand in the hold


def _mean_quat(q: np.ndarray) -> np.ndarray:
    """(N, 4) -> (4,) sign-aligned mean."""
    q = q * np.where(q @ q[-1] < 0, -1.0, 1.0)[:, None]
    m = q.sum(0)
    return m / np.linalg.norm(m)


class MotionMeter:
    """Palm angular speed (rad/s, from the gyro) and fastest finger rotation (deg/s, from q_rel).

    The finger speed is measured over `lag_s` (not frame to frame): sensor noise of ~1 deg per
    sample would otherwise look like 100 deg/s of motion."""

    def __init__(self, lag_s: float = 0.1):
        self.hist = deque(maxlen=int(round(lag_s * FS)) + 1)

    def update(self, f: Frame) -> tuple[float, float]:
        palm = float(np.linalg.norm(f.gyro))
        if not f.present:
            self.hist.clear()
            return palm, 0.0
        fing = 0.0
        if self.hist and f.t > self.hist[0].t:
            old = self.hist[0]
            dq = rot.quat_mul(rot.quat_inv(old.q[1:]), f.q[1:])
            fing = float(np.degrees(rot.quat_angle(dq)).max() / (f.t - old.t))
        self.hist.append(f)
        return palm, fing


# --------------------------------------------------------------------------- #
# Letters
# --------------------------------------------------------------------------- #


class LetterRecognizer:
    """Emit a letter when the hand has been still for `hold_s` and the pose is confidently a letter."""

    mode = "letter"

    def __init__(self, classify, threshold: float = 0.5, hold_s: float = 0.3, palm_still: float = 1.0,
                 finger_still_dps: float = 90.0, rearm_s: float = 0.15, rearm_same_s: float = 0.5,
                 every: int = 5):
        self.classify, self.classes = classify, list(classify.classes)
        self.threshold, self.hold = threshold, int(round(hold_s * FS))
        self.palm_still, self.finger_still = palm_still, finger_still_dps
        self.rearm, self.rearm_same, self.every = int(round(rearm_s * FS)), int(round(rearm_same_s * FS)), every
        self.reset()

    def reset(self):
        self.meter = MotionMeter()
        self.buf = deque(maxlen=self.hold)
        self.still_run = self.move_run = 0
        self.armed = True
        self.last_label, self.same_ok = None, True   # same letter again only after a clear movement
        self.last_probs = None
        self.status = ""

    def update(self, f: Frame) -> Event | None:
        palm, fing = self.meter.update(f)
        still = f.present and palm < self.palm_still and fing < self.finger_still
        if not still:
            self.still_run, self.move_run = 0, self.move_run + 1
            self.buf.clear()
            if self.move_run >= self.rearm:
                self.armed = True
            if self.move_run >= self.rearm_same or not f.present:
                self.same_ok = True
            self.status = "tangan tidak terlihat" if not f.present else "bergerak"
            return None
        self.move_run, self.still_run = 0, self.still_run + 1
        self.buf.append(f)
        self.status = f"diam {min(self.still_run / self.hold, 1):.0%}" + ("" if self.armed else " (sudah)")
        if not self.armed or self.still_run < self.hold or (self.still_run - self.hold) % self.every:
            return None
        q = np.stack([[*map(_mean_quat, np.stack([b.q for b in self.buf], 1))]])  # (1, 6, 4)
        lefts = [b.q_left for b in self.buf if b.q_left is not None]
        if getattr(self.classify, "hands", 1) == 2:
            ql = np.zeros((1, 6, 4))     # left hand absent (most of the hold) -> zeros
            if len(lefts) * 2 >= len(self.buf):
                ql = np.stack([[*map(_mean_quat, np.stack(lefts, 1))]])
            q = np.concatenate([q, ql], axis=1)                                     # (1, 12, 4)
        p = self.classify(q)[0]
        self.last_probs = p
        k = int(np.argmax(p))
        if self.classes[k] == "idle" or p[k] < self.threshold:
            return None
        if self.classes[k] == self.last_label and not self.same_ok:
            return None
        self.armed, self.same_ok, self.last_label = False, False, self.classes[k]
        hands = 1
        if q.shape[1] == 12:
            from signova import letters as lt
            hands = 2 if bool(lt.left_active(q)[0]) else 1
        return Event(f.t, self.mode, self.classes[k], float(p[k]), self.buf[0].t, f.t, hands)


# --------------------------------------------------------------------------- #
# Words
# --------------------------------------------------------------------------- #


class WordRecognizer:
    """Motion segmentation (hysteresis on palm gyro + finger speed) -> word model per segment."""

    mode = "word"

    def __init__(self, classify, threshold: float = 0.5, on: float = 1.2, off: float = 0.6, off_s: float = 0.3,
                 min_s: float = 0.3, max_s: float = 3.0, pre_s: float = 0.1, trims=(0.0, 0.1, 0.2, 0.3)):
        self.classify, self.classes = classify, list(classify.classes)
        self.threshold, self.on, self.off = threshold, on, off
        self.off_n, self.min_s, self.max_s, self.pre_s = int(round(off_s * FS)), min_s, max_s, pre_s
        self.trims = trims
        self.reset()

    def reset(self):
        self.meter = MotionMeter()
        self.buf = deque(maxlen=int((self.max_s + 2.0) * FS))
        self.m = 0.0
        self.active, self.on_run, self.off_run, self.start = False, 0, 0, 0.0
        self.last_probs = None
        self.status = "diam"

    def update(self, f: Frame) -> Event | None:
        palm, fing = self.meter.update(f)
        self.buf.append(f)
        m = palm + 0.5 * np.deg2rad(fing) if f.present else 0.0
        self.m = 0.7 * self.m + 0.3 * m
        if not self.active:
            self.on_run = self.on_run + 1 if (f.present and self.m > self.on) else 0
            if self.on_run >= 3:
                self.active, self.off_run = True, 0
                self.start = f.t - self.pre_s - 2 * DT
            self.status = "diam"
            return None
        self.status = f"gerak {f.t - self.start:.1f} s"
        self.off_run = self.off_run + 1 if (not f.present or self.m < self.off) else 0
        if self.off_run >= self.off_n:
            self.active = False
            return self._finish(self.start, f.t - self.off_n * DT, f.t)
        if f.t - self.start >= self.max_s - DT / 2:
            ev = self._finish(self.start, f.t, f.t)
            self.start = f.t
            return ev
        return None

    def flush(self) -> Event | None:
        """End of stream: classify a segment that is still open."""
        if not self.active or not self.buf:
            return None
        self.active = False
        t = self.buf[-1].t
        return self._finish(self.start, t, t)

    def _finish(self, t0: float, t1: float, now: float) -> Event | None:
        if t1 - t0 < self.min_s:
            return None
        fr = [b for b in self.buf if t0 - 1e-9 <= b.t <= t1 + 1e-9 and b.present]
        if len(fr) < 5:
            return None
        from signova.dataset import resample_window
        t = np.array([b.t for b in fr])
        q = np.stack([b.q for b in fr])
        g = np.stack([b.gyro for b in fr])
        a = np.stack([b.acc for b in fr])
        L, wins = t[-1] - t[0], []
        for s in self.trims:
            for e in self.trims:
                w0, w1 = t[0] + s * L, t[-1] - e * L
                if w1 - w0 >= self.min_s - 1e-9:
                    wins.append(resample_window(t, q, g, a, w0, w1))
        if not wins:
            return None
        P = self.classify(*(np.stack(x) for x in zip(*wins)))   # (W, C)
        idle = self.classes.index("idle")
        score = P.max(0)
        score[idle] = -1
        k = int(np.argmax(score))
        self.last_probs = P.mean(0)
        if score[k] < self.threshold:
            return None
        return Event(now, self.mode, self.classes[k], float(score[k]), t0, t1)


class AutoRecognizer:
    """Letters and words at the same time: both recognizers see every frame, an arbiter decides.

    Every output is held for `delay_s` before it is shown, so that its neighbours are known:

    * A word segment is "letter-adjacent" when a letter hold ends right before it starts or begins
      right after it ends (within `adj_s`): e.g. a word that ends with the hand held still (Saya), or the
      movement between two spelled letters.
    * Spelling: after 2 letters (gaps < `spell_gap_s`) the arbiter is in spelling mode until a pause of
      `spell_gap_s` or an accepted word. While spelling, a word segment counts only if it is strong
      (conf >= `strong_conf` and >= `strong_min_s` long); otherwise it is the movement to the next letter.
    * Not spelling and letter-adjacent: a letter held inside the movement of a confident word
      (conf >= `strong_conf`) loses; otherwise (and for a letter held
      right before / after it loses when the word's confidence is at least the letter's + `letter_bias`
      (else the word loses). Two-hand letters use `letter_bias_two` instead, also inside the movement. An accepted word drops the letters whose hold lies
      within it (+- `adj_s`).
    * A letter whose hold is followed by, or lies inside, a movement still in progress waits for that
      movement's word decision (the hold may be a pose of the word).
    """

    mode = "auto"

    def __init__(self, letter: LetterRecognizer, word: WordRecognizer, delay_s: float = 0.7, adj_s: float = 0.5,
                 spell_gap_s: float = 2.0, strong_conf: float = 0.85, strong_min_s: float = 0.6,
                 letter_bias: float = 0.1,    # adj_s, letter_bias: best of the grid in tools/eval_auto.py
                 letter_bias_two: float = 0.3):
        """`letter_bias_two`: like letter_bias for letters made with both hands. The word models see the
        right hand only, so e.g. moving into A / T (index fingers meet) looks like Teman to them, while the
        two-hand letter model saw both hands: its evidence counts more."""
        self.letter, self.word = letter, word
        self.delay, self.adj, self.spell_gap = delay_s, adj_s, spell_gap_s
        self.strong_conf, self.strong_min, self.letter_bias = strong_conf, strong_min_s, letter_bias
        self.letter_bias_two = letter_bias_two
        self.reset()

    def reset(self):
        self.letter.reset()
        self.word.reset()
        self.pending: list[Event] = []
        self.dropped: list[Event] = []          # decided against (kept for inspection / tests)
        self.letters_done: list[Event] = []     # accepted letters since the last word (spelling state)
        self.last_src = self.letter

    # --- display helpers (draw_overlay reads .status / .classes / .last_probs of the active recognizer)
    @property
    def status(self):
        sp = "  [mengeja]" if self.spelling(self._now) else ""
        return f"huruf: {self.letter.status} | kata: {self.word.status}{sp}"

    @property
    def classes(self):
        return self.last_src.classes

    @property
    def last_probs(self):
        return self.last_src.last_probs

    _now = 0.0

    def spelling(self, now: float) -> bool:
        L = self.letters_done
        return len(L) >= 2 and now - L[-1].t_end < self.spell_gap and L[-1].t_start - L[-2].t_end < self.spell_gap

    def _strong(self, w: Event) -> bool:
        return w.conf >= self.strong_conf and w.t_end - w.t_start >= self.strong_min - 1e-9

    def _adjacent(self, w: Event, l: Event) -> bool:
        return (w.t_start - self.adj <= l.t_end <= w.t_start + 0.1 + self.adj) or \
               (w.t_end - 0.1 <= l.t_start <= w.t_end + self.adj) or (w.t_start <= l.t_start <= w.t_end)

    def update(self, f: Frame) -> Event | None:
        self._now = f.t
        for rec in (self.word, self.letter):        # word first: on a tie its segment ended earlier
            ev = rec.update(f)
            if ev is not None:
                self.pending.append(ev)
        return self._decide(f.t)

    def flush(self) -> list[Event]:
        """End of stream: every remaining decision (a list, unlike the single-mode recognizers)."""
        ev = self.word.flush()
        if ev is not None:
            self.pending.append(ev)
        return self.drain(float("inf"))

    def drain(self, now: float = float("inf")) -> list[Event]:
        """All decisions that are due (tests / replay: several can be due in one frame)."""
        out = []
        while (ev := self._decide(now)) is not None:
            out.append(ev)
        return out

    def _decide(self, now: float) -> Event | None:
        """Decide the oldest due pending output; returns it if accepted (one per call)."""
        while True:
            due = [e for e in self.pending if now - e.t >= self.delay]
            if not due:
                return None
            e = min(due, key=lambda x: (x.t, x.mode != "word"))
            if e.mode == "letter":
                # its hold may be the start of a movement that is still being classified
                # (letter "still" < 1 rad/s while a word segment only ends below 0.6: the hold can lie inside it)
                if now != float("inf") and self.word.active and self.word.start <= e.t_end + self.adj:
                    return None
                later_words = [w for w in self.pending if w.mode == "word" and self._adjacent(w, e)]
                if later_words:   # decide the word first, it may claim this letter
                    e = later_words[0]
            self.pending.remove(e)
            if e.mode == "word":
                acc = self._judge_word(e, now)
            else:
                acc = True
            if acc:
                self.last_src = self.word if e.mode == "word" else self.letter
                if e.mode == "letter":
                    if self.letters_done and e.t_start - self.letters_done[-1].t_end >= self.spell_gap:
                        self.letters_done = []
                    self.letters_done.append(e)
                else:
                    self.letters_done = []
                return e
            self.dropped.append(e)

    def _judge_word(self, w: Event, now: float) -> bool:
        lets = [l for l in self.pending if l.mode == "letter" and self._adjacent(w, l)]
        recent = [l for l in self.letters_done if self._adjacent(w, l)]
        spelling = self.spelling(w.t_start)
        if spelling or (recent and len(self.letters_done) >= 1 and lets):
            ok = self._strong(w)            # movement between spelled letters, unless clearly a word
        elif lets or recent:
            # a hold inside the word's own movement is part of the word; the letter bias only weighs
            # letters held right before / after it
            inside_ok = w.conf >= self.strong_conf
            outside = [l for l in lets + recent
                       if l.hands == 2 or not (inside_ok and w.t_start <= l.t_start and l.t_end <= w.t_end + 0.05)]
            ok = all(w.conf >= l.conf + (self.letter_bias_two if l.hands == 2 else self.letter_bias) for l in outside)
        else:
            ok = True
        if ok:
            for l in lets:                    # the letter hold was part of the word
                self.pending.remove(l)
                self.dropped.append(l)
        return ok


class ModalRecognizer:
    """Mode switch: letters only, words only, or both with an arbiter (`auto`)."""

    MODES = ("letter", "word", "auto")

    def __init__(self, letter: LetterRecognizer | None, word: WordRecognizer | None, mode: str = "letter",
                 auto: AutoRecognizer | None = None):
        if auto is None and letter is not None and word is not None:
            auto = AutoRecognizer(letter, word)
        self.recs = {"letter": letter, "word": word, "auto": auto}
        self.mode = mode if self.recs.get(mode) is not None else next(k for k, v in self.recs.items() if v)

    @property
    def active(self):
        return self.recs[self.mode]

    def toggle(self):
        """letter -> word -> auto -> letter (modes without a model are skipped)."""
        i = self.MODES.index(self.mode)
        for k in range(1, len(self.MODES) + 1):
            m = self.MODES[(i + k) % len(self.MODES)]
            if self.recs[m] is not None:
                if m != self.mode:
                    self.mode = m
                    self.active.reset()
                return

    def update(self, f: Frame) -> Event | None:
        return self.active.update(f)

    def flush(self) -> Event | None:
        return getattr(self.active, "flush", lambda: None)()


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


def _torch_load(path):
    """Checkpoints saved with numpy 2 also load under numpy 1.x (the .venv-wilor env)."""
    import torch
    if "numpy._core" not in sys.modules:
        try:
            import numpy._core  # noqa: F401
        except ImportError:
            import numpy.core as _core
            sys.modules["numpy._core"] = _core
            sys.modules["numpy._core.multiarray"] = _core.multiarray
    return torch.load(path, map_location="cpu", weights_only=False)


class LetterModel:
    def __init__(self, path: Path):
        from signova import letters as lt
        ck = _torch_load(path)
        self.classes, self.mean, self.std = list(ck["classes"]), np.asarray(ck["mean"]), np.asarray(ck["std"])
        self.hands = 2 if len(self.mean) == lt.N_FEATURES_TWO else 1
        self.model = lt.make_mlp(len(self.mean), len(ck["classes"]), hidden=ck.get("hidden", 128))
        self.model.load_state_dict(ck["state_dict"])
        self.model.eval()

    def __call__(self, q):
        """q: (N, 6, 4) right hand, or (N, 12, 4) right + mirrored left (zeros = no left hand)."""
        from signova import letters as lt
        q = np.asarray(q, float)
        if self.hands == 1 and q.shape[1] == 12:
            q = q[:, :6]
        elif self.hands == 2 and q.shape[1] == 6:
            q = np.concatenate([q, np.zeros_like(q)], axis=1)
        return lt.predict(self.model, q, self.mean, self.std)


class WordModel:
    """Average of one or more Phase-3 checkpoints (e.g. the 5 LOSO models for a new person)."""

    def __init__(self, paths):
        import torch  # noqa: F401
        from signova.model import build_model
        self.nets = []
        for p in paths:
            ck = _torch_load(p)
            net = build_model(ck["arch"], ck["n_features"], len(ck["classes"]), **ck.get("model_kwargs", {}))
            net.load_state_dict(ck["state_dict"])
            net.eval()
            self.nets.append((net, np.asarray(ck["mean"], np.float32), np.asarray(ck["std"], np.float32),
                              ck["n_features"]))
            self.classes = list(ck["classes"])

    def __call__(self, q, g, a):
        import torch
        from signova.dataset import features
        out = 0
        for net, mean, std, nf in self.nets:
            x = np.stack([(features(qi, gi, ai, nf) - mean) / std for qi, gi, ai in zip(q, g, a)])
            with torch.no_grad():
                out = out + torch.softmax(net(torch.from_numpy(x.astype(np.float32))), 1).numpy()
        return out / len(self.nets)


class VocabMask:
    """Word model restricted to a vocabulary: other words get probability 0 (idle is always kept)."""

    def __init__(self, model, words):
        self.model, self.classes = model, list(model.classes)
        missing = sorted(set(words) - set(self.classes))
        if missing:
            raise ValueError(f"kata tidak ada di model: {missing}")
        self.keep = np.array([c in words or c == "idle" for c in self.classes])

    def __call__(self, q, g, a):
        return self.model(q, g, a) * self.keep


# --------------------------------------------------------------------------- #
# Replay source
# --------------------------------------------------------------------------- #


@dataclass
class ClipData:
    t: np.ndarray
    q: np.ndarray
    gyro: np.ndarray
    acc: np.ndarray
    label: str
    name: str = ""


def load_clip_csv(path: Path, label: str | None = None) -> ClipData:
    import pandas as pd
    df = pd.read_csv(path)
    q = np.stack([df[[f"{s}_{c}" for c in "wxyz"]].to_numpy() for s in rot.SENSORS], 1)
    acc = df[["acc_x", "acc_y", "acc_z"]].to_numpy() if "acc_x" in df else np.zeros((len(df), 3))
    return ClipData(df.t.to_numpy(), q, df[["gyro_x", "gyro_y", "gyro_z"]].to_numpy(), np.nan_to_num(acc),
                    label if label is not None else str(df.label.iloc[0]), Path(path).stem)


def augment_clip(c: ClipData, rng) -> ClipData:
    from signova.augment import augment
    t, q, g, a = augment(c.t, c.q, c.gyro, rng, acc=c.acc)
    return ClipData(t - t[0], q, g, a, c.label, c.name)


def build_replay_stream(clips: list[ClipData], gap_s: float = 1.0, transition_s: float = 0.3, rng=None,
                        gaps=None):
    """Join clips with rest gaps (last pose held, tiny noise) and slerp transitions. `gaps`: optional
    rest before each clip (overrides gap_s; e.g. 0 between spelled letters). Returns (frames, truth)
    with truth = [(label, t_start, t_end), ...] in stream time."""
    rng = rng or np.random.default_rng(0)
    frames, truth, n = [], [], 0

    def emit(q, g, a):
        nonlocal n
        frames.append(Frame(n * DT, rot.quat_normalize(q), g, a))
        n += 1

    prev_q = None
    for ci, c in enumerate(clips):
        if prev_q is not None:
            for _ in range(int(round((gap_s if gaps is None else gaps[ci]) * FS))):          # rest: hold the last pose
                noise = rot.quat_from_rotvec(rng.normal(0, np.deg2rad(0.3), (6, 3)))
                emit(rot.quat_mul(prev_q, noise), rng.normal(0, 0.02, 3), rng.normal(0, 0.05, 3))
            k = max(1, int(round(transition_s * FS)))        # move to the clip's first pose
            q0, q1 = prev_q, c.q[0] * np.where(np.sum(prev_q * c.q[0], -1, keepdims=True) < 0, -1, 1)
            for i in range(1, k + 1):
                u = 0.5 - 0.5 * np.cos(np.pi * i / k)
                qi = rot.quat_normalize((1 - u) * q0 + u * q1)
                w = rot.quat_to_rotvec(rot.quat_mul(rot.quat_inv(frames[-1].q[0]), qi[0])) / DT
                emit(qi, w, np.zeros(3))
        t0 = n * DT
        # clip at 50 Hz on the stream grid
        tt = c.t - c.t[0]
        idx = np.clip(np.searchsorted(tt, np.arange(0, tt[-1] + 1e-9, DT)), 0, len(tt) - 1)
        for i in idx:
            emit(c.q[i], c.gyro[i], c.acc[i])
        truth.append((c.label, t0, n * DT))
        prev_q = frames[-1].q.copy()
    return frames, truth


def align(ref: list[str], hyp: list[str]) -> dict:
    """Levenshtein alignment counts: correct, substitutions, deletions, insertions."""
    R, H = len(ref), len(hyp)
    D = np.zeros((R + 1, H + 1), int)
    D[:, 0], D[0, :] = np.arange(R + 1), np.arange(H + 1)
    for i in range(1, R + 1):
        for j in range(1, H + 1):
            D[i, j] = min(D[i - 1, j] + 1, D[i, j - 1] + 1, D[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]))
    i, j, c = R, H, {"correct": 0, "sub": 0, "del": 0, "ins": 0}
    while i or j:
        if i and j and D[i, j] == D[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]):
            c["correct" if ref[i - 1] == hyp[j - 1] else "sub"] += 1
            i, j = i - 1, j - 1
        elif i and D[i, j] == D[i - 1, j] + 1:
            c["del"] += 1
            i -= 1
        else:
            c["ins"] += 1
            j -= 1
    return c


# --------------------------------------------------------------------------- #
# Webcam source
# --------------------------------------------------------------------------- #


class OneEuro:
    """Causal One-Euro filter on arrays (real-time version of virtual_imu.one_euro)."""

    def __init__(self, min_cutoff: float = 1.5, beta: float = 0.3, d_cutoff: float = 1.0):
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self.x = self.dx = self.t = None

    @staticmethod
    def _a(cutoff, dt):
        tau = 1.0 / (2 * np.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, t, x):
        x = np.asarray(x, float)
        if self.x is None or t <= self.t:
            self.x, self.dx, self.t = x, np.zeros_like(x), t
            return x
        dt = t - self.t
        dx = (x - self.x) / dt
        self.dx = self.dx + self._a(self.d_cutoff, dt) * (dx - self.dx)
        cutoff = self.min_cutoff + self.beta * np.abs(self.dx)
        self.x = self.x + self._a(cutoff, dt) * (x - self.x)
        self.t = t
        return self.x


class _Grabber:
    """Reads the camera in a thread so capture overlaps with WiLoR; `latest()` returns the newest
    frame (older ones are dropped) with its capture time."""

    def __init__(self, cap):
        import threading
        self.cap, self.frame, self.t, self.seq, self.used = cap, None, 0.0, 0, 0
        self.cond, self.running, self.failed = threading.Condition(), True, False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while self.running:
            ok, img = self.cap.read()
            with self.cond:
                if not ok:
                    self.failed = True
                    self.cond.notify_all()
                    return
                self.frame, self.t, self.seq = img, time.monotonic(), self.seq + 1
                self.cond.notify_all()

    def latest(self, timeout: float = 2.0):
        with self.cond:
            if not self.cond.wait_for(lambda: self.seq > self.used or self.failed, timeout) or \
                    (self.failed and self.seq == self.used):
                return None
            self.used = self.seq
            return self.frame, self.t

    def stop(self):
        self.running = False
        self.thread.join(timeout=1.0)


class WebcamSource:
    """Camera -> WiLoR (right hand) -> calibrated q_rel, palm gyro / acc -> 50 Hz frames."""

    def __init__(self, cam=0, width: int = 1280, height: int = 720, hand_conf: float = 0.3,
                 flip_input: bool = False, max_width: int = 0, left_every: int = 0,
                 diff_base_s: float = 0.0, record: str | None = None):
        """`cam`: camera index, or a video file path (smoke tests; timestamps then follow the file).
        `flip_input`: the camera / driver already mirrors its picture -> flip it back before WiLoR,
        otherwise the signer's right hand is seen as a left hand.
        `max_width`: larger camera pictures (e.g. 1920x1080 from OBS) are scaled down first.
        `left_every`: when the left hand is needed (`self.need_left`, set by the caller from the active
        model), its pose model runs every n-th camera frame; in between the last left pose is kept.
        0 = old behaviour: the left hand runs on every frame, whatever the model needs.
        `record`: save the raw camera pictures that were processed to this .mp4 (+ `<stem>_t.npy` with
        their times), to replay the very same session later with `--cam <file>`."""
        self.flip_input, self.max_width = flip_input, (max_width or 10 ** 6)
        self.always_left, self.left_every = left_every == 0, max(1, left_every)
        # gyro / acc: diff_base_s = 0 -> original method (consecutive camera samples, gyro averaged 0.5/0.5
        # with the previous value); > 0 -> samples >= diff_base_s apart (noise independent of the frame rate).
        self.diff_base = diff_base_s
        self.prev_gyro = np.zeros(3)
        self.need_left = True
        self.n_read = 0
        self.q_left, self.lm_left = None, None
        if str(cam).startswith("/dev/video") and str(cam)[10:].isdigit():
            cam = str(cam)[10:]               # /dev/videoN -> camera index N (not a file)
        import cv2
        from signova.wilor_landmarks import make_pipeline
        self.cv2 = cv2
        self.is_file = not str(cam).isdigit()
        self.file_times, self.k_file = None, 0
        if self.is_file:
            side = Path(cam).with_name(Path(cam).stem + "_t.npy")
            self.file_times = np.load(side) if side.exists() else None   # recorded session: real times
        self.record, self.writer, self.rec_t = record, None, []
        self.cap = cv2.VideoCapture(str(cam) if self.is_file else int(cam))
        if not self.is_file:
            # many laptop webcams deliver only ~10 fps at 720p in the default raw (YUYV) format
            self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        if not self.cap.isOpened():
            raise SystemExit(f"cannot open camera {cam}")
        self.grabber = None if self.is_file else _Grabber(self.cap)
        self.pipe, self.hand_conf = make_pipeline(fast_blur=True), hand_conf
        self.prev_box = [None, None]
        self.f_lm, self.f_pos = OneEuro(), OneEuro(min_cutoff=1.0, beta=0.1)
        self.f_lm_left = OneEuro()
        self.t0 = time.monotonic()
        self.last = None          # (t, q, gyro, acc, present) of the previous camera sample
        self.hist = deque()       # (t, q_palm, filtered wrist pos) of recent camera samples with a right hand
        self.next_tick = 0.0
        self.fps = 0.0

    def _record(self, bgr, t):
        if self.writer is None:
            Path(self.record).parent.mkdir(parents=True, exist_ok=True)
            self.writer = self.cv2.VideoWriter(self.record, self.cv2.VideoWriter_fourcc(*"mp4v"), 30.0,
                                               (bgr.shape[1], bgr.shape[0]))
        self.writer.write(bgr)
        self.rec_t.append(t)

    def close(self):
        if self.writer is not None:
            self.writer.release()
            np.save(Path(self.record).with_name(Path(self.record).stem + "_t.npy"), np.array(self.rec_t))
            print(f"rekaman disimpan: {self.record} ({len(self.rec_t)} frame)")
        if self.grabber:
            self.grabber.stop()
        self.cap.release()

    def _sample_before(self, t_ref: float):
        """Newest history sample at least `diff_base` older than t_ref (None if there is none)."""
        for h in reversed(self.hist):
            if t_ref - h[0] >= self.diff_base - 1e-6:
                return h
        return None

    def _derivatives(self, t, q_palm, pos):
        """Palm gyro (sensor frame, rad/s) and linear acceleration (sensor frame, m/s²) from samples spaced
        >= diff_base apart: gyro over [t-b, t], acc = second difference over [t-2b, t-b, t]."""
        while self.hist and t - self.hist[0][0] > 4 * self.diff_base + 0.5:
            self.hist.popleft()
        gyro, acc = np.zeros(3), np.zeros(3)
        if self.diff_base <= 0:   # original: consecutive samples
            if self.hist:
                tb, qb, pb = self.hist[-1]
                g = rot.quat_to_rotvec(rot.quat_mul(rot.quat_inv(qb), q_palm)) / max(t - tb, 1e-3)
                gyro = 0.5 * g + 0.5 * self.prev_gyro
                if len(self.hist) >= 2:
                    ta, _, pa = self.hist[-2]
                    a_w = ((pos - pb) / max(t - tb, 1e-3) - (pb - pa) / max(tb - ta, 1e-3)) / max((t - ta) / 2, 1e-3)
                    acc = rot.quat_to_matrix(q_palm).T @ a_w
            self.prev_gyro = gyro
            return gyro, acc
        b = self._sample_before(t)
        if b is not None:
            tb, qb, pb = b
            gyro = rot.quat_to_rotvec(rot.quat_mul(rot.quat_inv(qb), q_palm)) / (t - tb)
            a = self._sample_before(tb)
            if a is not None:
                ta, _, pa = a
                a_w = ((pos - pb) / (t - tb) - (pb - pa) / (tb - ta)) / ((t - ta) / 2)
                acc = rot.quat_to_matrix(q_palm).T @ a_w
        return gyro, acc

    def read(self):
        """Returns (frames since the last call (50 Hz), BGR image, image landmarks of the detected hands).

        The left hand (if seen) is mirrored to a right hand, as a mirror-built left glove would report
        it, and attached to the frames as `q_left` (latest camera sample, not interpolated)."""
        from signova.virtual_imu import _q_ref, rescale_depth
        from signova.wilor_landmarks import detect_frame
        if self.grabber:
            got = self.grabber.latest()
            if got is None:
                return None
            bgr, t = got[0], got[1] - self.t0
        else:
            ok, bgr = self.cap.read()
            if not ok or (self.file_times is not None and self.k_file >= len(self.file_times)):
                return None
            if self.file_times is not None:
                t = float(self.file_times[self.k_file])
            else:
                t = self.cap.get(self.cv2.CAP_PROP_POS_MSEC) / 1000.0
            self.k_file += 1
        if self.record:
            self._record(bgr, t)
        if self.flip_input:
            bgr = self.cv2.flip(bgr, 1)
        if bgr.shape[1] > self.max_width:
            s = self.max_width / bgr.shape[1]
            bgr = self.cv2.resize(bgr, (self.max_width, round(bgr.shape[0] * s)), interpolation=self.cv2.INTER_AREA)
        rgb = self.cv2.cvtColor(bgr, self.cv2.COLOR_BGR2RGB)
        self.n_read += 1
        if self.always_left:
            self.need_left = True
        run_left = self.need_left and self.n_read % self.left_every == 0
        hands = (0, 1) if run_left else (0,)
        wf, imf, pf, sf, wcf, focal = detect_frame(rgb, self.pipe, self.hand_conf, self.prev_box, hands)
        present = bool(pf[0])
        if not self.need_left:
            self.q_left, self.lm_left = None, None
            self.f_lm_left = OneEuro()
        elif run_left:
            if pf[1]:
                lml = self.f_lm_left(t, wf[1])
                ql_palm, ql_rel = rot.hand_quats(rot.camera_to_world(rot.mirror_x(lml))[None])
                ql_rel = rot.apply_calibration(ql_rel, _q_ref())
                self.q_left = np.concatenate([ql_palm, *[ql_rel[f] for f in rot.FINGERS]])
                self.lm_left = imf[1].copy()
            else:
                self.q_left, self.lm_left = None, None
                self.f_lm_left = OneEuro()
        q_left = self.q_left
        if present:
            lm = self.f_lm(t, wf[0])
            q_palm, q_rel = rot.hand_quats(rot.camera_to_world(lm)[None])
            q_rel = rot.apply_calibration(q_rel, _q_ref())
            q = np.concatenate([q_palm, *[q_rel[f] for f in rot.FINGERS]])
            gyro, acc = np.zeros(3), np.zeros(3)
            if self.last is not None and self.last[4]:
                ql = self.last[1]
                q = q * np.where(np.sum(q * ql, -1, keepdims=True) < 0, -1, 1)
            pos = rot.camera_to_world(rescale_depth(wcf[0][None], focal)[0]) if focal else np.zeros(3)
            pos = self.f_pos(t, pos)
            gyro, acc = self._derivatives(t, q[0], pos)
            self.hist.append((t, q[0], pos))
        else:
            self.hist.clear()
            self.prev_gyro = np.zeros(3)
            q = self.last[1] if self.last is not None else np.tile([1.0, 0, 0, 0], (6, 1))
            gyro, acc = np.zeros(3), np.zeros(3)
        cur = (t, q, gyro, acc, present)
        frames = []
        prev = self.last or cur
        while self.next_tick <= t:
            u = 1.0 if t <= prev[0] else np.clip((self.next_tick - prev[0]) / (t - prev[0]), 0, 1)
            qi = rot.quat_normalize((1 - u) * prev[1] + u * q) if prev[4] and present else q
            frames.append(Frame(self.next_tick, qi, (1 - u) * prev[2] + u * gyro, (1 - u) * prev[3] + u * acc,
                                present, q_left))
            self.next_tick += DT
        self.fps = 0.9 * self.fps + 0.1 / max(t - prev[0], 1e-3) if self.last else 0.0
        self.last = cur
        return frames, bgr, [imf[0] if pf[0] else None, self.lm_left]   # [right, left], None = not seen


# --------------------------------------------------------------------------- #
# Guided test session (letters): the program asks for a letter, the tester signs it
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Glove (Signova watch) source
# --------------------------------------------------------------------------- #


class GloveStream:
    """Watch frames (signova.watch.Frame, absolute quaternions) -> recogniser `Frame`s.

    Pose calibration and heading-drift tracking come from `watch.GloveMonitor` / `PoseCalibration`
    (the same chain the app must use). Nothing is emitted before the calibration; a new calibration
    bumps `cal_version` so the caller can reset its recognisers. Frame time follows the sequence
    number (20 ms per frame, lost frames counted): USB lines arrive in bursts, PC time would jitter.
    `mirror` (left watch): frames are mirrored to a right hand first (`watch.mirror_frame`), as the left
    hand is in the training data; `raw_sink` still gets the unmirrored frame.
    `cal_limits` (default `watch.CAL_LIMITS`, None = accept anything): the calibration takes the first still,
    roughly flat `cal_seconds` window (sliding, checked every 0.1 s; `watch.GloveMonitor`). The first calibration
    searches until it finds one; a recalibration gives up after `CAL_RECAL_TIMEOUT_S` and keeps the previous one.
    """

    CAL_RECAL_TIMEOUT_S = 8.0

    def __init__(self, side: str = "R", cal_delay: float = 2.0, cal_seconds: float = 1.0, mirror: bool = False,
                 cal_limits: dict | None | str = "default"):
        from signova import watch as W
        self.W = W
        self.side, self.mirror = side, mirror
        self.mon = W.GloveMonitor(label=side, cal_limits=W.CAL_LIMITS if cal_limits == "default" else cal_limits)
        self.seq = W.SeqTracker()
        self.cal_at: float | None = cal_delay
        self.cal_seconds = cal_seconds
        self.cal_version = 0
        self.t: float | None = None
        self.raw_sink = None          # callable(t, watch_frame): every frame, also before the calibration
        self.msg = "Tahan tangan DATAR (telapak ke bawah, jari lurus ke depan) & diam: kalibrasi sebentar lagi..."

    def recalibrate(self, delay: float = 1.0) -> None:
        self.cal_at = (self.t or 0.0) + delay
        self.msg = "Kalibrasi ulang: tahan tangan DATAR & diam..."

    @property
    def ready(self) -> bool:
        return self.mon.cal is not None and not self.mon.calibrating

    def push(self, wf) -> Frame | None:
        lost = self.seq.update(wf.seq)
        self.t = 0.0 if self.t is None else self.t + DT * (1 + lost)
        if self.raw_sink is not None:
            self.raw_sink(self.t, wf)
        if self.mirror:
            wf = self.W.mirror_frame(wf)
        if self.cal_at is not None and self.t >= self.cal_at:
            self.mon.start_calibration(self.cal_seconds,
                                       timeout=None if self.mon.cal is None else self.CAL_RECAL_TIMEOUT_S)
            self.cal_at = None
            self.msg = "Kalibrasi... tahan tangan datar & diam"
        had = self.mon.cal
        self.mon.on_frame(wf, self.t)
        if self.mon.calibrating and self.mon.cal_hint:
            self.msg = "Kalibrasi... tahan tangan datar & diam (" + self.mon.cal_hint + ")"
        if self.mon.cal_message:
            self.msg = self.mon.cal_message
            self.mon.cal_message = None
            if self.mon.cal is not None and self.mon.cal is not had:
                self.cal_version += 1
            elif "GAGAL" in self.msg and self.mon.cal is not None:
                self.msg = ("Kalibrasi ulang gagal (" + self.msg.split(": ", 1)[-1] +
                            "), kalibrasi LAMA tetap dipakai (tekan c untuk mencoba lagi)")
        cal = self.mon.cal
        if cal is None or self.mon.calibrating:
            return None
        c = cal.apply(wf)
        q = np.stack([c["q_palm"]] + [c[n] for n in rot.FINGERS])
        return Frame(t=self.t, q=q, gyro=np.asarray(c["gyro"], float), acc=np.asarray(c["acc_lin"], float),
                     present=wf.ok(0))

    def status(self) -> str:
        f = self.mon.last
        if f is None:
            return "menunggu data jam..."
        s = f"{self.mon.fps:4.1f} fps  sensor {self.W.mask_letters(f.ok_mask)}  hilang {self.seq.lost}"
        if f.ok_mask & 0x3F != 0x3F:
            s += "  (SENSOR TIDAK LENGKAP)"
        return s

    def flexion(self) -> dict | None:
        f, cal = self.mon.last, self.mon.cal
        return None if f is None or cal is None else cal.flexion(f)


class _Tagged:
    """Queue adapter: a single-watch source puts (t, x); the shared queue gets (side, t, x)."""

    def __init__(self, q, side):
        self.q, self.side = q, side

    def put(self, item):
        self.q.put((self.side, *item))


def _ble_watches(q, stop, sides, scan_s: float = 5.0, tries: int = 4) -> None:
    """Connect the Signova watches of `sides` ("R", "L") over BLE in ONE asyncio loop (two scans / loops at once
    upset BlueZ) and put (side, t, frame) / (side, None, message) into q."""
    import asyncio
    import time as _time
    sys.path.insert(0, str(ROOT / "tools"))
    import watch_ble as B
    from signova import watch as W

    class Link(B.WatchLink):
        def on_frame_bytes(self, data, t=None):
            try:
                q.put((self.side, self.now(), W.decode_frame(bytes(data))))
            except ValueError:
                pass

        def on_event_bytes(self, data, t=None):
            ev = W.decode_event(bytes(data))
            self.events.append(ev)
            if ev["name"] == "ACK":
                self.acks[ev["seq"]] = ev
            elif ev["name"] == "HELLO":
                self.hello = ev
            elif ev["name"] == "STATUS":
                self.status = ev

    async def run():
        t0 = _time.monotonic()
        links = {}
        for k in range(tries):
            if stop.is_set() or len(links) == len(sides):
                break
            for s in sides:
                if s not in links:
                    q.put((s, None, f"mencari {W.NAMES[s]} lewat Bluetooth (percobaan {k + 1}/{tries})..."))
            found = await B.scan(scan_s)
            for dev, _rssi, side in sorted(found, key=lambda x: x[2] is None):
                if side is not None and (side not in sides or side in links):
                    continue
                link = Link(side or "?", t0)
                try:
                    await B.connect(link, dev, start=False)
                except Exception as e:      # busy / out of range: try the next one
                    q.put(((side or sides[0]), None, f"gagal menyambung {dev.address}: {e}"))
                    continue
                if link.side in sides and link.side not in links:
                    links[link.side] = link
                    await B.start_stream(link)
                    q.put((link.side, None, f"tersambung Bluetooth ke {W.NAMES[link.side]}"))
                else:
                    await link.client.disconnect()
        for s in sides:
            if s not in links:
                q.put((s, None, f"{W.NAMES[s]} tidak ditemukan (menyala? masih tersambung ke HP?)"))
        while not stop.is_set():
            await asyncio.sleep(0.2)
        for link in links.values():
            try:
                await link.cmd(W.CMD_STREAM_STOP, timeout=1.0)
                await link.client.disconnect()
            except Exception:
                pass

    asyncio.run(run())


class GloveSource:
    """Right watch (+ optional left watch) over USB serial, BLE, a watch_serial.py recording (`replay`) or a
    synthetic `demo`, read in background threads and turned into `Frame`s by one GloveStream per hand.
    The right hand drives the timeline; each right frame carries the latest calibrated left pose
    (`Frame.q_left`, mirrored to a right hand) while the left watch is calibrated and its data is fresh."""

    LEFT_STALE_S = 0.25

    def __init__(self, kind: str = "usb", port: str | None = None, path: str | None = None, side: str = "R",
                 cal_delay: float = 2.0, left: str | None = None, port_left: str | None = None,
                 path_left: str | None = None):
        import queue
        import threading
        sys.path.insert(0, str(ROOT / "tools"))
        import watch_hand3d as V
        self.stream = GloveStream(side, cal_delay=cal_delay)
        self.left = GloveStream("L", cal_delay=cal_delay, mirror=True) if left else None
        self.q: "queue.Queue" = queue.Queue()
        self.stop_ev = threading.Event()
        self.ended = False
        self._left_last: tuple | None = None          # (q (6, 4), PC time)
        jobs = []
        ble_sides = [s for s, k in (("R", kind), ("L", left)) if k == "ble"]
        if ble_sides:
            jobs.append((_ble_watches, (self.q, self.stop_ev, ble_sides)))
        for s, k, prt, pth in (("R", kind, port, path), ("L", left, port_left, path_left)):
            if k in (None, "ble"):
                continue
            fn, a = {"usb": (V.usb_source, (prt,)), "replay": (V.replay_source, (pth,)),
                     "demo": (V.demo_source, ())}[k]
            jobs.append((fn, (_Tagged(self.q, s), self.stop_ev, *a)))
        self.threads = []
        self._running = len(jobs)
        for fn, a in jobs:
            def run(fn=fn, a=a):
                try:
                    fn(*a)
                except BaseException as e:   # SystemExit from find_port, serial errors, ...
                    self.q.put(("R", None, f"[TOOL] sumber berhenti: {e}"))
                self.q.put(("R", None, "__END__"))
            th = threading.Thread(target=run, daemon=True)
            th.start()
            self.threads.append(th)

    @property
    def streams(self) -> list[GloveStream]:
        return [self.stream] + ([self.left] if self.left else [])

    @property
    def cal_version(self) -> int:
        return sum(1000 ** i * st.cal_version for i, st in enumerate(self.streams))

    @property
    def ready(self) -> bool:
        return all(st.ready for st in self.streams)

    def recalibrate(self, delay: float = 1.0) -> None:
        for st in self.streams:
            st.recalibrate(delay)

    def read(self, timeout: float = 0.1) -> list[Frame] | None:
        """New right-hand frames (possibly none); None once a source has ended and everything was read."""
        import queue
        if self.ended:
            return None
        out = []
        try:
            item = self.q.get(timeout=timeout)
        except queue.Empty:
            return out
        while True:
            side, t, x = item
            st = self.left if side == "L" and self.left else self.stream
            if t is None:
                if x == "__END__":
                    self._running -= 1
                    if self._running <= 0:
                        self.ended = True
                        break
                else:
                    st.msg = x[7:] if isinstance(x, str) and x.startswith("[TOOL]") else str(x)
            elif (f := st.push(x)) is not None:
                if st is self.left:
                    self._left_last = (f.q, time.monotonic())
                else:
                    if self._left_last is not None and self.left.ready \
                            and time.monotonic() - self._left_last[1] < self.LEFT_STALE_S:
                        f.q_left = self._left_last[0]
                    out.append(f)
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
        return out

    def close(self):
        self.stop_ev.set()
        for th in self.threads:
            th.join(timeout=2.0)


def _draw_stream_panel(img, st: GloveStream, x0: int, y0: int, title: str):
    import cv2
    cv2.putText(img, f"{title}: {st.status()}", (x0, y0), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (200, 200, 200), 1)
    cv2.putText(img, st.msg[:60], (x0, y0 + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (120, 255, 255), 1)
    flex = st.flexion()
    if flex is None:
        return
    names = {"thumb": "jempol", "index": "telunjuk", "middle": "tengah", "ring": "manis", "pinky": "kelingking"}
    for i, (n, v) in enumerate(flex.items()):
        y = y0 + 52 + 24 * i
        cv2.putText(img, names[n], (x0, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        if v == v:
            cv2.rectangle(img, (x0 + 95, y - 13), (x0 + 95 + int(2 * max(0.0, min(v, 120.0))), y + 2), (0, 200, 0), -1)
            cv2.putText(img, f"{v:+4.0f}", (x0 + 345, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        else:
            cv2.putText(img, "--", (x0 + 95, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)


def draw_glove_panel(img, src: GloveSource, y0: int = 230):
    """Connection status, calibration message and a bend bar per finger, per watch (right left, left right)."""
    _draw_stream_panel(img, src.stream, 10, y0, "KANAN")
    if src.left is not None:
        _draw_stream_panel(img, src.left, 460, y0, "KIRI")
    return img


def make_test_targets(letters, reps: int, rng) -> list[str]:
    """`reps` shuffled blocks of all letters, no letter twice in a row (a repeated letter would need
    an extra movement to re-arm, and is not a fair trial)."""
    out: list[str] = []
    for _ in range(reps):
        for _ in range(100):
            block = list(rng.permutation(list(letters)))
            if not out or len(block) < 2 or block[0] != out[-1]:
                break
        out += block
    return out


@dataclass
class Trial:
    trial: int
    target: str
    pred: str                # "-" = nothing recognised before the timeout / skipped
    conf: float
    latency_s: float         # trial start (target shown) -> decision
    outcome: str             # correct / wrong / timeout / skipped
    best_guess: str = ""     # top class of the last classified hold (diagnostics, also for timeouts)
    best_p: float = 0.0


class LetterTestSession:
    """State of a guided session; time comes from the caller (no camera / UI here, so it is testable).

    A trial starts when the previous one ends (or at `start`). The first emitted letter decides the
    trial; nothing within `timeout_s` -> timeout. Events while paused or before `start` are ignored."""

    def __init__(self, targets: list[str], timeout_s: float = 8.0):
        self.targets, self.timeout = list(targets), timeout_s
        self.i, self.results = 0, []
        self.t_trial = None          # None = not started
        self.paused_at = None

    @property
    def done(self) -> bool:
        return self.i >= len(self.targets)

    @property
    def target(self) -> str | None:
        return None if self.done else self.targets[self.i]

    @property
    def running(self) -> bool:
        return self.t_trial is not None and self.paused_at is None and not self.done

    def start(self, t: float):
        if self.t_trial is None:
            self.t_trial = t

    def pause(self, t: float):
        if self.running:
            self.paused_at = t

    def resume(self, t: float):
        if self.paused_at is not None:
            self.t_trial += t - self.paused_at
            self.paused_at = None

    def remaining(self, t: float) -> float:
        if self.t_trial is None:
            return self.timeout
        return max(0.0, self.timeout - ((self.paused_at or t) - self.t_trial))

    def _record(self, t, pred, conf, outcome, best=None) -> Trial:
        bg, bp = best if best else ("", 0.0)
        r = Trial(self.i + 1, self.target, pred, conf, round(t - self.t_trial, 3), outcome, bg, round(bp, 3))
        self.results.append(r)
        self.i += 1
        self.t_trial = t
        return r

    def on_event(self, ev: Event, best=None) -> Trial | None:
        if not self.running:
            return None
        return self._record(ev.t, ev.label, round(ev.conf, 3), "correct" if ev.label == self.target else "wrong",
                            best or (ev.label, ev.conf))

    def tick(self, t: float, best=None) -> Trial | None:
        if self.running and t - self.t_trial >= self.timeout:
            return self._record(t, "-", 0.0, "timeout", best)
        return None

    def skip(self, t: float) -> Trial | None:
        return self._record(t, "-", 0.0, "skipped") if self.running else None

    def undo(self, t: float) -> Trial | None:
        """Drop the last trial (e.g. the tester made the wrong sign by mistake) and ask for it again."""
        if not self.results or self.t_trial is None:
            return None
        r = self.results.pop()
        self.i -= 1
        self.t_trial = t
        if self.paused_at is not None:
            self.paused_at = t
        return r


def summarize_session(results: list[Trial], letters) -> tuple[str, "object"]:
    """Text report + per-letter table (pandas). Skipped trials are excluded from the accuracy."""
    import pandas as pd
    df = pd.DataFrame([r.__dict__ for r in results])
    if df.empty:
        return "belum ada percobaan", df
    scored = df[df.outcome != "skipped"]
    rows = []
    for L in letters:
        d = scored[scored.target == L]
        if len(d):
            wrong = d[d.outcome == "wrong"].pred.value_counts()
            rows.append(dict(letter=L, n=len(d), correct=int((d.outcome == "correct").sum()),
                             timeout=int((d.outcome == "timeout").sum()),
                             confused_with=", ".join(f"{k}×{v}" for k, v in wrong.items())))
    per = pd.DataFrame(rows)
    if not per.empty:
        per["acc"] = (per.correct / per.n).round(2)
    n, c = len(scored), int((scored.outcome == "correct").sum())
    ok = scored[scored.outcome == "correct"]
    lines = [f"percobaan dinilai {n} (dilewati {int((df.outcome == 'skipped').sum())})",
             f"benar {c}/{n} ({c / max(n, 1):.0%}), salah {int((scored.outcome == 'wrong').sum())}, "
             f"tidak terbaca (timeout) {int((scored.outcome == 'timeout').sum())}"]
    if len(ok):
        lines.append(f"waktu sampai benar: median {ok.latency_s.median():.2f} s sejak huruf ditampilkan")
    if not per.empty:
        lines.append("")
        lines.append(per.to_string(index=False))
    return "\n".join(lines), per


def save_session(results: list[Trial], letters, person: str, out_dir: Path, stamp: str) -> Path:
    import pandas as pd
    out_dir.mkdir(parents=True, exist_ok=True)
    base = out_dir / f"huruf_{person}_{stamp}"
    pd.DataFrame([r.__dict__ for r in results]).to_csv(f"{base}.csv", index=False)
    text, _ = summarize_session(results, letters)
    Path(f"{base}_ringkasan.txt").write_text(text + "\n")
    scored = [r for r in results if r.outcome != "skipped"]
    if scored:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        cols = list(letters) + ["-"]
        m = np.zeros((len(letters), len(cols)), int)
        for r in scored:
            if r.target in letters:
                m[list(letters).index(r.target), cols.index(r.pred) if r.pred in cols else -1] += 1
        fig, ax = plt.subplots(figsize=(0.55 * len(cols) + 2, 0.55 * len(letters) + 1.5))
        ax.imshow(m, cmap="Blues")
        for i in range(m.shape[0]):
            for j in range(m.shape[1]):
                if m[i, j]:
                    ax.text(j, i, m[i, j], ha="center", va="center", color="white" if m[i, j] > m.max() / 2 else "black")
        ax.set_xticks(range(len(cols)), [c if c != "-" else "tidak\nterbaca" for c in cols])
        ax.set_yticks(range(len(letters)), letters)
        ax.set_xlabel("keluaran model")
        ax.set_ylabel("huruf yang diminta")
        c = sum(r.outcome == "correct" for r in scored)
        ax.set_title(f"Uji huruf {person}: {c}/{len(scored)} benar")
        fig.tight_layout()
        fig.savefig(f"{base}_confusion.png", dpi=120)
        plt.close(fig)
    return base


def draw_test_overlay(img, sess: LetterTestSession, rec: LetterRecognizer, t: float, last: Trial | None,
                      t_last: float, fps: float):
    import cv2
    h, w = img.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    cv2.rectangle(img, (0, 0), (w, 70), (0, 0, 0), -1)
    n_done, n = len(sess.results), len(sess.targets)
    c = sum(r.outcome == "correct" for r in sess.results)
    cv2.putText(img, f"UJI HURUF  {n_done}/{n}  benar {c}   [spasi] mulai/jeda  [n] lewati  [u] ulangi  "
                     f"[q] selesai", (10, 25), font, 0.55, (255, 255, 255), 1)
    cv2.putText(img, f"{rec.status}   {fps:4.1f} fps", (10, 55), font, 0.6, (180, 220, 255), 1)
    if sess.done:
        msg, sub = "SELESAI", "tekan q untuk simpan & keluar"
    elif sess.t_trial is None:
        msg, sub = f"{sess.target}", "siapkan tangan kanan, tekan SPASI untuk mulai"
    elif sess.paused_at is not None:
        msg, sub = "JEDA", "tekan SPASI untuk lanjut"
    else:
        msg, sub = f"{sess.target}", f"peragakan lalu tahan diam  ({sess.remaining(t):.0f} s)"
    cv2.rectangle(img, (w - 230, 80), (w - 10, 300), (0, 0, 0), -1)
    cv2.putText(img, "peragakan:" if not sess.done else "", (w - 220, 110), font, 0.7, (255, 255, 255), 1)
    scale = 4.0 if len(msg) <= 2 else 1.4
    cv2.putText(img, msg, (w - 200, 250), font, scale, (0, 255, 255), 6 if len(msg) <= 2 else 3)
    cv2.putText(img, sub, (10, h - 20), font, 0.7, (255, 255, 255), 2)
    if last is not None and t - t_last < 1.5:
        ok = last.outcome == "correct"
        col = (0, 200, 0) if ok else (0, 0, 255)
        txt = {"correct": f"BENAR: {last.pred}", "wrong": f"SALAH: terbaca {last.pred} (diminta {last.target})",
               "timeout": f"TIDAK TERBACA ({last.target})", "skipped": f"dilewati ({last.target})"}[last.outcome]
        cv2.rectangle(img, (0, 80), (w - 240, 130), col, -1)
        cv2.putText(img, txt, (10, 117), font, 1.0, (255, 255, 255), 2)
    if rec.last_probs is not None:
        top = np.argsort(rec.last_probs)[::-1][:3]
        for r, k in enumerate(top):
            y = 330 + 26 * r
            cv2.rectangle(img, (w - 230, y - 16), (w - 230 + int(150 * rec.last_probs[k]), y + 4), (0, 160, 255), -1)
            cv2.putText(img, f"{rec.classes[k]}", (w - 75, y), font, 0.55, (255, 255, 255), 1)
    return img


# --------------------------------------------------------------------------- #
# Display
# --------------------------------------------------------------------------- #


def draw_overlay(img, rec: ModalRecognizer, history: list[Event], extra: str = ""):
    import cv2
    h, w = img.shape[:2]
    cv2.rectangle(img, (0, 0), (w, 120), (0, 0, 0), -1)
    act = rec.active
    mode = {"letter": "HURUF", "word": "KATA", "auto": "OTOMATIS"}[rec.mode]
    cv2.putText(img, f"MODE {mode}  [m] ganti  [r] reset  [q] keluar", (10, 25), cv2.FONT_HERSHEY_SIMPLEX,
                0.6, (255, 255, 255), 1)
    cv2.putText(img, f"{act.status}  {extra}", (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (180, 220, 255), 1)
    if history:
        e = history[-1]
        kind = ("  huruf" if e.mode == "letter" else "  kata") if rec.mode == "auto" else ""
        cv2.putText(img, f"{e.label} ({e.conf:.2f}){kind}", (10, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 255, 255), 3)
    txt = format_history(history[-24:])
    cv2.putText(img, txt[-60:], (10, h - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    if act.last_probs is not None:
        top = np.argsort(act.last_probs)[::-1][:3]
        for r, k in enumerate(top):
            y = 140 + 26 * r
            cv2.rectangle(img, (w - 230, y - 16), (w - 230 + int(150 * act.last_probs[k]), y + 4), (0, 160, 255), -1)
            cv2.putText(img, f"{act.classes[k]}", (w - 75, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    return img


def format_history(events: list[Event]) -> str:
    """Spelled letters run together, words separated by spaces: 'MAKAN halo CIL' -> 'Makan CIL'."""
    out = ""
    for i, e in enumerate(events):
        glue = "" if (i and e.mode == "letter" and events[i - 1].mode == "letter") else " "
        out += (glue if out else "") + e.label
    return out


def needs_left(recognizer) -> bool:
    """Only the two-hand letter model reads the left hand (word models and one-hand letter models
    don't): skipping it saves ~20 ms of WiLoR per camera frame."""
    if isinstance(recognizer, AutoRecognizer):
        recognizer = recognizer.letter
    return isinstance(recognizer, LetterRecognizer) and getattr(recognizer.classify, "hands", 1) == 2


def display_image(bgr, width: int):
    """Mirrored (like a mirror) copy of the camera picture, scaled down to `width` px if wider."""
    import cv2
    img = cv2.flip(bgr, 1)
    if width and img.shape[1] > width:
        img = cv2.resize(img, (width, round(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
    return img


def draw_hand(img, lm_img, mirror: bool):
    """lm_img: (21, 3) normalised image landmarks of the right hand, or [right, left] (None = not seen).
    Right hand yellow, left hand magenta."""
    import cv2
    if lm_img is None:
        return
    hands = lm_img if isinstance(lm_img, list) else [lm_img]
    h, w = img.shape[:2]
    for lm, col in zip(hands, ((0, 255, 255), (255, 0, 255))):
        if lm is None:
            continue
        for x, y in lm[:, :2]:
            px = int((1 - x) * w) if mirror else int(x * w)
            cv2.circle(img, (px, int(y * h)), 4, col, -1)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def make_recognizers(args, word_paths):
    letter = LetterRecognizer(LetterModel(args.letter_model), threshold=args.letter_threshold) \
        if args.letter_model.exists() else None
    word = WordRecognizer(WordModel(word_paths), threshold=args.word_threshold) if word_paths else None
    return ModalRecognizer(letter, word, args.mode)


def replay_clips(args, rng) -> list[ClipData]:
    import pandas as pd
    if args.mode == "letter":
        cls = LetterModel(args.letter_model).classes[:-1]
        d = ROOT / "data/virtual_capsi/letters"
        base = {L: load_clip_csv(d / f"{L}_right.csv", L) for L in cls if (d / f"{L}_right.csv").exists()}
        seq = [L for _ in range(args.reps) for L in rng.permutation(list(base))]
        return [augment_clip(base[L], rng) if args.glove_noise else base[L] for L in seq]
    man = pd.read_csv(ROOT / "data/virtual/_manifest.csv")
    man = man[(man.signer == args.signer) & (man.quality != "bad")]
    pick = man.sample(min(args.n, len(man)), random_state=args.seed)
    clips = [load_clip_csv(ROOT / "data/virtual" / f"{r['clip']}.csv", r["gloss"]) for _, r in pick.iterrows()]
    return [augment_clip(c, rng) for c in clips] if args.glove_noise else clips


def cmd_replay(args):
    rng = np.random.default_rng(args.seed)
    word_paths = [ROOT / args.word_dir / args.word_arch / f"test_{args.signer}.pt"] if args.mode == "word" else []
    rec = make_recognizers(args, word_paths)
    clips = replay_clips(args, rng)
    stream, truth = build_replay_stream(clips, gap_s=args.gap, rng=rng)
    events, img = [], None
    if args.show:
        import cv2
        img0 = np.zeros((420, 900, 3), np.uint8)
    t_wall = time.monotonic()
    for f in stream:
        ev = rec.update(f)
        if ev:
            events.append(ev)
        if args.show and int(f.t * FS) % 2 == 0:
            cur = next((lab for lab, a, b in truth if a <= f.t <= b), "-")
            img = draw_overlay(img0.copy(), rec, events, f"t={f.t:5.1f}s  sedang diputar: {cur}")
            cv2.imshow("signova realtime (replay)", img)
            delay = (f.t / args.speed) - (time.monotonic() - t_wall)
            k = cv2.waitKey(max(1, int(delay * 1000))) & 0xFF
            if k == ord("q"):
                break
    ref, hyp = [lab for lab, *_ in truth], [e.label for e in events]
    s = align(ref, hyp)
    n = len(ref)
    print(f"mode {args.mode}: {n} isyarat diputar, {len(hyp)} keluaran")
    print(f"  benar {s['correct']}/{n} ({s['correct'] / n:.0%}), salah {s['sub']}, terlewat {s['del']}, "
          f"keluaran berlebih {s['ins']}")
    # latency: first matching decision after the sign (clip) starts
    lat = []
    for lab, a, b in truth:
        m = [e for e in events if a <= e.t <= b + 1.0 and e.label == lab]
        if m:
            lat.append((m[0].t - a, b - a))
    if lat:
        print(f"  keputusan muncul median {np.median([x for x, _ in lat]):.2f} s setelah isyarat mulai "
              f"(durasi isyarat median {np.median([d for _, d in lat]):.2f} s)")
    print("  ref:", " ".join(ref[:40]))
    print("  hyp:", " ".join(hyp[:40]))
    out = ROOT / "reports/realtime"
    out.mkdir(parents=True, exist_ok=True)
    import pandas as pd
    pd.DataFrame([e.__dict__ for e in events]).to_csv(out / f"replay_{args.mode}_events.csv", index=False)
    pd.DataFrame(truth, columns=["label", "t_start", "t_end"]).to_csv(out / f"replay_{args.mode}_truth.csv",
                                                                      index=False)


def cmd_webcam(args):
    import cv2
    word_paths = sorted((ROOT / args.word_dir / args.word_arch).glob("test_signer*.pt"))
    rec = make_recognizers(args, word_paths)
    src = WebcamSource(args.cam, flip_input=args.flip_input, max_width=args.max_width, left_every=args.left_every,
                       record=getattr(args, "record", None), diff_base_s=args.diff_base)
    history: list[Event] = []
    src.need_left = needs_left(rec.active)
    if args.headless:  # smoke test without a window (e.g. --cam some_video.mp4)
        n = 0
        while (got := src.read()) is not None:
            n += 1
            for f in got[0]:
                if (ev := rec.update(f)):
                    history.append(ev)
                    print(f"t={ev.t:5.2f}s [{ev.mode}] {ev.label} ({ev.conf:.2f})", flush=True)
        src.close()
        evs = rec.flush()
        for ev in (evs if isinstance(evs, list) else [evs] if evs else []):
            history.append(ev)
            print(f"t={ev.t:5.2f}s [{ev.mode}] {ev.label} ({ev.conf:.2f})  (end of stream)", flush=True)
        print(f"{n} camera frames, {len(history)} outputs")
        return
    print("webcam siap. Tangan KANAN di depan kamera. Tombol: m = ganti mode (huruf -> kata -> otomatis), "
          "r = reset, q = keluar")
    try:
        while True:
            got = src.read()
            if got is None:
                break
            frames, bgr, lm = got
            for f in frames:
                ev = rec.update(f)
                if ev:
                    history.append(ev)
                    print(f"[{ev.mode}] {ev.label} ({ev.conf:.2f})", flush=True)
            src.need_left = needs_left(rec.active)
            img = display_image(bgr, args.display_width)  # mirrored, scaled for the window
            draw_hand(img, lm, mirror=True)
            draw_overlay(img, rec, history, f"{src.fps:4.1f} fps")
            cv2.imshow("signova realtime (webcam)", img)
            k = cv2.waitKey(1) & 0xFF
            if k == ord("q"):
                break
            if k == ord("m"):
                rec.toggle()
            if k == ord("r"):
                history.clear()
                rec.active.reset()
    finally:
        src.close()
        cv2.destroyAllWindows()


# Glove fine-tuned letter models: since 2026-12-17 trained on clips rebuilt with the hinge drift tracker
# (tools/rebuild_glove_letters.py), matching the runtime pipeline; models/letters_glove = old tracker, kept.
GLOVE_LETTER_DIR = ROOT / "models/letters_glove_hinge"


def cmd_glove(args):
    from signova import wl_bisindo as wl
    if args.letter_model is None:      # one watch: 10 one-hand letters; two watches: all 26 (two-hand model)
        name = "mlp_two26" if args.left else "mlp_one10"
        ft = GLOVE_LETTER_DIR / f"{name}_ft.pt"
        args.letter_model = ft if ft.exists() else ROOT / f"models/letters/{name}.pt"
    print(f"model huruf: {args.letter_model.relative_to(ROOT) if args.letter_model.is_relative_to(ROOT) else args.letter_model}")
    word_paths = sorted((ROOT / args.word_dir / args.word_arch).glob("test_signer*.pt"))
    rec = make_recognizers(args, word_paths)
    vocab = {"one-hand": wl.ONE_HAND, "wl": wl.GLOSSES}.get(args.vocab)
    if vocab is not None and rec.recs["word"] is not None:
        wr = rec.recs["word"]
        wr.classify = VocabMask(wr.classify, vocab)
        print(f"kosakata kata: {len(vocab)} kata ({args.vocab})")
    kind = "ble" if args.ble else "replay" if args.replay else "demo" if args.demo else "usb"
    check_glove_ports(kind, args.port, args.left, args.port_left)
    src = GloveSource(kind, port=args.port, path=args.replay, cal_delay=args.cal_delay, left=args.left,
                      port_left=args.port_left, path_left=args.replay_left)
    history: list[Event] = []
    cal_seen = 0

    def handle(ev):
        history.append(ev)
        print(f"t={ev.t:6.2f}s [{ev.mode}] {ev.label} ({ev.conf:.2f})", flush=True)

    def feed(frames):
        nonlocal cal_seen
        if src.cal_version != cal_seen:      # new pose calibration: start clean
            cal_seen = src.cal_version
            rec.active.reset()
        for f in frames:
            if (ev := rec.update(f)):
                handle(ev)

    hands = "KEDUA tangan" if args.left else "tangan kanan"
    print(f"glove ({kind}{', kiri ' + args.left if args.left else ''}): tahan {hands} DATAR & diam di awal (kalibrasi). "
          "Tombol jendela: m = ganti mode, c = kalibrasi ulang, r = reset, q = keluar", flush=True)
    if args.left:
        print("  Huruf satu tangan (C E I J L O R U V Z): biarkan tangan kiri turun / menggantung.", flush=True)
    last_msg = {}
    try:
        if args.headless:
            while (frames := src.read()) is not None:
                feed(frames)
                for st in src.streams:
                    if st.msg != last_msg.get(st.side):
                        last_msg[st.side] = st.msg
                        print(f"  [{st.side}] {st.msg}", flush=True)
            evs = rec.flush()
            for ev in (evs if isinstance(evs, list) else [evs] if evs else []):
                handle(ev)
            print(f"{src.stream.seq.received} frame jam, {len(history)} keluaran: {format_history(history)}")
            return
        import cv2
        canvas = np.zeros((420, 900, 3), np.uint8)
        while (frames := src.read(0.03)) is not None:
            feed(frames)
            img = draw_overlay(canvas.copy(), rec, history)
            draw_glove_panel(img, src)
            cv2.imshow("signova realtime (glove)", img)
            k = cv2.waitKey(1) & 0xFF
            if k == ord("q"):
                break
            if k == ord("m"):
                rec.toggle()
            if k == ord("c"):
                src.recalibrate()
            if k == ord("r"):
                history.clear()
                rec.active.reset()
    finally:
        src.close()
        if not args.headless:
            import cv2
            cv2.destroyAllWindows()


def check_glove_ports(kind: str, port: str | None, left: str | None, port_left: str | None) -> None:
    """Two watches on USB need explicit ports (auto-detect only works with one)."""
    if kind == "usb" and left == "usb" and not (port and port_left):
        import glob
        ports = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
        raise SystemExit("Dua jam lewat USB: sebutkan --port (kanan) dan --port-left (kiri). Port yang ada: "
                         + (", ".join(ports) or "tidak ada") + ". (Cabut satu jam untuk tahu port mana milik siapa.)")


def cmd_test(args):
    import cv2
    rng = np.random.default_rng(args.seed)
    model = LetterModel(args.letter_model)
    letters = [c for c in model.classes if c != "idle"]
    if args.letters:
        bad = set(args.letters) - set(letters)
        if bad:
            raise SystemExit(f"huruf {sorted(bad)} tidak ada di model ({''.join(letters)})")
        letters = [c for c in letters if c in args.letters]
    rec = LetterRecognizer(model, threshold=args.letter_threshold)
    sess = LetterTestSession(make_test_targets(letters, args.reps, rng), timeout_s=args.timeout)
    src = WebcamSource(args.cam, flip_input=args.flip_input, max_width=args.max_width, left_every=args.left_every,
                       record=getattr(args, "record", None), diff_base_s=args.diff_base)
    src.need_left = needs_left(rec)
    stamp = time.strftime("%Y%m%d_%H%M")
    print(f"uji huruf: {len(sess.targets)} percobaan ({''.join(letters)} × {args.reps}), batas {args.timeout:.0f} s.")
    print("tombol: spasi = mulai/jeda, n = lewati, u = ulangi percobaan terakhir, q = selesai & simpan")
    last, t_last, t = None, -9.0, 0.0

    def best():
        if rec.last_probs is None:
            return None
        k = int(np.argmax(rec.last_probs))
        return rec.classes[k], float(rec.last_probs[k])

    def report(r):
        nonlocal last, t_last
        last, t_last = r, t
        print(f"#{r.trial:3d} diminta {r.target}  -> {r.pred:5s} {r.outcome:8s} ({r.latency_s:.1f} s)", flush=True)

    try:
        while True:
            got = src.read()
            if got is None:
                break
            frames, bgr, lm = got
            for f in frames:
                t = f.t
                ev = rec.update(f)
                if ev and (r := sess.on_event(ev)):
                    report(r)
                elif (r := sess.tick(f.t, best())):
                    report(r)
                    rec.last_probs = None
            img = display_image(bgr, args.display_width)
            draw_hand(img, lm, mirror=True)
            draw_test_overlay(img, sess, rec, t, last, t_last, src.fps)
            cv2.imshow("signova uji huruf", img)
            k = cv2.waitKey(1) & 0xFF
            if k == ord("q"):
                break
            if k == ord(" "):
                if sess.t_trial is None:
                    sess.start(t)
                    rec.reset()
                elif sess.paused_at is None:
                    sess.pause(t)
                else:
                    sess.resume(t)
                    rec.reset()
            if k == ord("n") and (r := sess.skip(t)):
                report(r)
            if k == ord("u") and (r := sess.undo(t)):
                print(f"   ulangi #{r.trial} ({r.target})", flush=True)
                last = None
                rec.reset()
    finally:
        src.close()
        cv2.destroyAllWindows()
    if not sess.results:
        print("tidak ada percobaan, tidak disimpan")
        return
    base = save_session(sess.results, letters, args.person, ROOT / "reports/realtime/sessions", stamp)
    print()
    print(summarize_session(sess.results, letters)[0])
    print(f"\ntersimpan: {base}.csv, {base.name}_ringkasan.txt, {base.name}_confusion.png")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("replay", "webcam"):
        p = sub.add_parser(name)
        p.add_argument("--mode", choices=["letter", "word"] + (["auto"] if name == "webcam" else []), default="letter",
                       help="letter / word (manual) or auto = both at once (webcam; key m cycles the modes)")
        # webcam reads both hands -> two-hand model; replay letter clips (CAPSI CSV) hold the right hand only
        p.add_argument("--letter-model", type=Path,
                       default=ROOT / ("models/letters/mlp_two26.pt" if name == "webcam" else "models/letters/mlp_one10.pt"))
        p.add_argument("--word-arch", default="cnn30" if name == "replay" else "cnn27")
        p.add_argument("--word-dir", default="models/phase3_combined" if name == "webcam" else "models/phase3",
                       help="word model folder: models/phase3 (WL 32 words) or models/phase3_combined (+40 Kata, 63 words)")
        p.add_argument("--letter-threshold", type=float, default=0.5)
        p.add_argument("--word-threshold", type=float, default=0.5)
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--threads", type=int, default=2)
    r = sub.choices["replay"]
    r.add_argument("--signer", default="signer3", help="word mode: WL signer (its LOSO model is used)")
    r.add_argument("--n", type=int, default=40, help="word mode: number of clips")
    r.add_argument("--reps", type=int, default=3, help="letter mode: repetitions of each letter")
    r.add_argument("--gap", type=float, default=1.0, help="rest between signs, s")
    r.add_argument("--no-glove-noise", dest="glove_noise", action="store_false")
    r.add_argument("--show", action="store_true", help="window, played at real-time speed")
    r.add_argument("--speed", type=float, default=1.0)
    w = sub.choices["webcam"]
    w.add_argument("--cam", default="0", help="camera index (2 or /dev/video2) or a video file")
    w.add_argument("--max-width", type=int, default=0, help="scale larger camera pictures down to this width (0 = never; fast: 1280)")
    w.add_argument("--left-every", type=int, default=0,
                   help="0 = left hand on every frame always (original); n = only when the model needs it, every n-th frame (fast: 1)")
    w.add_argument("--diff-base", type=float, default=0.0,
                   help="gyro/acc from samples this far apart in s (0 = original, consecutive samples)")
    w.add_argument("--record", help="save the raw camera session to this .mp4 (replay later with --cam FILE)")
    w.add_argument("--display-width", type=int, default=960, help="window width in px (0 = camera size)")
    w.add_argument("--flip-input", action="store_true",
                   help="camera already mirrors its picture (your raised RIGHT hand is drawn magenta = left): flip it back")
    w.add_argument("--headless", action="store_true", help="no window, print outputs (smoke test)")
    g = sub.add_parser("glove", help="Signova watch: right hand (+ left with --left) over USB / BLE")
    g.add_argument("--mode", choices=["letter", "word", "auto"], default="letter")
    # right glove only -> one-hand letter model (C E I J L O R U V Z)
    g.add_argument("--letter-model", type=Path, default=None,
                   help="default: the glove fine-tuned model models/letters_glove_hinge/mlp_one10_ft.pt "
                        "(two watches: mlp_two26_ft.pt) if it exists, else models/letters/mlp_one10.pt")
    g.add_argument("--word-arch", default="cnn27")
    g.add_argument("--word-dir", default="models/phase3_combined",
                   help="models/phase3 (WL 32 words) or models/phase3_combined (+40 Kata, 63 words)")
    g.add_argument("--vocab", choices=["one-hand", "wl", "model"], default="one-hand",
                   help="words the recogniser may output: one-hand = 28 WL words without the left hand (right watch), "
                        "wl = 32 WL words, model = every word of the model")
    g.add_argument("--letter-threshold", type=float, default=0.5)
    g.add_argument("--word-threshold", type=float, default=0.5)
    gs = g.add_mutually_exclusive_group()
    gs.add_argument("--ble", action="store_true", help="over Bluetooth (default: USB)")
    gs.add_argument("--replay", help="play back a watch_serial.py --out recording")
    gs.add_argument("--demo", action="store_true", help="synthetic watch, no hardware")
    g.add_argument("--port", help="USB port of the right watch (default: auto-detect)")
    g.add_argument("--left", choices=["usb", "ble", "replay", "demo"], default=None,
                   help="also read the LEFT watch (mirrored to a right hand) -> two-hand letter model, all 26 letters")
    g.add_argument("--port-left", help="USB port of the left watch")
    g.add_argument("--replay-left", help="left-watch recording for --left replay")
    g.add_argument("--cal-delay", type=float, default=2.0, help="s after start before the flat-hand calibration")
    g.add_argument("--headless", action="store_true", help="no window, print outputs")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("--threads", type=int, default=2)
    te = sub.add_parser("test", help="guided letter test with the webcam, scored and saved")
    te.add_argument("--person", default="p01", help="tester name/ID (file name)")
    te.add_argument("--reps", type=int, default=5, help="repetitions of each letter")
    te.add_argument("--letters", type=lambda s: list(s.upper()), default=None, help="subset, e.g. CILV")
    te.add_argument("--timeout", type=float, default=8.0, help="seconds per trial before 'not recognised'")
    te.add_argument("--letter-model", type=Path, default=ROOT / "models/letters/mlp_two26.pt")
    te.add_argument("--letter-threshold", type=float, default=0.5)
    te.add_argument("--cam", default="0", help="camera index (2 or /dev/video2)")
    te.add_argument("--max-width", type=int, default=0, help="scale larger camera pictures down to this width (0 = never; fast: 1280)")
    te.add_argument("--left-every", type=int, default=0,
                   help="0 = left hand on every frame always (original); n = only when the model needs it, every n-th frame (fast: 1)")
    te.add_argument("--diff-base", type=float, default=0.0,
                   help="gyro/acc from samples this far apart in s (0 = original, consecutive samples)")
    te.add_argument("--record", help="save the raw camera session to this .mp4 (replay later with --cam FILE)")
    te.add_argument("--display-width", type=int, default=960, help="window width in px (0 = camera size)")
    te.add_argument("--flip-input", action="store_true",
                   help="camera already mirrors its picture (your raised RIGHT hand is drawn magenta = left): flip it back")
    te.add_argument("--seed", type=int, default=None)
    te.add_argument("--threads", type=int, default=2)
    args = ap.parse_args(argv)
    import torch
    torch.set_num_threads(args.threads)
    {"replay": cmd_replay, "webcam": cmd_webcam, "glove": cmd_glove, "test": cmd_test}[args.cmd](args)


if __name__ == "__main__":
    main()
