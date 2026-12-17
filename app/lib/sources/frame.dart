import 'dart:typed_data';

/// Sensor order in every frame / CSV (`rotations.SENSORS`).
const sensorIds = ['palm', 'thumb', 'index', 'middle', 'ring', 'pinky'];

/// One 50 Hz sample of the right hand, like `realtime.Frame`:
/// q = palm (world) + calibrated q_rel thumb..pinky, 6 × (w, x, y, z), flat;
/// gyro rad/s and acc m/s² in the palm sensor frame.
class Frame {
  final double t;
  final Float64List q;
  final Float64List gyro;
  final Float64List acc;

  /// Left hand mirrored to a right one (6 × 4), null = no left glove.
  final Float64List? qLeft;

  Frame(this.t, this.q, this.gyro, this.acc, {this.qLeft})
    : assert(q.length == 24),
      assert(gyro.length == 3),
      assert(acc.length == 3);
}

/// A recorded clip (project CSV schema), like `realtime.ClipData`.
class Clip {
  final List<double> t;
  final List<Float64List> q; // per sample, 24 values
  final List<Float64List> gyro;
  final List<Float64List> acc;
  final String label;
  final String name;

  /// Left hand mirrored to a right one (24 values) per sample, null where it was not tracked;
  /// the whole list is null for one-hand clips.
  final List<Float64List?>? qLeft;

  Clip({
    required this.t,
    required this.q,
    required this.gyro,
    required this.acc,
    required this.label,
    this.name = '',
    this.qLeft,
  });

  int get length => t.length;
  double get duration => t.isEmpty ? 0 : t.last - t.first;
}
