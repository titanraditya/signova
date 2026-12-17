// ignore_for_file: invalid_use_of_visible_for_testing_member
// Renders every main screen to PNG with the real fonts, for design review without a phone.
//   cd app && flutter test screenshots --update-goldens
// Output: screenshots/out/*.png (not part of the normal `flutter test` run).
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/app.dart';
import 'package:signova_app/screens/history_screen.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/state/app_scope.dart';
import 'package:signova_app/services/listening.dart';
import 'package:signova_app/state/history.dart';
import 'package:signova_app/watch/glove_hub.dart';
import 'package:signova_app/watch/protocol.dart';
import '../test/fake_watch.dart';
import 'package:signova_app/state/practice.dart';
import 'package:signova_app/state/phrases.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/state/talk_controller.dart';

import '../test/helpers.dart' show loadTestAssets, testVocabulary, testAudio, fixtureReplay, idleLoader, modelBundle;

Future<void> _loadFont(String family, List<String> files) async {
  final loader = FontLoader(family);
  for (final f in files) {
    loader.addFont(Future.value(ByteData.sublistView(File(f).readAsBytesSync())));
  }
  await loader.load();
}

Future<void> loadFonts() async {
  await _loadFont('PlusJakartaSans', [
    for (final w in [400, 500, 600, 700, 800]) 'assets/fonts/PlusJakartaSans-$w.ttf',
  ]);
  await _loadFont('JetBrainsMono', ['assets/fonts/JetBrainsMono-500.ttf', 'assets/fonts/JetBrainsMono-600.ttf']);
  final sdk = Platform.environment['FLUTTER_ROOT'] ?? '${Platform.environment['HOME']}/development/flutter';
  await _loadFont('MaterialIcons', ['$sdk/bin/cache/artifacts/material_fonts/MaterialIcons-Regular.otf']);
}

Future<AppServices> services({bool onboarded = true, bool contrast = false, GloveHub? hub}) async {
  SharedPreferences.setMockInitialValues({'onboarding_done': onboarded, 'high_contrast': contrast});
  final prefs = await SharedPreferences.getInstance();
  return AppServices(
    settings: AppSettings(prefs, const RecognitionDefaults()),
    phrases: PhraseStore(prefs, available: testAudio.board),
    history: HistoryStore(prefs),
    practice: PracticeStats(prefs),
    listener: FakeListener(),
    loader: idleLoader,
    bundle: modelBundle,
    speaker: FakeSpeaker(),
    vocabulary: testVocabulary,
    replay: fixtureReplay(),
    hub: hub,
  );
}

void phone(WidgetTester tester) {
  tester.view.physicalSize = const Size(390 * 3, 844 * 3);
  tester.view.devicePixelRatio = 3;
  addTearDown(tester.view.reset);
}

Future<void> tab(WidgetTester tester, String label) async {
  await tester.tap(find.text(label).last);
  await tester.pumpAndSettle();
}

Future<void> shot(String name) => expectLater(find.byType(MaterialApp), matchesGoldenFile('out/$name.png'));

void conversation(TalkController talk) {
  talk.addPartner('Halo, mau pesan apa?');
  talk.submit(Recognition(SignKind.word, [const Candidate('Saya', 0.94)]));
  talk.submit(Recognition(SignKind.word, [const Candidate('Makan', 0.91)]));
  for (final l in 'NASI'.split('')) {
    talk.submit(Recognition(SignKind.letter, [Candidate(l, 0.93)]));
  }
  talk.finishSpelling();
  talk.addPartner('Baik, tunggu sebentar ya.');
  talk.submit(Recognition(SignKind.word, [const Candidate('Teman', 0.41)]));
  talk.submit(Recognition(SignKind.letter, [const Candidate('B', 0.9)]));
  talk.submit(Recognition(SignKind.letter, [const Candidate('U', 0.9)]));
}

