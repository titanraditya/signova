"""Real-time logic: stillness / hold detection, letter emission, word segmentation, replay streams."""

import numpy as np
import pytest

from signova import realtime as rt
from signova import rotations as rot

FS = 50
I = np.array([1.0, 0, 0, 0])


def frames(spec):
    """spec: list of (duration_s, palm_gyro_rad_s, present). Static pose, palm gyro magnitude given."""
    out, t = [], 0.0
    for dur, g, present in spec:
        for _ in range(int(round(dur * FS))):
            out.append(rt.Frame(t=t, q=np.tile(I, (6, 1)), gyro=np.array([g, 0, 0]), acc=np.zeros(3),
                                present=present))
            t += 1 / FS
    return out


class OneHot:
    """Dummy classifier: always the given class with probability p."""

    def __init__(self, classes, label, p=0.95):
        self.classes, self.label, self.p = classes, label, p

    def probs(self, n):
        c = len(self.classes)
        out = np.full((n, c), (1 - self.p) / (c - 1))
        out[:, self.classes.index(self.label)] = self.p
        return out

    def __call__(self, q, *rest):
        return self.probs(len(q))


LETTERS = ["V", "I", "idle"]
WORDS = ["Makan", "Saya", "idle"]


def run(rec, fr):
    return [e for f in fr if (e := rec.update(f)) is not None]


def test_letter_emitted_once_per_hold():
    rec = rt.LetterRecognizer(OneHot(LETTERS, "V"))
    ev = run(rec, frames([(1.0, 3.0, True), (1.5, 0.0, True)]))
    assert [e.label for e in ev] == ["V"]
    # emitted after the hold time (0.3 s) of stillness, not before
    assert 1.25 <= ev[0].t <= 1.45


def test_letter_rearms_after_movement():
    rec = rt.LetterRecognizer(OneHot(LETTERS, "V"))
    ev = run(rec, frames([(1.0, 0.0, True), (0.6, 3.0, True), (1.0, 0.0, True)]))
    assert [e.label for e in ev] == ["V", "V"]


def test_letter_idle_and_low_confidence_not_emitted():
    assert run(rt.LetterRecognizer(OneHot(LETTERS, "idle")), frames([(2.0, 0.0, True)])) == []
    assert run(rt.LetterRecognizer(OneHot(LETTERS, "V", p=0.4), threshold=0.5), frames([(2.0, 0.0, True)])) == []


def test_letter_needs_hand_present():
    assert run(rt.LetterRecognizer(OneHot(LETTERS, "V")), frames([(2.0, 0.0, False)])) == []


def test_finger_speed_meter():
    m = rt.MotionMeter()
    speeds = []
    for k in range(20):
        q = np.tile(I, (6, 1))
        q[2] = rot.quat_from_rotvec(np.array([0, np.deg2rad(90 * k / FS), 0]))  # index bends 90 deg/s
        speeds.append(m.update(rt.Frame(t=k / FS, q=q, gyro=np.zeros(3), acc=np.zeros(3)))[1])
    np.testing.assert_allclose(speeds[5:], 90.0, rtol=1e-6)


def test_word_segment_one_event_with_bounds():
    rec = rt.WordRecognizer(OneHot(WORDS, "Makan"))
    ev = run(rec, frames([(1.0, 0.0, True), (1.0, 3.0, True), (1.0, 0.0, True)]))
    assert [e.label for e in ev] == ["Makan"]
    assert abs(ev[0].t_start - 1.0) <= 0.15 and abs(ev[0].t_end - 2.0) <= 0.15


def test_word_rest_only_and_idle_class_give_nothing():
    assert run(rt.WordRecognizer(OneHot(WORDS, "Makan")), frames([(3.0, 0.0, True)])) == []
    assert run(rt.WordRecognizer(OneHot(WORDS, "idle")),
               frames([(1.0, 0.0, True), (1.0, 3.0, True), (1.0, 0.0, True)])) == []


def test_word_segment_cut_at_max_length():
    rec = rt.WordRecognizer(OneHot(WORDS, "Saya"), max_s=2.0)
    ev = run(rec, frames([(0.5, 0.0, True), (4.5, 3.0, True), (0.5, 0.0, True)]))
    assert len(ev) >= 2
    assert all(e.t_end - e.t_start <= 2.0 + 1e-6 for e in ev)


def test_word_hand_lost_ends_segment():
    rec = rt.WordRecognizer(OneHot(WORDS, "Makan"))
    ev = run(rec, frames([(0.5, 0.0, True), (1.0, 3.0, True), (1.0, 0.0, False)]))
    assert [e.label for e in ev] == ["Makan"]


