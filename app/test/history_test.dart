import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:signova_app/data/vocabulary.dart';
import 'package:signova_app/services/speech.dart';
import 'package:signova_app/state/history.dart';
import 'package:signova_app/state/settings.dart';
import 'package:signova_app/state/talk_controller.dart';

Recognition word(String l, double p) => Recognition(SignKind.word, [Candidate(l, p)]);

void main() {
  late SharedPreferences prefs;
  late AppSettings settings;
  late HistoryStore history;
  late TalkController talk;
  var now = DateTime(2026, 12, 8, 9, 30);

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    prefs = await SharedPreferences.getInstance();
    settings = AppSettings(prefs, const RecognitionDefaults());
    history = HistoryStore(prefs);
    now = DateTime(2026, 12, 8, 9, 30);
    talk = TalkController(settings: settings, speaker: FakeSpeaker(), history: history, clock: () => now);
  });

  test('nothing is saved until the first entry', () {
    expect(history.sessions, isEmpty);
    expect(talk.sessionId, isNull);
  });

  test('the conversation is saved as it grows and survives a restart', () {
    talk.submit(word('Saya', 0.9));
    now = now.add(const Duration(minutes: 1));
    talk.addPartner('Mau makan apa?');
    talk.submit(word('Makan', 0.7));
    talk.confirmNo(); // single candidate: NO holds it
    expect(history.sessions.single.entries.length, 3);

    final reloaded = HistoryStore(prefs).sessions.single;
    expect(reloaded.id, talk.sessionId);
    expect(reloaded.start, DateTime(2026, 12, 8, 9, 30));
    expect(reloaded.end, DateTime(2026, 12, 8, 9, 31));
    expect([for (final e in reloaded.entries) e.text], ['Saya', 'Mau makan apa?', 'Makan']);
    expect(reloaded.entries[0].spoken, isTrue);
    expect(reloaded.entries[1].fromPartner, isTrue);
    expect(reloaded.entries[2].tier, Tier.hold);
    expect(reloaded.corrections, 1);
    expect(reloaded.signed, 2);
    expect(reloaded.toPlainText(), 'Saya: Saya\nLawan bicara: Mau makan apa?\nSaya: Makan (tidak diucapkan)');
  });

  test('a new conversation starts a new session; the old one is kept', () {
    talk.submit(word('Saya', 0.9));
    final first = talk.sessionId;
    talk.clear();
    now = now.add(const Duration(hours: 1));
    talk.submit(word('Teman', 0.9));
    expect(talk.sessionId, isNot(first));
    expect([for (final s in history.sessions) s.entries.single.text], ['Teman', 'Saya']); // newest first
  });

  test('removing every entry removes the session; delete and clear', () {
    talk.submit(word('Saya', 0.9));
    talk.removeLast();
    expect(history.sessions, isEmpty);
    talk.submit(word('Saya', 0.9));
    talk.clear();
    talk.submit(word('Teman', 0.9));
    history.delete(history.sessions.last.id);
    expect(history.sessions.single.entries.single.text, 'Teman');
    history.clear();
    expect(HistoryStore(prefs).sessions, isEmpty);
  });

  test('oldest sessions beyond the limit are dropped; unreadable data is ignored', () {
    for (var i = 0; i < HistoryStore.maxSessions + 5; i++) {
      history.save(
        ConversationSession('$i', DateTime(2026), [TranscriptEntry('x$i', Tier.speak, 1, at: DateTime(2026))]),
      );
    }
    expect(history.sessions.length, HistoryStore.maxSessions);
    expect(history.sessions.first.id, '${HistoryStore.maxSessions + 4}');
    prefs.setString('history_v1', '{broken');
    expect(HistoryStore(prefs).sessions, isEmpty);
  });
}
