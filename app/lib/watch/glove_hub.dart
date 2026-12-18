/// Both watches together (as `realtime.GloveSource`): the right watch drives the timeline; each right frame
/// carries the latest calibrated left pose (mirrored to a right hand) while the left watch is calibrated and
/// its data is fresh.
library;

import 'dart:async';

import 'package:flutter/foundation.dart';

import '../services/watch_audio.dart';
import '../sources/frame.dart';
import 'link.dart';
import 'protocol.dart';
import 'watch_connection.dart';

class GloveHub extends ChangeNotifier {
  GloveHub(this.transport, {double Function()? clock, Duration? reconnectDelay})
    : _clock = clock ?? _monotonic,
      right = WatchConnection(
        side: WatchSide.right,
        transport: transport,
        clock: clock,
        reconnectDelay: reconnectDelay ?? const Duration(seconds: 3),
      ),
      left = WatchConnection(
        side: WatchSide.left,
        transport: transport,
        clock: clock,
        reconnectDelay: reconnectDelay ?? const Duration(seconds: 3),
      ) {
    right.addListener(_changed);
    left.addListener(_changed);
    _subs
      ..add(right.frames.listen(_onRight))
      ..add(left.frames.listen((f) => _left = (f.q, _clock())));
    right.onCalibrated = () => _calibrated.add(null);
    left.onCalibrated = () => _calibrated.add(null);
  }

  static final Stopwatch _sw = Stopwatch()..start();
  static double _monotonic() => _sw.elapsedMicroseconds / 1e6;

  /// Left data older than this is not attached (`GloveSource.LEFT_STALE_S`).
  static const leftStaleS = 0.25;

  final WatchTransport transport;
  final WatchConnection right;
  final WatchConnection left;
  final double Function() _clock;
  final List<StreamSubscription> _subs = [];
  (Float64List, double)? _left;
  final _frames = StreamController<Frame>.broadcast();
  final _calibrated = StreamController<void>.broadcast();

  /// Recogniser frames (right hand, with `qLeft` when available).
  Stream<Frame> get frames => _frames.stream;

  /// A watch finished a new pose calibration.
  Stream<void> get calibrated => _calibrated.stream;

  /// Button presses of either watch (only the right one has buttons).
  Stream<ButtonEvent> get buttons => right.buttons;

  bool scanning = false;

  /// At least one scan has finished (to tell "nothing found" from "not searched yet").
  bool searchedOnce = false;
  List<FoundWatch> found = const [];
  String? scanError;

  /// Left hand data arrives with the right frames (the two-hand letter model can be used).
  bool get twoHands => left.ready;

  bool get anyWanted => right.wanted || left.wanted;

  /// Lowest battery of the connected watches (0..100), null = none known.
  int? get batteryPercent {
    final known = [right.batteryPercent, left.batteryPercent].whereType<int>();
    return known.isEmpty ? null : known.reduce((a, b) => a < b ? a : b);
  }

  WatchConnection of(WatchSide s) => s == WatchSide.right ? right : left;

  void _changed() => notifyListeners();

  void _onRight(Frame f) {
    final l = _left;
    final fresh = l != null && left.ready && _clock() - l.$2 < leftStaleS;
    _frames.add(fresh ? Frame(f.t, f.q, f.gyro, f.acc, qLeft: l.$1) : f);
  }

  /// Look for watches for [timeout]; [onFound] decides about each new one (e.g. connect it).
  Future<void> scan({Duration timeout = const Duration(seconds: 8), void Function(FoundWatch)? onFound}) async {
    if (scanning) return;
    scanning = true;
    scanError = null;
    found = const [];
    notifyListeners();
    final seen = <String>{};
    try {
      await for (final list in transport.scan(timeout: timeout)) {
        found = list;
        for (final w in list) {
          if (seen.add(w.id)) onFound?.call(w);
        }
        notifyListeners();
      }
    } on WatchLinkException catch (e) {
      scanError = e.message;
    } finally {
      scanning = false;
      searchedOnce = true;
      notifyListeners();
    }
  }

  /// Scan and connect the first right and the first left watch found (those not connected yet).
  Future<void> scanAndConnect({Duration timeout = const Duration(seconds: 8)}) async {
    await scan(
      timeout: timeout,
      onFound: (w) {
        final s = w.side;
        if (s == null || of(s).wanted) return;
        connect(w);
        if (right.wanted && left.wanted) transport.stopScan();
      },
    );
  }

  Future<void> connect(FoundWatch w) async {
    final s = w.side;
    if (s == null) return;
    await of(s).connect(w.id, name: w.name);
  }

  /// Both watches: calibrate the pose again (hand flat and still).
  void recalibrate({double delay = 1.0}) {
    for (final c in [right, left]) {
      if (c.streaming) c.recalibrate(delay: delay);
    }
  }

  Future<void> disconnectAll() async {
    await Future.wait([right.disconnect(), left.disconnect()]);
  }

  @override
  void dispose() {
    for (final s in _subs) {
      s.cancel();
    }
    right.removeListener(_changed);
    left.removeListener(_changed);
    right.dispose();
    left.dispose();
    _frames.close();
    _calibrated.close();
    super.dispose();
  }
}

/// The right watch's DFPlayer as the conversation's speaker ([WatchAudio]).
class BleWatchAudio implements WatchAudio {
  BleWatchAudio(this.watch, {this.perTrack = const Duration(seconds: 4)});

  final WatchConnection watch;

  /// Upper bound per track before giving up (a word or a letter is ~1 s).
  final Duration perTrack;
  int _gen = 0;

  @override
  bool get available => watch.streaming && (watch.hello?.hasAudio ?? false);

  @override
  Future<bool> play(List<int> ids, {bool append = false}) async {
    if (ids.isEmpty || !available) return false;
    final gen = ++_gen;
    var done = 0;
    final result = Completer<bool>();
    final sub = watch.audioEvents.listen((e) {
      if (result.isCompleted) return;
      switch (e.state) {
        case AudioState.done:
          if (++done >= ids.length) result.complete(true);
        case AudioState.error || AudioState.stopped:
          result.complete(false);
        case AudioState.started:
          break;
      }
    });
    try {
      for (var i = 0; i < ids.length; i += maxPlayIds) {
        final chunk = ids.sublist(i, i + maxPlayIds > ids.length ? ids.length : i + maxPlayIds);
        final ack = await watch.send(cmdPlay, playPayload(chunk, append: append || i > 0));
        if (ack == null || !ack.ok) return false;
      }
      final timeout = perTrack * ids.length + const Duration(seconds: 2);
      final ok = await result.future.timeout(timeout, onTimeout: () => false);
      return ok && gen == _gen;
    } finally {
      unawaited(sub.cancel());
    }
  }

  @override
  Future<void> stop() async {
    _gen++;
    await watch.send(cmdAudioStop);
  }
}
