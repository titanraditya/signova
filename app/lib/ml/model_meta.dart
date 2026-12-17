import 'dart:convert';

import 'package:flutter/services.dart' show AssetBundle, rootBundle;

/// Contents of `assets/models/<name>.json` (written by signova/export_onnx.py).
class ModelMeta {
  final String name;
  final String kind; // 'letters' | 'words'
  final List<String> classes;
  final String inputName;
  final List<Object> inputShape; // e.g. ['N', 47] or ['B', 64, 27]
  final int hands;
  final List<String> featureNames;

  const ModelMeta({
    required this.name,
    required this.kind,
    required this.classes,
    required this.inputName,
    required this.inputShape,
    this.hands = 1,
    this.featureNames = const [],
  });

  factory ModelMeta.fromJson(String name, Map<String, dynamic> j) => ModelMeta(
    name: name,
    kind: j['kind'] as String,
    classes: [for (final c in j['classes'] as List) c as String],
    inputName: j['input'] as String,
    inputShape: [for (final d in j['input_shape'] as List) d as Object],
    hands: (j['hands'] as num?)?.toInt() ?? 1,
    featureNames: [for (final f in (j['feature_names'] as List?) ?? const []) f as String],
  );

  static Future<ModelMeta> load(String name, [AssetBundle? bundle]) async => ModelMeta.fromJson(
    name,
    jsonDecode(await (bundle ?? rootBundle).loadString('assets/models/$name.json')) as Map<String, dynamic>,
  );

  String get asset => 'assets/models/$name.onnx';

  /// Per-sample shape without the batch dimension, e.g. [47] or [64, 27].
  List<int> get sampleShape => [for (final d in inputShape.skip(1)) d as int];
  int get sampleSize => sampleShape.fold(1, (a, b) => a * b);
  int get nClasses => classes.length;
}
