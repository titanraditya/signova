import 'package:flutter_tts/flutter_tts.dart';

/// Text-to-speech towards the conversation partner. Abstract so tests can use a fake.
abstract class Speaker {
  /// [queue]: say it after what is still being said (letters while spelling); otherwise replace it.
  Future<void> speak(String text, {bool queue = false});
  Future<void> stop();
  set rate(double value);
}

class TtsSpeaker implements Speaker {
  TtsSpeaker() {
    _tts.setLanguage('id-ID');
    _tts.awaitSpeakCompletion(false);
  }

  final FlutterTts _tts = FlutterTts();

  @override
  set rate(double value) => _tts.setSpeechRate(value);

  @override
  Future<void> speak(String text, {bool queue = false}) async {
    if (text.trim().isEmpty) return;
    await _tts.setQueueMode(queue ? 1 : 0); // Android: 1 = add to the queue, 0 = flush
    await _tts.speak(text);
  }

  @override
  Future<void> stop() async => _tts.stop();
}

/// Records what would be spoken (tests, "try without glove" on devices without TTS).
class FakeSpeaker implements Speaker {
  final List<String> spoken = [];
  final List<bool> queued = [];
  double currentRate = 0.5;

  @override
  set rate(double value) => currentRate = value;

  @override
  Future<void> speak(String text, {bool queue = false}) async {
    spoken.add(text);
    queued.add(queue);
  }

  @override
  Future<void> stop() async {}
}
