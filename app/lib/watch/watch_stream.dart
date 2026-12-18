/// One watch's frames -> recogniser frames (port of `realtime.GloveStream` + the calibration part of
/// `watch.GloveMonitor`; parity-tested against Python in test/watch_test.dart).
///
/// Frame time follows the sequence number (20 ms per frame, lost frames counted). Nothing is emitted before
/// the pose calibration, which starts [calDelay] s after the first frame and takes [calSeconds] s; a new
/// calibration bumps [calVersion] so the caller can reset its recognisers. The left watch is mirrored to a
/// right hand first (as in the training data).
///
/// [calLimits] (default [calLimitsDefault], null = accept anything): the calibration takes the first still,
/// roughly flat [calSeconds] window - a sliding window checked every [calCheckEvery] frames, so the user only
/// has to hold still for a moment at any time; while it searches, [message] says what is still wrong. The first
/// calibration searches until it finds one; a recalibration gives up after [calRecalTimeoutS] s and keeps the
/// previous calibration. Same rule as the PC recorder (`realtime.GloveStream` / `watch.GloveMonitor`, revised
/// 2026-12-17: the old fixed 1.5 s window + 0.5 s retry was refused again and again).
library;

import 'dart:math' as math;

import '../sources/frame.dart';
import 'pose_calibration.dart';
import 'protocol.dart';

const double _dt = 0.02;

class WatchStream {
  WatchStream({required this.side, double? calDelay = 2.0, this.calSeconds = 1.0, this.calLimits = calLimitsDefault})
      : calAt = calDelay;

  static const double calRecalTimeoutS = 8.0;

  /// Quality limits of a calibration window (null = no check).
  final CalLimits? calLimits;

  /// Quality of the last calibration window (accepted or refused).
  CalQuality? calQuality;

  /// Checks of the sliding calibration window that failed so far (one per [calCheckEvery] frames).
  int calRejected = 0;

  final WatchSide side;
  final double calSeconds;
  bool get mirror => side == WatchSide.left;

  final seq = SeqTracker();

  /// Stream time (s) of the last frame.
  double? t;

  /// Stream time at which the next pose calibration starts (null = none planned).
  double? calAt;
  int calVersion = 0;
  PoseCalibration? cal;
  bool calibrating = false;
  int _calN = 1;
  int? _calTimeoutN;
  int _calSeen = 0;
  String? _calHint;
  final List<WatchFrame> _calFrames = [];
  double? _lastFrameT;

  /// Last frame as used (mirrored for the left watch).
  WatchFrame? last;

  /// Short state for the screen.
  String message = 'Tahan tangan datar (telapak ke bawah, jari lurus ke depan) dan diam: kalibrasi sebentar lagi';

  /// Last calibration attempt failed (cleared by the next success).
  bool calFailed = false;

  bool get ready => cal != null && !calibrating;

  /// Calibrate again [delay] s from now (the hand has to get flat and still first).
  void recalibrate({double delay = 1.0}) {
    calAt = (t ?? 0.0) + delay;
    message = 'Kalibrasi ulang: tahan tangan datar dan diam';
  }

  void _startCalibration() {
    calibrating = true;
    _calN = math.max(1, (calSeconds / _dt).round());
    _calTimeoutN = cal == null ? null : math.max(_calN, (calRecalTimeoutS / _dt).round());
    _calSeen = 0;
    _calHint = null;
    _calFrames.clear();
  }

  /// One check of the sliding window (`GloveMonitor._check_calibration`); returns the success message or null.
  String? _checkCalibration() {
    final q = calibrationQuality(_calFrames);
    calQuality = q;
    var problems = calLimits == null ? const <String>[] : calibrationProblems(q, calLimits!);
    PoseCalibration? c;
    if (problems.isEmpty) {
      try {
        c = PoseCalibration.fromFrames(_calFrames);
      } on StateError {
        problems = const ['sensor tidak lengkap'];
      }
    }
    if (problems.isNotEmpty) {
      calRejected++;
      _calHint = problems.join('; ');
      return null;
    }
    cal = c;
    calibrating = false;
    calFailed = false;
    _calHint = null;
    return 'Kalibrasi pose OK (miring ${q.tiltDeg.toStringAsFixed(0)} deg)';
  }

  /// Feed one decoded watch frame; returns the contract frame once calibrated.
  Frame? push(WatchFrame raw) {
    final lost = seq.update(raw.seq);
    t = t == null ? 0.0 : t! + _dt * (1 + lost);
    final now = t!;
    final wf = mirror ? mirrorFrame(raw) : raw;
    if (calAt != null && now >= calAt!) {
      _startCalibration();
      calAt = null;
      message = 'Kalibrasi... tahan tangan datar dan diam';
    }
    final had = cal;
    String? calMessage;

    // --- GloveMonitor.on_frame (sliding calibration window + drift tracking)
    final prevT = _lastFrameT;
    _lastFrameT = now;
    last = wf;
    if (calibrating) {
      _calFrames.add(wf);
      _calSeen++;
      if (_calFrames.length > _calN) _calFrames.removeAt(0);
      if (_calFrames.length == _calN && (_calSeen - _calN) % calCheckEvery == 0) {
        calMessage = _checkCalibration();
      }
      if (calibrating && _calTimeoutN != null && _calSeen >= _calTimeoutN!) {
        calibrating = false;
        calFailed = true;
        calMessage = 'Kalibrasi ulang gagal (${_calHint ?? 'waktu habis'}), kalibrasi LAMA tetap dipakai '
            '(kalibrasi lagi untuk mencoba)';
      }
    }
    final c = cal;
    if (c != null && prevT != null) c.track(wf, math.min(0.1, now - prevT));

    if (calibrating && _calHint != null) {
      message = 'Kalibrasi... tahan tangan datar dan diam ($_calHint)';
    }
    if (calMessage != null) {
      message = calMessage;
      if (cal != null && !identical(cal, had)) calVersion++;
    }
    if (c == null || calibrating) return null;
    final p = c.apply(wf);
    return Frame(now, p.flatQ(), p.gyro, p.accLin);
  }

  /// Finger bends (degrees, NaN = sensor invalid) of the last frame, or null before calibration.
  List<double>? flexion() {
    final f = last, c = cal;
    return f == null || c == null ? null : c.flexion(f);
  }
}
