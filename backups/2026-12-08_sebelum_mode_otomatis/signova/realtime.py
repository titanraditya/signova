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
  glove   (Phase 4) serial / BLE

    .venv/bin/python -m signova.realtime replay --mode letter
    .venv/bin/python -m signova.realtime replay --mode word --signer signer3
    .venv-wilor/bin/python -m signova.realtime webcam            # keys: m mode, r reset, q quit
    .venv-wilor/bin/python -m signova.realtime test --person nama  # guided letter test session, scored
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
        return Event(f.t, self.mode, self.classes[k], float(p[k]), self.buf[0].t, f.t)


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


class ModalRecognizer:
    """Manual mode switch: only the selected recognizer runs."""

    def __init__(self, letter: LetterRecognizer | None, word: WordRecognizer | None, mode: str = "letter"):
        self.recs = {"letter": letter, "word": word}
        self.mode = mode if self.recs[mode] is not None else next(k for k, v in self.recs.items() if v)

    @property
    def active(self):
        return self.recs[self.mode]

    def toggle(self):
        other = "word" if self.mode == "letter" else "letter"
        if self.recs[other] is not None:
            self.mode = other
            self.active.reset()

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


def build_replay_stream(clips: list[ClipData], gap_s: float = 1.0, transition_s: float = 0.3, rng=None):
    """Join clips with rest gaps (last pose held, tiny noise) and slerp transitions. Returns
    (frames, truth) with truth = [(label, t_start, t_end), ...] in stream time."""
    rng = rng or np.random.default_rng(0)
    frames, truth, n = [], [], 0

    def emit(q, g, a):
        nonlocal n
        frames.append(Frame(n * DT, rot.quat_normalize(q), g, a))
        n += 1

    prev_q = None
    for c in clips:
        if prev_q is not None:
            for _ in range(int(round(gap_s * FS))):          # rest: hold the last pose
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
    mode = "HURUF" if rec.mode == "letter" else "KATA"
    cv2.putText(img, f"MODE {mode}  [m] ganti  [r] reset  [q] keluar", (10, 25), cv2.FONT_HERSHEY_SIMPLEX,
                0.6, (255, 255, 255), 1)
    cv2.putText(img, f"{act.status}  {extra}", (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (180, 220, 255), 1)
    if history:
        e = history[-1]
        cv2.putText(img, f"{e.label} ({e.conf:.2f})", (10, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 255, 255), 3)
    sep = "" if rec.mode == "letter" else " "
    txt = sep.join(e.label for e in history[-24:])
    cv2.putText(img, txt[-60:], (10, h - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    if act.last_probs is not None:
        top = np.argsort(act.last_probs)[::-1][:3]
        for r, k in enumerate(top):
            y = 140 + 26 * r
            cv2.rectangle(img, (w - 230, y - 16), (w - 230 + int(150 * act.last_probs[k]), y + 4), (0, 160, 255), -1)
            cv2.putText(img, f"{act.classes[k]}", (w - 75, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    return img


def needs_left(recognizer) -> bool:
    """Only the two-hand letter model reads the left hand (word models and one-hand letter models
    don't): skipping it saves ~20 ms of WiLoR per camera frame."""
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
        if (ev := rec.flush()):
            history.append(ev)
            print(f"t={ev.t:5.2f}s [{ev.mode}] {ev.label} ({ev.conf:.2f})  (end of stream)", flush=True)
        print(f"{n} camera frames, {len(history)} outputs")
        return
    print("webcam siap. Tangan KANAN di depan kamera. Tombol: m = ganti mode, r = reset, q = keluar")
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
        p.add_argument("--mode", choices=["letter", "word"], default="letter")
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
    {"replay": cmd_replay, "webcam": cmd_webcam, "test": cmd_test}[args.cmd](args)


if __name__ == "__main__":
    main()
