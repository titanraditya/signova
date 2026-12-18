// Watch protocol + pose calibration: Dart vs the Python reference (tools/export_watch_fixtures.py).
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'dart:math' as math;

import 'package:signova_app/watch/pose_calibration.dart';
import 'package:signova_app/watch/protocol.dart';
import 'package:signova_app/watch/watch_stream.dart';

Uint8List hex(String s) => Uint8List.fromList([for (var i = 0; i < s.length; i += 2) int.parse(s.substring(i, i + 2), radix: 16)]);

void main() {
  for (final name in ['right', 'left', 'tilted']) {
    test('$name watch: calibrated frames equal realtime.GloveStream', () {
      final fx = jsonDecode(File('test/fixtures/watch/stream_$name.json').readAsStringSync()) as Map<String, dynamic>;
      final side = fx['side'] == 'L' ? WatchSide.left : WatchSide.right;
      final recalAt = fx['recal_at'] as int;
      final st = WatchStream(side: side);
      final frames = (fx['frames'] as List).cast<String>();
      final out = (fx['out'] as List).cast<Map<String, dynamic>>();
      var emitted = 0;
      var maxDiff = 0.0;
      void close(List<double> got, List want, String what, int k) {
        for (var i = 0; i < got.length; i++) {
          final w = want[i];
          if (w == null) {
            expect(got[i].isNaN, isTrue, reason: '$what[$i] frame $k');
            continue;
          }
          final d = (got[i] - (w as num)).abs();
          if (d > maxDiff) maxDiff = d;
          expect(d, lessThan(1e-9), reason: '$what[$i] frame $k');
        }
      }

      for (var k = 0; k < frames.length; k++) {
        if (k == recalAt) st.recalibrate(delay: 1.0);
        final f = st.push(decodeFrame(hex(frames[k])));
        final want = out[k];
        expect(st.calVersion, want['ver'], reason: 'frame $k');
        expect(st.calRejected, want['rej'], reason: 'refused calibrations, frame $k');
        final wq = want['qual'] as List?;
        if (wq == null) {
          expect(st.calQuality, isNull, reason: 'frame $k');
        } else {
          final q = st.calQuality!;
          // finger motion = 2 acos(|dot|) near dot = 1: last-bit differences give ~1e-6 deg
          expect(q.tiltDeg, closeTo(wq[0] as num, 1e-6), reason: 'tilt, frame $k');
          expect(q.gyroMax, closeTo(wq[1] as num, 1e-9), reason: 'gyro, frame $k');
          expect(q.fingerMotionDeg, closeTo(wq[2] as num, 1e-5), reason: 'finger motion, frame $k');
        }
        if (want['q'] == null) {
          expect(f, isNull, reason: 'frame $k');
        } else {
          expect(f, isNotNull, reason: 'frame $k');
          emitted++;
          expect(f!.t, closeTo(want['t'] as num, 1e-9));
          close(f.q, want['q'] as List, 'q', k);
          close(f.gyro, want['gyro'] as List, 'gyro', k);
          close(f.acc, want['acc'] as List, 'acc', k);
        }
        final flex = st.flexion();
        if (want['flex'] == null) {
          expect(flex, isNull, reason: 'frame $k');
        } else {
          close(flex!, want['flex'] as List, 'flex', k);
        }
      }
      expect(emitted, greaterThan(650));
      expect(st.calVersion, out.last['ver']);
      if (name == 'tilted') expect(st.calRejected, greaterThan(0), reason: 'the tilted start is refused');
      expect(st.seq.lost, 3);
      // ignore: avoid_print
      print('$name: $emitted frames, max |diff| $maxDiff');
    });
  }

  test('frame encode/decode round trip and layout', () {
    final q = Float64List(24);
    for (var i = 0; i < 24; i++) {
      q[i] = (i - 12) / 16.0;
    }
    final f = WatchFrame(
      seq: 65535,
      tUs: 0xFFFFFFF0,
      flags: ffGyroBiasOk | ffSensorReset,
      q: q,
      gyro: Float64List.fromList([1.5, -2, 60]),
      acc: Float64List.fromList([9.81, -0.25, 300]),
      okMask: 0x3B,
    );
    final b = encodeFrame(f);
    expect(b.length, 70);
    expect(b[0], pktFrame);
    expect(b[68], 0x3B);
    final g = decodeFrame(b);
    expect(g.seq, 65535);
    expect(g.tUs, 0xFFFFFFF0);
    expect(g.flags, ffGyroBiasOk | ffSensorReset);
    expect(g.ok(2), isFalse);
    expect(g.ok(3), isTrue);
    for (var i = 0; i < 24; i++) {
      expect(g.q[i], closeTo(q[i], 1 / 16384));
    }
    expect(g.gyro[2], closeTo(60, 1e-9));
    expect(g.acc[2], closeTo(300, 1e-9));
    expect(() => decodeFrame(Uint8List(69)), throwsFormatException);
  });

  test('events decode like watch.decode_event', () {
    final hello = Uint8List.fromList([evHello, 3, 1, 1, 1, 1, 0, 6, 50, 0, 7, 0, 0xF4, 1, 100, 0, 8, 73]);
    final h = decodeEvent(hello) as HelloEvent;
    expect([h.proto, h.side, h.fw, h.dmp, h.nSensors, h.rateHz, h.accFsG, h.minMtu], [1, WatchSide.right, '1.1', false, 6, 50, 8, 73]);
    expect([h.hasButtons, h.hasOled, h.hasAudio], [true, true, true]);
    final ack = decodeEvent(Uint8List.fromList([evAck, 9, cmdStreamStart, 4])) as AckEvent;
    expect([ack.seq, ack.cmd, ack.ok, ack.text], [9, cmdStreamStart, false, 'MTU kurang']);
    final btn = decodeEvent(Uint8List.fromList([evButton, 0, 2, 2])) as ButtonEvent;
    expect([btn.button, btn.long], [2, true]);
    final au = decodeEvent(Uint8List.fromList([evAudio, 0, 3, 0x65, 0, 6])) as AudioEvent;
    expect([au.state, au.track, au.reasonText], [AudioState.error, 101, 'file tidak ada di kartu SD']);
    final st = BytesBuilder()
      ..add([evStatus, 0, 0, 0, 0x3F, 0x13])
      ..add([247, 0, 0, 0])
      ..add([10, 0, 0, 0, 0xE8, 3, 0, 0, 2, 0, 0, 0, 1, 0, 0, 0]);
    final s = decodeEvent(st.toBytes()) as StatusEvent;
    expect([s.side, s.okMask, s.streaming, s.biasOk, s.calibrating, s.playing, s.mtu, s.uptimeS, s.framesSent],
        [WatchSide.left, 0x3F, true, true, false, true, 247, 10, 1000]);
    expect((decodeEvent(Uint8List.fromList([evPong, 1, 0x10, 0, 0, 0])) as PongEvent).tUs, 16);
    expect((decodeEvent(Uint8List.fromList([evGyroCal, 1, 1, 0x3E])) as GyroCalEvent).text, 'tangan bergerak');
    expect(decodeEvent(Uint8List.fromList([0x99, 0])), isA<UnknownEvent>());
  });

  test('command payloads', () {
    expect(encodeCmd(cmdHello, 300), [1, 44]);
    expect(playPayload([101, 102], append: true), [1, 2, 101, 0, 102, 0]);
    expect(() => playPayload(List.filled(17, 1)), throwsArgumentError);
    final txt = displayTextPayload('MAKAN?', prompt: true);
    expect(txt, [1, ...'MAKAN?'.codeUnits]);
    final long = displayTextPayload('é' * 100);
    expect(long.length, 1 + 120); // 60 two-byte characters, none split
    final tp = ByteData.sublistView(setTimePayload(DateTime.utc(2026, 12, 16, 1)));
    expect(tp.getUint32(0, Endian.little), DateTime.utc(2026, 12, 16, 1).millisecondsSinceEpoch ~/ 1000);
  });

  test('left frames are mirrored; sequence tracking', () {
    final f = decodeFrame(encodeFrame(WatchFrame(
      seq: 1, tUs: 0, flags: 0,
      q: Float64List.fromList([for (var s = 0; s < 6; s++) ...[0.5, 0.5, 0.5, 0.5]]),
      gyro: Float64List.fromList([1, 2, 3]), acc: Float64List.fromList([4, 5, 6]), okMask: 0x3F)));
    final m = mirrorFrame(f);
    expect(m.q.sublist(0, 4), [0.5, -0.5, 0.5, -0.5]);
    expect(m.gyro, [-1, 2, -3]);
    expect(m.acc, [4, -5, 6]);
    final s = SeqTracker();
    expect([s.update(65534), s.update(65535), s.update(2), s.update(2)], [0, 0, 2, 0]);
    expect([s.lost, s.resets], [2, 1]);
    expect(maskLetters(0x3B), 'PJ.EMK');
  });

  // ---- calibration quality check (same rule as realtime.GloveStream; Python twins in tests/test_watch_tools.py)
  WatchFrame calFrame(int k, {double tiltDeg = 0, double wobbleDeg = 0}) {
    final a = tiltDeg * math.pi / 180;
    final q = Float64List(24);
    for (var s = 0; s < 6; s++) {
      final b = s == 0 ? 0.0 : wobbleDeg * math.sin(2 * math.pi * k / 25) * math.pi / 180;
      // rx(tilt) ⊗ ry(b)
      final cx = math.cos(a / 2), sx = math.sin(a / 2), cy = math.cos(b / 2), sy = math.sin(b / 2);
      q.setAll(s * 4, [cx * cy, sx * cy, cx * sy, sx * sy]);
    }
    return WatchFrame(seq: k, tUs: k * 20000, flags: ffGyroBiasOk, q: q, gyro: Float64List(3),
        acc: Float64List.fromList([0, gravity * math.sin(a), gravity * math.cos(a)]), okMask: 0x3F);
  }

  test('calibration quality: tilt and finger motion are measured', () {
    expect(calibrationQuality([for (var k = 0; k < 75; k++) calFrame(k)]).tiltDeg, lessThan(0.5));
    expect(calibrationQuality([for (var k = 0; k < 75; k++) calFrame(k, tiltDeg: 30)]).tiltDeg, closeTo(30, 0.5));
    expect(calibrationQuality([for (var k = 0; k < 75; k++) calFrame(k, wobbleDeg: 20)]).fingerMotionDeg, greaterThan(15));
  });

  test('calibration quality ignores single twitches (90th percentile)', () {
    final frames = [for (var k = 0; k < 75; k++) calFrame(k)];
    frames[30].gyro[0] = 3.0;
    expect(calibrationQuality(frames).gyroMax, lessThan(1e-9));
    expect(robustMax([for (var i = 1; i <= 10; i++) i.toDouble()]), 9.0);
    expect(robustMax(const []), 0.0);
  });

  test('a natural flat hand (20 deg) is accepted at once', () {
    final st = WatchStream(side: WatchSide.right, calDelay: 0.2, calSeconds: 1.0);
    for (var k = 0; k < 70; k++) {
      st.push(calFrame(k, tiltDeg: 20));
    }
    expect(st.ready, isTrue);
  });

  test('a tilted hand keeps searching until it lies flat', () {
    final st = WatchStream(side: WatchSide.right, calDelay: 0.2, calSeconds: 0.5);
    for (var k = 0; k < 300; k++) {
      // tilted, a moving transition (the gyro sees it), then flat
      final f = calFrame(k, tiltDeg: k < 150 ? 30 : (k < 165 ? 15 : 5));
      if (k >= 150 && k < 165) f.gyro[0] = 1.5;
      st.push(f);
      if (k == 140) {
        expect(st.ready, isFalse);
        expect(st.message, contains('miring'));
      }
    }
    expect(st.ready, isTrue);
    expect(st.calVersion, 1);
    expect(st.calQuality!.tiltDeg, lessThan(6));
  });

  test('a recalibration while the fingers move gives up after the timeout and keeps the old one', () {
    final st = WatchStream(side: WatchSide.right, calDelay: 0.2, calSeconds: 0.5);
    final n = 60 + (WatchStream.calRecalTimeoutS / 0.02).round() + 60;
    for (var k = 0; k < n; k++) {
      if (k == 60) {
        expect(st.ready, isTrue);
        st.recalibrate(delay: 0.1);
      }
      st.push(calFrame(k, wobbleDeg: k < 60 ? 0 : 25));
    }
    expect(st.ready, isTrue);
    expect(st.calVersion, 1);
    expect(st.calRejected, greaterThan(1));
    expect(st.message, contains('LAMA'));
  });

  test('without limits any calibration is accepted (old behaviour)', () {
    final st = WatchStream(side: WatchSide.right, calDelay: 0.2, calSeconds: 0.5, calLimits: null);
    for (var k = 0; k < 60; k++) {
      st.push(calFrame(k, tiltDeg: 30));
    }
    expect(st.ready, isTrue);
  });

}
