/// Model input features, ported from `signova/letters.py` (letters) and `signova/dataset.py` (words).
library;

import 'dart:math' as math;
import 'dart:typed_data';

import '../math/quat.dart';

const int letterFeaturesOneHand = 23;
const int letterFeaturesTwoHands = 2 * letterFeaturesOneHand + 1;
const double leftHangingCos = 0.7; // letters.LEFT_HANGING_COS
const int wordFrames = 64; // dataset.NUM_FRAMES

/// Gravity direction ("down", world −z) in the palm sensor frame for unit palm quaternion at [o].
List<double> downInPalm(Float64List q, int o) {
  final w = q[o], x = q[o + 1], y = q[o + 2], z = q[o + 3];
  // −(third row of R), R = rotation matrix whose columns are the sensor axes in W
  return [-2 * (x * z - w * y), -2 * (y * z + w * x), -(1 - 2 * (x * x + y * y))];
}

/// letters.pose_features: 6 quaternions at [o] → 5 finger q_rel (w ≥ 0) + down in palm = 23 values.
void _poseFeatures(Float64List q, int o, Float32List out, int oo) {
  final n = Float64List.fromList(q.sublist(o, o + 24));
  for (var s = 0; s < 6; s++) {
    quatNormalizeInto(n, s * 4);
  }
  for (var s = 1; s < 6; s++) {
    final sign = n[s * 4] < 0 ? -1.0 : 1.0;
    for (var j = 0; j < 4; j++) {
      out[oo + (s - 1) * 4 + j] = sign * n[s * 4 + j];
    }
  }
  final d = downInPalm(n, 0);
  for (var j = 0; j < 3; j++) {
    out[oo + 20 + j] = d[j];
  }
}

/// letters.left_present: left hand stored (non-zero quaternions).
bool leftPresent(Float64List q12) {
  final o = 24;
  return math.sqrt(q12[o] * q12[o] + q12[o + 1] * q12[o + 1] + q12[o + 2] * q12[o + 2] + q12[o + 3] * q12[o + 3]) > 0.5;
}

/// letters.left_active: present and not hanging down.
bool leftActive(Float64List q12) {
  if (!leftPresent(q12)) return false;
  final p = Float64List.fromList(q12.sublist(24, 28));
  quatNormalizeInto(p, 0);
  return downInPalm(p, 0)[0] < leftHangingCos;
}

/// letters.features for one pose: q = 6 × 4 (one hand, 23 values) or 12 × 4 (right + mirrored left, 47 values).
Float32List letterFeatures(Float64List q) {
  if (q.length == 24) {
    final out = Float32List(letterFeaturesOneHand);
    _poseFeatures(q, 0, out, 0);
    return out;
  }
  assert(q.length == 48);
  final out = Float32List(letterFeaturesTwoHands);
  _poseFeatures(q, 0, out, 0);
  final act = leftActive(q);
  if (act) _poseFeatures(q, 24, out, letterFeaturesOneHand);
  out[2 * letterFeaturesOneHand] = act ? 1 : 0;
  return out;
}

/// dataset.features for one frame: q (w ≥ 0, normalised) 24 + gyro 3 (+ acc 3 when [nFeatures] == 30).
void wordFrameFeatures(Float64List q, Float64List g, Float64List a, int nFeatures, Float32List out, int o) {
  for (var s = 0; s < 6; s++) {
    final b = s * 4;
    final n = math.sqrt(q[b] * q[b] + q[b + 1] * q[b + 1] + q[b + 2] * q[b + 2] + q[b + 3] * q[b + 3]);
    final sign = q[b] / n < 0 ? -1.0 : 1.0;
    for (var j = 0; j < 4; j++) {
      out[o + b + j] = sign * q[b + j] / n;
    }
  }
  for (var j = 0; j < 3; j++) {
    out[o + 24 + j] = g[j];
  }
  if (nFeatures == 30) {
    for (var j = 0; j < 3; j++) {
      out[o + 27 + j] = a[j];
    }
  }
}

/// numpy.linspace.
List<double> linspace(double a, double b, int n) {
  final step = (b - a) / (n - 1);
  return [for (var i = 0; i < n; i++) i == n - 1 ? b : a + i * step];
}

/// dataset.resample_window: slerp quaternions (scipy Slerp) and linearly interpolate gyro / acc onto
/// [n] equally spaced times in [t0, t1], clamped to the samples. Returns per-time q (24), gyro, acc.
({List<Float64List> q, List<Float64List> g, List<Float64List> a}) resampleWindow(
  List<double> t,
  List<Float64List> q,
  List<Float64List> g,
  List<Float64List> a,
  double t0,
  double t1, {
  int n = wordFrames,
}) {
  final tt = [for (final x in linspace(t0, t1, n)) x.clamp(t.first, t.last).toDouble()];
  final qOut = <Float64List>[];
  final gOut = <Float64List>[];
  final aOut = <Float64List>[];
  for (final x in tt) {
    // scipy: ind = searchsorted(times, x) - 1 (side left), x == times[0] -> 0
    var lo = 0, hi = t.length;
    while (lo < hi) {
      final mid = (lo + hi) >> 1;
      if (t[mid] < x) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    var ind = lo - 1;
    if (x == t.first) ind = 0;
    final alpha = (x - t[ind]) / (t[ind + 1] - t[ind]);
    final qo = Float64List(24);
    for (var s = 0; s < 6; s++) {
      final qa = quatNormalize(quatAt(q[ind], s * 4));
      final qb = quatNormalize(quatAt(q[ind + 1], s * 4));
      final rv = quatToRotvec(quatMul(quatInv(qa), qb));
      final r = quatMul(qa, quatFromRotvec(rv[0] * alpha, rv[1] * alpha, rv[2] * alpha));
      qo.setRange(s * 4, s * 4 + 4, r);
    }
    qOut.add(qo);
    // numpy.interp on the bracketing samples (j = last sample with t_j <= x)
    var j = ind;
    while (j + 1 < t.length && t[j + 1] <= x) {
      j++;
    }
    Float64List lerp(List<Float64List> v) {
      if (j >= t.length - 1) return Float64List.fromList(v.last);
      final u = (x - t[j]) / (t[j + 1] - t[j]);
      return Float64List.fromList([for (var k = 0; k < 3; k++) v[j][k] + u * (v[j + 1][k] - v[j][k])]);
    }

    gOut.add(lerp(g));
    aOut.add(lerp(a));
  }
  return (q: qOut, g: gOut, a: aOut);
}

/// realtime._mean_quat: sign-aligned (to the last) mean of unit quaternions.
Float64List meanQuat(List<Float64List> qs, int o) {
  final last = qs.last;
  final m = Float64List(4);
  for (final q in qs) {
    final sign = quatDot(q, o, last, o) < 0 ? -1.0 : 1.0;
    for (var j = 0; j < 4; j++) {
      m[j] += sign * q[o + j];
    }
  }
  quatNormalizeInto(m, 0);
  return m;
}
