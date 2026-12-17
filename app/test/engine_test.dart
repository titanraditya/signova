// RecognitionEngine end to end: recorded Python replay streams → engine → conversation.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/ml/model_meta.dart';
import 'package:signova_app/recognition/engine.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/sources/frame.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/state/talk_controller.dart';

import 'helpers.dart';
import 'recognizer_parity_test.dart' show RecordedClassifier, framesOf;

Future<(TalkController, RecognitionEngine, FakeSpeaker)> setup(Map<String, dynamic> fx, RecognitionMode mode) async {
  SharedPreferences.setMockInitialValues({});
  final settings = AppSettings(await SharedPreferences.getInstance(), const RecognitionDefaults())
    ..mode = mode
    ..speakThreshold = 0.0; // everything recognised is spoken: compare labels only
  final speaker = FakeSpeaker();
  final talk = TalkController(settings: settings, speaker: speaker);
  final engine = RecognitionEngine(
    settings: settings,
    talk: talk,
    bundle: modelBundle,
    loader: (ModelMeta m) async => RecordedClassifier(
      m,
      (fx[m.kind == 'letters' ? 'letter_calls' : 'word_calls'] as List).cast<Map<String, dynamic>>(),
    ),
  );
  return (talk, engine, speaker);
}

Future<void> feed(RecognitionEngine engine, List<Frame> frames) async {
  final ctrl = StreamController<Frame>();
  await engine.attach(ctrl.stream);
  for (final f in frames) {
    ctrl.add(f);
  }
  // let the engine drain its queue
  while (engine.framesProcessed < frames.length) {
    await Future<void>.delayed(Duration.zero);
  }
  await ctrl.close();
}

Map<String, dynamic>? load(String name) {
  final f = File('test/fixtures/recognizer/$name.json');
  return f.existsSync() ? jsonDecode(f.readAsStringSync()) as Map<String, dynamic> : null;
}

