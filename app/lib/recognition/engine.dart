import 'dart:async';
import 'dart:collection';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart' show AssetBundle;

import '../data/vocabulary.dart';
import '../ml/classifier.dart';
import '../ml/model_meta.dart';
import '../ml/parity.dart' show ClassifierLoader;
import '../sources/frame.dart';
import '../state/settings.dart';
import '../state/talk_controller.dart';
import 'recognizers.dart';

/// Connects a 50 Hz frame stream to the recognisers (mode from the settings) and hands their events to
/// the conversation (Speak / Confirm / Hold). Frames are processed strictly in order; model calls are
/// awaited, so a slow word classification only delays the following frames, it never reorders them.
class RecognitionEngine extends ChangeNotifier {
  RecognitionEngine({required this.settings, required this.talk, ClassifierLoader? loader, this.bundle})
    : _loader = loader ?? OrtClassifier.load {
    settings.addListener(_onSettings);
    talk.onUserAction = () => _touchT = _lastT;
  }

  final AppSettings settings;
  final TalkController talk;
  final AssetBundle? bundle;
  final ClassifierLoader _loader;

  /// Spelled letters end after this pause (AutoRecognizer.spell_gap_s).
  static const spellGapS = 2.0;

  /// The glove hand may move to touch the phone (YA / BUKAN): signs whose motion overlaps
  /// [touchBeforeS] before to [touchAfterS] after a touch are not passed on.
  static const touchBeforeS = 1.5;
  static const touchAfterS = 0.5;

  Classifier? _letterClassifier, _wordClassifier;

  /// One-hand letter model (right watch only) and the glove fine-tuned letter models (frames from the
  /// watches), each loaded when its asset exists.
  Classifier? _letterOneHand, _letterGlove, _letterGloveOneHand;
  LetterRecognizer? _letter;
  WordRecognizer? _word;
  AutoRecognizer? _auto;
  RecognitionMode? _mode;
  StreamSubscription<Frame>? _sub;
  final _queue = Queue<Frame>();
  bool _busy = false;
  double? _lastLetterEnd;
  Future<void>? _loading;
  double? _lastT;
  double? _touchT;

  /// Recent decisions (newest last), for the developer view.
  final List<RecEvent> recent = [];
  Object? error;
  int framesProcessed = 0;

  bool get ready => _letter != null && _word != null;
  int get backlog => _queue.length;

  Recognizer? get active => switch (settings.mode) {
    RecognitionMode.letter => _letter,
    RecognitionMode.word => _word,
    RecognitionMode.auto => _auto,
  };

  String get status {
    if (error != null) return 'model gagal dimuat';
    if (_paused) return 'dijeda (latihan)';
    if (_userPaused) return 'dijeda (tahan B2 untuk lanjut)';
    if (!ready) return 'memuat model…';
    return switch (active) {
      AutoRecognizer a => a.status,
      final r? => '${r.mode == 'letter' ? 'huruf' : 'kata'}: ${r.status}',
      null => '',
    };
  }

  Future<void> _ensureModels() => _loading ??= () async {
    try {
      final lm = await ModelMeta.load(settings.defaults.letterModel, bundle);
      final wm = await ModelMeta.load(settings.defaults.wordModel, bundle);
      final lc = await _loader(lm);
      final wc = await _loader(wm);
      _letterClassifier = lc;
      _wordClassifier = wc;
      Future<Classifier?> optional(String name) async {
        try {
          return await _loader(await ModelMeta.load(name, bundle));
        } catch (e) {
          debugPrint('RecognitionEngine: no letter model $name ($e)');
          return null;
        }
      }

      final d = settings.defaults;
      _letterOneHand = await optional(d.letterModelOneHand);
      _letterGlove = await optional(d.letterModelGlove);
      _letterGloveOneHand = await optional(d.letterModelGloveOneHand);
      _build();
      _mode = settings.mode;
    } catch (e) {
      error = e;
      debugPrint('RecognitionEngine: $e');
    }
    notifyListeners();
  }();

  /// The letter model for the current input, as `realtime glove` picks it: watches → the glove
  /// fine-tuned model if bundled; right hand only → the one-hand model; otherwise the two-hand model.
  Classifier _letterModel() {
    final candidates = [
      if (_glove && !_twoHands) _letterGloveOneHand,
      if (_glove && _twoHands) _letterGlove,
      if (!_twoHands) _letterOneHand,
      _letterClassifier,
    ];
    return candidates.whereType<Classifier>().first;
  }

  /// Name of the letter model in use (null before the models are loaded).
  String? get letterModelName => _letter?.classifier.meta.name;

  void _build() {
    final lc = _letterModel();
    final wc = _wordClassifier!;
    _letter = LetterRecognizer(lc);
    _word = WordRecognizer(wc);
    // the arbiter drives its own pair, so switching modes never shares state between them
    _auto = AutoRecognizer(LetterRecognizer(lc), WordRecognizer(wc));
  }

  /// Whether frames carry the left hand. A right watch alone uses the one-hand letter model (as
  /// `realtime glove` without `--left`); replay and two watches use the two-hand model.
  bool get twoHands => _twoHands;
  bool _twoHands = true;
  set twoHands(bool v) {
    if (v == _twoHands) return;
    _twoHands = v;
    if (_letterClassifier != null && _wordClassifier != null) {
      _queue.clear();
      _build();
      _lastLetterEnd = null;
      notifyListeners();
    }
  }

