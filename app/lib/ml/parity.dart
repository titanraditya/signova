import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/services.dart' show AssetBundle, rootBundle;

import 'classifier.dart';
import 'model_meta.dart';

/// One model's reference case from `assets/models/parity.json`: inputs and the probabilities
/// ONNX Runtime (Python) produced for them.
class ParityCase {
  final String model;
  final List<int> shape;
  final Float32List x;
  final Float32List y;
  const ParityCase(this.model, this.shape, this.x, this.y);

  int get batch => shape.first;

  static Future<List<ParityCase>> load([AssetBundle? bundle]) async {
    final j = jsonDecode(await (bundle ?? rootBundle).loadString('assets/models/parity.json')) as Map<String, dynamic>;
    return [
      for (final MapEntry(:key, :value) in j.entries)
        ParityCase(
          key,
          [for (final d in value['shape'] as List) d as int],
          Float32List.fromList([for (final v in value['x'] as List) (v as num).toDouble()]),
          Float32List.fromList([for (final v in value['y'] as List) (v as num).toDouble()]),
        ),
    ];
  }
}

class ParityResult {
  final String model;
  final double maxAbsDiff;
  final bool sameTopClass;
  final Duration loadTime;
  final Duration runTime;
  final int batch;
  final Object? error;

  const ParityResult({
    required this.model,
    this.maxAbsDiff = double.nan,
    this.sameTopClass = false,
    this.loadTime = Duration.zero,
    this.runTime = Duration.zero,
    this.batch = 0,
    this.error,
  });

  /// float32 ORT on another CPU: differences far below 1e-4 are rounding only.
  bool get ok => error == null && maxAbsDiff < 1e-4 && sameTopClass;
}

/// Compare [got] with the reference: max |Δp| and whether every row picks the same class.
(double, bool) compareProbs(Float32List got, Float32List want, int batch) {
  var maxDiff = 0.0;
  var sameTop = true;
  final c = want.length ~/ batch;
  for (var b = 0; b < batch; b++) {
    var ig = 0, iw = 0;
    for (var k = 0; k < c; k++) {
      final i = b * c + k;
      final d = (got[i] - want[i]).abs();
      if (d > maxDiff) maxDiff = d;
      if (got[i] > got[b * c + ig]) ig = k;
      if (want[i] > want[b * c + iw]) iw = k;
    }
    sameTop &= ig == iw;
  }
  return (maxDiff, sameTop);
}

typedef ClassifierLoader = Future<Classifier> Function(ModelMeta meta);

/// Load every model of the parity file, run its reference inputs, compare (the "Cek model" screen).
Future<List<ParityResult>> runParity({required ClassifierLoader loader, AssetBundle? bundle}) async {
  final results = <ParityResult>[];
  for (final c in await ParityCase.load(bundle)) {
    try {
      final sw = Stopwatch()..start();
      final clf = await loader(await ModelMeta.load(c.model, bundle));
      final load = sw.elapsed;
      sw.reset();
      final got = await clf.predict(c.x, c.batch);
      final run = sw.elapsed;
      await clf.close();
      final (diff, same) = compareProbs(got, c.y, c.batch);
      results.add(
        ParityResult(
          model: c.model,
          maxAbsDiff: diff,
          sameTopClass: same,
          loadTime: load,
          runTime: run,
          batch: c.batch,
        ),
      );
    } catch (e) {
      results.add(ParityResult(model: c.model, error: e));
    }
  }
  return results;
}
