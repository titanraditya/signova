import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart' show AssetBundle, rootBundle;

import '../math/quat.dart';
import 'clip_csv.dart';
import 'frame.dart';

const double fs = 50.0;
const double dt = 1.0 / fs;

class TruthSpan {
  final String label;
  final double t0, t1;
  const TruthSpan(this.label, this.t0, this.t1);
}

class ReplayStream {
  final List<Frame> frames;
  final List<TruthSpan> truth;
  const ReplayStream(this.frames, this.truth);

  double get duration => frames.isEmpty ? 0 : frames.last.t + dt;

  /// Label of the clip playing at stream time [t], or null during rests / transitions.
  String? labelAt(double t) {
    for (final s in truth) {
      if (t >= s.t0 && t < s.t1) return s.label;
    }
    return null;
  }
}

double _gauss(math.Random r) {
  // Box–Muller
  final u1 = 1.0 - r.nextDouble(), u2 = r.nextDouble();
  return math.sqrt(-2 * math.log(u1)) * math.cos(2 * math.pi * u2);
}

/// Port of `realtime.build_replay_stream`: clips joined by rests (last pose held, tiny noise) and
/// smooth transitions, resampled on a 50 Hz grid. [rng] null = no noise (exactly Python with zero noise).
ReplayStream buildReplayStream(
  List<Clip> clips, {
  double gapS = 1.0,
  double transitionS = 0.3,
  math.Random? rng,
  List<double>? gaps,
}) {
  final frames = <Frame>[];
  final truth = <TruthSpan>[];
  var n = 0;

  Float64List norm(Float64List q) {
    final qn = Float64List.fromList(q);
    for (var s = 0; s < 6; s++) {
      quatNormalizeInto(qn, s * 4);
    }
    return qn;
  }

  // the left hand only exists on clip frames (lowered during rests / transitions)
  void emit(Float64List q, Float64List g, Float64List a, [Float64List? qLeft]) {
    frames.add(Frame(n * dt, norm(q), g, a, qLeft: qLeft == null ? null : norm(qLeft)));
    n++;
  }

  double noise(double sigma) => rng == null ? 0.0 : sigma * _gauss(rng);

  Float64List? prevQ;
  for (var ci = 0; ci < clips.length; ci++) {
    final c = clips[ci];
    if (prevQ != null) {
      final rest = ((gaps == null ? gapS : gaps[ci]) * fs).round();
      final sig = 0.3 * math.pi / 180;
      for (var r = 0; r < rest; r++) {
        final q = Float64List(24);
        for (var s = 0; s < 6; s++) {
          final m = quatMul(quatAt(prevQ, s * 4), quatFromRotvec(noise(sig), noise(sig), noise(sig)));
          q.setRange(s * 4, s * 4 + 4, m);
        }
        emit(
          q,
          Float64List.fromList([noise(0.02), noise(0.02), noise(0.02)]),
          Float64List.fromList([noise(0.05), noise(0.05), noise(0.05)]),
        );
      }
      final k = math.max(1, (transitionS * fs).round());
      final q0 = prevQ;
      final q1 = Float64List.fromList(c.q.first);
      for (var s = 0; s < 6; s++) {
        if (quatDot(q0, s * 4, q1, s * 4) < 0) {
          for (var j = 0; j < 4; j++) {
            q1[s * 4 + j] = -q1[s * 4 + j];
          }
        }
      }
      for (var i = 1; i <= k; i++) {
        final u = 0.5 - 0.5 * math.cos(math.pi * i / k);
        final qi = Float64List(24);
        for (var j = 0; j < 24; j++) {
          qi[j] = (1 - u) * q0[j] + u * q1[j];
        }
        for (var s = 0; s < 6; s++) {
          quatNormalizeInto(qi, s * 4);
        }
        final rv = quatToRotvec(quatMul(quatInv(quatAt(frames.last.q, 0)), quatAt(qi, 0)));
        emit(qi, Float64List.fromList([rv[0] / dt, rv[1] / dt, rv[2] / dt]), Float64List(3));
      }
    }
    final t0 = n * dt;
    // the clip on the stream's 50 Hz grid: first sample at or after each grid time
    final tt = [for (final t in c.t) t - c.t.first];
    final stop = tt.last + 1e-9;
    final count = (stop / dt).ceil();
    var idx = 0;
    for (var gi = 0; gi < count; gi++) {
      final g = gi * dt;
      while (idx < tt.length && tt[idx] < g) {
        idx++;
      }
      final i = math.min(idx, tt.length - 1);
      emit(c.q[i], Float64List.fromList(c.gyro[i]), Float64List.fromList(c.acc[i]), c.qLeft?[i]);
    }
    truth.add(TruthSpan(c.label, t0, n * dt));
    prevQ = Float64List.fromList(frames.last.q);
  }
  return ReplayStream(frames, truth);
}

