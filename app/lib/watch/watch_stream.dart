/// One watch's frames -> recogniser frames (port of `realtime.GloveStream` + the calibration part of
/// `watch.GloveMonitor`; parity-tested against Python in test/watch_test.dart).
///
/// Frame time follows the sequence number (20 ms per frame, lost frames counted). Nothing is emitted before
/// the pose calibration, which starts [calDelay] s after the first frame and lasts [calSeconds] s; a new
/// calibration bumps [calVersion] so the caller can reset its recognisers. The left watch is mirrored to a
/// right hand first (as in the training data).
///
/// [calLimits] (default [calLimitsDefault], null = accept anything): a calibration window with the palm tilted
/// or the hand / fingers moving is refused with the reason in [message] and retried after [calRetryS] s -
/// forever while there is no calibration yet, at most [calRetries] times for a recalibration (then the
/// previous calibration stays). Same rule as the PC recorder (`realtime.GloveStream`, 2026-12-17).
library;

import 'dart:math' as math;

import '../sources/frame.dart';
import 'pose_calibration.dart';
import 'protocol.dart';

const double _dt = 0.02;

class WatchStream {
  WatchStream({required this.side, double? calDelay = 2.0, this.calSeconds = 1.5, this.calLimits = calLimitsDefault})
      : calAt = calDelay;

  static const double calRetryS = 0.5;
  static const int calRetries = 3;

  /// Quality limits of a calibration window (null = no check).
  final CalLimits? calLimits;

  /// Quality of the last calibration window (accepted or refused).
  CalQuality? calQuality;

  /// Calibration windows refused so far.
  int calRejected = 0;
  int _retries = 0;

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
  double? _calUntil;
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
    _retries = 0;
    message = 'Kalibrasi ulang: tahan tangan datar dan diam';
  }

  void _startCalibration() {
    calibrating = true;
    _calUntil = null;
    _calFrames.clear();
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
    var refused = false;

    // --- GloveMonitor.on_frame (calibration + drift tracking)
    final prevT = _lastFrameT;
    _lastFrameT = now;
    last = wf;
    if (calibrating) {
      _calUntil ??= now + calSeconds;
      _calFrames.add(wf);
      if (now >= _calUntil!) {
        calibrating = false;
        final q = calibrationQuality(_calFrames);
        calQuality = q;
        final problems = calLimits == null ? const <String>[] : calibrationProblems(q, calLimits!);
        if (problems.isNotEmpty) {
          calRejected++;
          calFailed = true;
          calMessage = 'Kalibrasi DITOLAK: ${problems.join('; ')}';
          refused = true;
        } else {
          try {
            cal = PoseCalibration.fromFrames(_calFrames);
            calFailed = false;
            calMessage = 'Kalibrasi pose OK (miring ${q.tiltDeg.toStringAsFixed(0)} deg)';
          } on StateError {
            calFailed = true;
            calMessage = 'Kalibrasi pose gagal: ada sensor yang tidak terbaca';
          }
        }
      }
    }
    final c = cal;
    if (c != null && prevT != null) c.track(wf, math.min(0.1, now - prevT));

    if (calMessage != null) {
      message = calMessage;
      if (cal != null && !identical(cal, had)) {
        calVersion++;
        _retries = 0;
      } else if (refused) {
        if (cal == null || _retries < calRetries) {
          _retries++;
          calAt = now + calRetryS;
          message = '$calMessage - coba lagi...';
        } else {
          message = 'Kalibrasi ulang gagal, kalibrasi LAMA tetap dipakai (kalibrasi lagi untuk mencoba)';
        }
      }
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
