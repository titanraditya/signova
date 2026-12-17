"""Copy what the Flutter app (app/) needs from the Python side, and write cross-language test fixtures.

    .venv/bin/python tools/export_app_assets.py            # models + parity + replay clips + test fixtures
    .venv/bin/python tools/export_app_assets.py --no-replay

Writes
  app/assets/models/<name>.onnx|.json      ONNX models from models/onnx/ (run signova.export_onnx first)
  app/assets/models/parity.json            per model: synthetic inputs + ONNX Runtime (Python) outputs; the app's
                                           "Cek model" screen runs the same inputs on the phone and compares
  app/assets/replay/                       a few virtual CSV clips for the replay source (git-ignored: dataset
                                           derived; for development builds only, do not distribute)
  app/test/fixtures/replay/                two SYNTHETIC clips + the stream `realtime.build_replay_stream`
                                           makes from them without noise (Dart replay must match it)
  app/test/fixtures/recognizer/            replay streams (letters / words / mixed, glove-like noise) run through
                                           realtime.Letter/Word/AutoRecognizer with every model call recorded
                                           (features in, probabilities out) and the events; the Dart recognizers
                                           must compute the same features and emit the same events
                                           (git-ignored: dataset derived)
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

from signova import rotations as rot
from signova import realtime as rt

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
MODELS = ["letters_one10", "letters_two26", "words_phase3_combined_cnn27", "words_phase3_combined_cnn30"]
# glove fine-tuned letter models: bundled when signova.export_onnx produced them (the app falls back
# to the video-trained model otherwise)
GLOVE_MODELS = ["letters_one10_glove", "letters_two26_glove"]
PARITY_ROWS = {"letters": 8, "words": 3}


def export_models(out: Path) -> None:
    import onnxruntime as ort
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(0)
    parity = {}
    glove = [m for m in GLOVE_MODELS if (ROOT / "models" / "onnx" / f"{m}.onnx").exists()]
    for stale in set(GLOVE_MODELS) - set(glove):
        for ext in (".onnx", ".json"):
            (out / f"{stale}{ext}").unlink(missing_ok=True)
    for name in MODELS + glove:
        src = ROOT / "models" / "onnx" / f"{name}.onnx"
        if not src.exists():
            raise SystemExit(f"{src} missing: run `.venv/bin/python -m signova.export_onnx` first")
        shutil.copy(src, out / src.name)
        shutil.copy(src.with_suffix(".json"), out / f"{name}.json")
        meta = json.loads(src.with_suffix(".json").read_text())
        shape = [PARITY_ROWS[meta["kind"]]] + meta["input_shape"][1:]
        # inputs on the scale the model sees in use: per-channel mean ± 1.5 std of its training data
        ck_stats = _norm_stats(meta)
        x = (ck_stats[0] + 1.5 * ck_stats[1] * rng.standard_normal(shape)).astype(np.float32)
        sess = ort.InferenceSession(str(src), providers=["CPUExecutionProvider"])
        y = sess.run(None, {meta["input"]: x})[0]
        parity[name] = {"input": meta["input"], "shape": shape, "x": x.ravel().tolist(), "y": y.ravel().tolist()}
        print(f"{name}: {src.stat().st_size / 1e6:.1f} MB, parity {shape} -> {list(y.shape)}")
    (out / "parity.json").write_text(json.dumps(parity))


def _norm_stats(meta):
    """Mean / std used inside the graph (read back from the first source checkpoint)."""
    src = meta["source"][0] if isinstance(meta["source"], list) else meta["source"]
    ck = rt._torch_load(ROOT / src)
    return np.asarray(ck["mean"], np.float32), np.asarray(ck["std"], np.float32)


CAPSI = ROOT / "data/virtual_capsi/letters"
LEFT_COLS = [f"left_{sn}_{c}" for sn in rot.SENSORS for c in "wxyz"]


def _capsi_letter_with_left(L: str) -> pd.DataFrame:
    """CAPSI right-hand clip + `left_*` columns: the left hand (already mirrored to a right one, like the
    two-hand letter model's training data) at the same video time, nearest sample within 30 ms; empty
    where the left hand was not tracked. One-hand letters get empty left columns."""
    man = pd.read_csv(CAPSI / "_manifest.csv")
    start = lambda hand: float(man[(man.letter == L) & (man.hand == hand)].t_start.iloc[0])  # noqa: E731
    df = pd.read_csv(CAPSI / f"{L}_right.csv")
    left = pd.DataFrame(np.nan, index=df.index, columns=LEFT_COLS)
    f = CAPSI / f"{L}_left.csv"
    if f.exists():
        dl = pd.read_csv(f)
        tl = dl["t"].to_numpy() + start("left")
        src = [c[len("left_"):] for c in LEFT_COLS]
        for i, t in enumerate(df["t"].to_numpy() + start("right")):
            j = int(np.argmin(np.abs(tl - t)))
            if abs(tl[j] - t) < 0.03:
                left.iloc[i] = dl.loc[j, src].to_numpy(float)
    return pd.concat([df, left], axis=1)


def export_replay(out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    (out / "words").mkdir(parents=True)
    (out / "letters").mkdir(parents=True)
    index = []
    man = pd.read_csv(ROOT / "data/virtual/_manifest.csv")
    man = man[man.quality == "ok"].sort_values("clip")
    for _, r in man.groupby("label_id").head(1).iterrows():
        clip = r["clip"]
        shutil.copy(ROOT / "data/virtual" / f"{clip}.csv", out / "words" / f"{clip}.csv")
        index.append({"file": f"words/{clip}.csv", "kind": "word", "label": r["gloss"], "signer": r["signer"],
                      "t_sign_start": float(r["t_sign_start"]), "t_sign_end": float(r["t_sign_end"])})
    for L in [chr(c) for c in range(ord("A"), ord("Z") + 1)]:
        df = _capsi_letter_with_left(L)
        df.to_csv(out / "letters" / f"{L}.csv", index=False, float_format="%.6f")
        index.append({"file": f"letters/{L}.csv", "kind": "letter", "label": L, "signer": "capsi",
                      "two_hands": bool(df["left_palm_w"].notna().any())})
    (out / "index.json").write_text(json.dumps(index, indent=1, ensure_ascii=False))
    print(f"replay: {sum(e['kind'] == 'word' for e in index)} word clips, "
          f"{sum(e['kind'] == 'letter' for e in index)} letter clips")


def _synthetic_clip(seed: int, n: int, fps: float, label: str) -> pd.DataFrame:
    """Smoothly rotating palm + bending fingers, irregular timestamps like video (not dataset-derived)."""
    rng = np.random.default_rng(seed)
    t = np.cumsum(np.r_[0, 1 / fps + rng.uniform(-0.004, 0.004, n - 1)])
    phase = np.linspace(0, 1, n)[:, None]
    rv = np.zeros((n, 6, 3))
    rv[:, 0] = phase * rng.normal(0, 0.8, 3)                     # palm turns
    rv[:, 1:, 1] = phase * rng.uniform(0.2, 1.4, 5)              # fingers bend about y
    q = rot.quat_from_rotvec(rv)
    for i in range(6):
        q[:, i] = rot.enforce_continuity(q[:, i])
    cols = {"t": t, "label": label, "signer": "synthetic", "source": "virtual"}
    for i, s in enumerate(rot.SENSORS):
        for j, c in enumerate("wxyz"):
            cols[f"{s}_{c}"] = q[:, i, j]
    for j, c in enumerate("xyz"):
        cols[f"gyro_{c}"] = rng.normal(0, 0.5, n)
        cols[f"acc_{c}"] = rng.normal(0, 1.0, n)
    return pd.DataFrame(cols)


class _NoNoise:
    def normal(self, loc, scale, size):
        return np.zeros(size)


class _Scripted:
    """Recognizer stub (as in tests/test_realtime.py): emits events at their decision time; `moving` spans
    are open word segments."""

    def __init__(self, mode, events, moving=()):
        self.mode, self.events, self.moving = mode, list(events), list(moving)
        self.classes, self.status, self.last_probs = ["x", "idle"], "", None
        self.active, self.start = False, 0.0

    def reset(self):
        pass

    def update(self, f):
        self.active = False
        for a, b in self.moving:
            if a <= f.t < b:
                self.active, self.start = True, a
        for e in self.events:
            if abs(e.t - f.t) < 1e-6:
                return e
        return None

    def flush(self):
        return None


def _arbiter_cases(n: int = 400, seed: int = 11) -> list:
    """Random letter / word event scripts through realtime.AutoRecognizer (synthetic: no data)."""
    rng = np.random.default_rng(seed)
    grid = lambda x: round(round(x * 50) / 50, 2)  # noqa: E731 - frame times
    cases = []
    for _ in range(n):
        L, W, moving = [], [], []
        for _ in range(int(rng.integers(0, 6))):
            t0 = grid(rng.uniform(0, 6))
            t1 = grid(t0 + rng.uniform(0.3, 0.6))
            L.append(rt.Event(t1, "letter", str(rng.choice(list("ABCILOUV"))), float(rng.uniform(0.5, 1)), t0, t1,
                              hands=2 if rng.random() < 0.2 else 1))
        for _ in range(int(rng.integers(0, 4))):
            t0 = grid(rng.uniform(0, 6))
            t1 = grid(t0 + rng.uniform(0.3, 2.0))
            W.append(rt.Event(grid(t1 + 0.3), "word", str(rng.choice(["Makan", "Saya", "Teman", "Minum"])),
                              float(rng.uniform(0.5, 1)), t0, t1))
            if rng.random() < 0.7:
                moving.append((t0, grid(t1 + 0.3)))
        auto = rt.AutoRecognizer(_Scripted("letter", L), _Scripted("word", W, moving))
        out = []
        for i in range(int(9.0 * rt.FS)):
            f = rt.Frame(round(i * rt.DT, 2), np.tile([1.0, 0, 0, 0], (6, 1)), np.zeros(3), np.zeros(3))
            if (e := auto.update(f)) is not None:
                out.append(e)
            out += auto.drain(f.t)
        out += auto.flush()
        ev = lambda e: [e.t, e.mode, e.label, e.conf, e.t_start, e.t_end, e.hands]  # noqa: E731
        cases.append({"letters": [ev(e) for e in L], "words": [ev(e) for e in W], "moving": moving,
                      "out": [ev(e) for e in out], "dropped": [ev(e) for e in auto.dropped]})
    return cases


def export_test_fixtures(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    clips = []
    for seed, n, fps, label in [(1, 40, 29.97, "Makan"), (2, 25, 27.7, "Saya")]:
        df = _synthetic_clip(seed, n, fps, label)
        path = out / f"synthetic_{label.lower()}.csv"
        df.to_csv(path, index=False, float_format="%.6f")
        clips.append(rt.load_clip_csv(path))
    frames, truth = rt.build_replay_stream(clips, gap_s=1.0, transition_s=0.3, rng=_NoNoise())
    exp = {
        "gap_s": 1.0, "transition_s": 0.3,
        "t": [f.t for f in frames],
        "q": np.stack([f.q for f in frames]).ravel().tolist(),
        "gyro": np.stack([f.gyro for f in frames]).ravel().tolist(),
        "acc": np.stack([f.acc for f in frames]).ravel().tolist(),
        "truth": [[lbl, t0, t1] for lbl, t0, t1 in truth],
    }
    (out / "replay_expected.json").write_text(json.dumps(exp))
    cases = _arbiter_cases()
    (out.parent / "arbiter_cases.json").write_text(json.dumps(cases))
    print(f"arbiter cases: {len(cases)}, {sum(len(c['out']) for c in cases)} outputs, "
          f"{sum(len(c['dropped']) for c in cases)} dropped")
    print(f"test fixtures: {len(frames)} stream frames from 2 synthetic clips")


def _two_hand_letter_stream(rng):
    """Letters A-Z with their (mirrored) left hand, like the app's letter replay."""
    clips, lefts = [], []
    for L in [chr(c) for c in range(ord("A"), ord("Z") + 1)]:
        df = _capsi_letter_with_left(L)
        ql = df[LEFT_COLS].to_numpy(float).reshape(-1, 6, 4)
        clips.append(rt.ClipData(df.t.to_numpy(), np.stack([df[[f"{sn}_{c}" for c in "wxyz"]].to_numpy()
                                                             for sn in rot.SENSORS], 1),
                                 df[["gyro_x", "gyro_y", "gyro_z"]].to_numpy(),
                                 np.nan_to_num(df[["acc_x", "acc_y", "acc_z"]].to_numpy()), L))
        lefts.append(ql)
    frames, truth = rt.build_replay_stream(clips, gap_s=0.6, rng=rng)
    # the clip frames use sample idx = first sample at / after each 50 Hz grid time (as build_replay_stream)
    for c, ql, (_, a, b) in zip(clips, lefts, truth):
        tt = c.t - c.t[0]
        idx = np.clip(np.searchsorted(tt, np.arange(0, tt[-1] + 1e-9, rt.DT)), 0, len(tt) - 1)
        k0 = int(round(a / rt.DT))
        for n, i in enumerate(idx):
            if not np.isnan(ql[i]).any():
                frames[k0 + n].q_left = rot.quat_normalize(ql[i])
    return frames, truth


class _Recorder:
    """Wraps realtime.LetterModel / WordModel: records features in, probabilities out."""

    def __init__(self, model, kind: str):
        self.m, self.kind, self.calls = model, kind, []
        self.classes = model.classes
        self.hands = getattr(model, "hands", 1)

    def __call__(self, *args):
        from signova import dataset as ds
        from signova import letters as lt
        p = self.m(*args)
        if self.kind == "letters":
            x = lt.features(args[0])
        else:
            nf = self.m.nets[0][3]
            x = np.stack([ds.features(qi, gi, ai, nf) for qi, gi, ai in zip(*args)])
        self.calls.append({"shape": list(x.shape), "x": x.astype(np.float32).ravel().tolist(),
                           "p": np.asarray(p, np.float32).ravel().tolist()})
        return p


def export_recognizer_fixtures(out: Path, seed: int = 7) -> None:
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    import eval_auto as ea
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    letter_model = rt.LetterModel(ROOT / "models/letters/mlp_two26.pt")
    word_model = rt.WordModel(sorted((ROOT / "models/phase3_combined/cnn27").glob("test_signer*.pt")))
    letters = ea.letter_clips(rng)

    seq = [str(L) for L in rng.permutation(ea.ONE_HAND)]
    words = ea.word_clips("signer3", 6, rng)
    units = ea.spelled_units(letters, 2, rng)
    mixed, gaps = [], []
    for item in [words[0], units[0], words[1], words[2], units[1]]:
        if isinstance(item, list):
            mixed += item
            gaps += [1.0] + [0.0] * (len(item) - 1)
        else:
            mixed.append(item)
            gaps.append(1.0)
    scenarios = {
        "letters2": (None, None, "letter2"),
        "letters": ([letters[L]() for L in seq], None, "letter"),
        "words": (words, None, "word"),
        "auto": (mixed, gaps, "auto"),
    }
    for name, (clips, gaps_, kind) in scenarios.items():
        if kind == "letter2":   # all 26 CAPSI letters, left hand attached to the clip frames
            frames, truth = _two_hand_letter_stream(rng)
            kind = "letter"
        else:
            frames, truth = rt.build_replay_stream(clips, gap_s=1.0, rng=rng, gaps=gaps_)
        lrec, wrec = _Recorder(letter_model, "letters"), _Recorder(word_model, "words")
        if kind == "letter":
            rec = rt.LetterRecognizer(lrec)
        elif kind == "word":
            rec = rt.WordRecognizer(wrec)
        else:
            rec = rt.AutoRecognizer(rt.LetterRecognizer(lrec), rt.WordRecognizer(wrec))
        events = ea.run(frames, rec)
        fx = {
            "kind": kind,
            "letter_model": "letters_two26",
            "word_model": "words_phase3_combined_cnn27",
            "frames": {"t": [f.t for f in frames],
                       "q_left": [None if f.q_left is None else np.asarray(f.q_left).ravel().tolist() for f in frames],
                       "q": np.stack([f.q for f in frames]).ravel().tolist(),
                       "gyro": np.stack([f.gyro for f in frames]).ravel().tolist(),
                       "acc": np.stack([f.acc for f in frames]).ravel().tolist()},
            "letter_calls": lrec.calls,
            "word_calls": wrec.calls,
            "events": [{"t": e.t, "mode": e.mode, "label": e.label, "conf": e.conf, "t_start": e.t_start,
                        "t_end": e.t_end, "hands": e.hands} for e in events],
            "truth": [[str(l), a, b] for l, a, b in truth],
        }
        (out / f"{name}.json").write_text(json.dumps(fx))
        print(f"recognizer fixture {name}: {len(frames)} frames, {len(lrec.calls)} letter / {len(wrec.calls)} word "
              f"calls, {len(events)} events: {[e.label for e in events]}  (truth {[t[0] for t in truth]})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-replay", action="store_true")
    a = ap.parse_args()
    export_models(APP / "assets" / "models")
    if not a.no_replay:
        export_replay(APP / "assets" / "replay")
    export_test_fixtures(APP / "test" / "fixtures" / "replay")
    if not a.no_replay:
        export_recognizer_fixtures(APP / "test" / "fixtures" / "recognizer")


if __name__ == "__main__":
    main()
