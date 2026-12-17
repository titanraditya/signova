"""Glove recordings: sign span from the real-time segmenter, clip files + manifest readable by the training
loader, undo, raw lines replayable by the watch tools."""

from __future__ import annotations

import numpy as np
import pytest

from signova import dataset as ds
from signova import glove_data as gd
from signova import realtime as rt
from signova import watch as W
from signova.rotations import quat_from_rotvec


def _stream(rest0=1.0, move=1.2, rest1=1.0, t0=5.0):
    """Rest, palm waving at ~4 rad/s with the index bending, rest (realtime.Frame list at 50 Hz)."""
    n0, n1, n2 = (int(round(x * rt.FS)) for x in (rest0, move, rest1))
    out = []
    for k in range(n0 + n1 + n2):
        t = t0 + k * rt.DT
        u = (k - n0) * rt.DT
        moving = n0 <= k < n0 + n1
        ang = 0.6 * np.sin(2 * np.pi * 1.5 * u) if moving else 0.0
        palm = quat_from_rotvec(np.array([0, 0, ang]))
        gyro = np.array([0, 0, 0.6 * 2 * np.pi * 1.5 * np.cos(2 * np.pi * 1.5 * u)]) if moving else np.zeros(3)
        q = np.tile([1.0, 0, 0, 0], (6, 1))
        q[0] = palm
        q[2] = quat_from_rotvec(np.array([0, 0.5 * (1 - np.cos(2 * np.pi * u / move)) if moving else 0.0, 0]))
        out.append(rt.Frame(t=t, q=q, gyro=gyro, acc=np.zeros(3)))
    return out


def test_sign_span_matches_motion():
    fr = _stream()
    s0, s1, nseg, quality = gd.sign_span(fr, "Makan")
    assert nseg == 1 and quality == "ok"
    assert s0 == pytest.approx(6.0, abs=0.2) and s1 == pytest.approx(7.2, abs=0.25)
    s0, s1, nseg, quality = gd.sign_span(_stream(move=0.0), "Makan")
    assert quality == "bad" and nseg == 0
    assert gd.sign_span(fr, "idle")[3] == "ok"


def test_save_clip_loads_in_training_loader_and_undo(tmp_path):
    gd.save_clip(_stream(), "Makan", "p01", "p01_x", 0, root=tmp_path)
    gd.save_clip(_stream(move=0.0, rest0=3.0), "idle", "p01", "p01_x", 1, root=tmp_path)
    clips = ds.load_clips(tmp_path / "words", cache=None)
    assert [c.label for c in clips] == [ds.CLASSES.index("Makan"), ds.IDLE_CLASS]
    c = clips[0]
    assert c.signer == "p01" and c.t[0] == 0.0
    assert c.sign_span[0] == pytest.approx(1.0, abs=0.2) and c.sign_span[1] == pytest.approx(2.2, abs=0.25)
    assert c.q.shape == (len(c.t), 6, 4) and np.isfinite(c.acc).all()
    items = ds.build_items(clips)
    assert {it.cls for it in items} == {ds.CLASSES.index("Makan"), ds.IDLE_CLASS}
    gd.drop_clip("p01_x_000", tmp_path)
    assert not (tmp_path / "words/p01_x_000.csv").exists()
    assert [c.name for c in ds.load_clips(tmp_path / "words", cache=None)] == ["p01_x_001"]


def test_raw_line_replayable():
    q = np.stack([quat_from_rotvec(np.array([0.1 * i, 0.2, -0.3])) for i in range(6)])
    wf = W.Frame(seq=1234, t_us=0, flags=1, q=q, gyro=np.array([0.1, -0.2, 0.3]),
                 acc=np.array([0.5, 0.0, 9.8]), ok_mask=0x3F)
    t, rest = gd.raw_line(3.5, wf).split(",", 1)
    back = W.parse_serial_line(rest)
    assert float(t) == 3.5 and back.seq == 1234 and back.ok_mask == 0x3F
    assert np.allclose(back.q, q, atol=1e-5) and np.allclose(back.acc, wf.acc, atol=1e-4)


def test_make_targets_balanced_blocks():
    rng = np.random.default_rng(0)
    words = ["A", "B", "C", "D"]
    t = gd.make_targets(words, 5, rng, idle=3)
    assert t.count("idle") == 3 and len(t) == 23
    assert all(t.count(w) == 5 for w in words)
    assert all(a != b for a, b in zip(t, t[1:]))


