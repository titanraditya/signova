/// Real-time recognisers, ported line by line from `signova/realtime.py`
/// (LetterRecognizer, WordRecognizer, AutoRecognizer). Model calls are async (ONNX Runtime), so
/// `update` returns a Future; frames must be fed in order, one at a time.
library;

import 'dart:collection';
import 'dart:math' as math;
import 'dart:typed_data';

import '../ml/classifier.dart';
import '../sources/frame.dart';
import 'features.dart';
import 'motion.dart';

const idleLabel = 'idle';

class RecEvent {
  final double t; // time of the decision
  final String mode; // 'letter' | 'word'
  final String label;
  final double conf;
  final double tStart, tEnd;
  final int hands; // letters: 2 = the two-hand model saw an active left hand

  /// Ranked alternatives (idle excluded), best first; the first one is [label].
  final List<(String, double)> candidates;

  const RecEvent(
    this.t,
    this.mode,
    this.label,
    this.conf,
    this.tStart,
    this.tEnd, {
    this.hands = 1,
    this.candidates = const [],
  });

  @override
  String toString() => '$mode:$label(${conf.toStringAsFixed(2)} @${t.toStringAsFixed(2)})';
}

List<(String, double)> _ranked(List<String> classes, List<double> score, {int top = 5}) {
  final idx = [
    for (var i = 0; i < classes.length; i++)
      if (classes[i] != idleLabel) i,
  ]..sort((a, b) => score[b].compareTo(score[a]));
  return [for (final i in idx.take(top)) (classes[i], score[i])];
}

int _argmax(List<double> v) {
  var k = 0;
  for (var i = 1; i < v.length; i++) {
    if (v[i] > v[k]) k = i;
  }
  return k;
}

abstract class Recognizer {
  String get mode;
  String get status;
  Future<RecEvent?> update(Frame f);
  void reset();
}

/// A recognizer of movement segments (the arbiter asks whether one is open and since when).
abstract class SegmentRecognizer implements Recognizer {
  bool get active;
  double get start;
  Future<RecEvent?> flush();
}

/// Emit a letter when the hand has been still for [holdS] and the pose is confidently a letter.
class LetterRecognizer implements Recognizer {
  LetterRecognizer(
    this.classifier, {
    this.threshold = 0.5,
    double holdS = 0.3,
    this.palmStill = 1.0,
    this.fingerStillDps = 90.0,
    double rearmS = 0.15,
    double rearmSameS = 0.5,
    this.every = 5,
  }) : hold = (holdS * fs).round(),
       rearm = (rearmS * fs).round(),
       rearmSame = (rearmSameS * fs).round() {
    reset();
  }

  final Classifier classifier;
  final double threshold, palmStill, fingerStillDps;
  final int hold, rearm, rearmSame, every;

  List<String> get classes => classifier.meta.classes;
  bool get twoHands => classifier.meta.hands == 2;

  @override
  String get mode => 'letter';

  late MotionMeter _meter;
  final _buf = Queue<Frame>();
  int _stillRun = 0, _moveRun = 0;
  bool _armed = true, _sameOk = true;
  String? _lastLabel;
  List<double>? lastProbs;
  @override
  String status = '';

  @override
  void reset() {
    _meter = MotionMeter();
    _buf.clear();
    _stillRun = _moveRun = 0;
    _armed = true;
    _lastLabel = null;
    _sameOk = true;
    lastProbs = null;
    status = '';
  }

