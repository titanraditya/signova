import 'dart:async';
import 'dart:typed_data';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/ml/classifier.dart';
import 'package:signova_app/ml/model_meta.dart';
import 'package:signova_app/recognition/engine.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/sources/frame.dart';
import 'package:signova_app/sources/replay.dart';
import 'package:signova_app/state/practice.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/state/talk_controller.dart';

import 'helpers.dart';

/// Every model call answers [label] (or idle for the other model).
class ConstClassifier implements Classifier {
  ConstClassifier(this.meta, this.label);
  @override
  final ModelMeta meta;
  final String label;
  @override
  Future<Float32List> predict(Float32List x, int batch) async {
    final k = meta.classes.contains(label) ? meta.classes.indexOf(label) : meta.classes.indexOf('idle');
    final p = Float32List(batch * meta.nClasses);
    for (var b = 0; b < batch; b++) {
      p[b * meta.nClasses + k] = 1;
    }
    return p;
  }

  @override
  Future<void> close() async {}
}

void main() {
  late SharedPreferences prefs;
  late AppSettings settings;
  late PracticeStats stats;
  const makan = SignEntry('Makan', SignKind.word, source: 'WL-BISINDO');
  const huruf = SignEntry('C', SignKind.letter, source: '-');

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    prefs = await SharedPreferences.getInstance();
    settings = AppSettings(prefs, const RecognitionDefaults());
    stats = PracticeStats(prefs);
  });

  RecognitionEngine engineAnswering(String label) => RecognitionEngine(
    settings: settings,
    talk: TalkController(settings: settings, speaker: FakeSpeaker()),
    bundle: modelBundle,
    loader: (m) async => ConstClassifier(m, label),
  );

  test('scores are kept per sign and survive a restart', () {
    stats.record(makan, correct: true);
    stats.record(makan, correct: false);
    stats.record(huruf, correct: true);
    final again = PracticeStats(prefs);
    expect(again.of(makan), (2, 1));
    expect(again.of(huruf), (1, 1));
    again.reset(makan);
    expect(PracticeStats(prefs).of(makan), (0, 0));
  });

  test('demo: the bundled clip of the sign is played into a word recogniser', () {
    fakeAsync((async) {
      final engine = engineAnswering('Makan');
      final c = PracticeController(
        target: makan,
        engine: engine,
        stats: stats,
        replay: fixtureReplay(),
        clock: () => async.elapsed,
      );
      c.open();
      async.flushMicrotasks();
      expect(engine.paused, isTrue);
      expect(c.sources, [PracticeSource.demo, PracticeSource.simulation]);
      expect(c.source, PracticeSource.demo);
      c.start();
      async.elapse(const Duration(seconds: 5));
      expect(c.phase, PracticePhase.result);
      expect(c.result!.label, 'Makan');
      expect(c.result!.correct, isTrue);
      expect(stats.of(makan), (1, 1));
      c.dispose();
      expect(engine.paused, isFalse);
    });
  });

  test('demo read as nothing counts as a miss', () {
    fakeAsync((async) {
      final c = PracticeController(
        target: makan,
        engine: engineAnswering('idle'),
        stats: stats,
        replay: fixtureReplay(),
        clock: () => async.elapsed,
      );
      c.open();
      async.flushMicrotasks();
      c.start();
      async.elapse(const Duration(seconds: 5));
      expect(c.result!.label, isNull);
      expect(c.result!.correct, isFalse);
      expect(stats.of(makan), (1, 0));
      c.dispose();
    });
  });

  test('glove source: first recognised sign decides; nothing within the timeout is a miss', () {
    fakeAsync((async) {
      final glove = StreamController<Frame>.broadcast();
      final c = PracticeController(
        target: makan,
        engine: engineAnswering('Saya'),
        stats: stats,
        replay: ReplayLibrary(const []),
        gloveFrames: glove.stream,
      );
      c.open();
      async.flushMicrotasks();
      expect(c.sources, [PracticeSource.glove, PracticeSource.simulation]);
      c.start();
      async.elapse(const Duration(seconds: 9));
      expect(c.result!.label, isNull);
      // a word motion: fast palm rotation for 0.6 s, then still
      c.start();
      for (var i = 0; i < 100; i++) {
        final moving = i < 30;
        final q = Float64List(24);
        for (var s = 0; s < 6; s++) {
          q[s * 4] = 1;
        }
        glove.add(Frame(i * 0.02, q, Float64List.fromList([moving ? 4.0 : 0, 0, 0]), Float64List(3)));
        async.flushMicrotasks();
      }
      async.elapse(const Duration(milliseconds: 100));
      expect(c.result!.label, 'Saya');
      expect(c.result!.correct, isFalse);
      expect(stats.of(makan), (2, 0));
      c.dispose();
      glove.close();
    });
  });

  test('simulation and source switching', () {
    fakeAsync((async) {
      final c = PracticeController(
        target: huruf,
        engine: engineAnswering('idle'),
        stats: stats,
        replay: fixtureReplay(),
      );
      c.open();
      async.flushMicrotasks();
      expect(c.sources, [PracticeSource.simulation]); // no letter clips in the fixture
      c.start();
      c.simulate(correct: false, wrongLabel: 'U', confidence: 0.6);
      expect(c.result!.label, 'U');
      c.start();
      c.simulate(correct: true);
      expect(c.result!.correct, isTrue);
      expect(stats.of(huruf), (2, 1));
      c.dispose();
    });
  });

  test('the conversation engine drops frames while paused', () async {
    final engine = engineAnswering('idle');
    final frames = StreamController<Frame>();
    await engine.attach(frames.stream);
    engine.paused = true;
    expect(engine.status, contains('dijeda'));
    final q = Float64List(24)..[0] = 1;
    for (var s = 1; s < 6; s++) {
      q[s * 4] = 1;
    }
    frames.add(Frame(0, q, Float64List(3), Float64List(3)));
    await Future<void>.delayed(Duration.zero);
    expect(engine.framesProcessed, 0);
    engine.paused = false;
    frames.add(Frame(0.02, q, Float64List(3), Float64List(3)));
    await Future<void>.delayed(Duration.zero);
    expect(engine.framesProcessed, 1);
    await frames.close();
  });
}
