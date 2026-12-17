// The watches inside the app: source switching, buttons, OLED prompt, letter model, speech, saved watches.
import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/services/watch_audio.dart';
import 'package:signova_app/state/app_scope.dart';
import 'package:signova_app/state/talk_controller.dart';
import 'package:signova_app/watch/glove_hub.dart';
import 'package:signova_app/watch/protocol.dart';

import 'fake_watch.dart';
import 'helpers.dart';

Recognition word(String l, double c) => Recognition(SignKind.word, [Candidate(l, c), Candidate('Minum', 0.1)]);

void main() {
  setUpAll(loadTestAssets);

  late FakeWatch r, l;
  late GloveHub hub;
  late double now;

  setUp(() {
    r = FakeWatch(WatchSide.right, id: 'AA:R');
    l = FakeWatch(WatchSide.left, id: 'BB:L');
    now = 0;
  });

  // created inside fakeAsync: its streams must deliver in fake time
  GloveHub newHub() => hub = GloveHub(FakeTransport([r, l]), clock: () => now);

  void stream(FakeAsync async, List<FakeWatch> ws, int n) {
    for (var i = 0; i < n; i++) {
      for (final w in ws) {
        w.send(1);
      }
      now += 0.02;
      async.elapse(const Duration(milliseconds: 20));
    }
  }

  test('connecting a watch makes it the source; one-hand letter model until the left watch is ready', () {
    fakeAsync((async) {
      late AppServices app;
      makeServices(hub: newHub()).then((v) => app = v.$1);
      async.flushMicrotasks();
      app.glove.startReplay(app.replay, 'word');
      async.flushMicrotasks();
      expect(app.glove.source, GloveSource.replay);
      expect(app.engine.letterModelName, 'letters_two26');
      hub.right.connect('AA:R');
      async.flushMicrotasks();
      expect(app.glove.source, GloveSource.glove);
      expect(app.glove.player, isNull);
      expect(app.glove.status, GloveStatus.connected);
      expect(app.glove.calibrated, isFalse);
      stream(async, [r], 200);
      expect(app.glove.calibrated, isTrue);
      expect(app.engine.twoHands, isFalse);
      expect(app.engine.glove, isTrue);
      expect(app.engine.letterModelName, 'letters_one10_glove', reason: 'glove fine-tuned model when bundled');
      expect(app.engine.framesProcessed, greaterThan(0));
      hub.left.connect('BB:L');
      async.flushMicrotasks();
      stream(async, [r, l], 200);
      expect(app.engine.twoHands, isTrue);
      // two watches: the two-hand glove fine-tuned model (bundled since 2026-12-17)
      expect(app.engine.letterModelName, 'letters_two26_glove', reason: 'two-hand glove model when bundled');
      // a replay started now wins over the still-connected watches
      app.glove.startReplay(app.replay, 'word');
      async.flushMicrotasks();
      stream(async, [r, l], 60);
      expect(app.glove.source, GloveSource.replay);
      expect(app.engine.twoHands, isTrue);
      expect(app.engine.glove, isFalse);
      expect(app.engine.letterModelName, 'letters_two26');
      app.glove.disconnect();
      hub.disconnectAll();
      async.flushMicrotasks();
    });
  });

  test('watch buttons: B1 yes, B2 no, hold B1 calibrate, hold B2 pause; OLED shows the open card', () {
    fakeAsync((async) {
      late AppServices app;
      late FakeSpeaker speaker;
      makeServices(hub: newHub()).then((v) => (app, speaker) = v);
      async.flushMicrotasks();
      var touches = 0;
      app.talk.onUserAction = () => touches++;
      hub.right.connect('AA:R');
      async.flushMicrotasks();
      stream(async, [r], 200);

      app.talk.submit(word('Makan', 0.7));
      async.flushMicrotasks();
      expect(r.texts.last, 'Makan?');
      r.button(1);
      async.flushMicrotasks();
      expect(speaker.spoken, ['Makan']);
      expect(touches, 0, reason: 'a watch button is not a reach for the phone');
      expect(r.texts.last, '');

      app.talk.submit(word('Makan', 0.7));
      async.flushMicrotasks();
      r.button(2);
      async.flushMicrotasks();
      expect(app.talk.pending!.current.label, 'Minum');
      expect(r.texts.last, 'Minum?');

      r.button(1, long: true);
      async.flushMicrotasks();
      expect(hub.right.stream.calAt, isNotNull);
      r.button(2, long: true);
      async.flushMicrotasks();
      expect(app.engine.userPaused, isTrue);
      expect(app.engine.status, contains('dijeda'));
      r.button(2, long: true);
      async.flushMicrotasks();
      expect(app.engine.userPaused, isFalse);
      hub.disconnectAll();
      async.flushMicrotasks();
    });
  });

  test('speech goes to the watch speaker, the phone only as backup; watches are remembered', () {
    fakeAsync((async) {
      final phone = FakeSpeaker();
      final routed = RoutedSpeaker(catalog: testAudio, backup: phone);
      late AppServices app;
      makeServices(hub: newHub(), speaker: routed).then((v) => app = v.$1);
      async.flushMicrotasks();
      routed.speak('Makan');
      async.flushMicrotasks();
      expect(phone.spoken, ['Makan'], reason: 'no watch yet');
      hub.right.connect('AA:R');
      hub.left.connect('BB:L');
      async.flushMicrotasks();
      expect(app.settings.watchIdRight, 'AA:R');
      expect(app.settings.watchIdLeft, 'BB:L');
      routed.speak('Makan');
      async.flushMicrotasks();
      final play = r.commands.lastWhere((c) => c[0] == cmdPlay);
      expect(play.sublist(2), [0, 1, ...[testAudio.idsFor('Makan')!.single & 0xFF, testAudio.idsFor('Makan')!.single >> 8]]);
      r.audioEvent(AudioState.done, testAudio.idsFor('Makan')!.single);
      async.flushMicrotasks();
      expect(phone.spoken, ['Makan']);
      expect(routed.lastRoute.value, SpeechRoute.watch);
      hub.disconnectAll();
      async.flushMicrotasks();
    });
  });

  test('saved watches reconnect at start without a scan', () {
    fakeAsync((async) {
      late AppServices app;
      makeServices(hub: newHub(), prefsValues: {'watch_id_right': 'AA:R', 'watch_id_left': 'BB:L'}).then((v) => app = v.$1);
      async.flushMicrotasks();
      app.reconnectSavedWatches();
      async.flushMicrotasks();
      expect(hub.right.streaming && hub.left.streaming, isTrue);
      expect(hub.searchedOnce, isFalse);
      hub.disconnectAll();
      async.flushMicrotasks();
    });
  });
}
