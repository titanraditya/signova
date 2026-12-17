import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/ml/classifier.dart';
import 'package:signova_app/ml/model_meta.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/services/watch_audio.dart';
import 'package:signova_app/sources/replay.dart';
import 'package:signova_app/state/app_scope.dart';
import 'package:signova_app/services/listening.dart';
import 'package:signova_app/state/history.dart';
import 'package:signova_app/state/practice.dart';
import 'package:signova_app/state/phrases.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/watch/glove_hub.dart';

/// Serves asset keys from files in the app directory; [rewrite] maps key prefixes to other folders.
class FileBundle extends CachingAssetBundle {
  FileBundle({this.rewrite = const {}});

  final Map<String, String> rewrite;

  String pathOf(String assetKey) {
    for (final e in rewrite.entries) {
      if (assetKey.startsWith(e.key)) return e.value + assetKey.substring(e.key.length);
    }
    return assetKey;
  }

  @override
  Future<ByteData> load(String key) async => ByteData.sublistView(File(pathOf(key)).readAsBytesSync());

  /// Synchronous read: the default decodes large files in an isolate, which never finishes under fake time.
  @override
  Future<String> loadString(String key, {bool cache = true}) async => File(pathOf(key)).readAsStringSync();
}

final modelBundle = FileBundle();

Future<Vocabulary> loadVocabulary() async => Vocabulary.fromModels(
  wordModel: await ModelMeta.load('words_phase3_combined_cnn27', modelBundle),
  letterModel: await ModelMeta.load('letters_two26', modelBundle),
);

/// Replay library over the two synthetic fixture clips.
ReplayLibrary fixtureReplay() => ReplayLibrary(const [
  ReplayEntry('words/synthetic_makan.csv', 'word', 'Makan', 'synthetic'),
  ReplayEntry('words/synthetic_saya.csv', 'word', 'Saya', 'synthetic'),
], FileBundle(rewrite: {'assets/replay/words/': 'test/fixtures/replay/'}));

/// Loaded once per test file in `setUpAll(loadTestAssets)`: real file I/O must not run inside
/// testWidgets' fake-async zone.
late Vocabulary testVocabulary;
late AudioCatalog testAudio;

Future<void> loadTestAssets() async {
  testVocabulary = await loadVocabulary();
  testAudio = await AudioCatalog.load(modelBundle);
}

/// Every model call answers "idle" (no ONNX Runtime in unit tests).
Future<Classifier> idleLoader(ModelMeta meta) async => IdleClassifier(meta);

class IdleClassifier implements Classifier {
  IdleClassifier(this.meta);
  @override
  final ModelMeta meta;
  int calls = 0;
  @override
  Future<Float32List> predict(Float32List x, int batch) async {
    calls++;
    final p = Float32List(batch * meta.nClasses);
    for (var b = 0; b < batch; b++) {
      p[b * meta.nClasses + meta.classes.indexOf('idle')] = 1;
    }
    return p;
  }

  @override
  Future<void> close() async {}
}

Future<(AppServices, FakeSpeaker)> makeServices({
  bool onboarded = true,
  GloveHub? hub,
  Speaker? speaker,
  Map<String, Object> prefsValues = const {},
}) async {
  SharedPreferences.setMockInitialValues({'onboarding_done': onboarded, ...prefsValues});
  final prefs = await SharedPreferences.getInstance();
  final fake = FakeSpeaker();
  return (
    AppServices(
      settings: AppSettings(prefs, const RecognitionDefaults()),
      phrases: PhraseStore(prefs, available: testAudio.board),
      history: HistoryStore(prefs),
      practice: PracticeStats(prefs),
      listener: FakeListener(),
      speaker: speaker ?? fake,
      vocabulary: testVocabulary,
      replay: fixtureReplay(),
      loader: idleLoader,
      bundle: modelBundle,
      hub: hub,
    ),
    fake,
  );
}
