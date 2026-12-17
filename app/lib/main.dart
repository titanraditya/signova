import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app.dart';
import 'data/vocabulary.dart';
import 'ml/model_meta.dart';
import 'services/speech.dart';
import 'services/watch_audio.dart';
import 'sources/replay.dart';
import 'state/app_scope.dart';
import 'state/history.dart';
import 'state/practice.dart';
import 'state/phrases.dart';
import 'state/settings.dart';
import 'watch/ble_fbp.dart';
import 'watch/glove_hub.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final settings = await AppSettings.load();
  final prefs = await SharedPreferences.getInstance();
  var audio = AudioCatalog.empty;
  try {
    audio = await AudioCatalog.load();
  } catch (e) {
    debugPrint(
      'audio catalogue missing ($e): run tools/audio_catalog.py build',
    );
  }
  final phrases = PhraseStore(prefs, available: audio.board);
  // the watch speaks (DFPlayer, M5 connects it); the phone's TTS is the backup
  final speaker = RoutedSpeaker(
    catalog: audio,
    backup: TtsSpeaker()..rate = settings.speechRate,
  );
  var vocabulary = Vocabulary.empty;
  try {
    vocabulary = Vocabulary.fromModels(
      wordModel: await ModelMeta.load(settings.defaults.wordModel),
      letterModel: await ModelMeta.load(settings.defaults.letterModel),
    );
  } catch (e) {
    debugPrint('model metadata missing ($e): run tools/export_app_assets.py');
  }
  final services = AppServices(
    settings: settings,
    phrases: phrases,
    history: HistoryStore(prefs),
    practice: PracticeStats(prefs),
    speaker: speaker,
    vocabulary: vocabulary,
    replay: await ReplayLibrary.load(),
    hub: GloveHub(FbpTransport()),
  );
  runApp(SignovaApp(services: services));
  // watches used last time reconnect by themselves (no scan)
  services.reconnectSavedWatches();
}
