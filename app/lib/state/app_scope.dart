import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/widgets.dart';

import '../data/vocabulary.dart';
import '../ml/parity.dart' show ClassifierLoader;
import '../recognition/engine.dart';
import '../services/speech.dart';
import '../sources/frame.dart';
import '../sources/replay.dart';
import '../services/listening.dart';
import '../services/watch_audio.dart';
import '../watch/glove_hub.dart';
import '../watch/protocol.dart';
import 'history.dart';
import 'listen_controller.dart';
import 'practice.dart';
import 'phrases.dart';
import 'settings.dart';
import 'talk_controller.dart';

/// Where the frames come from (docs/spesifikasi_app.md §2).
enum GloveSource { none, glove, replay, mock }

enum GloveStatus { disconnected, connecting, connected }

class GloveState extends ChangeNotifier {
  GloveState({this.hub}) {
    hub?.addListener(_onHub);
  }

  /// The real watches (null in tests that do not need them).
  final GloveHub? hub;

  GloveSource source = GloveSource.none;
  GloveStatus status = GloveStatus.disconnected;
  /// Lowest battery of the connected watches (0..100), null = unknown / no real watch.
  int? batteryPercent;

  bool get batteryLow => (batteryPercent ?? 100) <= batteryLowPercent;
  bool calibrated = false;

  /// Active replay (source == replay).
  ReplayPlayer? player;

  /// 50 Hz frames of the active source (null for none / mock glove).
  Stream<Frame>? get frames => source == GloveSource.glove ? hub?.frames : player?.frames;

  /// Changes whenever [frames] comes from somewhere else (a [StreamController] hands out a new Stream
  /// object on every access, so the stream itself cannot be compared).
  Object? get frameSource => source == GloveSource.glove ? hub : player;

  bool _hubWanted = false;

  /// Use the watches as the frame source (replay stops).
  void useGlove() {
    if (source == GloveSource.glove) return;
    _stopPlayer();
    source = GloveSource.glove;
    _onHub();
  }

  void _onHub() {
    final h = hub;
    if (h == null) return;
    // asking for a watch makes the watches the source (a replay started later still wins)
    final wanted = h.anyWanted;
    if (wanted && !_hubWanted && source != GloveSource.glove) {
      _stopPlayer();
      source = GloveSource.glove;
    }
    _hubWanted = wanted;
    if (source != GloveSource.glove) return;
    final r = h.right;
    status = r.streaming
        ? GloveStatus.connected
        : r.wanted
        ? GloveStatus.connecting
        : GloveStatus.disconnected;
    calibrated = r.ready;
    batteryPercent = h.batteryPercent;
    notifyListeners();
  }

  void useDemo(GloveSource s) {
    _stopPlayer();
    source = s;
    status = GloveStatus.connected;
    batteryPercent = null;
    calibrated = true;
    notifyListeners();
  }

  /// Replay bundled clips of one kind ('word' | 'letter') in shuffled order, looping.
  Future<void> startReplay(ReplayLibrary library, String kind, {int seed = 0}) async {
    final entries = library.of(kind)..shuffle(math.Random(seed));
    if (entries.isEmpty) return;
    _stopPlayer();
    source = GloveSource.replay;
    status = GloveStatus.connecting;
    notifyListeners();
    final clips = [for (final e in entries) await library.loadClip(e)];
    // spelled letters follow each other closely; words get a rest like the Python replay
    final stream = buildReplayStream(clips, gapS: kind == 'letter' ? 0.6 : 1.0, rng: math.Random(seed));
    player = ReplayPlayer(stream, title: kind == 'letter' ? 'Huruf CAPSI' : 'Kata WL-BISINDO')..start();
    status = GloveStatus.connected;
    batteryPercent = null;
    calibrated = true;
    notifyListeners();
  }

  void disconnect() {
    if (source == GloveSource.glove) hub?.disconnectAll();
    _stopPlayer();
    source = GloveSource.none;
    status = GloveStatus.disconnected;
    calibrated = false;
    batteryPercent = null;
    notifyListeners();
  }

  void _stopPlayer() {
    player?.dispose();
    player = null;
  }

