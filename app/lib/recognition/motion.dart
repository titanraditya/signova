import 'dart:collection';
import 'dart:math' as math;

import '../math/quat.dart';
import '../sources/frame.dart';

const double fs = 50.0;
const double dt = 1.0 / fs;

/// realtime.MotionMeter: palm angular speed (rad/s, gyro) and fastest finger rotation (deg/s, from q_rel,
/// measured over [lagS] so per-sample sensor noise does not look like motion).
class MotionMeter {
  MotionMeter({double lagS = 0.1}) : _max = (lagS * fs).round() + 1;

  final int _max;
  final _hist = Queue<Frame>();

  (double palm, double fingerDps) update(Frame f) {
    final palm = math.sqrt(f.gyro[0] * f.gyro[0] + f.gyro[1] * f.gyro[1] + f.gyro[2] * f.gyro[2]);
    var fing = 0.0;
    if (_hist.isNotEmpty && f.t > _hist.first.t) {
      final old = _hist.first;
      var maxAng = 0.0;
      for (var s = 1; s < 6; s++) {
        final dq = quatNormalize(quatMul(quatInv(quatAt(old.q, s * 4)), quatAt(f.q, s * 4)));
        final ang = 2.0 * math.acos(dq[0].abs().clamp(0.0, 1.0));
        if (ang > maxAng) maxAng = ang;
      }
      fing = maxAng * 180 / math.pi / (f.t - old.t);
    }
    _hist.addLast(f);
    while (_hist.length > _max) {
      _hist.removeFirst();
    }
    return (palm, fing);
  }
}
