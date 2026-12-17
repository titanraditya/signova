import 'dart:typed_data';

import 'frame.dart';

/// Parse a clip in the project CSV schema (CLAUDE.md "Skema CSV per klip"), like `realtime.load_clip_csv`:
/// quaternions (w, x, y, z) per sensor, gyro, optional acc (missing / NaN → 0).
Clip parseClipCsv(String text, {String? label, String name = ''}) {
  final lines = text.split(RegExp(r'\r?\n')).where((l) => l.trim().isNotEmpty).toList();
  if (lines.isEmpty) throw const FormatException('empty CSV');
  final header = lines.first.split(',').map((h) => h.trim()).toList();
  int col(String name) {
    final i = header.indexOf(name);
    if (i < 0) throw FormatException('CSV has no column "$name"');
    return i;
  }

  final tCol = col('t');
  final qCols = [
    for (final s in sensorIds)
      for (final c in 'wxyz'.split('')) col('${s}_$c'),
  ];
  final gCols = [for (final c in 'xyz'.split('')) col('gyro_$c')];
  final hasAcc = header.contains('acc_x');
  final aCols = hasAcc ? [for (final c in 'xyz'.split('')) col('acc_$c')] : const <int>[];
  final labelCol = header.indexOf('label');
  // optional left hand (letters replay): left_palm_w ... left_pinky_z, empty where not tracked
  final hasLeft = header.contains('left_palm_w');
  final lCols = hasLeft
      ? [
          for (final s in sensorIds)
            for (final c in 'wxyz'.split('')) col('left_${s}_$c'),
        ]
      : const <int>[];

  double num(String s) {
    final v = double.tryParse(s.trim());
    return v == null || v.isNaN ? 0.0 : v;
  }

  final t = <double>[];
  final q = <Float64List>[];
  final g = <Float64List>[];
  final a = <Float64List>[];
  final left = <Float64List?>[];
  String? csvLabel;
  for (final line in lines.skip(1)) {
    final f = line.split(',');
    t.add(num(f[tCol]));
    q.add(Float64List.fromList([for (final i in qCols) num(f[i])]));
    g.add(Float64List.fromList([for (final i in gCols) num(f[i])]));
    a.add(hasAcc ? Float64List.fromList([for (final i in aCols) num(f[i])]) : Float64List(3));
    if (csvLabel == null && labelCol >= 0) csvLabel = f[labelCol].trim();
    if (hasLeft) {
      final v = [for (final i in lCols) i < f.length ? double.tryParse(f[i].trim()) : null];
      left.add(v.any((x) => x == null || x.isNaN) ? null : Float64List.fromList([for (final x in v) x!]));
    }
  }
  return Clip(
    t: t,
    q: q,
    gyro: g,
    acc: a,
    label: label ?? csvLabel ?? '',
    name: name,
    qLeft: hasLeft && left.any((x) => x != null) ? left : null,
  );
}
