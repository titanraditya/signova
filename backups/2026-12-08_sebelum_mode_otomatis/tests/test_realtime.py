"""Real-time logic: stillness / hold detection, letter emission, word segmentation, replay streams."""

import numpy as np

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
