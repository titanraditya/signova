import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../data/vocabulary.dart';
import '../recognition/engine.dart';
import '../recognition/recognizers.dart';
import '../sources/frame.dart';
import '../sources/replay.dart';

/// Per-sign practice score, kept on the phone ("3 dari 4 benar").
class PracticeStats extends ChangeNotifier {
  PracticeStats(this._prefs) {
    try {
      final raw = _prefs.getString(_key);
      if (raw != null) {
        (jsonDecode(raw) as Map<String, dynamic>).forEach((k, v) {
          final l = (v as List).cast<num>();
          _scores[k] = (l[0].toInt(), l[1].toInt());
        });
      }
    } catch (e) {
      debugPrint('PracticeStats: unreadable scores dropped ($e)');
    }
  }

  static const _key = 'practice_v1';
  final SharedPreferences _prefs;
  final Map<String, (int attempts, int correct)> _scores = {};

  static String keyOf(SignEntry e) => '${e.kind.name}:${e.label}';

  (int attempts, int correct) of(SignEntry e) => _scores[keyOf(e)] ?? (0, 0);

  void record(SignEntry e, {required bool correct}) {
    final (a, c) = of(e);
    _scores[keyOf(e)] = (a + 1, c + (correct ? 1 : 0));
    _prefs.setString(_key, jsonEncode({for (final MapEntry(:key, :value) in _scores.entries) key: [value.$1, value.$2]}));
    notifyListeners();
  }

  void reset(SignEntry e) {
    if (_scores.remove(keyOf(e)) == null) return;
    _prefs.setString(_key, jsonEncode({for (final MapEntry(:key, :value) in _scores.entries) key: [value.$1, value.$2]}));
    notifyListeners();
  }
}

/// Where the practice movement comes from: the glove (M5), the bundled replay clip of the sign
/// ("demo": shows what a correct performance looks like to the recogniser), or simulated results.
enum PracticeSource { glove, demo, simulation }

enum PracticePhase { loading, ready, waiting, result, failed }

class PracticeResult {
  final String? label; // null = nothing recognised in time
  final double confidence;
  final List<(String, double)> candidates;
  final bool correct;
  const PracticeResult(this.label, this.confidence, this.candidates, {required this.correct});
}

/// Clip played once, then the last pose held so a word segment can end and a letter hold is complete.
ReplayStream practiceStream(Clip clip, {double tailS = 1.2}) {
  final base = buildReplayStream([clip]);
  if (base.frames.isEmpty) return base;
  final last = base.frames.last;
  final frames = List.of(base.frames);
  for (var i = 1; i <= (tailS * fs).round(); i++) {
    frames.add(Frame(last.t + i * dt, last.q, Float64List(3), Float64List(3)));
  }
  return ReplayStream(frames, base.truth);
}

/// "Peragakan" for one sign (spec §3.6): the conversation recogniser is paused, a dedicated letter or
/// word recogniser reads the source, and the first sign recognised in time decides the attempt.
class PracticeController extends ChangeNotifier {
  PracticeController({
    required this.target,
    required this.engine,
    required this.stats,
    required this.replay,
    this.gloveFrames,
    this.timeout = const Duration(seconds: 8),
    this.clock,
  });

  final SignEntry target;
  final RecognitionEngine engine;
  final PracticeStats stats;
  final ReplayLibrary replay;

  /// Live frames of a connected glove (null until M5).
  final Stream<Frame>? gloveFrames;
  final Duration timeout;

  /// Overrides the wall clock of the demo player (tests use fake time).
  final Duration Function()? clock;

  PracticePhase phase = PracticePhase.loading;
  late PracticeSource source;
  PracticeResult? result;
  String status = '';
  Recognizer? _rec;
  StreamSubscription<Frame>? _sub;
  ReplayPlayer? _player;
  Timer? _timer;
  final List<Frame> _queue = [];
  bool _busy = false;
  int _attempt = 0;
  bool _disposed = false;

  ReplayEntry? get demoClip {
    for (final e in replay.of(target.kind == SignKind.letter ? 'letter' : 'word')) {
      if (e.label == target.label) return e;
    }
    return null;
  }

  List<PracticeSource> get sources => [
    if (gloveFrames != null) PracticeSource.glove,
    if (demoClip != null) PracticeSource.demo,
    PracticeSource.simulation,
  ];

