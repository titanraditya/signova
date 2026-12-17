import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import '../services/listening.dart';
import '../services/speech.dart';
import 'settings.dart';
import 'talk_controller.dart';

enum ListenState { idle, starting, listening, unavailable }

/// Indonesian message for an Android recogniser error code (null = say nothing).
String? listenErrorText(String? code) {
  if (code == null) return null;
  final c = code.toLowerCase();
  if (c.contains('no_match') || c.contains('speech_timeout')) return 'Tidak ada ucapan yang dikenali';
  if (c.contains('network') || c.contains('server')) {
    return 'Pengenal suara butuh internet (atau pasang bahasa Indonesia offline)';
  }
  if (c.contains('language')) return 'Bahasa Indonesia offline belum terpasang di HP ini';
  if (c.contains('permission')) return 'Izin mikrofon ditolak';
  if (c.contains('busy')) return 'Pengenal suara sedang dipakai, coba lagi';
  return 'Pengenal suara gagal ($code)';
}

/// "Dengarkan": partner speech → text in the conversation (spec §3.4). One listening session per tap;
/// the recogniser ends it after a pause, or the user taps again.
class ListenController extends ChangeNotifier {
  ListenController({
    required this.listener,
    required this.talk,
    required this.settings,
    required this.speaker,
    void Function()? haptic,
  }) : _haptic = haptic ?? (() => HapticFeedback.vibrate());

  final PartnerListener listener;
  final TalkController talk;
  final AppSettings settings;
  final Speaker speaker;
  final void Function() _haptic;

  ListenState state = ListenState.idle;

  /// Words heard so far in this session (partial result).
  String partial = '';

  /// Last problem, shown under the button until the next session.
  String? message;
  bool _initialised = false;
  bool _delivered = false;

  bool get listening => state == ListenState.listening || state == ListenState.starting;

  Future<void> toggle() => listening ? stop() : start();

  Future<void> start() async {
    if (listening) return;
    message = null;
    partial = '';
    _delivered = false;
    state = ListenState.starting;
    notifyListeners();
    if (!_initialised) {
      _initialised = await listener.init();
      if (!_initialised) {
        state = ListenState.unavailable;
        message = 'Pengenal suara tidak tersedia di HP ini. Ketik ucapan lawan bicara.';
        notifyListeners();
        return;
      }
    }
    // our own text-to-speech must not be transcribed as the partner
    await speaker.stop();
    state = ListenState.listening;
    notifyListeners();
    await listener.start(onText: _onText, onDone: _onDone, offline: settings.sttOffline);
  }

  Future<void> stop() async {
    if (!listening) return;
    await listener.stop();
  }

  void _onText(String text, bool isFinal) {
    partial = text;
    if (isFinal) _deliver();
    notifyListeners();
  }

  void _onDone(String? error) {
    // a session cut short keeps what was heard
    if (!_delivered && partial.trim().isNotEmpty) {
      _deliver();
    } else if (!_delivered) {
      message = listenErrorText(error);
    }
    state = ListenState.idle;
    partial = '';
    notifyListeners();
  }

  void _deliver() {
    if (_delivered || partial.trim().isEmpty) return;
    _delivered = true;
    talk.addPartner(_sentence(partial));
    if (settings.vibrate) _haptic();
  }

  /// Typed instead of spoken (no recogniser, noisy room).
  void addTyped(String text) {
    if (text.trim().isEmpty) return;
    talk.addPartner(_sentence(text));
  }

  static String _sentence(String s) {
    final t = s.trim();
    return t.isEmpty ? t : t[0].toUpperCase() + t.substring(1);
  }
}
