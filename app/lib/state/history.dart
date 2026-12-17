import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'talk_controller.dart';

/// One conversation (from an empty Talk screen until "Bersihkan percakapan").
class ConversationSession {
  ConversationSession(this.id, this.start, this.entries);

  final String id;
  final DateTime start;
  final List<TranscriptEntry> entries;

  DateTime get end => entries.isEmpty ? start : entries.last.at;
  int get corrections => entries.fold(0, (n, e) => n + e.corrections);
  int get signed => entries.where((e) => !e.fromPartner).length;

  /// Plain text for copying: "Saya: …" / "Lawan bicara: …", held entries marked.
  String toPlainText() => [
    for (final e in entries)
      '${e.fromPartner ? 'Lawan bicara' : 'Saya'}: ${e.text}${e.tier == Tier.hold && !e.fromPartner ? ' (tidak diucapkan)' : ''}',
  ].join('\n');

  Map<String, dynamic> toJson() => {
    'id': id,
    'start': start.millisecondsSinceEpoch,
    'entries': [for (final e in entries) e.toJson()],
  };

  factory ConversationSession.fromJson(Map<String, dynamic> j) => ConversationSession(
    j['id'] as String,
    DateTime.fromMillisecondsSinceEpoch(j['start'] as int),
    [for (final e in j['entries'] as List) TranscriptEntry.fromJson(e as Map<String, dynamic>)],
  );
}

/// Transcript history on this phone only (spec §3.7, §6), newest first. Kept in SharedPreferences as JSON:
/// transcripts are small (a long conversation is a few KB); sensor recordings (M5) go to files instead.
class HistoryStore extends ChangeNotifier {
  HistoryStore(this._prefs) {
    try {
      final raw = _prefs.getString(_key);
      if (raw != null) {
        _sessions.addAll([
          for (final s in jsonDecode(raw) as List) ConversationSession.fromJson(s as Map<String, dynamic>),
        ]);
      }
    } catch (e) {
      debugPrint('HistoryStore: unreadable history dropped ($e)');
    }
  }

  static const _key = 'history_v1';
  static const maxSessions = 100;

  final SharedPreferences _prefs;
  final List<ConversationSession> _sessions = [];

  List<ConversationSession> get sessions => List.unmodifiable(_sessions);

  ConversationSession? byId(String id) {
    for (final s in _sessions) {
      if (s.id == id) return s;
    }
    return null;
  }

  /// Insert or replace (by id); an empty session is removed.
  void save(ConversationSession s) {
    final i = _sessions.indexWhere((x) => x.id == s.id);
    if (s.entries.isEmpty) {
      if (i < 0) return;
      _sessions.removeAt(i);
    } else if (i >= 0) {
      _sessions[i] = s;
    } else {
      _sessions.insert(0, s);
      if (_sessions.length > maxSessions) _sessions.removeRange(maxSessions, _sessions.length);
    }
    _write();
  }

  void delete(String id) {
    _sessions.removeWhere((s) => s.id == id);
    _write();
  }

  void clear() {
    _sessions.clear();
    _write();
  }

  void _write() {
    _prefs.setString(_key, jsonEncode([for (final s in _sessions) s.toJson()]));
    notifyListeners();
  }
}