  @override
  Future<RecEvent?> update(Frame f) async {
    final (palm, fing) = _meter.update(f);
    final still = palm < palmStill && fing < fingerStillDps;
    if (!still) {
      _stillRun = 0;
      _moveRun++;
      _buf.clear();
      if (_moveRun >= rearm) _armed = true;
      if (_moveRun >= rearmSame) _sameOk = true;
      status = 'bergerak';
      return null;
    }
    _moveRun = 0;
    _stillRun++;
    _buf.addLast(f);
    while (_buf.length > hold) {
      _buf.removeFirst();
    }
    status = 'diam ${(math.min(_stillRun / hold, 1) * 100).round()}%${_armed ? '' : ' (sudah)'}';
    if (!_armed || _stillRun < hold || (_stillRun - hold) % every != 0) return null;

    final frames = _buf.toList();
    final qs = [for (final b in frames) b.q];
    final q = Float64List(twoHands ? 48 : 24);
    for (var s = 0; s < 6; s++) {
      q.setRange(s * 4, s * 4 + 4, meanQuat(qs, s * 4));
    }
    if (twoHands) {
      // left hand absent for most of the hold -> zeros
      final lefts = [
        for (final b in frames)
          if (b.qLeft != null) b.qLeft!,
      ];
      if (lefts.length * 2 >= frames.length) {
        for (var s = 0; s < 6; s++) {
          q.setRange(24 + s * 4, 28 + s * 4, meanQuat(lefts, s * 4));
        }
      }
    }
    final p = await classifier.predict(letterFeatures(q), 1);
    final probs = [for (final v in p) v.toDouble()];
    lastProbs = probs;
    final k = _argmax(probs);
    if (classes[k] == idleLabel || probs[k] < threshold) return null;
    if (classes[k] == _lastLabel && !_sameOk) return null;
    _armed = false;
    _sameOk = false;
    _lastLabel = classes[k];
    final hands = twoHands && leftActive(q) ? 2 : 1;
    return RecEvent(
      f.t,
      mode,
      classes[k],
      probs[k],
      frames.first.t,
      f.t,
      hands: hands,
      candidates: _ranked(classes, probs),
    );
  }
}

/// Motion segmentation (hysteresis on palm gyro + finger speed) → word model per segment, on 16 trimmed
/// sub-windows; the most confident non-idle word wins.
class WordRecognizer implements SegmentRecognizer {
  WordRecognizer(
    this.classifier, {
    this.threshold = 0.5,
    this.on = 1.2,
    this.off = 0.6,
    double offS = 0.3,
    this.minS = 0.3,
    this.maxS = 3.0,
    this.preS = 0.1,
    this.trims = const [0.0, 0.1, 0.2, 0.3],
  }) : offN = (offS * fs).round(),
       _bufMax = ((maxS + 2.0) * fs).toInt() {
    reset();
  }

  final Classifier classifier;
  final double threshold, on, off, minS, maxS, preS;
  final int offN;
  final List<double> trims;
  final int _bufMax;

  List<String> get classes => classifier.meta.classes;
  int get nFeatures => classifier.meta.sampleShape.last;

  @override
  String get mode => 'word';

  late MotionMeter _meter;
  final _buf = Queue<Frame>();
  double _m = 0;
  @override
  bool active = false;
  int _onRun = 0, _offRun = 0;
  @override
  double start = 0;
  List<double>? lastProbs;
  @override
  String status = 'diam';

  @override
  void reset() {
    _meter = MotionMeter();
    _buf.clear();
    _m = 0;
    active = false;
    _onRun = _offRun = 0;
    start = 0;
    lastProbs = null;
    status = 'diam';
  }

  @override
  Future<RecEvent?> update(Frame f) async {
    final (palm, fing) = _meter.update(f);
    _buf.addLast(f);
    while (_buf.length > _bufMax) {
      _buf.removeFirst();
    }
    final m = palm + 0.5 * fing * math.pi / 180;
    _m = 0.7 * _m + 0.3 * m;
    if (!active) {
      _onRun = _m > on ? _onRun + 1 : 0;
      if (_onRun >= 3) {
        active = true;
        _offRun = 0;
        start = f.t - preS - 2 * dt;
      }
      status = 'diam';
      return null;
    }
    status = 'gerak ${(f.t - start).toStringAsFixed(1)} s';
    _offRun = _m < off ? _offRun + 1 : 0;
    if (_offRun >= offN) {
      active = false;
      return _finish(start, f.t - offN * dt, f.t);
    }
    if (f.t - start >= maxS - dt / 2) {
      final ev = await _finish(start, f.t, f.t);
      start = f.t;
      return ev;
    }
    return null;
  }

