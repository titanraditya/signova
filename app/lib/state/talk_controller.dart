import 'dart:async';

import 'package:flutter/foundation.dart';

import '../data/vocabulary.dart';
import '../services/speech.dart';
import 'history.dart';
import 'settings.dart';

/// Speak / Confirm / Hold (docs/spesifikasi_app.md §5).
enum Tier { speak, confirm, hold }

Tier decideTier(double confidence, {required double speak, required double confirm}) {
  if (confidence >= speak) return Tier.speak;
  if (confidence >= confirm) return Tier.confirm;
  return Tier.hold;
}

class Candidate {
  final String label;
  final double confidence;
  const Candidate(this.label, this.confidence);
}

/// One output of the referee: ranked candidates (best first) of a letter or a word.
class Recognition {
  final SignKind kind;
  final List<Candidate> candidates;
  Recognition(this.kind, List<Candidate> candidates)
    : assert(candidates.isNotEmpty),
      candidates = List.of(candidates)..sort((a, b) => b.confidence.compareTo(a.confidence));

  Candidate get top => candidates.first;
}

class TranscriptEntry {
  final String text;
  final Tier tier;
  final double confidence;
  final bool spelled;

  /// Said by the conversation partner (speech-to-text), not signed by the user.
  final bool fromPartner;
  bool spoken;

  /// When it entered the transcript.
  final DateTime at;

  /// How often the user corrected the system on the way (each BUKAN, an edited spelling).
  final int corrections;

  TranscriptEntry(
    this.text,
    this.tier,
    this.confidence, {
    this.spelled = false,
    this.spoken = false,
    this.fromPartner = false,
    this.corrections = 0,
    DateTime? at,
  }) : at = at ?? DateTime.now();

  TranscriptEntry.partner(this.text, {DateTime? at})
    : tier = Tier.speak,
      confidence = 1,
      spelled = false,
      spoken = false,
      fromPartner = true,
      corrections = 0,
      at = at ?? DateTime.now();

  Map<String, dynamic> toJson() => {
    'text': text,
    'tier': tier.name,
    'conf': confidence,
    if (spelled) 'spelled': true,
    if (spoken) 'spoken': true,
    if (fromPartner) 'partner': true,
    if (corrections > 0) 'corr': corrections,
    'at': at.millisecondsSinceEpoch,
  };

  factory TranscriptEntry.fromJson(Map<String, dynamic> j) => TranscriptEntry(
    j['text'] as String,
    Tier.values.firstWhere((t) => t.name == j['tier'], orElse: () => Tier.hold),
    (j['conf'] as num).toDouble(),
    spelled: j['spelled'] == true,
    spoken: j['spoken'] == true,
    fromPartner: j['partner'] == true,
    corrections: (j['corr'] as num?)?.toInt() ?? 0,
    at: DateTime.fromMillisecondsSinceEpoch(j['at'] as int),
  );
}

class PendingConfirm {
  final Recognition recognition;
  final bool spelled;
  int index = 0;

  /// BUKAN presses so far.
  int rejected = 0;
  PendingConfirm(this.recognition, {this.spelled = false});

  Candidate get current => recognition.candidates[index];
}

/// Turns recognitions into transcript entries and speech. Letters are collected into a spelled word; with
/// [AppSettings.speakLettersNow] (default) each letter is said at once (no card per letter; an unsure "hold"
/// letter is only shown) and the finished word is recorded without being said again. Otherwise the letters
/// stay silent and the word is judged once when spelling ends.
///
/// One Confirm card at a time: a new sign while it is open means the user moved on, so the card becomes
/// Hold (spec §5). Every change of the transcript is saved to [history] as the current session.
class TalkController extends ChangeNotifier {
  TalkController({required this.settings, required this.speaker, this.history, DateTime Function()? clock})
    : _clock = clock ?? DateTime.now;

  final AppSettings settings;
  final Speaker speaker;
  final HistoryStore? history;
  final DateTime Function() _clock;

  final List<TranscriptEntry> _entries = [];
  final List<Candidate> _spelling = [];
  PendingConfirm? _pending;
  Timer? _timer;
  String? _sessionId;
  static int _sessionSeq = 0;
  DateTime? _sessionStart;

  /// Called when the user answers a card on the screen (the glove hand may have moved to touch it).
  void Function()? onUserAction;

  /// Id of the history session the transcript is saved under (null until the first entry).
  String? get sessionId => _sessionId;

  List<TranscriptEntry> get entries => List.unmodifiable(_entries);
  List<Candidate> get spelling => List.unmodifiable(_spelling);
  PendingConfirm? get pending => _pending;

  Tier _tier(double c) => decideTier(c, speak: settings.speakThreshold, confirm: settings.confirmThreshold);

  void submit(Recognition r) {
    // the user signs again instead of answering: the open card is not what they meant to say
    if (_pending != null) _hold();
    if (r.kind == SignKind.letter) {
      _spelling.add(r.top);
      // queued: a fast next letter must not cut this one off
      if (settings.speakLettersNow && _tier(r.top.confidence) != Tier.hold) speaker.speak(r.top.label, queue: true);
      notifyListeners();
      return;
    }
    finishSpelling();
    _handle(r, spelled: false);
  }