/// One clip listed in `assets/replay/index.json` (written by tools/export_app_assets.py).
class ReplayEntry {
  final String file, kind, label, signer;
  const ReplayEntry(this.file, this.kind, this.label, this.signer);

  factory ReplayEntry.fromJson(Map<String, dynamic> j) =>
      ReplayEntry(j['file'] as String, j['kind'] as String, j['label'] as String, j['signer'] as String);
}

/// Clips bundled for development replay. Empty when the assets were not exported.
class ReplayLibrary {
  ReplayLibrary(this.entries, [AssetBundle? bundle]) : _bundle = bundle ?? rootBundle;

  final List<ReplayEntry> entries;
  final AssetBundle _bundle;

  static Future<ReplayLibrary> load([AssetBundle? bundle]) async {
    final b = bundle ?? rootBundle;
    try {
      final list = jsonDecode(await b.loadString('assets/replay/index.json')) as List;
      return ReplayLibrary([for (final e in list) ReplayEntry.fromJson(e as Map<String, dynamic>)], b);
    } catch (_) {
      return ReplayLibrary(const [], b);
    }
  }

  List<ReplayEntry> of(String kind) => entries.where((e) => e.kind == kind).toList();

  Future<Clip> loadClip(ReplayEntry e) async =>
      parseClipCsv(await _bundle.loadString('assets/replay/${e.file}'), label: e.label, name: e.file);
}

/// Plays a [ReplayStream] in real time at 50 Hz (catching up after jank), looping if asked.
class ReplayPlayer extends ChangeNotifier {
  /// [elapsed] overrides the wall clock (tests use fake time).
  ReplayPlayer(this.stream, {this.loop = true, this.title = '', this._elapsed});

  final ReplayStream stream;
  final bool loop;
  final String title;
  final _out = StreamController<Frame>.broadcast();
  final _clock = Stopwatch();
  final Duration Function()? _elapsed;
  Duration _t0 = Duration.zero;
  Timer? _timer;
  int _sent = 0; // frames emitted since start (across loops)
  int _lastNotify = 0;

  Stream<Frame> get frames => _out.stream;
  bool get playing => _timer != null;
  int get framesSent => _sent;

  /// Stream time of the last emitted frame within the current loop.
  double get position =>
      stream.frames.isEmpty ? 0 : stream.frames[(_sent - 1).clamp(0, 1 << 30) % stream.frames.length].t;
  String? get currentLabel => _sent == 0 ? null : stream.labelAt(position);

  void start() {
    if (_timer != null || stream.frames.isEmpty) return;
    _clock.start();
    _t0 = _elapsed?.call() ?? Duration.zero;
    _timer = Timer.periodic(const Duration(milliseconds: 10), (_) => _tick());
  }

  void _tick() {
    final now = _elapsed == null ? _clock.elapsed : _elapsed() - _t0;
    final due = (now.inMicroseconds / 1e6 / dt).floor();
    final total = stream.frames.length;
    while (_sent < due) {
      if (!loop && _sent >= total) {
        stop();
        break;
      }
      final f = stream.frames[_sent % total];
      final lap = _sent ~/ total;
      // loops keep time increasing so consumers see one continuous stream
      _out.add(lap == 0 ? f : Frame(f.t + lap * stream.duration, f.q, f.gyro, f.acc, qLeft: f.qLeft));
      _sent++;
    }
    if (_sent - _lastNotify >= 10) {
      _lastNotify = _sent;
      notifyListeners();
    }
  }

  void stop() {
    _timer?.cancel();
    _timer = null;
    _clock.stop();
    notifyListeners();
  }

  @override
  void dispose() {
    stop();
    _out.close();
    super.dispose();
  }
}