  /// End of stream: classify a segment that is still open.
  @override
  Future<RecEvent?> flush() async {
    if (!active || _buf.isEmpty) return null;
    active = false;
    final t = _buf.last.t;
    return _finish(start, t, t);
  }

  Future<RecEvent?> _finish(double t0, double t1, double now) async {
    if (t1 - t0 < minS) return null;
    final fr = [
      for (final b in _buf)
        if (t0 - 1e-9 <= b.t && b.t <= t1 + 1e-9) b,
    ];
    if (fr.length < 5) return null;
    final t = [for (final b in fr) b.t];
    final q = [for (final b in fr) b.q];
    final g = [for (final b in fr) b.gyro];
    final a = [for (final b in fr) b.acc];
    final len = t.last - t.first;
    final nf = nFeatures;
    final wins = <Float32List>[];
    for (final s in trims) {
      for (final e in trims) {
        final w0 = t.first + s * len, w1 = t.last - e * len;
        if (w1 - w0 >= minS - 1e-9) {
          final r = resampleWindow(t, q, g, a, w0, w1);
          final x = Float32List(wordFrames * nf);
          for (var i = 0; i < wordFrames; i++) {
            wordFrameFeatures(r.q[i], r.g[i], r.a[i], nf, x, i * nf);
          }
          wins.add(x);
        }
      }
    }
    if (wins.isEmpty) return null;
    final flat = Float32List(wins.length * wordFrames * nf);
    for (var i = 0; i < wins.length; i++) {
      flat.setRange(i * wordFrames * nf, (i + 1) * wordFrames * nf, wins[i]);
    }
    final p = await classifier.predict(flat, wins.length);
    final c = classes.length;
    final score = List<double>.filled(c, -double.infinity);
    final mean = List<double>.filled(c, 0);
    for (var w = 0; w < wins.length; w++) {
      for (var k = 0; k < c; k++) {
        final v = p[w * c + k].toDouble();
        if (v > score[k]) score[k] = v;
        mean[k] += v / wins.length;
      }
    }
    final idle = classes.indexOf(idleLabel);
    score[idle] = -1;
    final k = _argmax(score);
    lastProbs = mean;
    if (score[k] < threshold) return null;
    return RecEvent(now, mode, classes[k], score[k], t0, t1, candidates: _ranked(classes, score));
  }
}

/// Letters and words at the same time; an arbiter decides (see realtime.AutoRecognizer).
class AutoRecognizer implements Recognizer {
  AutoRecognizer(
    this.letter,
    this.word, {
    this.delayS = 0.7,
    this.adjS = 0.5,
    this.spellGapS = 2.0,
    this.strongConf = 0.85,
    this.strongMinS = 0.6,
    this.letterBias = 0.1,
    this.letterBiasTwo = 0.3,
  }) {
    reset();
  }

  final Recognizer letter;
  final SegmentRecognizer word;
  final double delayS, adjS, spellGapS, strongConf, strongMinS, letterBias, letterBiasTwo;

  final List<RecEvent> pending = [];
  final List<RecEvent> dropped = [];
  List<RecEvent> lettersDone = [];
  double _now = 0;

  @override
  String get mode => 'auto';

  @override
  String get status => 'huruf: ${letter.status} | kata: ${word.status}${spelling(_now) ? '  [mengeja]' : ''}';

  @override
  void reset() {
    letter.reset();
    word.reset();
    pending.clear();
    dropped.clear();
    lettersDone = [];
  }

  bool spelling(double now) {
    final l = lettersDone;
    return l.length >= 2 && now - l.last.tEnd < spellGapS && l.last.tStart - l[l.length - 2].tEnd < spellGapS;
  }

