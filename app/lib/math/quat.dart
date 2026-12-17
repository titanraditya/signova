/// Quaternion helpers, (w, x, y, z) order, mirroring `signova/rotations.py`.
/// A quaternion is a 4-element slice of a [Float64List] (`o` = offset), so frames can keep all sensors flat.
library;

import 'dart:math' as math;
import 'dart:typed_data';

typedef Quat = Float64List;

Quat quat(double w, double x, double y, double z) => Float64List.fromList([w, x, y, z]);

Quat quatAt(Float64List a, int o) => Float64List.sublistView(a, o, o + 4);

double quatDot(Float64List a, int ao, Float64List b, int bo) =>
    a[ao] * b[bo] + a[ao + 1] * b[bo + 1] + a[ao + 2] * b[bo + 2] + a[ao + 3] * b[bo + 3];

/// In place.
void quatNormalizeInto(Float64List a, int o) {
  final n = math.sqrt(quatDot(a, o, a, o));
  for (var i = 0; i < 4; i++) {
    a[o + i] /= n;
  }
}

Quat quatNormalize(Quat q) {
  final c = Float64List.fromList(q);
  quatNormalizeInto(c, 0);
  return c;
}

/// Hamilton product a ⊗ b.
Quat quatMul(Quat a, Quat b) {
  final aw = a[0], ax = a[1], ay = a[2], az = a[3];
  final bw = b[0], bx = b[1], by = b[2], bz = b[3];
  return quat(
    aw * bw - ax * bx - ay * by - az * bz,
    aw * bx + ax * bw + ay * bz - az * by,
    aw * by - ax * bz + ay * bw + az * bx,
    aw * bz + ax * by - ay * bx + az * bw,
  );
}

Quat quatInv(Quat q) {
  final n2 = q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3];
  return quat(q[0] / n2, -q[1] / n2, -q[2] / n2, -q[3] / n2);
}

/// Rotation vector (axis · angle, rad) → unit quaternion.
Quat quatFromRotvec(double x, double y, double z) {
  final ang = math.sqrt(x * x + y * y + z * z);
  final half = 0.5 * ang;
  final k = ang > 1e-8 ? math.sin(half) / ang : 0.5 - ang * ang / 48.0;
  return quat(math.cos(half), k * x, k * y, k * z);
}

/// Unit quaternion → rotation vector, angle in [0, π] (q and −q agree).
Float64List quatToRotvec(Quat q0) {
  final q = quatNormalize(q0);
  if (q[0] < 0) {
    for (var i = 0; i < 4; i++) {
      q[i] = -q[i];
    }
  }
  final s = math.sqrt(q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
  final ang = 2.0 * math.atan2(s, q[0]);
  final k = s > 1e-8 ? ang / s : 2.0 / q[0];
  return Float64List.fromList([k * q[1], k * q[2], k * q[3]]);
}
