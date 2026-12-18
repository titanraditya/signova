/// One watch over Bluetooth: handshake (README §6), commands with ACK, events, pose calibration, reconnect.
library;

import 'dart:async';
import 'package:flutter/foundation.dart';

import '../sources/frame.dart';
import 'link.dart';
import 'protocol.dart';
import 'watch_stream.dart';

enum WatchPhase {
  /// Not connected and not trying.
  idle,
  connecting,

  /// Connected, handshake (HELLO, STREAM_START) running.
  starting,
  streaming,

  /// Connection lost; trying again.
  reconnecting,

  /// Gave up (see [WatchConnection.error]).
  failed,
}

class WatchConnection extends ChangeNotifier {
  WatchConnection({
    required this.side,
    required this.transport,
    double Function()? clock,
    this.reconnectDelay = const Duration(seconds: 3),
    this.keepCalibrationFor = const Duration(minutes: 1),
    this.commandTimeout = const Duration(seconds: 3),
  }) : _clock = clock ?? _monotonic;

  static final Stopwatch _sw = Stopwatch()..start();
  static double _monotonic() => _sw.elapsedMicroseconds / 1e6;

  final WatchSide side;
  final WatchTransport transport;
  final double Function() _clock;
  final Duration reconnectDelay;

  /// After a reconnect within this time the pose calibration is kept (same fusion state on the watch).
  final Duration keepCalibrationFor;
  final Duration commandTimeout;

  WatchPhase phase = WatchPhase.idle;
  String? error;
  String? deviceId;
  String deviceName = '';
  HelloEvent? hello;
  StatusEvent? status;
  GyroCalEvent? lastGyroCal;
  WatchFrame? lastRaw;
  late WatchStream stream = WatchStream(side: side);

  /// Frames per second over the last full second, and frames lost since connecting.
  double fps = 0;
  int get lost => stream.seq.lost;

  WatchLink? _link;
  bool _wanted = false;
  int _cmdSeq = 0;
  final Map<int, Completer<AckEvent>> _acks = {};
  final List<StreamSubscription> _subs = [];
  Timer? _retry;
  double? _lostAt;
  double? _winStart;
  int _winCount = 0;
  int _lastCalVersion = 0;

  final _frames = StreamController<Frame>.broadcast();
  final _buttons = StreamController<ButtonEvent>.broadcast();
  final _audio = StreamController<AudioEvent>.broadcast();

  /// Calibrated contract frames (nothing before the pose calibration).
  Stream<Frame> get frames => _frames.stream;
  Stream<ButtonEvent> get buttons => _buttons.stream;
  Stream<AudioEvent> get audioEvents => _audio.stream;

  /// Called after every new pose calibration (recognisers should start over).
  VoidCallback? onCalibrated;

  bool get streaming => phase == WatchPhase.streaming;
  bool get ready => streaming && stream.ready;

  /// Battery shown in the app while streaming, null = not connected. Fixed values for now (user 2026-12-18):
  /// the watches do not measure their battery.
  static const fixedBatteryPercent = {WatchSide.right: 75, WatchSide.left: 73};
  int? get batteryPercent => streaming ? fixedBatteryPercent[side] : null;
  bool get wanted => _wanted;

  Future<void> connect(String id, {String name = ''}) async {
    if (_wanted && deviceId == id && phase != WatchPhase.failed && phase != WatchPhase.idle) return;
    await _teardown();
    _wanted = true;
    deviceId = id;
    if (name.isNotEmpty) deviceName = name;
    stream = WatchStream(side: side);
    _lastCalVersion = 0;
    await _open(WatchPhase.connecting);
  }