# --------------------------------------------------------------------------- letters
def _hold_clip(pose, move_s=0.6, hold_s=2.0):
    n_mv, n = int(move_s * rt.FS), int((move_s + hold_s) * rt.FS)
    fr = []
    for k in range(n):
        mv = 1.0 if k < n_mv else 0.0                                 # moving, then held still
        q = np.array(pose, float).copy()
        q[2] = quat_from_rotvec(np.array([0, 1.2 * mv, 0]))          # index still closing during the move
        fr.append(rt.Frame(t=k * rt.DT, q=q, gyro=np.array([0, 0, 3.0 * mv]), acc=np.zeros(3)))
    return fr


def test_letter_clip_hold_span_and_loader(tmp_path):
    pose = np.tile([1.0, 0, 0, 0], (6, 1))
    row = gd.save_letter_clip(_hold_clip(pose), "C", "p01", "s1", 0, root=tmp_path)
    assert row["quality"] == "ok" and row["still_s"] == pytest.approx(2.0, abs=0.25)
    assert row["t_hold_start"] == pytest.approx(0.6, abs=0.25)
    bad = gd.save_letter_clip(_hold_clip(pose, move_s=2.0, hold_s=0.2), "L", "p01", "s1", 1, root=tmp_path)
    assert bad["quality"] == "bad"
    gd.save_letter_clip(_hold_clip(pose), "idle", "p01", "s2", 0, root=tmp_path)
    g = gd.load_letter_glove(tmp_path)
    assert set(g["label"]) == {"C", "idle"}                          # bad clip skipped
    assert np.allclose(np.abs(g["q"][:, :, 0]), 1.0, atol=1e-6)      # windows only from the still part
    assert set(gd.load_letter_glove(tmp_path, exclude_sessions=["s1"])["label"]) == {"idle"}
    assert set(gd.load_letter_glove(tmp_path, sessions=["s1"])["label"]) == {"C"}
    gd.drop_letter_clip("s1_000", tmp_path)
    assert set(gd.load_letter_glove(tmp_path)["label"]) == {"idle"}


def test_finetune_folds_and_fit_learns_shifted_glove():
    torch = pytest.importorskip("torch")
    from signova import letters as lt
    from signova import letters_finetune as ft
    g = {"session": np.array(["a"] * 6), "clip": np.array(list("112233")), "label": np.array(list("CCLLCC"))}
    fold, kind = ft.make_folds(g)
    assert len(set(fold)) == 2 and "klip" in kind                    # one session: clips dealt per letter
    g["session"] = np.array(list("aabbcc"))
    assert ft.make_folds(g)[0].tolist() == [0, 0, 1, 1, 2, 2]
    fold, kind = ft.make_folds(g, mode="clip")                          # forced: clips dealt per letter
    assert len(set(fold)) == 2 and "klip" in kind
    with pytest.raises(ValueError):
        ft.make_folds(g, mode="nope")
    # two classes that a fresh model separates after fine-tuning on a few samples
    rng = np.random.default_rng(0)
    torch.manual_seed(0)
    qa = np.tile([1.0, 0, 0, 0], (40, 6, 1))
    qb = qa.copy()
    qb[:, 2] = quat_from_rotvec(np.array([0, 1.4, 0]))
    q, y = np.concatenate([qa, qb]), np.r_[np.zeros(40, int), np.ones(40, int)]
    f = lt.features(q)
    mean, std = f.mean(0), f.std(0) + 0.1       # constant features: keep augmentation noise O(1)
    model = lt.make_mlp(lt.N_FEATURES, 3)
    cfg = ft.FTConfig(epochs=15, lr=3e-3, per_class=64, virtual_mix=0.0)
    ft.fit(model, mean, std, q, y, q[:0], y[:0], 3, cfg, rng)
    assert (lt.predict(model, q, mean, std).argmax(1) == y).mean() > 0.95