def test_replay_stream_concat():
    t1 = np.arange(0, 1.0, 1 / FS)
    clip = rt.ClipData(t=t1, q=np.tile(I, (len(t1), 6, 1)), gyro=np.ones((len(t1), 3)),
                       acc=np.zeros((len(t1), 3)), label="Makan")
    stream, truth = rt.build_replay_stream([clip, clip], gap_s=1.0, transition_s=0.2, rng=np.random.default_rng(0))
    t = np.array([f.t for f in stream])
    np.testing.assert_allclose(np.diff(t), 1 / FS, atol=1e-9)
    assert [lab for lab, *_ in truth] == ["Makan", "Makan"]
    # rest frames between clips are (nearly) still
    gap = [f for f in stream if truth[0][2] + 0.25 < f.t < truth[1][1] - 0.25]
    assert gap and max(np.linalg.norm(f.gyro) for f in gap) < 0.2


def test_sequence_alignment():
    s = rt.align(["A", "B", "C", "D"], ["A", "X", "C", "D", "E"])
    assert (s["correct"], s["sub"], s["del"], s["ins"]) == (3, 1, 0, 1)


def test_same_letter_needs_clear_movement():
    rec = rt.LetterRecognizer(OneHot(LETTERS, "V"))
    # short wobble (0.2 s) re-arms for a different letter but not for the same one
    assert [e.label for e in run(rec, frames([(1.0, 0.0, True), (0.2, 3.0, True), (1.0, 0.0, True)]))] == ["V"]
    rec = rt.LetterRecognizer(OneHot(LETTERS, "V"))
    assert len(run(rec, frames([(1.0, 0.0, True), (0.6, 3.0, True), (1.0, 0.0, True)]))) == 2


# --------------------------------------------------------------------------- #
# Guided letter test session
# --------------------------------------------------------------------------- #


def _ev(t, label, conf=0.9):
    return rt.Event(t, "letter", label, conf, t - 0.3, t)


def test_test_targets_balanced_no_repeat():
    rng = np.random.default_rng(1)
    for _ in range(20):
        tg = rt.make_test_targets(list("CEIJLORUVZ"), 5, rng)
        assert len(tg) == 50
        assert all(tg.count(L) == 5 for L in "CEIJLORUVZ")
        assert all(a != b for a, b in zip(tg, tg[1:]))


def test_session_scores_events_and_timeout():
    s = rt.LetterTestSession(["V", "I", "L"], timeout_s=5.0)
    assert s.on_event(_ev(0.5, "V")) is None          # not started: ignored
    s.start(1.0)
    r = s.on_event(_ev(2.0, "V"))
    assert (r.target, r.outcome, r.latency_s) == ("V", "correct", 1.0)
    r = s.on_event(_ev(3.5, "U"))
    assert (r.target, r.pred, r.outcome) == ("I", "U", "wrong")
    assert s.tick(8.0) is None
    r = s.tick(8.6, best=("idle", 0.7))
    assert (r.target, r.outcome, r.best_guess) == ("L", "timeout", "idle")
    assert s.done and s.on_event(_ev(9.0, "L")) is None


def test_session_pause_skip_undo():
    s = rt.LetterTestSession(["V", "I"], timeout_s=5.0)
    s.start(0.0)
    s.pause(1.0)
    assert s.on_event(_ev(2.0, "V")) is None and s.tick(10.0) is None   # paused: nothing counts
    s.resume(10.0)
    assert s.remaining(11.0) == 3.0                    # 1 s before + 1 s after the pause
    r = s.on_event(_ev(11.0, "U"))
    assert r.outcome == "wrong"
    s.undo(12.0)                                       # tester made a mistake: ask V again
    assert s.target == "V" and not s.results
    s.on_event(_ev(13.0, "V"))
    r = s.skip(14.0)
    assert (r.target, r.outcome) == ("I", "skipped") and s.done


def test_session_summary_and_save(tmp_path):
    res = [rt.Trial(1, "V", "V", 0.9, 1.2, "correct"), rt.Trial(2, "I", "U", 0.8, 1.5, "wrong"),
           rt.Trial(3, "V", "-", 0.0, 8.0, "timeout"), rt.Trial(4, "I", "-", 0.0, 0.5, "skipped")]
    text, per = rt.summarize_session(res, ["I", "V"])
    assert "benar 1/3" in text
    assert per.set_index("letter").loc["V", "acc"] == 0.5
    assert per.set_index("letter").loc["I", "confused_with"] == "U×1"
    base = rt.save_session(res, ["I", "V"], "uji", tmp_path, "x")
    assert (tmp_path / "huruf_uji_x.csv").exists() and (tmp_path / "huruf_uji_x_confusion.png").exists()