  Future<void> _open(WatchPhase via) async {
    final id = deviceId;
    if (id == null || !_wanted) return;
    phase = via;
    error = null;
    notifyListeners();
    WatchLink link;
    try {
      link = await transport.connect(id);
    } on WatchLinkException catch (e) {
      _fail(e.message);
      return;
    }
    if (!_wanted || id != deviceId) {
      await link.disconnect();
      return;
    }
    _link = link;
    phase = WatchPhase.starting;
    notifyListeners();
    _subs
      ..add(link.events.listen(_onEvent))
      ..add(link.frames.listen(_onFrame));
    unawaited(link.done.then((_) => _onLinkDone(link)));
    try {
      if (link.mtu < minMtu) throw WatchLinkException('MTU Bluetooth terlalu kecil (${link.mtu} < $minMtu)');
      final helloWait = _next<HelloEvent>();
      await _command(cmdHello);
      final h = hello = await helloWait.timeout(commandTimeout);
      if (h.proto != 1) throw WatchLinkException('Versi protokol wristband ${h.proto} tidak didukung (app: 1)');
      if (h.side != side) {
        throw WatchLinkException('Ini wristband ${h.side == WatchSide.right ? 'kanan' : 'kiri'}, bukan wristband ${_sideName(side)}');
      }
      if (h.hasOled) await _command(cmdSetTime, setTimePayload(DateTime.now())); // clock on the OLED
      final ack = await _command(cmdStreamStart);
      if (!ack.ok) throw WatchLinkException('Wristband menolak mulai kirim data: ${ack.text}');
      phase = WatchPhase.streaming;
      notifyListeners();
    } on WatchLinkException catch (e) {
      await _teardown();
      _fail(e.message, retry: false);
    } catch (e) {
      // no answer in time, or the write itself failed (connection dropped mid-handshake)
      debugPrint('WatchConnection($side) handshake: $e');
      await _teardown();
      _fail(e is TimeoutException ? 'Wristband tidak menjawab' : 'Gagal memulai wristband', retry: true);
    }
  }

  static String _sideName(WatchSide s) => s == WatchSide.right ? 'kanan' : 'kiri';

  void _fail(String message, {bool retry = true}) {
    error = message;
    if (retry && _wanted) {
      phase = WatchPhase.reconnecting;
      _scheduleRetry();
    } else {
      phase = WatchPhase.failed;
      _wanted = false;
    }
    notifyListeners();
  }

  void _scheduleRetry() {
    _retry?.cancel();
    _retry = Timer(reconnectDelay, () => _open(WatchPhase.reconnecting));
  }

  Future<void> _onLinkDone(WatchLink link) async {
    if (!identical(link, _link)) return;
    _clearLink();
    if (!_wanted) {
      phase = WatchPhase.idle;
      notifyListeners();
      return;
    }
    _lostAt = _clock();
    error = 'Sambungan terputus, menyambung ulang…';
    phase = WatchPhase.reconnecting;
    notifyListeners();
    _scheduleRetry();
  }

  void _clearLink() {
    for (final s in _subs) {
      s.cancel();
    }
    _subs.clear();
    _link = null;
    for (final c in _acks.values) {
      if (!c.isCompleted) c.completeError(TimeoutException('disconnected'));
    }
    _acks.clear();
    fps = 0;
    _winStart = null;
  }

  Future<void> _teardown() async {
    _retry?.cancel();
    final link = _link;
    _clearLink();
    if (link != null) {
      try {
        await link.disconnect();
      } catch (_) {}
    }
  }

  /// Stop and forget this watch until [connect] is called again.
  Future<void> disconnect() async {
    _wanted = false;
    if (_link != null && phase == WatchPhase.streaming) {
      try {
        await _command(cmdStreamStop).timeout(const Duration(milliseconds: 500));
      } catch (_) {}
    }
    await _teardown();
    phase = WatchPhase.idle;
    error = null;
    notifyListeners();
  }

