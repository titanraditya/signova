/// Pose calibration of a watch (port of `signova/watch.py` `PoseCalibration`, line by line; parity-tested
/// against Python in test/watch_test.dart).
///
/// Calibration pose = hand flat, palm down, fingers forward (CLAUDE.md). Every sensor's fusion has its own
/// arbitrary heading (no magnetometer), so each finger is first brought to the palm's heading:
///
///   yaw_i     = rotation about world Z aligning finger i's heading to the palm (from the calibration pose)
///   q_palm_W  = yaw_ref^-1 ⊗ q_palm                  (heading removed; tilt stays gravity-true)
///   q_rel     = q_palm^-1 ⊗ (yaw_i ⊗ q_finger)
///   q_rel_cal = q_rel_ref^-1 ⊗ q_rel                 (identity in the calibration pose)
///   acc_lin   = acc - R(q_palm)^T (0, 0, g)
library;

import 'dart:math' as math;
import 'dart:typed_data';

import '../math/quat.dart';
import 'protocol.dart';

Quat _conj(Quat q) => quat(q[0], -q[1], -q[2], -q[3]);

/// Heading part of q: rotation about world Z that points the sensor X axis like q does.
Quat yawQuat(Quat q) {
  final w = q[0], x = q[1], y = q[2], z = q[3];
  final fx = 1 - 2 * (y * y + z * z);
  final fy = 2 * (x * y + w * z);
  final psi = math.atan2(fy, fx);
  return quat(math.cos(psi / 2), 0, 0, math.sin(psi / 2));
}

/// Rotation about world Z contained in q (swing-twist decomposition).
Quat twistZ(Quat q) {
  final w = q[0], z = q[3];
  final n = math.sqrt(w * w + z * z);
  return n < 1e-9 ? quat(1, 0, 0, 0) : quat(w / n, 0, 0, z / n);
}

/// Mean of nearby quaternions: sign-aligned to the first, summed, normalised.
Quat averageQuat(List<Quat> qs) {
  final ref = qs.first;
  final s = Float64List(4);
  for (final q in qs) {
    final sign = (q[0] * ref[0] + q[1] * ref[1] + q[2] * ref[2] + q[3] * ref[3]) < 0 ? -1.0 : 1.0;
    for (var i = 0; i < 4; i++) {
      s[i] += sign * q[i];
    }
  }
  return quatNormalize(s);
}

/// Column 0 of R(q) (the body X axis in the parent frame), q normalised first like scipy.
Float64List xAxis(Quat q0) {
  final q = quatNormalize(q0);
  final w = q[0], x = q[1], y = q[2], z = q[3];
  return Float64List.fromList([1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)]);
}

/// Signed bend of the sensor X axis toward the palm (rotation about local Y), degrees (`rotations.flexion_deg`).
double flexionDeg(Quat qRel) {
  final x = xAxis(qRel);
  return math.atan2(-x[2], x[0]) * 180 / math.pi;
}

/// Contract values of one frame.
class CalibratedPose {
  CalibratedPose(this.qPalm, this.fingers, this.gyro, this.accLin);

  /// Palm in world W (heading removed).
  final Quat qPalm;

  /// Calibrated q_rel: thumb, index, middle, ring, pinky.
  final List<Quat> fingers;
  final Float64List gyro;
  final Float64List accLin;

  /// 24 values: palm + 5 fingers (the recogniser's `Frame.q`).
  Float64List flatQ() {
    final out = Float64List(24);
    out.setAll(0, qPalm);
    for (var i = 0; i < 5; i++) {
      out.setAll(4 + 4 * i, fingers[i]);
    }
    return out;
  }
}

class PoseCalibration {
  PoseCalibration({required this.yawRef, required this.relRef, required this.fingerYaw});

  final Quat yawRef;

  /// Per finger (thumb .. pinky).
  final List<Quat> relRef;
  final List<Quat> fingerYaw;

  /// Heading-drift tracking (see [track]): seconds; 0 disables.
  double driftTau = 5.0;

  /// |palm Z . world Z| needed (palm roughly level, up or down).
  double driftLevel = 0.85;

  /// Finger indices (0 thumb .. 4 pinky) whose heading is tracked: the thumb really moves sideways a lot.
  Set<int> driftFingers = const {1, 2, 3, 4};

  /// From frames of the calibration pose; throws [StateError] if no frame has all 6 sensors.
  factory PoseCalibration.fromFrames(List<WatchFrame> frames) {
    final good = [for (final f in frames) if (f.complete) f];
    if (good.isEmpty) throw StateError('tidak ada frame dengan 6 sensor valid untuk kalibrasi');
    final palms = [for (final f in good) quatAt(f.q, 0)];
    final palm = averageQuat(palms);
    final relRef = <Quat>[], fingerYaw = <Quat>[];
    for (var i = 1; i <= 5; i++) {
      final raw = [for (final f in good) quatAt(f.q, 4 * i)];
      final finger = averageQuat(raw);
      final yaw = twistZ(quatMul(palm, _conj(finger)));
      fingerYaw.add(yaw);
      relRef.add(averageQuat([for (var k = 0; k < good.length; k++) quatMul(_conj(palms[k]), quatMul(yaw, raw[k]))]));
    }
    return PoseCalibration(yawRef: yawQuat(palm), relRef: relRef, fingerYaw: fingerYaw);
  }