void main() {
  const skip = 'run tools/export_app_assets.py (dataset-derived fixture, not committed)';

  test('word mode: every word of the replay is spoken in order', () async {
    final fx = load('words')!;
    final (talk, engine, speaker) = await setup(fx, RecognitionMode.word);
    await feed(engine, framesOf(fx));
    final want = [for (final e in fx['events'] as List) e['label'] as String];
    // the last segment may still be open at the end of the stream (Python flushes it)
    expect(speaker.spoken, want.take(speaker.spoken.length).toList());
    expect(speaker.spoken.length, greaterThanOrEqualTo(want.length - 1));
  }, skip: load('words') == null ? skip : false);

  test('letter mode: letters are spelled and joined after a 2 s pause', () async {
    final fx = load('letters')!;
    final (talk, engine, _) = await setup(fx, RecognitionMode.letter);
    await feed(engine, framesOf(fx));
    final want = [for (final e in fx['events'] as List) e['label'] as String].join();
    final spelled = [for (final e in talk.entries) e.text].join() + talk.spelling.map((c) => c.label).join();
    expect(spelled, want);
  }, skip: load('letters') == null ? skip : false);

  test('auto mode: words and spelled letters arrive as Python decided', () async {
    final fx = load('auto')!;
    final (talk, engine, _) = await setup(fx, RecognitionMode.auto);
    await feed(engine, framesOf(fx));
    final events = (fx['events'] as List).cast<Map<String, dynamic>>();
    // expected transcript: words as they come, consecutive letters joined into one spelled word
    final want = <String>[];
    var spell = '';
    for (final e in events) {
      if (e['mode'] == 'letter') {
        spell += e['label'] as String;
      } else {
        if (spell.isNotEmpty) want.add(spell);
        spell = '';
        want.add(e['label'] as String);
      }
    }
    final got = [for (final e in talk.entries) e.text];
    final pendingSpell = talk.spelling.map((c) => c.label).join();
    if (spell.isNotEmpty) want.add(spell);
    if (pendingSpell.isNotEmpty) got.add(pendingSpell);
    // events still held by the arbiter's 0.7 s delay at the very end are not shown yet
    expect(want.join(' ').startsWith(got.join(' ')), isTrue, reason: 'got $got, want $want');
    expect(got.length, greaterThanOrEqualTo(want.length - 1));
  }, skip: load('auto') == null ? skip : false);

  test('a sign made while reaching for the phone is not passed on', () async {
    final fx = load('words')!;
    final (talk, engine, speaker) = await setup(fx, RecognitionMode.word);
    final frames = framesOf(fx);
    final events = (fx['events'] as List).cast<Map<String, dynamic>>();
    final hit = events[2];
    final touchT = ((hit['t_start'] as num) + (hit['t_end'] as num)) / 2;
    final ctrl = StreamController<Frame>();
    await engine.attach(ctrl.stream);
    final before = frames.where((f) => f.t <= touchT).toList();
    before.forEach(ctrl.add);
    while (engine.framesProcessed < before.length) {
      await Future<void>.delayed(Duration.zero);
    }
    talk.onUserAction!(); // as confirmYes / confirmNo do
    frames.skip(before.length).forEach(ctrl.add);
    while (engine.framesProcessed < frames.length) {
      await Future<void>.delayed(Duration.zero);
    }
    await ctrl.close();
    bool near(Map<String, dynamic> e) =>
        (e['t_start'] as num) <= touchT + RecognitionEngine.touchAfterS &&
        (e['t_end'] as num) >= touchT - RecognitionEngine.touchBeforeS;
    final want = [for (final e in events) if (!near(e)) e['label'] as String];
    expect(engine.droppedNearTouch, events.where(near).length);
    expect(engine.droppedNearTouch, greaterThanOrEqualTo(1));
    expect(speaker.spoken, want.take(speaker.spoken.length).toList());
    expect(speaker.spoken.length, greaterThanOrEqualTo(want.length - 1));
  }, skip: load('words') == null ? skip : false);

  test('mode switch resets the recogniser; engine without a source idles', () async {
    SharedPreferences.setMockInitialValues({});
    final settings = AppSettings(await SharedPreferences.getInstance(), const RecognitionDefaults());
    final talk = TalkController(settings: settings, speaker: FakeSpeaker());
    final engine = RecognitionEngine(settings: settings, talk: talk, bundle: modelBundle, loader: idleLoader);
    await engine.attach(null);
    expect(engine.ready, isFalse);
    await engine.attach(const Stream<Frame>.empty());
    expect(engine.ready, isTrue);
    expect(engine.status, startsWith('huruf:'));
    settings.mode = RecognitionMode.word;
    expect(engine.status, startsWith('kata:'));
  });

  test('letter model per input: glove fine-tuned when bundled, video model as fallback; practice follows', () async {
    Future<RecognitionEngine> make(RecognitionDefaults d) async {
      SharedPreferences.setMockInitialValues({});
      final settings = AppSettings(await SharedPreferences.getInstance(), d);
      final e = RecognitionEngine(
        settings: settings,
        talk: TalkController(settings: settings, speaker: FakeSpeaker()),
        bundle: modelBundle,
        loader: idleLoader,
      );
      await e.attach(const Stream<Frame>.empty());
      return e;
    }

    final e = await make(const RecognitionDefaults());
    expect(e.letterModelName, 'letters_two26');
    e.twoHands = false;
    expect(e.letterModelName, 'letters_one10', reason: 'replay / mock never uses the glove model');
    e.glove = true;
    expect(e.letterModelName, 'letters_one10_glove');
    expect((await e.classifiers())!.$1.meta.name, 'letters_one10_glove');
    e.twoHands = true;
    expect(e.letterModelName, 'letters_two26_glove', reason: 'two-hand glove model bundled since 2026-12-17');
    expect((await e.classifiers())!.$1.meta.name, 'letters_two26_glove');

    // an app built without the glove assets keeps working on the video models
    final bare = await make(const RecognitionDefaults(letterModelGloveOneHand: 'missing_model'));
    bare
      ..glove = true
      ..twoHands = false;
    expect(bare.letterModelName, 'letters_one10');
    expect(bare.error, isNull);
    // ... also for two watches when the two-hand glove model is missing
    final bare2 = await make(const RecognitionDefaults(letterModelGlove: 'missing_model'));
    bare2
      ..glove = true
      ..twoHands = true;
    expect(bare2.letterModelName, 'letters_two26');
    expect(bare2.error, isNull);
  });
}