  // ---------------------------------------------------------------- frames
  void _onFrame(Uint8List data) {
    final WatchFrame raw;
    try {
      raw = decodeFrame(data);
    } on FormatException {
      return;
    }
    final now = _clock();
    // a reconnect long after the loss: the watch may have restarted, calibrate again
    final lostAt = _lostAt;
    if (lostAt != null) {
      _lostAt = null;
      if (now - lostAt > keepCalibrationFor.inMicroseconds / 1e6) {
        stream = WatchStream(side: side);
        _lastCalVersion = 0;
      }
    }
    lastRaw = raw;
    _winStart ??= now;
    _winCount++;
    if (now - _winStart! >= 1.0) {
      fps = (_winCount - 1) / (now - _winStart!);
      _winStart = now;
      _winCount = 1;
      notifyListeners();
    }
    final wasReady = stream.ready, msg = stream.message;
    final f = stream.push(raw);
    if (stream.calVersion != _lastCalVersion) {
      _lastCalVersion = stream.calVersion;
      onCalibrated?.call();
    }
    if (stream.ready != wasReady || stream.message != msg) notifyListeners();
    if (f != null) _frames.add(f);
  }

  /// Hold the hand flat: calibrate the pose again [delay] s from now.
  void recalibrate({double delay = 1.0}) {
    stream.recalibrate(delay: delay);
    notifyListeners();
  }

  // ---------------------------------------------------------------- events & commands
  final List<(bool Function(WatchEvent), Completer<WatchEvent>)> _waiters = [];

  Future<T> _next<T extends WatchEvent>() {
    final c = Completer<WatchEvent>();
    _waiters.add(((e) => e is T, c));
    return c.future.then((e) => e as T);
  }

  void _onEvent(Uint8List data) {
    final WatchEvent ev;
    try {
      ev = decodeEvent(data);
    } catch (_) {
      return;
    }
    for (final w in List.of(_waiters)) {
      if (w.$1(ev)) {
        _waiters.remove(w);
        if (!w.$2.isCompleted) w.$2.complete(ev);
      }
    }
    switch (ev) {
      case AckEvent():
        final c = _acks.remove(ev.seq);
        if (c != null && !c.isCompleted) c.complete(ev);
      case StatusEvent():
        status = ev;
        notifyListeners();
      case ButtonEvent():
        _buttons.add(ev);
      case AudioEvent():
        _audio.add(ev);
      case GyroCalEvent():
        lastGyroCal = ev;
        notifyListeners();
      case HelloEvent() || PongEvent() || UnknownEvent():
        break;
    }
  }

  Future<AckEvent> _command(int cmd, [List<int> payload = const []]) async {
    final link = _link;
    if (link == null) throw const WatchLinkException('Wristband belum tersambung');
    final seq = _cmdSeq = (_cmdSeq + 1) & 0xFF;
    final c = _acks[seq] = Completer<AckEvent>();
    await link.write(encodeCmd(cmd, seq, payload));
    return c.future.timeout(commandTimeout);
  }

  /// Send a command; null if the watch is not connected or did not answer.
  Future<AckEvent?> send(int cmd, [List<int> payload = const []]) async {
    if (!streaming && phase != WatchPhase.starting) return null;
    try {
      return await _command(cmd, payload);
    } catch (e) {
      debugPrint('WatchConnection($side).send($cmd): $e');
      return null;
    }
  }

  /// Gyro bias calibration on the watch (hand still ~1 s); result in [lastGyroCal].
  Future<GyroCalEvent?> calibrateGyro() async {
    final wait = _next<GyroCalEvent>();
    final ack = await send(cmdGyroCal);
    if (ack == null || !ack.ok) return null;
    try {
      return await wait.timeout(const Duration(seconds: 5));
    } on TimeoutException {
      return null;
    }
  }

  /// OLED text (right watch); [prompt] adds "B1: YA  B2: BUKAN". Empty text clears it.
  Future<void> display(String text, {bool prompt = false}) async {
    if (hello?.hasOled != true) return;
    await send(cmdDisplayText, displayTextPayload(text, prompt: prompt));
  }

  @override
  void dispose() {
    _wanted = false;
    _teardown();
    _frames.close();
    _buttons.close();
    _audio.close();
    super.dispose();
  }
}
