import 'dart:convert';
import 'dart:math';
import 'dart:io';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/math/quat.dart';
import 'package:signova_app/sources/clip_csv.dart';
import 'package:signova_app/sources/frame.dart';
import 'package:signova_app/sources/replay.dart';

const fixtures = 'test/fixtures/replay';

Clip clip(String name) => parseClipCsv(File('$fixtures/$name').readAsStringSync(), name: name);

void main() {
  test('CSV parser reads the project schema', () {
    final c = clip('synthetic_makan.csv');
    expect(c.label, 'Makan');
    expect(c.length, 40);
    expect(c.q.first.length, 24);
    expect(c.t.first, 0);
    // quaternions in the CSV are unit length
    for (var s = 0; s < 6; s++) {
      expect(quatDot(c.q[10], s * 4, c.q[10], s * 4), closeTo(1, 1e-5));
    }
  });

  test('CSV without acc columns gets zeros; NaN becomes 0', () {
    final header = [
      't',
      'label',
      for (final s in sensorIds)
        for (final k in 'wxyz'.split('')) '${s}_$k',
      'gyro_x',
      'gyro_y',
      'gyro_z',
    ];
    final row = [
      '0.0',
      'A',
      for (var i = 0; i < 6; i++) ...['1', '0', '0', '0'],
      'nan',
      '0.5',
      '0',
    ];
    final c = parseClipCsv('${header.join(',')}\n${row.join(',')}\n');
    expect(c.acc.single, [0, 0, 0]);
    expect(c.gyro.single, [0, 0.5, 0]);
    expect(c.label, 'A');
  });

  test('replay stream equals realtime.build_replay_stream (Python, no noise)', () {
    final exp = jsonDecode(File('$fixtures/replay_expected.json').readAsStringSync()) as Map<String, dynamic>;
    final s = buildReplayStream(
      [clip('synthetic_makan.csv'), clip('synthetic_saya.csv')],
      gapS: (exp['gap_s'] as num).toDouble(),
      transitionS: (exp['transition_s'] as num).toDouble(),
    );
    final t = (exp['t'] as List).cast<num>();
    final q = (exp['q'] as List).cast<num>();
    final g = (exp['gyro'] as List).cast<num>();
    final a = (exp['acc'] as List).cast<num>();
    expect(s.frames.length, t.length);
    var maxQ = 0.0, maxG = 0.0;
    for (var i = 0; i < s.frames.length; i++) {
      final f = s.frames[i];
      expect(f.t, closeTo(t[i], 1e-9));
      for (var j = 0; j < 24; j++) {
        maxQ = [maxQ, (f.q[j] - q[i * 24 + j]).abs()].reduce((x, y) => x > y ? x : y);
      }
      for (var j = 0; j < 3; j++) {
        maxG = [
          maxG,
          (f.gyro[j] - g[i * 3 + j]).abs(),
          (f.acc[j] - a[i * 3 + j]).abs(),
        ].reduce((x, y) => x > y ? x : y);
      }
    }
    expect(maxQ, lessThan(1e-9));
    expect(maxG, lessThan(1e-6)); // transition gyro = rotvec / dt
    final truth = exp['truth'] as List;
    expect(s.truth.length, truth.length);
    for (var i = 0; i < truth.length; i++) {
      expect(s.truth[i].label, truth[i][0]);
      expect(s.truth[i].t0, closeTo((truth[i][1] as num).toDouble(), 1e-9));
      expect(s.truth[i].t1, closeTo((truth[i][2] as num).toDouble(), 1e-9));
    }
    expect(s.labelAt(s.truth[1].t0 + 0.01), 'Saya');
    expect(s.labelAt(s.truth[0].t1 + 0.01), isNull); // rest between clips
  });

  test('player emits 50 frames per second and keeps time increasing across loops', () {
    final s = buildReplayStream([clip('synthetic_saya.csv')]); // ~0.9 s
    fakeAsync((async) {
      final p = ReplayPlayer(s, elapsed: () => async.elapsed);
      final got = <Frame>[];
      p.frames.listen(got.add);
      p.start();
      async.elapse(const Duration(milliseconds: 1000));
      expect(got.length, inInclusiveRange(48, 50));
      async.elapse(const Duration(milliseconds: 2000));
      for (var i = 1; i < got.length; i++) {
        expect(got[i].t, greaterThan(got[i - 1].t));
      }
      p.dispose();
    });
  });

  test('noisy replay keeps unit quaternions', () {
    final s = buildReplayStream([clip('synthetic_makan.csv'), clip('synthetic_saya.csv')], rng: Random(3));
    for (final f in s.frames) {
      for (var k = 0; k < 6; k++) {
        expect(quatDot(f.q, k * 4, f.q, k * 4), closeTo(1, 1e-9));
      }
    }
  });

  test('letter CSV with left_* columns: left hand per sample, carried on clip frames only', () {
    final header = [
      't',
      'label',
      for (final s in sensorIds)
        for (final k in 'wxyz'.split('')) '${s}_$k',
      'gyro_x',
      'gyro_y',
      'gyro_z',
      for (final s in sensorIds)
        for (final k in 'wxyz'.split('')) 'left_${s}_$k',
    ];
    String row(double t, bool left) => [
      '$t',
      'A',
      for (var i = 0; i < 6; i++) ...['1', '0', '0', '0'],
      '0',
      '0',
      '0',
      for (var i = 0; i < 6; i++) ...(left ? ['0', '0', '2', '0'] : ['', '', '', '']),
    ].join(',');
    final csv = [header.join(','), for (var i = 0; i < 10; i++) row(i * 0.02, i >= 3)].join('\n');
    final c = parseClipCsv(csv);
    expect(c.qLeft, isNotNull);
    expect(c.qLeft![0], isNull);
    expect(c.qLeft![5]!.sublist(0, 4), [0, 0, 2, 0]);
    final s = buildReplayStream([c, c]);
    final withLeft = s.frames.where((f) => f.qLeft != null).toList();
    expect(withLeft.length, 14); // samples 3..9 of both clips
    expect(withLeft.first.qLeft!.sublist(0, 4), [0, 0, 1, 0]); // normalised
    // rest + transition between the clips carry no left hand
    final rest = s.frames.where((f) => f.t >= s.truth[0].t1 && f.t < s.truth[1].t0);
    expect(rest.every((f) => f.qLeft == null), isTrue);
    // a one-hand CSV has no left list at all
    expect(clip('synthetic_makan.csv').qLeft, isNull);
  });
}
