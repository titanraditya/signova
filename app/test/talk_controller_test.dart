import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/state/talk_controller.dart';

Recognition word(List<(String, double)> c) => Recognition(SignKind.word, [for (final (l, p) in c) Candidate(l, p)]);
Recognition letter(String l, double p) => Recognition(SignKind.letter, [Candidate(l, p)]);

void main() {
  late AppSettings settings;
  late FakeSpeaker speaker;
  late TalkController talk;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    settings = AppSettings(await SharedPreferences.getInstance(), const RecognitionDefaults());
    speaker = FakeSpeaker();
    talk = TalkController(settings: settings, speaker: speaker);
  });

  test('decideTier boundaries', () {
    expect(decideTier(0.85, speak: 0.85, confirm: 0.6), Tier.speak);
    expect(decideTier(0.849, speak: 0.85, confirm: 0.6), Tier.confirm);
    expect(decideTier(0.60, speak: 0.85, confirm: 0.6), Tier.confirm);
    expect(decideTier(0.59, speak: 0.85, confirm: 0.6), Tier.hold);
  });

  test('confident word is spoken immediately', () {
    talk.submit(word([('Makan', 0.93), ('Minum', 0.05)]));
    expect(speaker.spoken, ['Makan']);
    expect(talk.entries.single.spoken, isTrue);
    expect(talk.pending, isNull);
  });

  test('candidates are ranked regardless of input order', () {
    final r = word([('Minum', 0.2), ('Makan', 0.7)]);
    expect(r.top.label, 'Makan');
  });

  test('medium word asks; YES speaks it', () {
    talk.submit(word([('Makan', 0.71), ('Minum', 0.2)]));
    expect(speaker.spoken, isEmpty);
    expect(talk.pending!.current.label, 'Makan');
    talk.confirmYes();
    expect(speaker.spoken, ['Makan']);
    expect(talk.pending, isNull);
  });

  test('NO walks the candidates, then holds after max_candidates', () {
    settings.maxCandidates = 2;
    talk.submit(word([('Makan', 0.71), ('Minum', 0.2), ('Mandi', 0.05)]));
    talk.confirmNo();
    expect(talk.pending!.current.label, 'Minum');
    talk.confirmNo();
    expect(talk.pending, isNull);
    expect(talk.entries.single.tier, Tier.hold);
    expect(talk.entries.single.text, 'Makan');
    expect(speaker.spoken, isEmpty);
  });

  test('NO then YES speaks the second candidate', () {
    talk.submit(word([('Makan', 0.71), ('Minum', 0.2)]));
    talk.confirmNo();
    talk.confirmYes();
    expect(speaker.spoken, ['Minum']);
  });

  test('low word is held, not spoken', () {
    talk.submit(word([('Teman', 0.42)]));
    expect(speaker.spoken, isEmpty);
    expect(talk.entries.single.tier, Tier.hold);
  });

  test('confirmation times out into hold', () {
    fakeAsync((async) {
      talk.submit(word([('Makan', 0.71)]));
      async.elapse(const Duration(milliseconds: 3900));
      expect(talk.pending, isNotNull);
      async.elapse(const Duration(milliseconds: 200));
      expect(talk.pending, isNull);
      expect(talk.entries.single.tier, Tier.hold);
    });
  });

  test('a new sign while the card is open holds it (user moved on)', () {
    settings.speakLettersNow = false;
    talk.submit(word([('Makan', 0.71)]));
    talk.submit(word([('Minum', 0.65)]));
    expect(talk.entries.single.text, 'Makan');
    expect(talk.entries.single.tier, Tier.hold);
    expect(talk.pending!.current.label, 'Minum');
    talk.submit(letter('A', 0.95));
    expect(talk.entries.last.text, 'Minum');
    expect(talk.pending, isNull);
    expect(talk.spelling.single.label, 'A');
    expect(speaker.spoken, isEmpty);
  });

  test('corrections are counted: BUKAN presses and an edited spelling', () {
    settings.speakLettersNow = false;
    talk.submit(word([('Makan', 0.71), ('Minum', 0.2)]));
    talk.confirmNo();
    talk.confirmYes();
    expect(talk.entries.single.corrections, 1);
    talk.submit(letter('B', 0.95));
    talk.submit(letter('O', 0.65));
    talk.finishSpelling();
    expect(talk.pending!.spelled, isTrue);
    talk.confirmEdited(' BUDI ');
    expect(speaker.spoken, ['Minum', 'BUDI']);
    expect(talk.entries.last.text, 'BUDI');
    expect(talk.entries.last.corrections, 1);
    expect(talk.entries.last.spelled, isTrue);
  });

  test('keepOpen stops the timeout and reports a touch', () {
    fakeAsync((async) {
      var touches = 0;
      talk.onUserAction = () => touches++;
      talk.submit(word([('Makan', 0.71)]));
      talk.keepOpen();
      async.elapse(const Duration(seconds: 30));
      expect(talk.pending, isNotNull);
      talk.confirmEdited('Makan');
      expect(talk.entries.single.corrections, 0);
      expect(touches, 2);
    });
  });

  test('removeLastLetter only touches the spelling', () {
    talk.submit(word([('Saya', 0.9)]));
    talk.submit(letter('A', 0.95));
    talk.submit(letter('B', 0.95));
    talk.removeLastLetter();
    talk.removeLastLetter();
    talk.removeLastLetter();
    expect(talk.spelling, isEmpty);
    expect(talk.entries.length, 1);
  });

  test('wait mode: letters are collected, not spoken; the word is judged once', () {
    settings.speakLettersNow = false;
    for (final l in 'BUDI'.split('')) {
      talk.submit(letter(l, 0.95));
    }
    expect(speaker.spoken, isEmpty);
    expect(talk.spelling.map((c) => c.label).join(), 'BUDI');
    talk.finishSpelling();
    expect(speaker.spoken, ['BUDI']);
    expect(talk.entries.single.spelled, isTrue);
    expect(talk.spelling, isEmpty);
  });

  test('wait mode: one unsure letter makes the spelled word ask; NO holds it', () {
    settings.speakLettersNow = false;
    talk.submit(letter('B', 0.95));
    talk.submit(letter('U', 0.65));
    talk.finishSpelling();
    expect(talk.pending!.current.label, 'BU');
    talk.confirmNo();
    expect(talk.pending, isNull);
    expect(talk.entries.single.tier, Tier.hold);
  });

  test('wait mode: a word ends the spelling first', () {
    settings.speakLettersNow = false;
    talk.submit(letter('A', 0.95));
    talk.submit(letter('B', 0.95));
    talk.submit(word([('Saya', 0.9)]));
    expect(speaker.spoken, ['AB', 'Saya']);
  });

  // ---- default: every letter is spoken as soon as it is recognised (user request 2026-12-17)
  test('letters are spoken one by one; the finished word is recorded, not spoken again', () {
    expect(settings.speakLettersNow, isTrue, reason: 'default');
    for (final l in 'BUDI'.split('')) {
      talk.submit(letter(l, 0.95));
    }
    expect(speaker.spoken, ['B', 'U', 'D', 'I']);
    expect(talk.spelling.map((c) => c.label).join(), 'BUDI');
    expect(speaker.queued, [true, true, true, true], reason: 'letters queue, a fast next letter must not cut one off');
    expect(talk.pending, isNull, reason: 'no card per letter');
    talk.finishSpelling();
    expect(speaker.spoken, ['B', 'U', 'D', 'I'], reason: 'the word was already said letter by letter');
    expect(talk.pending, isNull);
    final e = talk.entries.single;
    expect((e.text, e.spelled, e.spoken, e.tier), ('BUDI', true, true, Tier.speak));
    expect(talk.lastSpoken, 'BUDI');
  });

  test('a medium letter is spoken, an unsure one only shown; the word is then held', () {
    talk.submit(letter('B', 0.95));
    talk.submit(letter('U', 0.65));
    talk.submit(letter('D', 0.40));
    expect(speaker.spoken, ['B', 'U']);
    expect(talk.spelling.map((c) => c.label).join(), 'BUD');
    talk.finishSpelling();
    expect(talk.pending, isNull);
    expect((talk.entries.single.text, talk.entries.single.tier), ('BUD', Tier.hold));
    expect(talk.entries.single.spoken, isFalse);
  });

  test('a word ends the spelling without repeating it', () {
    talk.submit(letter('A', 0.95));
    talk.submit(letter('B', 0.95));
    talk.submit(word([('Saya', 0.9)]));
    expect(speaker.spoken, ['A', 'B', 'Saya']);
    expect(speaker.queued, [true, true, false], reason: 'a word replaces what is still playing');
    expect(talk.entries.map((e) => e.text), ['AB', 'Saya']);
  });

  test('a letter while a word card is open holds the card and is spoken', () {
    talk.submit(word([('Makan', 0.71)]));
    talk.submit(letter('A', 0.95));
    expect(talk.pending, isNull);
    expect(talk.entries.single.tier, Tier.hold);
    expect(speaker.spoken, ['A']);
  });

  test('thresholds follow the settings', () {
    settings.speakThreshold = 0.7;
    talk.submit(word([('Makan', 0.71)]));
    expect(speaker.spoken, ['Makan']);
  });

  test('repeat, remove, clear', () {
    talk.submit(word([('Saya', 0.9)]));
    talk.submit(word([('Teman', 0.3)]));
    expect(talk.lastSpoken, 'Saya');
    talk.repeatLast();
    expect(speaker.spoken, ['Saya', 'Saya']);
    talk.removeLast();
    expect(talk.entries.length, 1);
    talk.clear();
    expect(talk.entries, isEmpty);
    expect(talk.lastSpoken, isNull);
  });
}