  @override
  void dispose() {
    hub?.removeListener(_onHub);
    _stopPlayer();
    super.dispose();
  }
}

/// App-wide objects, reachable with `AppScope.of(context)`.
class AppServices {
  AppServices({
    required this.settings,
    required this.phrases,
    required this.speaker,
    HistoryStore? history,
    PartnerListener? listener,
    required this.practice,
    this.vocabulary = Vocabulary.empty,
    ReplayLibrary? replay,
    ClassifierLoader? loader,
    AssetBundle? bundle,
    GloveHub? hub,
  }) : replay = replay ?? ReplayLibrary(const []),
       glove = GloveState(hub: hub),
       history = history,
       talk = TalkController(settings: settings, speaker: speaker, history: history) {
    listen = ListenController(listener: listener ?? SttListener(), talk: talk, settings: settings, speaker: speaker);
    engine = RecognitionEngine(settings: settings, talk: talk, loader: loader, bundle: bundle);
    // follow the active frame source (replay or the watches)
    glove.addListener(() {
      final src = glove.frameSource;
      if (!identical(src, _attached)) {
        _attached = src;
        engine.attach(glove.frames);
      }
      final h = glove.hub;
      final fromWatches = glove.source == GloveSource.glove && h != null;
      engine.twoHands = !fromWatches || h.twoHands;
      engine.glove = fromWatches;
    });
    final h = hub;
    if (h != null) _wireWatches(h);
  }

  void _wireWatches(GloveHub h) {
    final s = speaker;
    if (s is RoutedSpeaker) s.watch = BleWatchAudio(h.right);
    // a new pose calibration measures the hand differently: start the recognisers over
    h.calibrated.listen((_) => engine.resetRecognizers());
    h.buttons.listen(onWatchButton);
    // OLED: the open Confirm card, so it can be answered on the watch
    String? shown;
    talk.addListener(() {
      final p = talk.pending;
      final text = p == null ? '' : '${p.current.label}?';
      if (text == shown || !h.right.streaming) return;
      shown = text;
      h.right.display(text, prompt: p != null);
    });
    // remember the watches for the next start
    void remember() {
      for (final c in [h.right, h.left]) {
        final id = c.deviceId;
        if (!c.streaming || id == null) continue;
        if (c.side == WatchSide.right && settings.watchIdRight != id) settings.watchIdRight = id;
        if (c.side == WatchSide.left && settings.watchIdLeft != id) settings.watchIdLeft = id;
      }
    }

    h.addListener(remember);
  }

  /// Watch buttons (firmware README §3): B1 = YA, B2 = BUKAN, hold B1 = pose calibration, hold B2 = pause.
  void onWatchButton(ButtonEvent e) {
    switch ((e.button, e.long)) {
      case (1, false):
        talk.confirmYes(touch: false);
      case (2, false):
        talk.confirmNo(touch: false);
      case (1, true):
        glove.hub?.recalibrate();
      case (2, true):
        engine.userPaused = !engine.userPaused;
      default:
        break;
    }
  }

  /// Connect the watches used last time (no scan needed).
  void reconnectSavedWatches() {
    final h = glove.hub;
    if (h == null) return;
    final r = settings.watchIdRight, l = settings.watchIdLeft;
    if (r != null && !h.right.wanted) h.right.connect(r, name: watchNames[WatchSide.right]!);
    if (l != null && !h.left.wanted) h.left.connect(l, name: watchNames[WatchSide.left]!);
  }

  final AppSettings settings;
  final PhraseStore phrases;
  final Speaker speaker;
  final Vocabulary vocabulary;
  final ReplayLibrary replay;
  final GloveState glove;

  /// Saved conversations (null = not kept, e.g. in some tests).
  final HistoryStore? history;
  final TalkController talk;
  late final RecognitionEngine engine;
  late final ListenController listen;

  /// Practice scores per sign.
  final PracticeStats practice;
  Object? _attached;
}

class AppScope extends InheritedWidget {
  const AppScope({super.key, required this.services, required super.child});

  final AppServices services;

  static AppServices of(BuildContext context) => context.dependOnInheritedWidgetOfExactType<AppScope>()!.services;

  @override
  bool updateShouldNotify(AppScope oldWidget) => services != oldWidget.services;
}