void main() {
  setUpAll(() async {
    await loadFonts();
    await loadTestAssets();
  });

  testWidgets('01 onboarding', (tester) async {
    phone(tester);
    await tester.pumpWidget(SignovaApp(services: await services(onboarded: false)));
    // the logo decodes outside fake time: wait for it once (later tests hit the image cache)
    await tester.runAsync(
      () =>
          precacheImage(const AssetImage('assets/brand/signova_logo.png'), tester.element(find.byType(Scaffold).first)),
    );
    await tester.pumpAndSettle();
    await shot('01_onboarding');
  });

  testWidgets('02 home, not connected', (tester) async {
    phone(tester);
    await tester.pumpWidget(SignovaApp(services: await services()));
    await tester.runAsync(
      () => precacheImage(
        const AssetImage('assets/brand/signova_logo_noslogan.png'),
        tester.element(find.byType(Scaffold).first),
      ),
    );
    await tester.pumpAndSettle();
    await shot('02_home_disconnected');
  });

  testWidgets('03 home, connected', (tester) async {
    phone(tester);
    final app = await services();
    app.glove.useDemo(GloveSource.mock);
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await shot('03_home_connected');
  });

  testWidgets('04 talk, empty', (tester) async {
    phone(tester);
    await tester.pumpWidget(SignovaApp(services: await services()));
    await tester.pumpAndSettle();
    await tab(tester, 'Bicara');
    await shot('04_talk_empty');
  });

  testWidgets('05 talk, conversation', (tester) async {
    phone(tester);
    final app = await services();
    app.glove.useDemo(GloveSource.mock);
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tab(tester, 'Bicara');
    conversation(app.talk);
    await tester.pumpAndSettle();
    await shot('05_talk_conversation');
  });

  testWidgets('06 talk, confirm', (tester) async {
    phone(tester);
    final app = await services();
    app.glove.useDemo(GloveSource.mock);
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tab(tester, 'Bicara');
    app.talk.addPartner('Mau minum apa?');
    app.talk.submit(
      Recognition(SignKind.word, [
        const Candidate('Minum', 0.71),
        const Candidate('Makan', 0.18),
        const Candidate('Mandi', 0.06),
      ]),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 1200));
    await shot('06_talk_confirm');
    app.talk.clear();
  });

  testWidgets('07 board', (tester) async {
    phone(tester);
    await tester.pumpWidget(SignovaApp(services: await services()));
    await tester.pumpAndSettle();
    await tab(tester, 'Papan');
    await shot('07_board');
  });

  testWidgets('08 dictionary', (tester) async {
    phone(tester);
    await tester.pumpWidget(SignovaApp(services: await services()));
    await tester.pumpAndSettle();
    await tab(tester, 'Kamus');
    await shot('08_dictionary_words');
    await tester.tap(find.textContaining('Huruf ·'));
    await tester.pumpAndSettle();
    await shot('09_dictionary_letters');
    await tester.tap(find.text('L'));
    await tester.pumpAndSettle();
    await shot('10_sign_detail');
  });

  testWidgets('11 more', (tester) async {
    phone(tester);
    await tester.pumpWidget(SignovaApp(services: await services()));
    await tester.pumpAndSettle();
    await tab(tester, 'Lainnya');
    await shot('11_more');
  });

  testWidgets('12 glove', (tester) async {
    phone(tester);
    await tester.pumpWidget(SignovaApp(services: await services()));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home_connect')));
    await tester.pumpAndSettle();
    await shot('12_glove');
  });

  testWidgets('13 talk, high contrast', (tester) async {
    phone(tester);
    final app = await services(contrast: true);
    app.glove.useDemo(GloveSource.mock);
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tab(tester, 'Bicara');
    conversation(app.talk);
    await tester.pumpAndSettle();
    await shot('13_talk_high_contrast');
  });

  testWidgets('14 glove, replay running', (tester) async {
    phone(tester);
    final app = await services();
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home_connect')));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('replay_word')));
    await tester.tap(find.byKey(const Key('replay_word')));
    for (var i = 0; i < 8; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    await shot('14_glove_replay');
    app.glove.disconnect();
    await tester.pump();
  });

  testWidgets('15 talk, spelled word confirm', (tester) async {
    phone(tester);
    final app = await services();
    app.glove.useDemo(GloveSource.mock);
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tab(tester, 'Bicara');
    for (final (l, c) in [('B', 0.95), ('O', 0.66), ('D', 0.9), ('I', 0.92)]) {
      app.talk.submit(Recognition(SignKind.letter, [Candidate(l, c)]));
    }
    await tester.pumpAndSettle();
    await shot('15_talk_spelling');
    app.talk.finishSpelling();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 1200));
    await shot('16_talk_confirm_spelled');
    app.talk.clear();
  });

  testWidgets('17 history', (tester) async {
    phone(tester);
    final app = await services();
    conversation(app.talk);
    app.talk.clear();
    app.talk.submit(Recognition(SignKind.word, [const Candidate('Terima kasih', 0.94)]));
    app.talk.addPartner('Sama-sama!');
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tab(tester, 'Lainnya');
    await shot('17_more_history');
    await tester.tap(find.byKey(const Key('open_history')));
    await tester.pumpAndSettle();
    await shot('18_history');
    await tester.tap(find.byType(SessionCard).last);
    await tester.pumpAndSettle();
    await shot('19_history_session');
  });

  testWidgets('20 talk, listening to the partner', (tester) async {
    phone(tester);
    final app = await services();
    app.glove.useDemo(GloveSource.mock);
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tab(tester, 'Bicara');
    app.talk.submit(Recognition(SignKind.word, [const Candidate('Saya', 0.93)]));
    app.talk.submit(Recognition(SignKind.word, [const Candidate('Makan', 0.9)]));
    await app.listen.start();
    (app.listen.listener as FakeListener).hear('mau makan di sini atau dibungkus');
    await tester.pumpAndSettle();
    await shot('20_talk_listening');
  });

  testWidgets('21 practice', (tester) async {
    phone(tester);
    final app = await services();
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tab(tester, 'Kamus');
    await tester.enterText(find.byKey(const Key('dictionary_search')), 'makan');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Makan'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('open_practice')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('open_practice')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Simulasi'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('practice_start')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('practice_sim_wrong')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('practice_start')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('practice_sim_ok')));
    await tester.pumpAndSettle();
    await shot('21_practice');
  });

  testWidgets('22 glove, both watches', (tester) async {
    phone(tester);
    final r = FakeWatch(WatchSide.right, id: 'AA:R'), l = FakeWatch(WatchSide.left, id: 'BB:L');
    var now = 0.0;
    final hub = GloveHub(FakeTransport([r, l]), clock: () => now);
    final app = await services(hub: hub);
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home_connect')));
    await tester.pumpAndSettle();
    hub.scanAndConnect();
    for (var i = 0; i < 260; i++) {
      r.send(1, bendDeg: i < 200 ? 0 : 55);
      l.send(1, bendDeg: i < 200 ? 0 : 20);
      now += 0.02;
      await tester.pump(const Duration(milliseconds: 20));
    }
    await shot('22_glove_watches');
    await hub.disconnectAll();
    await tester.pump();
  });
}