  CalibratedPose apply(WatchFrame f) {
    final palm = quatNormalize(quatAt(f.q, 0));
    final qPalm = quatMul(_conj(yawRef), palm);
    final w = palm[0], x = palm[1], y = palm[2], z = palm[3];
    final up = [2 * (x * z - w * y), 2 * (w * x + y * z), w * w - x * x - y * y + z * z];
    final accLin = Float64List.fromList([for (var k = 0; k < 3; k++) f.acc[k] - gravity * up[k]]);
    final fingers = <Quat>[];
    for (var i = 1; i <= 5; i++) {
      final finger = f.ok(i) ? quatMul(fingerYaw[i - 1], quatNormalize(quatAt(f.q, 4 * i))) : palm;
      final rel = quatMul(_conj(palm), finger);
      fingers.add(quatMul(_conj(relRef[i - 1]), rel));
    }
    return CalibratedPose(qPalm, fingers, Float64List.fromList(f.gyro), accLin);
  }

  /// Pull each finger's heading towards the palm while the palm is level (world Z = palm Z axis): then a
  /// sideways deviation of the finger (rotation about the palm normal) is mostly heading drift.
  void track(WatchFrame f, double dt) {
    if (driftTau <= 0 || !f.ok(0) || dt <= 0) return;
    final palm = quatNormalize(quatAt(f.q, 0));
    final w = palm[0], x = palm[1], y = palm[2], z = palm[3];
    final palmZUp = w * w - x * x - y * y + z * z;
    if (palmZUp.abs() < driftLevel) return;
    final k = math.min(1.0, dt / driftTau);
    final cal = apply(f);
    for (var i = 0; i < 5; i++) {
      if (!driftFingers.contains(i) || !f.ok(i + 1)) continue;
      final xr = xAxis(cal.fingers[i]);
      final h = math.sqrt(xr[0] * xr[0] + xr[1] * xr[1]);
      if (h < 0.5) continue; // bent towards vertical: sideways angle undefined
      final side = math.atan2(xr[1], xr[0]);
      final corr = -side * k * (palmZUp > 0 ? 1.0 : -1.0);
      final rz = quat(math.cos(corr / 2), 0, 0, math.sin(corr / 2));
      fingerYaw[i] = quatNormalize(quatMul(rz, fingerYaw[i]));
    }
  }

  /// Bend per finger in degrees; NaN where the finger or the palm is invalid.
  List<double> flexion(WatchFrame f) {
    final cal = apply(f);
    return [for (var i = 0; i < 5; i++) f.ok(i + 1) && f.ok(0) ? flexionDeg(cal.fingers[i]) : double.nan];
  }
}

// ---------------------------------------------------------------- calibration quality (port of watch.py, 2026-12-17)
/// Limits for a pose-calibration window (`watch.CAL_LIMITS`). The calibration defines "flat hand" for every
/// finger angle of the session: letter recordings calibrated with the left palm tilted 21-35 deg, or while the
/// hand moved, shifted the same letter by 60-130 deg between sessions.
class CalLimits {
  const CalLimits({this.tiltDeg = 15.0, this.gyroMax = 0.5, this.fingerMotionDeg = 10.0});

  /// Palm normal vs gravity (palm accelerometer), degrees.
  final double tiltDeg;

  /// Palm rotation speed, rad/s, any frame of the window.
  final double gyroMax;

  /// Largest deviation of a finger (relative to the palm) from its mean, degrees.
  final double fingerMotionDeg;
}

const calLimitsDefault = CalLimits();

class CalQuality {
  const CalQuality(this.tiltDeg, this.gyroMax, this.fingerMotionDeg, this.n);
  final double tiltDeg, gyroMax, fingerMotionDeg;
  final int n;
}

/// Tilt of the palm from flat, palm rotation speed and finger motion over the calibration frames
/// (`watch.calibration_quality`).
CalQuality calibrationQuality(List<WatchFrame> frames) {
  final complete = [for (final f in frames) if (f.complete) f];
  final good = complete.isNotEmpty ? complete : frames;
  final acc = Float64List(3);
  var gyro = 0.0;
  for (final f in good) {
    for (var i = 0; i < 3; i++) {
      acc[i] += f.acc[i] / good.length;
    }
    final g = math.sqrt(f.gyro[0] * f.gyro[0] + f.gyro[1] * f.gyro[1] + f.gyro[2] * f.gyro[2]);
    if (g > gyro) gyro = g;
  }
  final n = math.sqrt(acc[0] * acc[0] + acc[1] * acc[1] + acc[2] * acc[2]);
  final tilt = n > 1e-6 ? math.acos((acc[2] / n).clamp(-1.0, 1.0)) * 180 / math.pi : 180.0;
  var motion = 0.0;
  for (var i = 1; i <= 5; i++) {
    final rel = [for (final f in good) quatMul(_conj(quatAt(f.q, 0)), quatAt(f.q, 4 * i))];
    final m = averageQuat(rel);
    for (final r in rel) {
      final d = (r[0] * m[0] + r[1] * m[1] + r[2] * m[2] + r[3] * m[3]).abs().clamp(-1.0, 1.0);
      final a = 2 * math.acos(d) * 180 / math.pi;
      if (a > motion) motion = a;
    }
  }
  return CalQuality(tilt, gyro, motion, good.length);
}

/// Reasons (Indonesian, as `watch.calibration_problems`) why a calibration window fails [limits]; empty = fine.
List<String> calibrationProblems(CalQuality q, CalLimits limits) => [
      if (q.tiltDeg > limits.tiltDeg)
        'telapak miring ${q.tiltDeg.toStringAsFixed(0)} deg (maks ${limits.tiltDeg.toStringAsFixed(0)}): letakkan DATAR',
      if (q.gyroMax > limits.gyroMax) 'tangan bergerak (${q.gyroMax.toStringAsFixed(1)} rad/s): DIAM',
      if (q.fingerMotionDeg > limits.fingerMotionDeg)
        'jari bergerak (${q.fingerMotionDeg.toStringAsFixed(0)} deg): jari lurus & diam',
    ];
