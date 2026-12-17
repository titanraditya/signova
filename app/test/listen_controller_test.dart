import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/services/listening.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/state/listen_controller.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/state/talk_controller.dart';

class StoppableSpeaker extends FakeSpeaker {
  int stops = 0;
  @override
  Future<void> stop() async => stops++;
}

void main() {
  late AppSettings settings;
  late TalkController talk;
  late FakeListener stt;
  late StoppableSpeaker speaker;
  late ListenController listen;
  late int buzz;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    settings = AppSettings(await SharedPreferences.getInstance(), const RecognitionDefaults());
    speaker = StoppableSpeaker();
    talk = TalkController(settings: settings, speaker: speaker);
    stt = FakeListener();
    buzz = 0;
    listen = ListenController(listener: stt, talk: talk, settings: settings, speaker: speaker, haptic: () => buzz++);
  });

  test('partial words show while listening; the final sentence enters the chat and buzzes', () async {
    await listen.toggle();
    expect(listen.state, ListenState.listening);
    expect(speaker.stops, 1, reason: 'own TTS must not be transcribed');
    expect(stt.lastOffline, isFalse);
    stt.hear('mau makan');
    expect(listen.partial, 'mau makan');
    expect(talk.entries, isEmpty);
    stt.hear('mau makan apa', isFinal: true);
    stt.end();
    expect(talk.entries.single.text, 'Mau makan apa');
    expect(talk.entries.single.fromPartner, isTrue);
    expect(buzz, 1);
    expect(listen.state, ListenState.idle);
    expect(listen.partial, isEmpty);
  });

  test('stopping early keeps what was heard; no vibration when switched off', () async {
    settings.vibrate = false;
    await listen.start();
    stt.hear('tunggu sebentar');
    await listen.toggle(); // stop
    expect(talk.entries.single.text, 'Tunggu sebentar');
    expect(buzz, 0);
    expect(listen.listening, isFalse);
  });

  test('errors become an Indonesian message; nothing heard adds nothing', () async {
    await listen.start();
    stt.end('error_network');
    expect(talk.entries, isEmpty);
    expect(listen.message, contains('internet'));
    await listen.start();
    expect(listen.message, isNull);
    stt.end('error_no_match');
    expect(listen.message, 'Tidak ada ucapan yang dikenali');
    expect(listenErrorText('error_language_unavailable'), contains('offline'));
    expect(listenErrorText(null), isNull);
  });

  test('offline setting is passed to the recogniser', () async {
    settings.sttOffline = true;
    await listen.start();
    expect(stt.lastOffline, isTrue);
  });

  test('no recogniser on the phone: say so, typing still works', () async {
    stt.available = false;
    await listen.start();
    expect(listen.state, ListenState.unavailable);
    expect(listen.message, contains('Ketik'));
    listen.addTyped('  namamu siapa? ');
    listen.addTyped('   ');
    expect(talk.entries.single.text, 'Namamu siapa?');
  });
}