  Future<void> open() async {
    engine.paused = true;
    source = sources.first;
    final models = await engine.classifiers();
    if (_disposed) return;
    if (models == null) {
      phase = PracticePhase.failed;
      status = 'Model gagal dimuat';
    } else {
      final (letter, word) = models;
      _rec = target.kind == SignKind.letter ? LetterRecognizer(letter) : WordRecognizer(word);
      phase = PracticePhase.ready;
    }
    notifyListeners();
  }

  void selectSource(PracticeSource s) {
    if (phase == PracticePhase.waiting) _cancel();
    source = s;
    if (phase == PracticePhase.waiting) phase = PracticePhase.ready;
    notifyListeners();
  }

  /// Begin one attempt: the user signs now (or the demo clip plays).
  Future<void> start() async {
    final rec = _rec;
    if (rec == null || phase == PracticePhase.waiting) return;
    _cancel();
    final attempt = ++_attempt;
    rec.reset();
    result = null;
    phase = PracticePhase.waiting;
    status = 'Peragakan "${target.label}"…';
    notifyListeners();
    switch (source) {
      case PracticeSource.simulation:
        return; // waits for simulate()
      case PracticeSource.glove:
        _listen(gloveFrames!, attempt);
        _timer = Timer(timeout, () => _miss(attempt));
      case PracticeSource.demo:
        final clip = await replay.loadClip(demoClip!);
        if (attempt != _attempt || _disposed) return;
        final player = _player = ReplayPlayer(
          practiceStream(clip),
          loop: false,
          title: 'Demo ${target.label}',
          elapsed: clock,
        );
        _listen(player.frames, attempt);
        player.addListener(() {
          if (!player.playing) _endOfDemo(attempt);
        });
        player.start();
    }
  }

  void _listen(Stream<Frame> frames, int attempt) {
    _sub = frames.listen((f) {
      _queue.add(f);
      _pump(attempt);
    });
  }

  Future<void> _pump(int attempt) async {
    if (_busy) return;
    _busy = true;
    try {
      while (_queue.isNotEmpty && attempt == _attempt && phase == PracticePhase.waiting) {
        final f = _queue.removeAt(0);
        final ev = await _rec!.update(f);
        if (attempt != _attempt) break;
        status = _rec!.status;
        if (ev != null) {
          _finish(ev.label, ev.conf, ev.candidates);
          break;
        }
      }
      if (attempt == _attempt && phase == PracticePhase.waiting) notifyListeners();
    } finally {
      _busy = false;
    }
  }

  Future<void> _endOfDemo(int attempt) async {
    // let queued frames finish, then classify a word segment the clip left open
    while (_busy || _queue.isNotEmpty) {
      if (attempt != _attempt || phase != PracticePhase.waiting) return;
      await Future<void>.delayed(const Duration(milliseconds: 5));
    }
    if (attempt != _attempt || phase != PracticePhase.waiting) return;
    final rec = _rec;
    final ev = rec is SegmentRecognizer ? await rec.flush() : null;
    if (attempt != _attempt || phase != PracticePhase.waiting) return;
    ev == null ? _miss(attempt) : _finish(ev.label, ev.conf, ev.candidates);
  }

  void _miss(int attempt) {
    if (attempt != _attempt || phase != PracticePhase.waiting) return;
    _finish(null, 0, const []);
  }

  void _finish(String? label, double conf, List<(String, double)> candidates) {
    final correct = label == target.label;
    result = PracticeResult(label, conf, candidates.take(3).toList(), correct: correct);
    stats.record(target, correct: correct);
    phase = PracticePhase.result;
    status = '';
    _cancel(keepAttempt: true);
    notifyListeners();
  }

  /// Simulated attempt (no glove): read correctly, or as another sign of the same kind.
  void simulate({required bool correct, String? wrongLabel, double confidence = 0.9}) {
    if (phase != PracticePhase.waiting || source != PracticeSource.simulation) return;
    final label = correct ? target.label : (wrongLabel ?? '?');
    _finish(label, confidence, [(label, confidence)]);
  }

  void _cancel({bool keepAttempt = false}) {
    if (!keepAttempt) _attempt++;
    _timer?.cancel();
    _timer = null;
    _sub?.cancel();
    _sub = null;
    _queue.clear();
    _player?.dispose();
    _player = null;
  }

  @override
  void dispose() {
    _disposed = true;
    _cancel();
    engine.paused = false;
    super.dispose();
  }
}
