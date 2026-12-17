import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/ml/classifier.dart';
import 'package:signova_app/ml/model_meta.dart';
import 'package:signova_app/ml/parity.dart';

import 'helpers.dart';

/// Returns the reference outputs (optionally perturbed) instead of running ONNX Runtime.
class FakeClassifier implements Classifier {
  FakeClassifier(this.meta, this.out);

  @override
  final ModelMeta meta;
  final Float32List out;

  @override
  Future<Float32List> predict(Float32List x, int batch) async {
    expect(x.length, batch * meta.sampleSize);
    return out;
  }

  @override
  Future<void> close() async {}
}

void main() {
  test('model metadata of the bundled models', () async {
    final w = await ModelMeta.load('words_phase3_combined_cnn27', modelBundle);
    expect(w.kind, 'words');
    expect(w.sampleShape, [64, 27]);
    expect(w.nClasses, 64);
    expect(w.classes.last, 'idle');
    final l = await ModelMeta.load('letters_two26', modelBundle);
    expect(l.sampleShape, [47]);
    expect(l.hands, 2);
    final w30 = await ModelMeta.load('words_phase3_combined_cnn30', modelBundle);
    expect(w30.sampleShape, [64, 30]);
    expect(w30.classes, w.classes);
  });

  test('vocabulary comes from the model classes', () async {
    final v = await loadVocabulary();
    expect(v.words.length, 63);
    expect(v.letters.length, 26);
    expect(v.words.any((e) => e.label == idleClass), isFalse);
    expect(v.letters.where((l) => !l.twoHanded).map((l) => l.label).toSet(), oneHandedLetters);
    expect(v.words.firstWhere((e) => e.label == 'Makan').source, 'WL-BISINDO');
    expect(v.words.firstWhere((e) => e.label == 'Minum').source, 'BISINDO 40 Kata');
    expect(v.words.firstWhere((e) => e.label == 'Tidur').twoHanded, isTrue);
  });

  test('parity file covers every bundled model with consistent sizes', () async {
    final cases = await ParityCase.load(modelBundle);
    expect(cases.map((c) => c.model).toSet(), {
      'letters_one10',
      'letters_two26',
      'letters_one10_glove',
      'letters_two26_glove',
      'words_phase3_combined_cnn27',
      'words_phase3_combined_cnn30',
    });
    for (final c in cases) {
      final meta = await ModelMeta.load(c.model, modelBundle);
      expect(c.x.length, c.batch * meta.sampleSize, reason: c.model);
      expect(c.y.length, c.batch * meta.nClasses, reason: c.model);
      for (var b = 0; b < c.batch; b++) {
        final row = c.y.sublist(b * meta.nClasses, (b + 1) * meta.nClasses);
        expect(row.reduce((a, b) => a + b), closeTo(1, 1e-4), reason: 'softmax row ${c.model}');
      }
    }
  });

  test('runParity passes on identical outputs and fails on changed ones', () async {
    final cases = {for (final c in await ParityCase.load(modelBundle)) c.model: c};
    final ok = await runParity(loader: (m) async => FakeClassifier(m, cases[m.name]!.y), bundle: modelBundle);
    expect(ok.every((r) => r.ok), isTrue);

    final bad = await runParity(
      loader: (m) async {
        final y = Float32List.fromList(cases[m.name]!.y);
        y[0] += 0.01;
        return FakeClassifier(m, y);
      },
      bundle: modelBundle,
    );
    expect(bad.every((r) => !r.ok), isTrue);
    expect(bad.first.maxAbsDiff, closeTo(0.01, 1e-6));
  });

  test('compareProbs detects a different top class', () {
    final want = Float32List.fromList([0.6, 0.4, 0.1, 0.9]);
    final got = Float32List.fromList([0.4, 0.6, 0.1, 0.9]);
    final (diff, same) = compareProbs(got, want, 2);
    expect(diff, closeTo(0.2, 1e-6));
    expect(same, isFalse);
  });

  test('loader errors are reported per model', () async {
    final r = await runParity(loader: (m) async => throw StateError('no ORT here'), bundle: modelBundle);
    expect(r.length, 6);
    expect(r.every((x) => !x.ok && x.error != null), isTrue);
  });
}
