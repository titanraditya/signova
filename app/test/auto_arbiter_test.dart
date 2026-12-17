// Port of the AutoRecognizer tests in tests/test_realtime.py (scripted recognizers, every arbiter branch).
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/recognition/recognizers.dart';
import 'package:signova_app/sources/frame.dart';

double _r2(double x) => (x * 100).round() / 100;

/// Emits the given events at their decision time; [moving] = spans in which a word segment is open.
class Scripted implements SegmentRecognizer {
  Scripted(this.mode, this.events, [this.moving = const []]);

  @override
  final String mode;
  final List<RecEvent> events;
  final List<(double, double)> moving;
  @override
  bool active = false;
  @override
  double start = 0;
  @override
  String get status => '';
  @override
  void reset() {}
  @override
  Future<RecEvent?> flush() async => null;

  @override
  Future<RecEvent?> update(Frame f) async {
    active = false;
    for (final (a, b) in moving) {
      if (a <= f.t && f.t < b) {
        active = true;
        start = a;
      }
    }
    for (final e in events) {
      if ((e.t - f.t).abs() < 1e-6) return e;
    }
    return null;
  }
}

RecEvent aev(String mode, String label, double conf, double t0, double t1, {double? t, int hands = 1}) =>
    RecEvent(t ?? _r2(t1 + (mode == 'word' ? 0.3 : 0.0)), mode, label, conf, t0, t1, hands: hands);

Future<(List<String>, AutoRecognizer)> runAuto(
  List<RecEvent> letters,
  List<RecEvent> words, {
  List<(double, double)> moving = const [],
  double T = 8.0,
}) async {
  final (out, auto) = await runAutoEvents(letters, words, moving: moving, T: T);
  return ([for (final e in out) e.label], auto);
}

Future<(List<RecEvent>, AutoRecognizer)> runAutoEvents(
  List<RecEvent> letters,
  List<RecEvent> words, {
  List<(double, double)> moving = const [],
  double T = 8.0,
}) async {
  final auto = AutoRecognizer(Scripted('letter', letters), Scripted('word', words, moving));
  final out = <RecEvent>[];
  final q = Float64List(24);
  for (var s = 0; s < 6; s++) {
    q[s * 4] = 1;
  }
  for (var i = 0; i < (T * 50).toInt(); i++) {
    final f = Frame(_r2(i / 50), q, Float64List(3), Float64List(3));
    final e = await auto.update(f);
    if (e != null) out.add(e);
    out.addAll(auto.drain(f.t));
  }
  out.addAll(await auto.flush());
  return (out, auto);
}

RecEvent _fromJson(List e) => RecEvent(
  (e[0] as num).toDouble(),
  e[1] as String,
  e[2] as String,
  (e[3] as num).toDouble(),
  (e[4] as num).toDouble(),
  (e[5] as num).toDouble(),
  hands: e[6] as int,
);

String _key(RecEvent e) =>
    '${e.mode}:${e.label}@${e.t.toStringAsFixed(2)}[${e.tStart.toStringAsFixed(2)}-'
    '${e.tEnd.toStringAsFixed(2)}]x${e.hands}';

List<String> labels(List<RecEvent> e) => [for (final x in e) x.label];

void main() {
  test('lone word and lone letter', () async {
    final (l, _) = await runAuto([aev('letter', 'C', 0.9, 4.0, 4.3)], [aev('word', 'Halo', 0.7, 0.5, 1.5)]);
    expect(l, ['Halo', 'C']);
  });

  test('spelling drops weak movement words', () async {
    final (l, auto) = await runAuto(
      [aev('letter', 'C', 0.9, 0.5, 0.8), aev('letter', 'I', 0.9, 1.5, 1.8), aev('letter', 'L', 0.9, 2.5, 2.8)],
      [aev('word', 'Kamu', 0.7, 0.9, 1.4), aev('word', 'Dia', 0.6, 1.9, 2.4)],
    );
    expect(l, ['C', 'I', 'L']);
    expect(labels(auto.dropped).toSet(), {'Kamu', 'Dia'});
  });

  test('strong word wins while spelling', () async {
    final (l, _) = await runAuto(
      [aev('letter', 'C', 0.9, 0.5, 0.8), aev('letter', 'I', 0.9, 1.5, 1.8)],
      [aev('word', 'Makan', 0.95, 2.0, 3.0)],
    );
    expect(l, ['C', 'I', 'Makan']);
  });

  test('word ending in a hold is not a letter (Saya)', () async {
    final (l, auto) = await runAuto([aev('letter', 'B', 0.8, 1.0, 1.3)], [aev('word', 'Saya', 0.9, 0.2, 1.0)]);
    expect(l, ['Saya']);
    expect(labels(auto.dropped), ['B']);
  });

  test('letter waits for the following movement', () async {
    final (l, auto) = await runAuto(
      [aev('letter', 'L', 0.7, 0.5, 0.8)],
      [aev('word', 'Minum', 0.9, 0.9, 2.5)],
      moving: [(0.9, 2.8)],
    );
    expect(l, ['Minum']);
    expect(labels(auto.dropped), ['L']);
  });

  test('letter inside an open word segment waits (Minum)', () async {
    final (l, auto) = await runAuto(
      [aev('letter', 'I', 0.94, 0.8, 1.2)],
      [aev('word', 'Minum', 0.97, 0.3, 2.2)],
      moving: [(0.3, 2.5)],
    );
    expect(l, ['Minum']);
    expect(labels(auto.dropped), ['I']);
  });

  test('two-hand letter beats a right-hand look-alike word (A vs Teman)', () async {
    final a = RecEvent(1.3, 'letter', 'A', 0.8, 1.0, 1.3, hands: 2);
    final (l, auto) = await runAuto([a], [aev('word', 'Teman', 0.95, 0.3, 1.0)]);
    expect(l, ['A']);
    expect(labels(auto.dropped), ['Teman']);
    final t = RecEvent(1.3, 'letter', 'T', 0.55, 1.0, 1.3, hands: 2);
    final (l2, _) = await runAuto([t], [aev('word', 'Teman', 0.92, 0.2, 1.7)], moving: [(0.2, 1.7)]);
    expect(l2, ['Teman']);
  });

  test('400 random event scripts decide exactly like realtime.AutoRecognizer', () async {
    final cases = jsonDecode(File('test/fixtures/arbiter_cases.json').readAsStringSync()) as List;
    var outputs = 0, drops = 0;
    for (final (i, c) in cases.cast<Map<String, dynamic>>().indexed) {
      final (out, auto) = await runAutoEvents(
        [for (final e in c['letters'] as List) _fromJson(e as List)],
        [for (final e in c['words'] as List) _fromJson(e as List)],
        moving: [for (final m in c['moving'] as List) ((m[0] as num).toDouble(), (m[1] as num).toDouble())],
        T: 9.0,
      );
      expect(out.map(_key).toList(), [for (final e in c['out'] as List) _key(_fromJson(e as List))], reason: 'case $i');
      expect(auto.dropped.map(_key).toList(), [
        for (final e in c['dropped'] as List) _key(_fromJson(e as List)),
      ], reason: 'case $i dropped');
      outputs += out.length;
      drops += auto.dropped.length;
    }
    expect(outputs, greaterThan(1000));
    expect(drops, greaterThan(300));
  });
}
