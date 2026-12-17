import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/services/watch_audio.dart';

import 'helpers.dart';

class _SlowWatch extends FakeWatchAudio {
  final _calls = <Completer<bool>>[];
  @override
  Future<bool> play(List<int> ids, {bool append = false}) {
    played.add(ids);
    return (_calls..add(Completer<bool>())).last.future;
  }
}

void main() {
  setUpAll(loadTestAssets);

  test('catalogue covers every word, letter and board phrase', () {
    for (final w in [...testVocabulary.words, ...testVocabulary.letters]) {
      expect(testAudio.has(w.label), isTrue, reason: w.label);
    }
    for (final p in testAudio.board) {
      expect(testAudio.idsFor(p), isNotNull, reason: p);
    }
  });

  test('lookup: own file, spelled letter by letter, else none', () {
    final cat = AudioCatalog(const [
      AudioTrack(1, 'Air', AudioKind.word),
      AudioTrack(2, 'Terima kasih', AudioKind.word),
      AudioTrack(101, 'A', AudioKind.letter),
      AudioTrack(102, 'B', AudioKind.letter),
      AudioTrack(208, 'Di mana toilet?', AudioKind.phrase),
    ]);
    expect(cat.idsFor('terima  KASIH'), [2]);
    expect(cat.idsFor('Di mana toilet'), [208]);
    expect(cat.idsFor('AIR'), [1], reason: 'spelled word with its own recording');
    expect(cat.idsFor('BABA'), [102, 101, 102, 101]);
    expect(cat.idsFor('BC'), isNull, reason: 'C has no recording');
    expect(cat.idsFor('Saya mau pesan'), isNull);
  });

  test('watch speaks; phone is the backup', () async {
    final phone = FakeSpeaker();
    final watch = FakeWatchAudio();
    final s = RoutedSpeaker(catalog: testAudio, backup: phone, watch: watch);
    final makan = testAudio.idsFor('Makan')!;

    await s.speak('Makan');
    expect(watch.played, [makan]);
    expect(phone.spoken, isEmpty);
    expect(s.lastRoute.value, SpeechRoute.watch);

    await s.speak('BUDI');
    expect(watch.played.last.length, 4);

    watch.succeeds = false; // DFPlayer error
    await s.speak('Makan');
    expect(phone.spoken, ['Makan']);

    s.watch = const NoWatchAudio(); // watch not connected
    await s.speak('Halo');
    expect(phone.spoken.last, 'Halo');
    expect(s.lastRoute.value, SpeechRoute.phone);
  });

  test('queued speech (letters) is appended on the watch and queued on the phone', () async {
    final phone = FakeSpeaker();
    final watch = FakeWatchAudio();
    final s = RoutedSpeaker(catalog: testAudio, backup: phone, watch: watch);
    await s.speak('A', queue: true);
    await s.speak('Makan');
    expect(watch.appended, [true, false]);
    s.watch = const NoWatchAudio();
    await s.speak('B', queue: true);
    expect((phone.spoken.single, phone.queued.single), ('B', true));
  });

  test('speech replaced by newer speech does not fall back to the phone', () async {
    final phone = FakeSpeaker();
    final watch = _SlowWatch();
    final s = RoutedSpeaker(catalog: testAudio, backup: phone, watch: watch);
    final first = s.speak('BUDI');
    final second = s.speak('Makan');
    watch._calls[0].complete(false); // superseded on the watch
    watch._calls[1].complete(true);
    await Future.wait([first, second]);
    expect(phone.spoken, isEmpty);
  });
}
