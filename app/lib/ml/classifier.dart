import 'dart:typed_data';

import 'package:flutter_onnxruntime/flutter_onnxruntime.dart';

import 'model_meta.dart';

/// Class probabilities from raw features. The graphs contain normalisation + softmax
/// (signova/export_onnx.py), so callers pass features exactly as the Python runtime computes them.
abstract class Classifier {
  ModelMeta get meta;

  /// [x] = batch × sampleSize values (row-major). Returns batch × nClasses probabilities.
  Future<Float32List> predict(Float32List x, int batch);

  Future<void> close();
}

/// ONNX Runtime on the device (flutter_onnxruntime → official onnxruntime-android).
class OrtClassifier implements Classifier {
  OrtClassifier._(this.meta, this._session);

  @override
  final ModelMeta meta;
  final OrtSession _session;

  static final _ort = OnnxRuntime();

  static Future<OrtClassifier> load(ModelMeta meta) async =>
      OrtClassifier._(meta, await _ort.createSessionFromAsset(meta.asset));

  @override
  Future<Float32List> predict(Float32List x, int batch) async {
    if (x.length != batch * meta.sampleSize) {
      throw ArgumentError('expected ${batch * meta.sampleSize} values, got ${x.length}');
    }
    final input = await OrtValue.fromList(x, [batch, ...meta.sampleShape]);
    try {
      final out = await _session.run({meta.inputName: input});
      try {
        final flat = await out.values.first.asFlattenedList();
        return Float32List.fromList([for (final v in flat) (v as num).toDouble()]);
      } finally {
        for (final v in out.values) {
          await v.dispose();
        }
      }
    } finally {
      await input.dispose();
    }
  }

  @override
  Future<void> close() => _session.close();
}
