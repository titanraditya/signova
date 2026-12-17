// Dart recognisers vs signova/realtime.py on recorded replay streams (tools/export_app_assets.py):
// same model inputs (features) at every call, and the same events.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/ml/classifier.dart';
import 'package:signova_app/ml/model_meta.dart';
import 'package:signova_app/recognition/recognizers.dart';
import 'package:signova_app/sources/frame.dart';

import 'helpers.dart';

const dir = 'test/fixtures/recognizer';

/// Replays the probabilities Python's model returned, after checking the features match.
class RecordedClassifier implements Classifier {
  RecordedClassifier(this.meta, this.calls);

  @override
  final ModelMeta meta;
  final List<Map<String, dynamic>> calls;
  int n = 0;
  double maxFeatureDiff = 0;

  @override
  Future<Float32List> predict(Float32List x, int batch) async {
    expect(n, lessThan(calls.length), reason: '${meta.name}: more model calls than Python made');
    final c = calls[n++];
    final shape = (c['shape'] as List).cast<int>();
    expect(batch, shape.first, reason: '${meta.name} call ${n - 1}: batch');
    final want = (c['x'] as List).cast<num>();
    expect(x.length, want.length, reason: '${meta.name} call ${n - 1}: feature count');
    for (var i = 0; i < x.length; i++) {
      final d = (x[i] - want[i]).abs();
      if (d > maxFeatureDiff) maxFeatureDiff = d;
    }
    expect(maxFeatureDiff, lessThan(1e-4), reason: '${meta.name} call ${n - 1}: features differ from Python');
    return Float32List.fromList([for (final v in c['p'] as List) (v as num).toDouble()]);
  }

  @override
  Future<void> close() async {}
}

List<Frame> framesOf(Map<String, dynamic> fx) {
  final f = fx['frames'] as Map<String, dynamic>;
  final t = (f['t'] as List).cast<num>();
  final q = (f['q'] as List).cast<num>();
  final g = (f['gyro'] as List).cast<num>();
  final a = (f['acc'] as List).cast<num>();
  final ql = f['q_left'] as List?;
  return [
    for (var i = 0; i < t.length; i++)
      Frame(
        t[i].toDouble(),
        Float64List.fromList([for (var j = 0; j < 24; j++) q[i * 24 + j].toDouble()]),
        Float64List.fromList([for (var j = 0; j < 3; j++) g[i * 3 + j].toDouble()]),
        Float64List.fromList([for (var j = 0; j < 3; j++) a[i * 3 + j].toDouble()]),
        qLeft: ql?[i] == null ? null : Float64List.fromList([for (final v in ql![i] as List) (v as num).toDouble()]),
      ),
  ];
}

/// tools/eval_auto.run
Future<List<RecEvent>> run(List<Frame> frames, Recognizer rec) async {
  final out = <RecEvent>[];
  for (final f in frames) {
    final e = await rec.update(f);
    if (e != null) out.add(e);
    if (rec is AutoRecognizer) out.addAll(rec.drain(f.t));
  }
  if (rec is AutoRecognizer) {
    out.addAll(await rec.flush());
  } else if (rec is WordRecognizer) {
    final e = await rec.flush();
    if (e != null) out.add(e);
  }
  return out;
}

void main() {
  for (final name in ['letters', 'letters2', 'words', 'auto']) {
    final file = File('$dir/$name.json');
    test(
      'recognizer parity: $name',
      () async {
        final fx = jsonDecode(file.readAsStringSync()) as Map<String, dynamic>;
        final lm = await ModelMeta.load(fx['letter_model'] as String, modelBundle);
        final wm = await ModelMeta.load(fx['word_model'] as String, modelBundle);
        final lc = RecordedClassifier(lm, (fx['letter_calls'] as List).cast<Map<String, dynamic>>());
        final wc = RecordedClassifier(wm, (fx['word_calls'] as List).cast<Map<String, dynamic>>());
        final Recognizer rec = switch (fx['kind']) {
          'letter' => LetterRecognizer(lc),
          'word' => WordRecognizer(wc),
          _ => AutoRecognizer(LetterRecognizer(lc), WordRecognizer(wc)),
        };
        final got = await run(framesOf(fx), rec);
        expect(lc.n, lc.calls.length, reason: 'letter model calls');
        expect(wc.n, wc.calls.length, reason: 'word model calls');
        final want = (fx['events'] as List).cast<Map<String, dynamic>>();
        expect(got.map((e) => '${e.mode}:${e.label}').toList(), want.map((e) => '${e['mode']}:${e['label']}').toList());
        for (var i = 0; i < want.length; i++) {
          final w = want[i], e = got[i];
          expect(e.t, closeTo((w['t'] as num).toDouble(), 1e-9));
          expect(e.tStart, closeTo((w['t_start'] as num).toDouble(), 1e-9));
          expect(e.tEnd, closeTo((w['t_end'] as num).toDouble(), 1e-9));
          expect(e.conf, closeTo((w['conf'] as num).toDouble(), 1e-6));
          expect(e.hands, w['hands']);
          expect(e.candidates.first.$1, e.label);
        }
        // ignore: avoid_print
        print(
          '$name: ${got.length} events, max feature diff letters ${lc.maxFeatureDiff.toStringAsExponential(1)} '
          'words ${wc.maxFeatureDiff.toStringAsExponential(1)}',
        );
      },
      skip: file.existsSync() ? false : 'run tools/export_app_assets.py (dataset-derived fixture, not committed)',
    );
  }
}
