/// Speech through the right watch's DFPlayer, with the phone's TTS as backup.
///
/// The watch plays only pre-recorded files `MP3/NNNN.mp3`; [AudioCatalog] says which number says which
/// text (`assets/config/audio_catalog.json`, made by `tools/audio_catalog.py`, same list as the SD card).
library;

import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'speech.dart';

enum AudioKind { word, letter, phrase }

class AudioTrack {
  final int id;
  final String text;
  final AudioKind kind;
  const AudioTrack(this.id, this.text, this.kind);
}

class AudioCatalog {
  AudioCatalog(List<AudioTrack> tracks, {this.board = const []})
    : tracks = List.unmodifiable(tracks),
      _byKey = {for (final t in tracks) normalize(t.text): t},
      _letters = {
        for (final t in tracks)
          if (t.kind == AudioKind.letter) t.text.toUpperCase(): t.id,
      };

  static const asset = 'assets/config/audio_catalog.json';
  static final empty = AudioCatalog(const []);

  final List<AudioTrack> tracks;

  /// Board phrases in display order (each has a file).
  final List<String> board;
  final Map<String, AudioTrack> _byKey;
  final Map<String, int> _letters;

  factory AudioCatalog.fromJson(Map<String, dynamic> j) => AudioCatalog(
    [
      for (final t in j['tracks'] as List)
        AudioTrack(
          (t['id'] as num).toInt(),
          t['text'] as String,
          AudioKind.values.byName(t['kind'] as String),
        ),
    ],
    board: [for (final p in j['board'] as List) p as String],
  );

  static Future<AudioCatalog> load([AssetBundle? bundle]) async =>
      AudioCatalog.fromJson(jsonDecode(await (bundle ?? rootBundle).loadString(asset)) as Map<String, dynamic>);

  /// Lookup key, identical to `normalize` in tools/audio_catalog.py.
  static String normalize(String text) =>
      text.toLowerCase().replaceAll(RegExp(r'[?!.,]'), '').trim().split(RegExp(r'\s+')).join(' ');

  bool has(String text) => _byKey.containsKey(normalize(text));

  /// Files that say [text]: its own file if it has one, else letter by letter for a spelled word
  /// (letters only), else null (the watch cannot say it).
  List<int>? idsFor(String text) {
    final t = _byKey[normalize(text)];
    if (t != null) return [t.id];
    final s = text.trim().toUpperCase();
    if (s.isEmpty || !RegExp(r'^[A-Z]+$').hasMatch(s)) return null;
    final ids = [for (final c in s.split('')) _letters[c]];
    return ids.contains(null) ? null : ids.cast<int>();
  }
}

/// The watch's speaker. Implemented over BLE (AUDIO_PLAY / AUDIO events) once the glove is connected (M5).
abstract class WatchAudio {
  /// A watch with a DFPlayer is connected and ready.
  bool get available;

  /// Play the files one after another. A new call replaces what is still playing, or with [append] plays
  /// after it. Completes with false if the watch could not play them (error, disconnected, superseded).
  Future<bool> play(List<int> ids, {bool append = false});

  Future<void> stop();
}

/// No watch (yet): everything goes to the phone.
class NoWatchAudio implements WatchAudio {
  const NoWatchAudio();
  @override
  bool get available => false;
  @override
  Future<bool> play(List<int> ids, {bool append = false}) async => false;
  @override
  Future<void> stop() async {}
}

/// Records what the watch was asked to play (tests, mock glove).
class FakeWatchAudio implements WatchAudio {
  FakeWatchAudio({this.available = true, this.succeeds = true});
  @override
  bool available;
  bool succeeds;
  final List<List<int>> played = [];
  final List<bool> appended = [];
  int stops = 0;
  @override
  Future<bool> play(List<int> ids, {bool append = false}) async {
    played.add(ids);
    appended.add(append);
    return succeeds;
  }

  @override
  Future<void> stop() async => stops++;
}

enum SpeechRoute { watch, phone }

/// Says text on the watch when it can, otherwise (no watch, not in the catalogue, playback failed)
/// on the phone.
class RoutedSpeaker implements Speaker {
  RoutedSpeaker({required this.catalog, required this.backup, this.watch = const NoWatchAudio()});

  final AudioCatalog catalog;
  final Speaker backup;

  /// Swapped when the glove connects / disconnects.
  WatchAudio watch;

  /// Where the last text went (for the screen).
  final ValueNotifier<SpeechRoute?> lastRoute = ValueNotifier(null);
  int _seq = 0;

  @override
  set rate(double value) => backup.rate = value;

  @override
  Future<void> speak(String text, {bool queue = false}) async {
    if (text.trim().isEmpty) return;
    final seq = ++_seq;
    final ids = catalog.idsFor(text);
    if (ids != null && watch.available) {
      lastRoute.value = SpeechRoute.watch;
      if (await watch.play(ids, append: queue)) return;
      // replaced by newer speech: that one is being said, not this one
      if (seq != _seq) return;
    }
    lastRoute.value = SpeechRoute.phone;
    await backup.speak(text, queue: queue);
  }

  @override
  Future<void> stop() async {
    _seq++;
    await watch.stop();
    await backup.stop();
  }
}