def test_two_hand_letter_model_gets_left_hand():
    class Rec(OneHot):
        hands = 2
        seen = []

        def __call__(self, q, *rest):
            self.seen.append(np.array(q))
            return self.probs(len(q))

    clf = Rec(LETTERS, "V")
    rec = rt.LetterRecognizer(clf)
    fr = frames([(0.2, 3.0, True), (0.6, 0.0, True)])
    ql = np.tile(I, (6, 1)) * 0.5 + 0.5 * np.tile([0.0, 1.0, 0, 0], (6, 1))
    ql /= np.linalg.norm(ql, axis=-1, keepdims=True)
    for f in fr:
        f.q_left = ql
    ev = [e for f in fr if (e := rec.update(f))]
    assert len(ev) == 1 and clf.seen[-1].shape == (1, 12, 4)
    np.testing.assert_allclose(np.abs(clf.seen[-1][0, 6:]), np.abs(ql), atol=1e-9)
    # no left hand during the hold -> zeros for the left block
    clf.seen.clear()
    rec.reset()
    for f in frames([(0.2, 3.0, True), (0.6, 0.0, True)]):
        rec.update(f)
    assert (clf.seen[-1][0, 6:] == 0).all()


def test_needs_left_only_for_two_hand_letter_model():
    class M:
        classes = ["A", "idle"]
        def __init__(self, hands): self.hands = hands
        def __call__(self, q): return np.array([0.5, 0.5])
    assert rt.needs_left(rt.LetterRecognizer(M(2)))
    assert not rt.needs_left(rt.LetterRecognizer(M(1)))
    assert not rt.needs_left(None)


# --------------------------------------------------------------------------- #
# Auto mode arbiter
# --------------------------------------------------------------------------- #


class _Scripted:
    """Recognizer stub: emits the given events at their decision time `t`; `moving` = (start, end) spans
    during which a word segment is open."""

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


def _aev(mode, label, conf, t0, t1, t=None):
    return rt.Event(round(t1 + (0.3 if mode == "word" else 0.0) if t is None else t, 2), mode, label, conf, t0, t1)


def _run_auto(letters, words, moving=(), T=8.0, **kw):
    auto = rt.AutoRecognizer(_Scripted("letter", letters), _Scripted("word", words, moving), **kw)
    out = []
    for i in range(int(T * rt.FS)):
        f = rt.Frame(round(i * rt.DT, 2), np.tile([1.0, 0, 0, 0], (6, 1)), np.zeros(3), np.zeros(3))
        if (e := auto.update(f)) is not None:
            out.append(e)
        out += auto.drain(f.t)
    out += auto.flush()
    return [e.label for e in out], auto


def test_auto_lone_word_and_lone_letter():
    labels, _ = _run_auto([_aev("letter", "C", 0.9, 4.0, 4.3)], [_aev("word", "Halo", 0.7, 0.5, 1.5)])
    assert labels == ["Halo", "C"]


def test_auto_spelling_drops_weak_movement_words():
    L = [_aev("letter", "C", 0.9, 0.5, 0.8), _aev("letter", "I", 0.9, 1.5, 1.8), _aev("letter", "L", 0.9, 2.5, 2.8)]
    W = [_aev("word", "Kamu", 0.7, 0.9, 1.4), _aev("word", "Dia", 0.6, 1.9, 2.4)]
    labels, auto = _run_auto(L, W)
    assert labels == ["C", "I", "L"]
    assert {e.label for e in auto.dropped} == {"Kamu", "Dia"}


def test_auto_strong_word_wins_while_spelling():
    L = [_aev("letter", "C", 0.9, 0.5, 0.8), _aev("letter", "I", 0.9, 1.5, 1.8)]
    W = [_aev("word", "Makan", 0.95, 2.0, 3.0)]
    labels, _ = _run_auto(L, W)
    assert labels == ["C", "I", "Makan"]


def test_auto_word_ending_in_a_hold_is_not_a_letter():
    """Saya: the hand moves to the chest and stays there -> the held pose also looks like a letter."""
    labels, auto = _run_auto([_aev("letter", "B", 0.8, 1.0, 1.3)], [_aev("word", "Saya", 0.9, 0.2, 1.0)])
    assert labels == ["Saya"] and [e.label for e in auto.dropped] == ["B"]


def test_auto_letter_waits_for_following_movement():
    """A hold right before a movement: the letter is decided only after the movement's word."""
    labels, auto = _run_auto([_aev("letter", "L", 0.7, 0.5, 0.8)], [_aev("word", "Minum", 0.9, 0.9, 2.5)],
                             moving=[(0.9, 2.8)])
    assert labels == ["Minum"] and [e.label for e in auto.dropped] == ["L"]


def test_modal_toggle_cycles_through_auto():
    m = rt.ModalRecognizer(_Scripted("letter", []), _Scripted("word", []), "letter")
    seen = []
    for _ in range(3):
        m.toggle()
        seen.append(m.mode)
    assert seen == ["word", "auto", "letter"]


