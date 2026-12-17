import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart' show rootBundle;
import 'package:shared_preferences/shared_preferences.dart';

/// Recognition mode on the Talk screen (manual = one model active, auto = referee).
enum RecognitionMode { letter, word, auto }

RecognitionMode modeFromName(String? s) =>
    RecognitionMode.values.firstWhere((m) => m.name == s, orElse: () => RecognitionMode.auto);

/// Defaults of the recognition layer, from `assets/config/recognition.json`.
class RecognitionDefaults {
  final double speakThreshold;
  final double confirmThreshold;
  final double confirmTimeoutS;
  final int maxCandidates;
  final RecognitionMode defaultMode;

  /// Bundled models (`assets/models/<name>.onnx`) the recognisers use.
  final String letterModel;

  /// Letter model when only the right watch is connected.
  final String letterModelOneHand;

  /// Glove fine-tuned letter models (`signova.letters_finetune`), used while the frames come from the
  /// watches; optional assets: without them the video-trained models above are used.
  final String letterModelGlove;
  final String letterModelGloveOneHand;
  final String wordModel;

  const RecognitionDefaults({
    this.letterModel = 'letters_two26',
    this.letterModelOneHand = 'letters_one10',
    this.letterModelGlove = 'letters_two26_glove',
    this.letterModelGloveOneHand = 'letters_one10_glove',
    this.wordModel = 'words_phase3_combined_cnn27',
    this.speakThreshold = 0.85,
    this.confirmThreshold = 0.60,
    this.confirmTimeoutS = 4.0,
    this.maxCandidates = 3,
    this.defaultMode = RecognitionMode.auto,
  });

  factory RecognitionDefaults.fromJson(Map<String, dynamic> j) => RecognitionDefaults(
    speakThreshold: (j['speak_threshold'] as num?)?.toDouble() ?? 0.85,
    confirmThreshold: (j['confirm_threshold'] as num?)?.toDouble() ?? 0.60,
    confirmTimeoutS: (j['confirm_timeout_s'] as num?)?.toDouble() ?? 4.0,
    maxCandidates: (j['max_candidates'] as num?)?.toInt() ?? 3,
    defaultMode: modeFromName(j['default_mode'] as String?),
    letterModel: j['letter_model'] as String? ?? 'letters_two26',
    letterModelOneHand: j['letter_model_one_hand'] as String? ?? 'letters_one10',
    letterModelGlove: j['letter_model_glove'] as String? ?? 'letters_two26_glove',
    letterModelGloveOneHand: j['letter_model_glove_one_hand'] as String? ?? 'letters_one10_glove',
    wordModel: j['word_model'] as String? ?? 'words_phase3_combined_cnn27',
  );

  static Future<RecognitionDefaults> load() async {
    try {
      return RecognitionDefaults.fromJson(
        jsonDecode(await rootBundle.loadString('assets/config/recognition.json')) as Map<String, dynamic>,
      );
    } catch (_) {
      return const RecognitionDefaults();
    }
  }
}

/// User settings, persisted in SharedPreferences. Recognition values fall back to the config defaults.
class AppSettings extends ChangeNotifier {
  AppSettings(this._prefs, this.defaults);

  final SharedPreferences _prefs;
  final RecognitionDefaults defaults;

  static Future<AppSettings> load() async =>
      AppSettings(await SharedPreferences.getInstance(), await RecognitionDefaults.load());

  T _get<T>(String key, T fallback) => (_prefs.get(key) as T?) ?? fallback;

  Future<void> _set(String key, Object value) async {
    switch (value) {
      case bool v:
        await _prefs.setBool(key, v);
      case int v:
        await _prefs.setInt(key, v);
      case double v:
        await _prefs.setDouble(key, v);
      case String v:
        await _prefs.setString(key, v);
    }
    notifyListeners();
  }

  // --- general ---------------------------------------------------------------
  bool get onboardingDone => _get('onboarding_done', false);
  set onboardingDone(bool v) => _set('onboarding_done', v);

  /// Consent to keep sensor recordings of corrections / practice for personalisation.
  bool get dataConsent => _get('data_consent', false);
  set dataConsent(bool v) => _set('data_consent', v);

  bool get developerMode => _get('developer_mode', false);
  set developerMode(bool v) => _set('developer_mode', v);

  // --- display & sound -------------------------------------------------------
  double get textScale => _get('text_scale', 1.0);
  set textScale(double v) => _set('text_scale', v);

  bool get highContrast => _get('high_contrast', false);
  set highContrast(bool v) => _set('high_contrast', v);

  bool get vibrate => _get('vibrate', true);
  set vibrate(bool v) => _set('vibrate', v);

  /// flutter_tts rate (0..1, 0.5 = normal on Android).
  double get speechRate => _get('speech_rate', 0.5);
  set speechRate(double v) => _set('speech_rate', v);

  /// Letters: say each one as soon as it is recognised (default, user request 2026-12-17). Off = the old way:
  /// letters collected silently, the spelled word judged (speak / confirm / hold) once spelling ends.
  bool get speakLettersNow => _get('speak_letters_now', true);
  set speakLettersNow(bool v) => _set('speak_letters_now', v);

  /// Partner speech-to-text only on the phone (no online service); needs the offline language pack.
  bool get sttOffline => _get('stt_offline', false);
  set sttOffline(bool v) => _set('stt_offline', v);

  // --- watches -------------------------------------------------------------
  /// Bluetooth id of the last connected right / left watch (reconnected at start).
  String? get watchIdRight => _get<String?>('watch_id_right', null);
  set watchIdRight(String? v) => v == null ? _remove('watch_id_right') : _set('watch_id_right', v);
  String? get watchIdLeft => _get<String?>('watch_id_left', null);
  set watchIdLeft(String? v) => v == null ? _remove('watch_id_left') : _set('watch_id_left', v);

  Future<void> _remove(String key) async {
    await _prefs.remove(key);
    notifyListeners();
  }

  // --- recognition -----------------------------------------------------------
  RecognitionMode get mode => modeFromName(_get<String?>('mode', null) ?? defaults.defaultMode.name);
  set mode(RecognitionMode v) => _set('mode', v.name);

  double get speakThreshold => _get('speak_threshold', defaults.speakThreshold);
  set speakThreshold(double v) => _set('speak_threshold', v);

  double get confirmThreshold => _get('confirm_threshold', defaults.confirmThreshold);
  set confirmThreshold(double v) => _set('confirm_threshold', v);

  double get confirmTimeoutS => _get('confirm_timeout_s', defaults.confirmTimeoutS);
  set confirmTimeoutS(double v) => _set('confirm_timeout_s', v);

  int get maxCandidates => _get('max_candidates', defaults.maxCandidates);
  set maxCandidates(int v) => _set('max_candidates', v);

  Future<void> resetRecognition() async {
    for (final k in ['speak_threshold', 'confirm_threshold', 'confirm_timeout_s', 'max_candidates', 'mode']) {
      await _prefs.remove(k);
    }
    notifyListeners();
  }
}
