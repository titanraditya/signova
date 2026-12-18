// A firmware-like watch behind a fake Bluetooth transport (no radio): answers HELLO / STREAM_START / PLAY /
// DISPLAY_TEXT / GYRO_CAL as firmware/signova_watch does (README §6) and streams frames the test pushes.
import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:signova_app/watch/link.dart';
import 'package:signova_app/watch/protocol.dart';

class FakeWatch {
  FakeWatch(this.side, {this.id = '', this.mtu = 247, this.audio = true, this.helloSide, this.name})
    : yaw = [for (var i = 0; i < 6; i++) (side == WatchSide.right ? 0.7 : -1.1) * (i + 1)];

  final WatchSide side;
  String id;
  int mtu;
  bool audio;

  /// Side reported in HELLO (default: [side]).
  WatchSide? helloSide;
  String? name;

  /// Each sensor's own heading (rad): the fusion has no magnetometer.
  final List<double> yaw;
  final List<List<int>> commands = [];
  final List<String> texts = [];
  bool streaming = false;
  int seq = 0;
  FakeLink? link;

  bool get connected => link != null && !link!._done.isCompleted;

  /// Flat hand (calibration pose) with an optional bend (degrees) of every finger about its Y axis.
  WatchFrame pose({double bendDeg = 0, int okMask = 0x3F}) {
    final q = Float64List(24);
    for (var s = 0; s < 6; s++) {
      final hz = yaw[s] / 2;
      final hb = s == 0 ? 0.0 : bendDeg * math.pi / 360;
      // rz(yaw) ⊗ ry(bend)
      q[s * 4] = math.cos(hz) * math.cos(hb);
      q[s * 4 + 1] = -math.sin(hz) * math.sin(hb);
      q[s * 4 + 2] = math.cos(hz) * math.sin(hb);
      q[s * 4 + 3] = math.sin(hz) * math.cos(hb);
      if (okMask >> s & 1 == 0) q.fillRange(s * 4, s * 4 + 4, 0);
    }
    return WatchFrame(
      seq: seq,
      tUs: seq * 20000,
      flags: ffGyroBiasOk,
      q: q,
      gyro: Float64List(3),
      acc: Float64List.fromList([0, 0, gravity]),
      okMask: okMask,
    );
  }

  /// Send [n] frames (50 Hz in stream time; delivery is immediate).
  void send(int n, {double bendDeg = 0}) {
    for (var i = 0; i < n; i++) {
      if (!streaming || link == null) return;
      link!._frames.add(encodeFrame(pose(bendDeg: bendDeg)));
      seq = (seq + 1) & 0xFFFF;
    }
  }

  void event(List<int> bytes) => link?._events.add(Uint8List.fromList(bytes));
  void button(int b, {bool long = false}) => event([evButton, 0, b, long ? 2 : 1]);
  void audioEvent(AudioState s, int track, [int reason = 0]) =>
      event([evAudio, 0, s.index + 1, track & 0xFF, track >> 8, reason]);

  void drop() {
    streaming = false;
    link?._close();
  }

  void _onCommand(Uint8List c) {
    commands.add(c);
    final cmd = c[0], s = c[1];
    void ack([int status = 0]) => event([evAck, s, cmd, status]);
    switch (cmd) {
      case cmdHello:
        final hs = (helloSide ?? side) == WatchSide.right ? 1 : 0;
        final caps = side == WatchSide.right ? (capButtons | capOled | (audio ? capDfplayer : 0)) : 0;
        event([evHello, s, 1, hs, 1, 1, 0, 6, 50, 0, caps, 0, 0xF4, 1, 100, 0, 8, minMtu]);
        ack();
      case cmdStreamStart:
        if (mtu < minMtu) return ack(4);
        streaming = true;
        ack();
      case cmdStreamStop:
        streaming = false;
        ack();
      case cmdSetTime:
        ack(side == WatchSide.right ? 0 : 3);
      case cmdDisplayText:
        if (side != WatchSide.right) return ack(3);
        texts.add(String.fromCharCodes(c.sublist(3)));
        ack();
      case cmdPlay:
        ack(audio ? 0 : 3);
      case cmdAudioStop:
        ack();
      case cmdGyroCal:
        ack();
        event([evGyroCal, 0, 0, 0x3F]);
      default:
        ack(5);
    }
  }
}

class FakeTransport implements WatchTransport {
  FakeTransport(this.watches);

  final List<FakeWatch> watches;
  final _adapter = StreamController<AdapterState>.broadcast();
  int connectCalls = 0;
  bool reachable = true;

  void setAdapter(AdapterState s) => _adapter.add(s);

  @override
  Stream<AdapterState> get adapter => _adapter.stream;

  @override
  Future<void> turnOn() async => _adapter.add(AdapterState.on);

  @override
  Stream<List<FoundWatch>> scan({Duration timeout = const Duration(seconds: 8)}) async* {
    final list = <FoundWatch>[];
    for (final w in watches) {
      list.add(FoundWatch(w.id, w.name ?? watchNames[w.side]!, -60));
      yield List.of(list);
    }
  }

  @override
  Future<void> stopScan() async {}

  @override
  Future<WatchLink> connect(String id, {Duration timeout = const Duration(seconds: 15)}) async {
    connectCalls++;
    final w = watches.where((w) => w.id == id).firstOrNull;
    if (w == null || !reachable) throw const WatchLinkException('Tidak bisa tersambung ke wristband (tidak ada)');
    final l = w.link = FakeLink(w);
    return l;
  }
}

class FakeLink implements WatchLink {
  FakeLink(this.w);
  final FakeWatch w;
  final _frames = StreamController<Uint8List>.broadcast(sync: true);
  final _events = StreamController<Uint8List>.broadcast(sync: true);
  final _done = Completer<void>();

  @override
  String get id => w.id;
  @override
  int get mtu => w.mtu;
  @override
  Stream<Uint8List> get frames => _frames.stream;
  @override
  Stream<Uint8List> get events => _events.stream;
  @override
  Future<void> get done => _done.future;

  @override
  Future<void> write(Uint8List data) async {
    if (_done.isCompleted) throw const WatchLinkException('terputus');
    // answer after the caller registered its ACK waiter
    scheduleMicrotask(() => w._onCommand(data));
  }

  void _close() {
    if (_done.isCompleted) return;
    _done.complete();
  }

  @override
  Future<void> disconnect() async {
    w.streaming = false;
    _close();
  }
}