def test_format_history():
    E = [rt.Event(0, "word", "Halo", 1, 0, 0), rt.Event(0, "letter", "C", 1, 0, 0), rt.Event(0, "letter", "I", 1, 0, 0),
         rt.Event(0, "word", "Makan", 1, 0, 0)]
    assert rt.format_history(E) == "Halo CI Makan"


def test_auto_letter_inside_open_word_segment_waits():
    """Minum: a short hold in the middle of the word's movement (segment still open) is no letter."""
    labels, auto = _run_auto([_aev("letter", "I", 0.94, 0.8, 1.2)], [_aev("word", "Minum", 0.97, 0.3, 2.2)],
                             moving=[(0.3, 2.5)])
    assert labels == ["Minum"] and [e.label for e in auto.dropped] == ["I"]


def test_auto_two_hand_letter_beats_right_hand_lookalike_word():
    """Moving into A (index fingers meet) looks like Teman to the right-hand-only word model."""
    A = rt.Event(1.3, "letter", "A", 0.8, 1.0, 1.3, hands=2)
    labels, auto = _run_auto([A], [_aev("word", "Teman", 0.95, 0.3, 1.0)])
    assert labels == ["A"] and [e.label for e in auto.dropped] == ["Teman"]
    # the real word Teman: its end pose is only weakly a letter -> the word stays
    T = rt.Event(1.3, "letter", "T", 0.55, 1.0, 1.3, hands=2)
    labels, _ = _run_auto([T], [_aev("word", "Teman", 0.92, 0.2, 1.7)], moving=[(0.2, 1.7)])
    assert labels == ["Teman"]


# --------------------------------------------------------------------------- glove source
def _watch_frame(seq, palm, fingers, gyro=(0, 0, 0)):
    from signova import watch as W
    from signova.rotations import quat_mul as qm
    q = np.stack([palm] + [qm(palm, f) for f in fingers])
    up = np.array([0, 0, 1.0])
    acc = rt.rot.quat_to_matrix(palm).T @ (W.GRAVITY * up)       # gravity only, palm sensor frame
    return W.Frame(seq=seq & 0xFFFF, t_us=0, flags=1, q=q, gyro=np.array(gyro, float), acc=acc, ok_mask=0x3F)


def test_glove_stream_calibrates_then_emits_contract_frames():
    from signova.rotations import quat_from_rotvec, flexion_deg
    ident = np.array([1.0, 0, 0, 0])
    yaw = quat_from_rotvec(np.array([0, 0, 1.2]))                 # arbitrary sensor heading
    # each finger sensor has its own heading offset too (no magnetometer)
    fyaw = [quat_from_rotvec(np.array([0, 0, a])) for a in (0.3, -0.5, 0.2, 0.9, -1.1)]
    s = rt.GloveStream(cal_delay=0.2, cal_seconds=0.4)
    out = []
    for n in range(40):                                           # flat & still: calibration
        out.append(s.push(_watch_frame(n, yaw, fyaw)))
    assert out[0] is None and s.cal_version == 1
    flat = [f for f in out if f is not None]
    assert flat, "frames after the calibration"
    f = flat[-1]
    assert np.allclose(np.abs(f.q[:, 0]), 1.0, atol=1e-6)        # palm in W (heading removed) & fingers = identity
    assert np.linalg.norm(f.acc) < 1e-6 and f.present
    # index bent 60 deg about its hinge (sensor Y); frames 40-42 lost
    bend = rt.rot.quat_mul(fyaw[1], quat_from_rotvec(np.array([0, np.deg2rad(60), 0])))
    fingers = list(fyaw)
    fingers[1] = bend
    t_before = s.t
    g = s.push(_watch_frame(43, yaw, fingers))
    assert g.t == pytest.approx(t_before + 4 * rt.DT)
    assert flexion_deg(g.q[2]) == pytest.approx(60, abs=0.5)
    assert all(flexion_deg(g.q[i]) < 0.5 for i in (1, 3, 4, 5))
    # recalibration bumps the version
    s.recalibrate(delay=0.0)
    for n in range(44, 80):
        s.push(_watch_frame(n, yaw, fyaw))
    assert s.cal_version == 2


def test_vocab_mask_zeroes_other_words():
    class M:
        classes = ["Air", "Rumah", "Makan", "idle"]

        def __call__(self, q, g, a):
            return np.tile([0.1, 0.6, 0.2, 0.1], (len(q), 1))
    p = rt.VocabMask(M(), ["Air", "Makan"])(np.zeros((2, 64, 6, 4)), None, None)
    assert np.allclose(p[0], [0.1, 0.0, 0.2, 0.1])
    with pytest.raises(ValueError):
        rt.VocabMask(M(), ["Teman"])
