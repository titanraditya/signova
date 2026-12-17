import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/state/phrases.dart';
import 'package:signova_app/state/settings.dart';

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  test('settings fall back to config defaults and persist overrides', () async {
    final prefs = await SharedPreferences.getInstance();
    const d = RecognitionDefaults(speakThreshold: 0.9, defaultMode: RecognitionMode.word);
    final s = AppSettings(prefs, d);
    expect(s.speakThreshold, 0.9);
    expect(s.mode, RecognitionMode.word);
    s.speakThreshold = 0.8;
    s.mode = RecognitionMode.letter;
    final again = AppSettings(prefs, d);
    expect(again.speakThreshold, 0.8);
    expect(again.mode, RecognitionMode.letter);
    await again.resetRecognition();
    expect(again.speakThreshold, 0.9);
    expect(again.mode, RecognitionMode.word);
  });

  test('RecognitionDefaults.fromJson', () {
    final d = RecognitionDefaults.fromJson({'speak_threshold': 0.8, 'default_mode': 'letter', 'max_candidates': 2});
    expect(d.speakThreshold, 0.8);
    expect(d.confirmThreshold, 0.6);
    expect(d.defaultMode, RecognitionMode.letter);
    expect(d.maxCandidates, 2);
  });

  test('phrase store keeps only phrases the watch can say', () async {
    const avail = ['Saya Tuli', 'Ya', 'Tidak'];
    SharedPreferences.setMockInitialValues({
      'board_phrases': ['Tidak', 'Saya mau pesan', 'Ya'],
    });
    final prefs = await SharedPreferences.getInstance();
    final p = PhraseStore(prefs, available: avail);
    expect(p.items, ['Tidak', 'Ya'], reason: 'typed phrase of an older version has no recording');
    expect(p.hidden, ['Saya Tuli']);
    await p.add('Halo juga');
    expect(p.items, ['Tidak', 'Ya']);
    await p.add('Saya Tuli');
    await p.move(2, 0);
    expect(PhraseStore(prefs, available: avail).items, ['Saya Tuli', 'Tidak', 'Ya']);
    await p.removeAt(1);
    await p.resetToDefault();
    expect(p.items, avail);
  });
}
