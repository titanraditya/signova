import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/app.dart';
import 'package:signova_app/ml/classifier.dart';
import 'package:signova_app/ml/model_meta.dart';
import 'package:signova_app/ml/parity.dart';
import 'package:signova_app/screens/model_check_screen.dart';
import 'package:signova_app/state/app_scope.dart';
import 'package:signova_app/ui/tokens.dart';

import 'helpers.dart';

class _Echo implements Classifier {
  _Echo(this.meta, this.out);
  @override
  final ModelMeta meta;
  final Float32List out;
  @override
  Future<Float32List> predict(Float32List x, int batch) async => out;
  @override
  Future<void> close() async {}
}

void main() {
  late Map<String, ParityCase> cases;
  setUpAll(() async {
    await loadTestAssets();
    cases = {for (final c in await ParityCase.load(modelBundle)) c.model: c};
  });

  testWidgets('model check screen lists every model as passed', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        theme: buildTheme(highContrast: false),
        home: ModelCheckScreen(loader: (m) async => _Echo(m, cases[m.name]!.y), bundle: modelBundle),
      ),
    );
    await tester.tap(find.byKey(const Key('run_parity')));
    await tester.pumpAndSettle();
    expect(find.text('Semua model sama dengan Python'), findsOneWidget);
    expect(find.text('LULUS'), findsWidgets);
    expect(find.text('GAGAL'), findsNothing);
  });

  testWidgets('replay starts from the glove screen and shows on the talk screen', (tester) async {
    final (app, _) = await makeServices();
    await tester.pumpWidget(SignovaApp(services: app));
    await tester.tap(find.byKey(const Key('home_connect')));
    await tester.pumpAndSettle();
    expect(find.text('Kata · 2'), findsOneWidget);
    await tester.ensureVisible(find.byKey(const Key('replay_word')));
    await tester.tap(find.byKey(const Key('replay_word')));
    for (var i = 0; i < 5; i++) {
      await tester.pump(const Duration(milliseconds: 50));
    }
    expect(app.glove.source, GloveSource.replay);
    expect(app.glove.status, GloveStatus.connected);
    expect(app.glove.player?.playing, isTrue);
    expect(app.glove.player!.stream.truth.map((s) => s.label).toSet(), {'Makan', 'Saya'});
    expect(find.textContaining('Kata WL-BISINDO'), findsOneWidget); // live status on the glove screen
    tester.state<NavigatorState>(find.byType(Navigator)).pop();
    for (var i = 0; i < 20; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    await tester.tap(find.byKey(const Key('home_start')));
    for (var i = 0; i < 10; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }
    expect(find.textContaining('Kata WL-BISINDO'), findsOneWidget);
    app.glove.disconnect(); // stop the player's timer before the test ends
    await tester.pump();
  });
}