  bool _strong(RecEvent w) => w.conf >= strongConf && w.tEnd - w.tStart >= strongMinS - 1e-9;

  bool _adjacent(RecEvent w, RecEvent l) =>
      (w.tStart - adjS <= l.tEnd && l.tEnd <= w.tStart + 0.1 + adjS) ||
      (w.tEnd - 0.1 <= l.tStart && l.tStart <= w.tEnd + adjS) ||
      (w.tStart <= l.tStart && l.tStart <= w.tEnd);

  @override
  Future<RecEvent?> update(Frame f) async {
    _now = f.t;
    for (final rec in <Recognizer>[word, letter]) {
      // word first: on a tie its segment ended earlier
      final ev = await rec.update(f);
      if (ev != null) pending.add(ev);
    }
    return _decide(f.t);
  }

  /// End of stream: every remaining decision.
  Future<List<RecEvent>> flush() async {
    final ev = await word.flush();
    if (ev != null) pending.add(ev);
    return drain(double.infinity);
  }

  /// All decisions that are due (several can be due in one frame).
  List<RecEvent> drain([double now = double.infinity]) {
    final out = <RecEvent>[];
    for (RecEvent? ev; (ev = _decide(now)) != null;) {
      out.add(ev!);
    }
    return out;
  }

  RecEvent? _decide(double now) {
    while (true) {
      final due = [
        for (final e in pending)
          if (now - e.t >= delayS) e,
      ];
      if (due.isEmpty) return null;
      // min by (t, mode != 'word'), first in pending order on ties (Python min)
      var e = due.first;
      for (final x in due.skip(1)) {
        final kx = (x.t, x.mode == 'word' ? 0 : 1), ke = (e.t, e.mode == 'word' ? 0 : 1);
        if (kx.$1 < ke.$1 || (kx.$1 == ke.$1 && kx.$2 < ke.$2)) e = x;
      }
      if (e.mode == 'letter') {
        // its hold may be the start of a movement that is still being classified
        if (now != double.infinity && word.active && word.start <= e.tEnd + adjS) return null;
        final later = [
          for (final w in pending)
            if (w.mode == 'word' && _adjacent(w, e)) w,
        ];
        if (later.isNotEmpty) e = later.first; // decide the word first, it may claim this letter
      }
      pending.remove(e);
      final acc = e.mode == 'word' ? _judgeWord(e) : true;
      if (acc) {
        if (e.mode == 'letter') {
          if (lettersDone.isNotEmpty && e.tStart - lettersDone.last.tEnd >= spellGapS) lettersDone = [];
          lettersDone.add(e);
        } else {
          lettersDone = [];
        }
        return e;
      }
      dropped.add(e);
    }
  }

  bool _judgeWord(RecEvent w) {
    final lets = [
      for (final l in pending)
        if (l.mode == 'letter' && _adjacent(w, l)) l,
    ];
    final recent = [
      for (final l in lettersDone)
        if (_adjacent(w, l)) l,
    ];
    final spell = spelling(w.tStart);
    bool ok;
    if (spell || (recent.isNotEmpty && lettersDone.isNotEmpty && lets.isNotEmpty)) {
      ok = _strong(w); // movement between spelled letters, unless clearly a word
    } else if (lets.isNotEmpty || recent.isNotEmpty) {
      final insideOk = w.conf >= strongConf;
      final outside = [
        for (final l in [...lets, ...recent])
          if (l.hands == 2 || !(insideOk && w.tStart <= l.tStart && l.tEnd <= w.tEnd + 0.05)) l,
      ];
      ok = outside.every((l) => w.conf >= l.conf + (l.hands == 2 ? letterBiasTwo : letterBias));
    } else {
      ok = true;
    }
    if (ok) {
      for (final l in lets) {
        pending.remove(l);
        dropped.add(l);
      }
    }
    return ok;
  }
}