  /// Whether the frames come from the watches (selects the glove fine-tuned letter models).
  bool get glove => _glove;
  bool _glove = false;
  set glove(bool v) {
    if (v == _glove) return;
    _glove = v;
    if (_letterClassifier != null && _wordClassifier != null) {
      _queue.clear();
      _build();
      _lastLetterEnd = null;
      notifyListeners();
    }
  }

  /// Start over (e.g. after a new pose calibration: earlier motion was measured differently).
  void resetRecognizers() {
    _queue.clear();
    _resetAll();
    notifyListeners();
  }

  /// Paused by the user (watch button B2 held): frames are dropped until resumed.
  bool get userPaused => _userPaused;
  bool _userPaused = false;
  set userPaused(bool v) {
    if (v == _userPaused) return;
    _userPaused = v;
    _queue.clear();
    _resetAll();
    notifyListeners();
  }

  /// The models in use for the current input (practice runs its own recogniser on them); null if
  /// loading failed.
  Future<(Classifier letter, Classifier word)?> classifiers() async {
    await _ensureModels();
    final w = _wordClassifier;
    return _letterClassifier == null || w == null ? null : (_letterModel(), w);
  }

  /// While paused (practice screen open) frames are dropped, not recognised for the conversation.
  bool get paused => _paused;
  bool _paused = false;
  set paused(bool v) {
    if (v == _paused) return;
    _paused = v;
    _queue.clear();
    _resetAll(); // whatever was half-recognised before or during the pause is stale
    notifyListeners();
  }

  /// Start reading [frames] (null = no source): previous state is discarded.
  Future<void> attach(Stream<Frame>? frames) async {
    // not awaited: a broadcast subscription's cancel needs nothing, and waiting would delay the switch
    unawaited(_sub?.cancel());
    _sub = null;
    _queue.clear();
    _resetAll();
    if (frames == null) {
      notifyListeners();
      return;
    }
    _sub = frames.listen((f) {
      if (_paused || _userPaused) return;
      _queue.add(f);
      _pump();
    });
    await _ensureModels();
    _pump();
  }

  void _resetAll() {
    _letter?.reset();
    _word?.reset();
    _auto?.reset();
    _lastLetterEnd = null;
    _lastT = null;
    _touchT = null;
  }

  void _onSettings() {
    if (_mode != null && settings.mode != _mode) {
      _mode = settings.mode;
      active?.reset();
      notifyListeners();
    }
  }

  Future<void> _pump() async {
    if (_busy || !ready) return;
    _busy = true;
    try {
      while (_queue.isNotEmpty) {
        final f = _queue.removeFirst();
        _lastT = f.t;
        final rec = active;
        if (rec == null) continue;
        final events = <RecEvent>[];
        final e = await rec.update(f);
        if (_paused) break; // paused while the model ran: drop the result
        if (e != null) events.add(e);
        if (rec is AutoRecognizer) events.addAll(rec.drain(f.t));
        for (final ev in events) {
          _deliver(ev);
        }
        if (talk.spelling.isNotEmpty && _lastLetterEnd != null && _spellingOver(rec, f.t)) {
          talk.finishSpelling();
          _lastLetterEnd = null;
        }
        framesProcessed++;
        if (framesProcessed % 10 == 0) notifyListeners();
      }
    } finally {
      _busy = false;
    }
  }

  /// No further letter can still join the spelled word: a new hold would have to start within
  /// [spellGapS] of the last letter, then last [LetterRecognizer.hold] frames and (auto) wait out the
  /// arbiter's delay; letters the arbiter is still holding back keep the word open.
  bool _spellingOver(Recognizer rec, double now) {
    var wait = spellGapS + (_letter?.hold ?? 15) * 0.02 + 0.1;
    if (rec is AutoRecognizer) {
      if (rec.pending.any((e) => e.mode == 'letter')) return false;
      wait += rec.delayS;
    }
    return now - _lastLetterEnd! >= wait;
  }

  /// Events dropped because the hand was reaching for the phone (developer view).
  int droppedNearTouch = 0;

  bool _nearTouch(RecEvent ev) {
    final t = _touchT;
    return t != null && ev.tStart <= t + touchAfterS && ev.tEnd >= t - touchBeforeS;
  }

  void _deliver(RecEvent ev) {
    recent.add(ev);
    if (recent.length > 20) recent.removeAt(0);
    if (_nearTouch(ev)) {
      droppedNearTouch++;
      return;
    }
    final kind = ev.mode == 'letter' ? SignKind.letter : SignKind.word;
    final cands = ev.candidates.isEmpty ? [(ev.label, ev.conf)] : ev.candidates.take(3);
    if (kind == SignKind.letter) {
      // a letter held long after the previous one starts a new spelled word (AutoRecognizer.spelling)
      if (talk.spelling.isNotEmpty && _lastLetterEnd != null && ev.tStart - _lastLetterEnd! >= spellGapS) {
        talk.finishSpelling();
      }
      _lastLetterEnd = ev.tEnd;
    }
    talk.submit(Recognition(kind, [for (final (l, c) in cands) Candidate(l, c)]));
    notifyListeners();
  }

  @override
  void dispose() {
    settings.removeListener(_onSettings);
    _sub?.cancel();
    super.dispose();
  }
}