def test_left_rest_substitution_only_touches_one_hand_letters_without_left():
    from signova import letters_finetune as ft
    rng = np.random.default_rng(0)
    q = np.zeros((400, 12, 4))
    q[:, :6, 0] = 1.0
    y = np.r_[np.zeros(200, int), np.ones(200, int)]          # class 0 = one-hand letter, class 1 = two-hand letter
    q[200:, 6:, 0] = 1.0                                       # two-hand windows carry a left hand
    pool = np.zeros((5, 6, 4))
    pool[:, :, 3] = 1.0                                        # recognisable "resting left" poses
    out = ft.with_left_rest(q, y, one_hand=[0], pool=pool, p=0.5, rng=rng)
    got = np.all(out[:200, 6:, 3] == 1.0, axis=1)
    assert 0.35 < got.mean() < 0.65                            # about half of the one-hand windows
    assert np.all(out[:200][~got][:, 6:] == 0.0)               # the rest keep an absent left hand
    assert np.array_equal(out[200:], q[200:])                  # two-hand windows untouched
    assert np.array_equal(out[:, :6], q[:, :6])                # right hand never touched
    assert np.all(q[:200, 6:] == 0.0)                          # input not modified in place
    assert np.array_equal(ft.with_left_rest(q, y, [0], pool[:0], 0.5, rng), q)   # empty pool: no-op


def test_left_rest_plan_rotates_positions_for_one_hand_letters_and_idle():
    targets = list("CCCCAAAA") + ["idle"] * 4 + list("LLLL")
    plan = gd.left_rest_plan(targets)
    keys = [k for k, _ in gd.LEFT_REST_POSES]
    assert len(plan) == len(targets)
    assert all(p == "" for t, p in zip(targets, plan) if t == "A")              # two-hand letter: no rest prompt
    for item in ("C", "L", "idle"):                                             # each repetition a new position
        got = [p for t, p in zip(targets, plan) if t == item]
        assert all(g in keys for g in got) and len(set(got)) == min(4, len(keys))
    assert gd.left_rest_plan(targets, two_hands=False) == [""] * len(targets)   # right watch only: nothing


def test_letter_clip_records_left_rest_and_upgrades_manifest(tmp_path):
    pose = np.tile([1.0, 0, 0, 0], (6, 1))
    gd.save_letter_clip(_hold_clip(pose), "C", "p01", "s1", 0, root=tmp_path)
    row = gd.save_letter_clip(_hold_clip(pose), "C", "p01", "s1", 1, root=tmp_path, left_rest="pangkuan")
    assert row["left_rest"] == "pangkuan"
    import pandas as pd
    man = pd.read_csv(tmp_path / "letters" / "_manifest.csv", keep_default_na=False)
    assert list(man.left_rest) == ["", "pangkuan"]


def test_two_hand_letter_clips(tmp_path):
    from signova import letters as lt
    pose = np.tile([1.0, 0, 0, 0], (6, 1))
    left = np.tile([1.0, 0, 0, 0], (6, 1))
    left[3] = quat_from_rotvec(np.array([0, 1.0, 0]))               # left middle finger bent
    # an old one-hand manifest (no left_frac column) is upgraded in place
    gd.save_letter_clip(_hold_clip(pose), "C", "p01", "s0", 0, root=tmp_path)
    man = tmp_path / "letters/_manifest.csv"
    txt = man.read_text().splitlines()
    man.write_text("\n".join([",".join(txt[0].split(",")[:-1])] + [",".join(r.split(",")[:-1]) for r in txt[1:]]) + "\n")
    fr = _hold_clip(pose)
    for f in fr:
        f.q_left = left
    row = gd.save_letter_clip(fr, "A", "p01", "s1", 0, root=tmp_path)
    assert row["quality"] == "ok" and row["left_frac"] == 1.0
    bad = gd.save_letter_clip(_hold_clip(pose), "A", "p01", "s1", 1, root=tmp_path)   # two-hand letter, no left
    assert bad["quality"] == "bad"
    import pandas as pd
    m = pd.read_csv(man)
    assert list(m["clip"]) == ["s0_000", "s1_000", "s1_001"] and "left_frac" in m
    g = gd.load_letter_glove(tmp_path, two_hands=True)
    assert g["q"].shape[1:] == (12, 4) and set(g["label"]) == {"A", "C"}
    qa, qc = g["q"][g["label"] == "A"], g["q"][g["label"] == "C"]
    assert np.allclose(qa[:, 6:], left, atol=1e-6)                   # left pose kept
    assert not qc[:, 6:].any()                                       # right-watch-only clip: left absent (zeros)
    assert lt.left_active(qa).all() and not lt.left_active(qc).any()
    assert gd.load_letter_glove(tmp_path)["q"].shape[1] == 6         # one-hand view unchanged
