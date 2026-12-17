import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:speech_to_text/speech_to_text.dart';

/// Speech-to-text for what the conversation partner says (spec §3.4). Abstract so tests can fake it.
abstract class PartnerListener {
  /// Prepare the recogniser (asks for the microphone permission); false if speech recognition is unavailable.
  Future<bool> init();

  /// Listen once. [onText] gets partial results and finally the full text with `isFinal`;
  /// [onDone] fires when the session ends (silence, stop, or error with [error] set).
  Future<void> start({
    required void Function(String text, bool isFinal) onText,
    required void Function(String? error) onDone,
    bool offline = false,
  });

  Future<void> stop();
}

/// Android's speech recogniser through `speech_to_text`, Indonesian. `offline` asks for on-device recognition
/// (needs the Indonesian offline language pack; otherwise it fails with an error instead of going online).
class SttListener implements PartnerListener {
  final _stt = SpeechToText();
  void Function(String? error)? _onDone;
  String? _localeId;
  bool _ended = true;

  void _finish(String? error) {
    if (_ended) return;
    _ended = true;
    _onDone?.call(error);
  }

  @override
  Future<bool> init() async {
    final ok = await _stt.initialize(
      onError: (e) => _finish(e.errorMsg),
      onStatus: (s) {
        if (s == SpeechToText.doneStatus || s == SpeechToText.notListeningStatus) _finish(null);
      },
    );
    if (ok && _localeId == null) {
      try {
        final locales = await _stt.locales();
        _localeId = locales
            .map((l) => l.localeId)
            .firstWhere((id) => id.toLowerCase().replaceAll('-', '_').startsWith('id_'), orElse: () => 'id_ID');
      } catch (e) {
        _localeId = 'id_ID';
      }
    }
    return ok;
  }

  @override
  Future<void> start({
    required void Function(String text, bool isFinal) onText,
    required void Function(String? error) onDone,
    bool offline = false,
  }) async {
    _onDone = onDone;
    _ended = false;
    try {
      await _stt.listen(
        onResult: (r) => onText(r.recognizedWords, r.finalResult),
        listenOptions: SpeechListenOptions(
          localeId: _localeId ?? 'id_ID',
          onDevice: offline,
          partialResults: true,
          cancelOnError: true,
          listenMode: ListenMode.dictation,
          listenFor: const Duration(seconds: 60),
          pauseFor: const Duration(seconds: 4),
        ),
      );
    } catch (e) {
      debugPrint('SttListener: $e');
      _finish('$e');
    }
  }

  @override
  Future<void> stop() => _stt.stop();
}

/// Scripted partner for tests and phones without a recogniser.
class FakeListener implements PartnerListener {
  FakeListener({this.available = true});

  bool available;
  bool listening = false;
  bool? lastOffline;
  void Function(String text, bool isFinal)? _onText;
  void Function(String? error)? _onDone;

  @override
  Future<bool> init() async => available;

  @override
  Future<void> start({
    required void Function(String text, bool isFinal) onText,
    required void Function(String? error) onDone,
    bool offline = false,
  }) async {
    listening = true;
    lastOffline = offline;
    _onText = onText;
    _onDone = onDone;
  }

  /// The partner says something (partial unless [isFinal]).
  void hear(String text, {bool isFinal = false}) => _onText?.call(text, isFinal);

  void end([String? error]) {
    if (!listening) return;
    listening = false;
    _onDone?.call(error);
  }

  @override
  Future<void> stop() async => end();
}