  /// End of spelling (pause > 2 s or a word starts): judge the spelled word once.
  void finishSpelling() {
    if (_spelling.isEmpty) return;
    final word = _spelling.map((c) => c.label).join();
    final conf = _spelling.map((c) => c.confidence).reduce((a, b) => a < b ? a : b);
    _spelling.clear();
    if (settings.speakLettersNow) {
      // already said letter by letter: record it; a word with an unsure (unspoken) letter is held
      final held = _tier(conf) == Tier.hold;
      final e = TranscriptEntry(word, held ? Tier.hold : Tier.speak, conf, spelled: true, at: _clock());
      e.spoken = !held;                    // "repeat" must not say an unsure letter that was never spoken
      _add(e);
      notifyListeners();
      return;
    }
    // a spelled word has one candidate: "no" means the user re-spells it
    _handle(Recognition(SignKind.word, [Candidate(word, conf)]), spelled: true);
  }

  void _handle(Recognition r, {required bool spelled}) {
    switch (_tier(r.top.confidence)) {
      case Tier.speak:
        _say(TranscriptEntry(r.top.label, Tier.speak, r.top.confidence, spelled: spelled, at: _clock()));
      case Tier.confirm:
        _open(PendingConfirm(r, spelled: spelled));
      case Tier.hold:
        _add(TranscriptEntry(r.top.label, Tier.hold, r.top.confidence, spelled: spelled, at: _clock()));
    }
    notifyListeners();
  }

  void _add(TranscriptEntry e) {
    if (_sessionId == null) {
      _sessionStart = e.at;
      _sessionId = '${e.at.microsecondsSinceEpoch}-${_sessionSeq++}';
    }
    _entries.add(e);
    _persist();
  }

  void _persist() {
    final id = _sessionId;
    if (history == null || id == null) return;
    history!.save(ConversationSession(id, _sessionStart!, List.of(_entries)));
  }

  void _say(TranscriptEntry e) {
    e.spoken = true;
    _add(e);
    speaker.speak(e.text);
  }

  void _open(PendingConfirm p) {
    _pending = p;
    _timer?.cancel();
    _timer = Timer(Duration(milliseconds: (settings.confirmTimeoutS * 1000).round()), () => _hold());
  }

  void _close() {
    _timer?.cancel();
    _pending = null;
    notifyListeners();
  }

  /// [touch] = answered on the phone screen (the glove hand may have moved); false for the watch buttons.
  void confirmYes({bool touch = true}) {
    final p = _pending;
    if (p == null) return;
    if (touch) onUserAction?.call();
    _say(
      TranscriptEntry(
        p.current.label,
        Tier.confirm,
        p.current.confidence,
        spelled: p.spelled,
        corrections: p.rejected,
        at: _clock(),
      ),
    );
    _close();
  }

  /// The user is answering on the screen (e.g. typing a correction): stop the timeout.
  void keepOpen() {
    if (_pending == null) return;
    onUserAction?.call();
    _timer?.cancel();
  }

  /// The user typed the right spelling on the card: speak it as written.
  void confirmEdited(String text) {
    final p = _pending;
    final t = text.trim();
    if (p == null || t.isEmpty) return;
    onUserAction?.call();
    final changed = t != p.current.label;
    _say(
      TranscriptEntry(
        t,
        Tier.confirm,
        p.current.confidence,
        spelled: p.spelled,
        corrections: p.rejected + (changed ? 1 : 0),
        at: _clock(),
      ),
    );
    _close();
  }

  void confirmNo({bool touch = true}) {
    final p = _pending;
    if (p == null) return;
    if (touch) onUserAction?.call();
    p.rejected++;
    final limit = p.spelled ? 1 : settings.maxCandidates.clamp(1, p.recognition.candidates.length);
    if (p.index + 1 < limit) {
      p.index++;
      _open(p);
      notifyListeners();
    } else {
      _hold();
    }
  }

  /// Confirmation timed out, ran out of candidates, or the user started a new sign.
  void _hold() {
    final p = _pending;
    if (p == null) return;
    final top = p.recognition.top;
    _add(
      TranscriptEntry(top.label, Tier.hold, top.confidence, spelled: p.spelled, corrections: p.rejected, at: _clock()),
    );
    _close();
  }

  /// Partner speech recognised as text (M4: speech-to-text).
  void addPartner(String text) {
    if (text.trim().isEmpty) return;
    _add(TranscriptEntry.partner(text.trim(), at: _clock()));
    notifyListeners();
  }

  /// Text spoken so far (for "repeat").
  String? get lastSpoken {
    for (final e in _entries.reversed) {
      if (e.spoken && !e.fromPartner) return e.text;
    }
    return null;
  }

  void repeatLast() {
    final t = lastSpoken;
    if (t != null) speaker.speak(t);
  }

  void removeLast() {
    if (_spelling.isNotEmpty) {
      _spelling.removeLast();
    } else if (_entries.isNotEmpty) {
      _entries.removeLast();
      _persist();
    }
    notifyListeners();
  }

  /// Delete the last spelled letter only (spelling bubble).
  void removeLastLetter() {
    if (_spelling.isEmpty) return;
    _spelling.removeLast();
    notifyListeners();
  }

  /// Start a new conversation; the current one stays in the history.
  void clear() {
    _timer?.cancel();
    _entries.clear();
    _spelling.clear();
    _pending = null;
    _sessionId = null;
    _sessionStart = null;
    notifyListeners();
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }
}
