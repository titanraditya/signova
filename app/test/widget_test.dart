import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/screens/glove_screen.dart';
import 'package:signova_app/app.dart';
import 'package:signova_app/state/app_scope.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/screens/practice_screen.dart';
import 'package:signova_app/services/listening.dart';
import 'package:signova_app/watch/glove_hub.dart';
import 'package:signova_app/watch/protocol.dart';

import 'fake_watch.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/state/talk_controller.dart';

import 'helpers.dart';

Future<void> openTab(WidgetTester tester, String label) async {
  await tester.tap(find.text(label).last);
  await tester.pumpAndSettle();
}

void usePhone(WidgetTester tester, {double w = 360, double h = 640}) {
  tester.view.physicalSize = Size(w * 2, h * 2);
  tester.view.devicePixelRatio = 2;
  addTearDown(tester.view.reset);
}

/// Tap a chip of the (horizontally scrolling) simulation tray.
Future<void> tapSim(WidgetTester tester, String key) async {
  final target = find.byKey(Key(key));
  await tester.drag(find.byKey(const Key('sim_tray')), const Offset(3000, 0)); // back to the start
  await tester.pumpAndSettle();
  await tester.scrollUntilVisible(
    target,
    80,
    scrollable: find.descendant(of: find.byKey(const Key('sim_tray')), matching: find.byType(Scrollable)),
  );
  await tester.ensureVisible(target);
  await tester.pumpAndSettle();
  await tester.tap(target);
  await tester.pump();
}

/// Scroll the current page until [key] is on screen, then tap it (plain pumps: spinners never settle).
Future<void> tapScrolled(WidgetTester tester, String key) async {
  final f = find.byKey(Key(key));
  await tester.scrollUntilVisible(f, 120, scrollable: find.byType(Scrollable).last);
  await tester.pump();
  await tester.tap(f);
  await tester.pump();
}

