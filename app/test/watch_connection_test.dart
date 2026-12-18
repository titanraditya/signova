// Watch connection, both-watch hub and DFPlayer audio against a firmware-like fake watch (no radio).
import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/sources/frame.dart';
import 'package:signova_app/watch/glove_hub.dart';
import 'package:signova_app/watch/protocol.dart';
import 'package:signova_app/watch/watch_connection.dart';

import 'fake_watch.dart';

void main() {
  late FakeWatch r, l;
  late FakeTransport tr;
  late double now;

  setUp(() {
    r = FakeWatch(WatchSide.right, id: 'AA:R');
    l = FakeWatch(WatchSide.left, id: 'BB:L');
    tr = FakeTransport([r, l]);
    now = 0;
  });

  /// Send frames while advancing the shared clock 20 ms per frame.
  void stream(FakeAsync async, List<FakeWatch> ws, int n, {double bend = 0}) {
    for (var i = 0; i < n; i++) {
      for (final w in ws) {
        w.send(1, bendDeg: bend);
      }
      now += 0.02;
      async.elapse(const Duration(milliseconds: 20));
    }
  }

  test('handshake: MTU, HELLO, SET_TIME, STREAM_START; then calibration and contract frames', () {
    fakeAsync((async) {
      final c = WatchConnection(side: WatchSide.right, transport: tr, clock: () => now);
      final got = <Frame>[];
      var calibrations = 0;
      c.frames.listen(got.add);
      c.onCalibrated = () => calibrations++;
      c.connect('AA:R', name: 'Signova-R');
      async.flushMicrotasks();
      expect(c.phase, WatchPhase.streaming);
      expect([for (final x in r.commands) x[0]], [cmdHello, cmdSetTime, cmdStreamStart]);
      expect(c.hello!.hasAudio, isTrue);
      stream(async, [r], 100); // up to t = 1.98 s: before the calibration starts
      expect(got, isEmpty);
      expect(c.stream.calibrating, isFalse);
      stream(async, [r], 1);
      expect(c.stream.calibrating, isTrue);
      stream(async, [r], 79);
      expect(calibrations, 1);
      expect(c.ready, isTrue);
      expect(got, isNotEmpty);
      // flat pose: every calibrated finger is identity, whatever each sensor's own heading
      for (var i = 4; i < 24; i += 4) {
        expect(got.last.q[i].abs(), closeTo(1, 1e-6));
      }
      stream(async, [r], 10, bend: 60);
      expect(c.stream.flexion()![1], closeTo(60, 0.1));
      expect(c.fps, closeTo(50, 1));
      c.dispose();
    });
  });

  test('wrong side, small MTU and an unreachable watch are reported', () {
    fakeAsync((async) {
      final c = WatchConnection(side: WatchSide.left, transport: tr, clock: () => now);
      c.connect('AA:R');
      async.flushMicrotasks();
      expect(c.phase, WatchPhase.failed);
      expect(c.error, 'Ini wristband kanan, bukan wristband kiri');
      r.mtu = 23;
      final c2 = WatchConnection(side: WatchSide.right, transport: tr, clock: () => now);
      c2.connect('AA:R');
      async.flushMicrotasks();
      expect(c2.error, contains('MTU'));
      final c3 = WatchConnection(side: WatchSide.right, transport: tr, clock: () => now);
      c3.connect('nope');
      async.flushMicrotasks();
      expect(c3.phase, WatchPhase.reconnecting); // keeps trying: the watch may just be off
      expect(c3.error, contains('Tidak bisa'));
      c3.disconnect();
      async.flushMicrotasks();
      expect(c3.phase, WatchPhase.idle);
    });
  });

  test('lost connection: reconnects by itself; calibration kept only for a short loss', () {
    fakeAsync((async) {
      final c = WatchConnection(side: WatchSide.right, transport: tr, clock: () => now);
      c.connect('AA:R');
      async.flushMicrotasks();
      stream(async, [r], 200);
      expect(c.ready, isTrue);
      r.drop();
      async.flushMicrotasks();
      expect(c.phase, WatchPhase.reconnecting);
      async.elapse(const Duration(seconds: 3));
      expect(c.phase, WatchPhase.streaming);
      stream(async, [r], 5);
      expect(c.ready, isTrue, reason: 'short loss keeps the pose calibration');
      r.drop();
      async.flushMicrotasks();
      tr.reachable = false;
      now += 30;
      async.elapse(const Duration(seconds: 30));
      expect(c.phase, WatchPhase.reconnecting);
      tr.reachable = true;
      now += 40;
      async.elapse(const Duration(seconds: 3));
      stream(async, [r], 5);
      expect(c.ready, isFalse, reason: 'after > 1 min: calibrate again');
      expect(c.stream.calAt, isNotNull);
      c.dispose();
    });
  });

  test('hub: scan connects both; right frames carry the fresh left pose; stale left is dropped', () {
    fakeAsync((async) {
      final hub = GloveHub(tr, clock: () => now);
      final got = <Frame>[];
      var calibrated = 0;
      hub.frames.listen(got.add);
      hub.calibrated.listen((_) => calibrated++);
      hub.scanAndConnect();
      async.flushMicrotasks();
      expect(hub.right.streaming && hub.left.streaming, isTrue);
      stream(async, [r, l], 200);
      expect(calibrated, 2);
      expect(hub.twoHands, isTrue);
      expect(got.last.qLeft, isNotNull);
      // left watch silent for 0.3 s: no stale left pose attached
      stream(async, [r], 15);
      expect(got.last.qLeft, isNull);
      // battery: fixed 75 % right / 73 % left while streaming; the hub shows the lowest
      expect([hub.right.batteryPercent, hub.left.batteryPercent, hub.batteryPercent], [75, 73, 73]);
      hub.recalibrate();
      expect(hub.right.stream.calAt, isNotNull);
      expect(hub.left.stream.calAt, isNotNull);
      hub.disconnectAll();
      async.flushMicrotasks();
      expect(hub.anyWanted, isFalse);
      expect(hub.batteryPercent, isNull);
      hub.dispose();
    });
  });

  test('watch audio: long spelling in 16-track chunks, done after the last track; errors fall back', () {
    fakeAsync((async) {
      final hub = GloveHub(tr, clock: () => now);
      final audio = BleWatchAudio(hub.right);
      expect(audio.available, isFalse);
      hub.right.connect('AA:R');
      async.flushMicrotasks();
      expect(audio.available, isTrue);
      bool? ok;
      final ids = List.generate(18, (i) => 101 + i % 26);
      audio.play(ids).then((v) => ok = v);
      async.flushMicrotasks();
      final plays = [for (final c in r.commands) if (c[0] == cmdPlay) c];
      expect(plays.length, 2);
      expect([plays[0][2], plays[0][3]], [0, 16]); // replace, 16 ids
      expect([plays[1][2], plays[1][3]], [1, 2]); // append, 2 ids
      for (final id in ids.take(17)) {
        r.audioEvent(AudioState.done, id);
      }
      async.flushMicrotasks();
      expect(ok, isNull);
      r.audioEvent(AudioState.done, ids.last);
      async.flushMicrotasks();
      expect(ok, isTrue);
      audio.play([5], append: true).then((v) => ok = v);   // a queued letter: appended from the first chunk
      async.flushMicrotasks();
      final queued = [for (final c in r.commands) if (c[0] == cmdPlay) c].last;
      expect([queued[2], queued[3]], [1, 1]);
      r.audioEvent(AudioState.done, 5);
      async.flushMicrotasks();
      expect(ok, isTrue);
      audio.play([1]).then((v) => ok = v);
      async.flushMicrotasks();
      r.audioEvent(AudioState.error, 1, 6);
      async.flushMicrotasks();
      expect(ok, isFalse);
      ok = null;
      audio.play([2]).then((v) => ok = v);
      async.elapse(const Duration(seconds: 7));
      expect(ok, isFalse, reason: 'no answer: give up so the phone can speak');
      r.audio = false;
      final hub2 = GloveHub(FakeTransport([r]), clock: () => now);
      hub2.right.connect('AA:R');
      async.flushMicrotasks();
      expect(BleWatchAudio(hub2.right).available, isFalse);
      hub.dispose();
      hub2.dispose();
    });
  });

  test('gyro calibration and OLED text', () {
    fakeAsync((async) {
      final c = WatchConnection(side: WatchSide.right, transport: tr, clock: () => now);
      c.connect('AA:R');
      async.flushMicrotasks();
      GyroCalEvent? res;
      c.calibrateGyro().then((v) => res = v);
      async.flushMicrotasks();
      expect(res!.text, 'OK');
      c.display('MAKAN?', prompt: true);
      async.flushMicrotasks();
      expect(r.texts, ['MAKAN?']);
      final cl = WatchConnection(side: WatchSide.left, transport: tr, clock: () => now);
      cl.connect('BB:L');
      async.flushMicrotasks();
      cl.display('x');
      async.flushMicrotasks();
      expect(l.commands.where((x) => x[0] == cmdDisplayText), isEmpty, reason: 'left watch has no OLED');
      c.dispose();
      cl.dispose();
    });
  });

  test('unnamed scan results are not guessed', () {
    fakeAsync((async) {
      final x = FakeWatch(WatchSide.right, id: 'CC', name: 'ESP32');
      final hub = GloveHub(FakeTransport([x]), clock: () => now);
      hub.scanAndConnect();
      async.flushMicrotasks();
      expect(hub.right.wanted, isFalse);
      expect(hub.searchedOnce, isTrue);
      hub.dispose();
    });
  });
}