void main() {
  setUpAll(loadTestAssets);

  testWidgets('onboarding ends on the home screen and stores consent', (tester) async {
    final (app, _) = await makeServices(onboarded: false);
    await tester.pumpWidget(SignovaApp(services: app));
    for (var i = 0; i < 3; i++) {
      await tester.tap(find.byKey(const Key('onboarding_next')));
      await tester.pumpAndSettle();
    }
    await tester.ensureVisible(find.byKey(const Key('consent_switch')));
    await tester.tap(find.byKey(const Key('consent_switch')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('onboarding_next')));
    await tester.pumpAndSettle();
    expect(find.text('Beranda'), findsOneWidget);
    expect(app.settings.dataConsent, isTrue);
    expect(app.settings.onboardingDone, isTrue);
  });

  testWidgets('connect mock glove from home -> talk -> unsure word -> YES speaks it', (tester) async {
    final (app, speaker) = await makeServices();
    await tester.pumpWidget(SignovaApp(services: app));
    expect(find.text('Wristband belum tersambung'), findsOneWidget);
    await tester.tap(find.byKey(const Key('home_connect')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('use_mock')));
    await tester.tap(find.byTooltip('Kembali'));
    await tester.pumpAndSettle();
    expect(app.glove.source, GloveSource.mock);

    await tester.tap(find.byKey(const Key('home_start')));
    await tester.pumpAndSettle();
    await tapSim(tester, 'sim_confirm');
    await tester.pump();
    expect(find.byKey(const Key('confirm_card')), findsOneWidget);
    await tester.tap(find.byKey(const Key('confirm_yes')));
    await tester.pump();
    expect(find.byKey(const Key('confirm_card')), findsNothing);
    expect(speaker.spoken.length, 1);
    expect(find.text(speaker.spoken.single), findsOneWidget);
  });

  testWidgets('partner message and spelling appear in the chat', (tester) async {
    final (app, _) = await makeServices();
    app.glove.useDemo(GloveSource.mock);
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Bicara');
    await tapSim(tester, 'sim_partner');
    await tapSim(tester, 'sim_letter');
    await tester.pump();
    expect(find.text('LAWAN BICARA'), findsOneWidget);
    expect(find.byKey(const Key('spelling_row')), findsOneWidget);
  });

  testWidgets('spelling bubble: delete a letter, finish now', (tester) async {
    final (app, speaker) = await makeServices();
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Bicara');
    for (final l in 'BUDX'.split('')) {
      app.talk.submit(Recognition(SignKind.letter, [Candidate(l, 0.95)]));
    }
    await tester.pump();
    await tester.tap(find.byKey(const Key('spell_delete')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('spell_done')));
    await tester.pump();
    // letters are said as they come (default): the deleted X was already said, the word is not said again
    expect(speaker.spoken, ['B', 'U', 'D', 'X']);
    expect(app.talk.entries.single.text, 'BUD');
    expect(find.byKey(const Key('spelling_row')), findsNothing);
  });

  testWidgets('unsure spelling can be edited on the card, timeout paused', (tester) async {
    final (app, speaker) = await makeServices();
    app.settings.speakLettersNow = false;            // the card exists in the "wait" mode only
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Bicara');
    for (final (l, c) in [('B', 0.95), ('O', 0.65), ('D', 0.9), ('I', 0.9)]) {
      app.talk.submit(Recognition(SignKind.letter, [Candidate(l, c)]));
    }
    app.talk.finishSpelling();
    await tester.pump();
    await tester.tap(find.byKey(const Key('confirm_edit')));
    await tester.pumpAndSettle();
    await tester.pump(const Duration(seconds: 10)); // longer than the confirm timeout
    expect(app.talk.pending, isNotNull);
    await tester.enterText(find.byKey(const Key('edit_spelling_field')), 'BUDI');
    await tester.tap(find.byKey(const Key('edit_spelling_ok')));
    await tester.pumpAndSettle();
    expect(speaker.spoken, ['BUDI']);
    expect(app.talk.entries.single.corrections, 1);
    expect(find.byKey(const Key('confirm_card')), findsNothing);
  });

  testWidgets('a new sign closes the edit dialog and holds the card', (tester) async {
    final (app, speaker) = await makeServices();
    app.settings.speakLettersNow = false;
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Bicara');
    app.talk.submit(Recognition(SignKind.letter, [Candidate('A', 0.65)]));
    app.talk.finishSpelling();
    await tester.pump();
    await tester.tap(find.byKey(const Key('confirm_edit')));
    await tester.pumpAndSettle();
    app.talk.submit(Recognition(SignKind.word, [Candidate('Saya', 0.95)]));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('edit_spelling_field')), findsNothing);
    expect([for (final e in app.talk.entries) e.tier], [Tier.hold, Tier.speak]);
    expect(speaker.spoken, ['Saya']);
  });

  testWidgets('history: conversation listed, opened, copied, deleted (small phone)', (tester) async {
    usePhone(tester);
    final (app, _) = await makeServices();
    app.settings.textScale = 1.4;
    app.talk.submit(Recognition(SignKind.word, [Candidate('Saya', 0.95)]));
    app.talk.addPartner('Mau makan apa?');
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Lainnya');
    expect(find.text('1 percakapan tersimpan'), findsOneWidget);
    await tester.tap(find.byKey(const Key('open_history')));
    await tester.pumpAndSettle();
    expect(find.text('SEDANG BERJALAN'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.tap(find.byKey(Key('session_${app.talk.sessionId}')));
    await tester.pumpAndSettle();
    expect(find.text('Mau makan apa?'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.tap(find.byKey(const Key('session_copy')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('session_delete')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('confirm_delete')));
    await tester.pumpAndSettle();
    expect(app.history!.sessions, isEmpty);
    expect(app.talk.entries, isEmpty);
    expect(find.text('Belum ada percakapan tersimpan.'), findsOneWidget);
  });

  testWidgets('Dengarkan: partner speech appears live, then in the chat', (tester) async {
    final (app, _) = await makeServices();
    final stt = app.listen.listener as FakeListener;
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Bicara');
    await tester.tap(find.byKey(const Key('listen_button')));
    await tester.pump();
    expect(find.text('Mendengarkan lawan bicara…'), findsOneWidget);
    expect(find.text('Selesai'), findsOneWidget);
    stt.hear('mau minum apa');
    await tester.pump();
    expect(find.text('mau minum apa'), findsOneWidget);
    stt.hear('mau minum apa', isFinal: true);
    stt.end();
    await tester.pump();
    expect(find.text('Mau minum apa'), findsOneWidget);
    expect(find.text('LAWAN BICARA'), findsOneWidget);
    expect(find.byKey(const Key('listen_strip')), findsNothing);
  });

  testWidgets('no recogniser: message with a typing fallback', (tester) async {
    final (app, _) = await makeServices();
    (app.listen.listener as FakeListener).available = false;
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Bicara');
    await tester.tap(find.byKey(const Key('listen_button')));
    await tester.pump();
    await tester.tap(find.byKey(const Key('listen_type')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('partner_field')), 'apa kabar?');
    await tester.tap(find.byKey(const Key('partner_ok')));
    await tester.pumpAndSettle();
    expect(app.talk.entries.single.text, 'Apa kabar?');
  });

  testWidgets('dictionary -> sign -> practice (simulation) keeps the score (small phone)', (tester) async {
    usePhone(tester);
    final (app, _) = await makeServices();
    app.settings.textScale = 1.4;
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Kamus');
    await tester.enterText(find.byKey(const Key('dictionary_search')), 'bingung');
    await tester.pumpAndSettle();
    await tester.tap(find.text('Bingung'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('open_practice')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('open_practice')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(find.byType(PracticeScreen), findsOneWidget);
    expect(app.engine.paused, isTrue);
    expect(find.textContaining('dua tangan'), findsOneWidget); // Bingung is two-handed
    await tapScrolled(tester, 'practice_start');
    await tapScrolled(tester, 'practice_sim_ok');
    expect(find.text('Terbaca: Bingung'), findsOneWidget);
    expect(find.text('1 dari 1 percobaan benar'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tapScrolled(tester, 'practice_start');
    await tapScrolled(tester, 'practice_sim_wrong');
    expect(find.textContaining('coba lagi'), findsOneWidget);
    Navigator.of(tester.element(find.byType(PracticeScreen))).pop();
    await tester.pumpAndSettle();
    expect(app.engine.paused, isFalse);
    expect(find.text('1 dari 2 percobaan benar'), findsOneWidget);
  });

  testWidgets('mode selector persists', (tester) async {
    final (app, _) = await makeServices();
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Bicara');
    await tester.tap(find.text('Huruf'));
    await tester.pump();
    expect(app.settings.mode, RecognitionMode.letter);
  });

  testWidgets('board phrase tap speaks; hide and add back a catalogue phrase', (tester) async {
    final (app, speaker) = await makeServices();
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Papan');
    await tester.tap(find.text('Terima kasih'));
    expect(speaker.spoken, ['Terima kasih']);
    await tester.pump(const Duration(seconds: 1));

    await tester.tap(find.byKey(const Key('board_edit')));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('Hapus dari papan').first);
    await tester.pumpAndSettle();
    expect(app.phrases.items, isNot(contains('Saya Tuli')));
    await tester.drag(find.byType(ReorderableListView), const Offset(0, -3000));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('board_add')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('add_phrase_Saya Tuli')));
    await tester.pumpAndSettle();
    expect(app.phrases.items.last, 'Saya Tuli');
  });

  testWidgets('dictionary search', (tester) async {
    final (app, _) = await makeServices();
    await tester.pumpWidget(SignovaApp(services: app));
    await openTab(tester, 'Kamus');
    await tester.enterText(find.byKey(const Key('dictionary_search')), 'mak');
    await tester.pumpAndSettle();
    expect(find.text('Makan'), findsOneWidget);
    expect(find.text('Minum'), findsNothing);
  });

  for (final contrast in [false, true]) {
    testWidgets('every tab fits a small phone with large text (high contrast: $contrast)', (tester) async {
      usePhone(tester);
      final (app, _) = await makeServices();
      app.settings.textScale = 1.4;
      app.settings.highContrast = contrast;
      app.glove.useDemo(GloveSource.mock);
      await tester.pumpWidget(SignovaApp(services: app));
      await tester.pumpAndSettle();
      for (final tab in ['Bicara', 'Papan', 'Kamus', 'Lainnya', 'Beranda']) {
        await openTab(tester, tab);
        expect(tester.takeException(), isNull, reason: tab);
      }
      await openTab(tester, 'Bicara');
      await tapSim(tester, 'sim_letter');
      await tapSim(tester, 'sim_partner');
      await tapSim(tester, 'sim_confirm');
      await tester.pump();
      expect(find.byKey(const Key('confirm_card')), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.tap(find.byKey(const Key('confirm_yes')));
      await tester.pump();
    });
  }

  testWidgets('glove screen: scan connects both watches, calibration, sensors (small phone)', (tester) async {
    usePhone(tester);
    final r = FakeWatch(WatchSide.right, id: 'AA:R'), l = FakeWatch(WatchSide.left, id: 'BB:L');
    var now = 0.0;
    final hub = GloveHub(FakeTransport([r, l]), clock: () => now);
    final (app, _) = await makeServices(hub: hub);
    app.settings.textScale = 1.4;
    await tester.pumpWidget(SignovaApp(services: app));
    // small phone + large text: the connect button sits under the floating tab bar until the home is scrolled
    await tester.drag(find.byType(Scrollable).first, const Offset(0, -200));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home_connect')));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.byKey(const Key('scan_watches')), 120, scrollable: find.byType(Scrollable).last);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('scan_watches')));
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 10));
    }
    expect(hub.right.streaming && hub.left.streaming, isTrue);
    await tester.scrollUntilVisible(find.text('TERSAMBUNG, BELUM DIKALIBRASI'), -120,
        scrollable: find.byType(Scrollable).last);
    expect(find.text('TERSAMBUNG, BELUM DIKALIBRASI'), findsWidgets);
    for (var i = 0; i < 200; i++) {
      r.send(1);
      l.send(1);
      now += 0.02;
      await tester.pump(const Duration(milliseconds: 20));
    }
    expect(hub.right.ready && hub.left.ready && hub.twoHands, isTrue);
    expect(find.text('TERSAMBUNG'), findsWidgets);
    expect(find.text('Telunjuk 0°'), findsWidgets);
    expect(app.glove.source, GloveSource.glove);
    // battery (fixed values): card line per watch, lowest one in the app state
    expect(app.glove.batteryPercent, 73);
    expect(app.glove.batteryLow, isFalse);
    expect(hub.right.batteryPercent, 75); // its card is scrolled out of the (lazy) list here
    expect(find.text('Baterai 73%'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.scrollUntilVisible(find.byKey(const Key('calibrate_pose')), 120, scrollable: find.byType(Scrollable).last);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('calibrate_pose')));
    await tester.pump();
    expect(hub.right.stream.calAt, isNotNull);
    // back home: the header chip carries the battery (lowest watch) and still fits
    Navigator.of(tester.element(find.byType(GloveScreen))).pop();
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('battery_badge')), findsWidgets);
    expect(find.text('75%'), findsOneWidget); // right tile
    expect(find.text('73%'), findsOneWidget); // left tile
    // each home tile follows its own watch (the left one no longer says "Menyusul")
    expect(find.text('Tersambung · terkalibrasi'), findsNWidgets(2));
    expect(find.text('Menyusul'), findsNothing);
    await hub.left.disconnect();
    await tester.pump();
    expect(find.text('Tersambung · terkalibrasi'), findsOneWidget);
    expect(find.text('Belum tersambung'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await hub.disconnectAll();
    await tester.pump();
    expect(app.glove.status, GloveStatus.disconnected);
    expect(find.byKey(const Key('battery_badge')), findsNothing);
  });

    testWidgets('glove screen fits a small phone', (tester) async {
    usePhone(tester);
    final (app, _) = await makeServices();
    app.settings.textScale = 1.4;
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.tap(find.byKey(const Key('home_connect')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });
}
