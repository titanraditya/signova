import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../data/vocabulary.dart';
import '../state/app_scope.dart';
import '../state/listen_controller.dart';
import '../state/settings.dart';
import '../state/talk_controller.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';
import '../widgets/glove_status_bar.dart';
import 'glove_screen.dart' show ReplayStatus;
import 'home_shell.dart';

const _modeHint = {
  RecognitionMode.letter: 'Mengeja huruf demi huruf',
  RecognitionMode.word: 'Mengenali kata utuh',
  RecognitionMode.auto: 'Huruf dan kata otomatis',
};

/// Conversation screen (spec §3.4): two-way chat, Speak / Confirm / Hold.
class TalkScreen extends StatelessWidget {
  const TalkScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return ListenableBuilder(
      listenable: Listenable.merge([app.talk, app.settings, app.glove, app.listen]),
      builder: (context, _) {
        final talk = app.talk;
        final showSim = app.glove.source == GloveSource.mock || app.settings.developerMode;
        return Stack(
          children: [
            SafeArea(
              bottom: false,
              child: Column(
                children: [
                  PageHeader(
                    title: 'Bicara',
                    subtitle: _modeHint[app.settings.mode],
                    trailing: [
                      const GloveStatusChip(compact: true),
                      const SizedBox(width: 8),
                      NeuIconButton(
                        icon: Icons.delete_sweep_outlined,
                        tooltip: 'Percakapan baru',
                        size: 40,
                        onPressed: talk.entries.isEmpty && talk.spelling.isEmpty ? null : talk.clear,
                      ),
                    ],
                  ),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 20),
                    child: SegControl<RecognitionMode>(
                      key: const Key('mode_selector'),
                      values: RecognitionMode.values,
                      labels: const ['Huruf', 'Kata', 'Otomatis'],
                      selected: app.settings.mode,
                      onChanged: (m) => app.settings.mode = m,
                    ),
                  ),
                  if (app.glove.player != null)
                    Padding(
                      padding: const EdgeInsets.fromLTRB(20, 10, 20, 0),
                      child: InsetBox(
                        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: [
                            ReplayStatus(player: app.glove.player!),
                            const SizedBox(height: 6),
                            const EngineStatus(),
                          ],
                        ),
                      ),
                    ),
                  const SizedBox(height: 6),
                  Expanded(
                    child: _Chat(talk: talk, gloveReady: app.glove.status == GloveStatus.connected),
                  ),
                  if (showSim) _SimulationTray(talk: talk, vocabulary: app.vocabulary),
                  _ListenStrip(listen: app.listen),
                  _Composer(talk: talk, listen: app.listen),
                  const SizedBox(height: tabBarClearance),
                ],
              ),
            ),
            if (talk.pending != null)
              _ConfirmSheet(
                key: const Key('confirm_card'),
                talk: talk,
                timeout: Duration(milliseconds: (app.settings.confirmTimeoutS * 1000).round()),
              ),
          ],
        );
      },
    );
  }
}

class _Chat extends StatelessWidget {
  const _Chat({required this.talk, required this.gloveReady});

  final TalkController talk;
  final bool gloveReady;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    if (talk.entries.isEmpty && talk.spelling.isEmpty) {
      return Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(32),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const IconOrb(Icons.sign_language_rounded, size: 76),
              const SizedBox(height: 20),
              Text(
                gloveReady ? 'Mulai berisyarat' : 'Wristband belum tersambung',
                style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800, color: t.ink),
              ),
              const SizedBox(height: 6),
              Text(
                gloveReady
                    ? 'Isyarat Anda muncul di kanan, ucapan lawan bicara di kiri.'
                    : 'Hubungkan wristband, atau coba dulu dengan perangkat tiruan.',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 13.5, color: t.muted, fontWeight: FontWeight.w600),
              ),
              if (!gloveReady) ...[
                const SizedBox(height: 18),
                SoftButton(
                  label: 'Hubungkan',
                  icon: Icons.bluetooth_rounded,
                  onPressed: () => openGloveScreen(context),
                ),
              ],
            ],
          ),
        ),
      );
    }
    final items = <Widget>[
      for (final e in talk.entries) _Bubble(entry: e),
      if (talk.spelling.isNotEmpty) _SpellingBubble(talk: talk),
    ];
    return ListView(
      reverse: true,
      padding: const EdgeInsets.fromLTRB(20, 16, 20, 8),
      children: items.reversed.toList(),
    );
  }
}

class _Bubble extends StatelessWidget {
  const _Bubble({required this.entry});

  final TranscriptEntry entry;

  static BorderRadius _radius(bool me) => BorderRadius.only(
    topLeft: const Radius.circular(20),
    topRight: const Radius.circular(20),
    bottomLeft: Radius.circular(me ? 20 : 6),
    bottomRight: Radius.circular(me ? 6 : 20),
  );

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final me = !entry.fromPartner;
    final hold = me && entry.tier == Tier.hold;
    final meta = entry.fromPartner
        ? 'LAWAN BICARA'
        : [
            if (entry.spelled) 'EJAAN',
            switch (entry.tier) {
              Tier.speak => 'DIUCAPKAN',
              Tier.confirm => 'DIKONFIRMASI',
              Tier.hold => 'TIDAK DIUCAPKAN',
            },
            '${(entry.confidence * 100).round()}%',
          ].join(' · ');

    final BoxDecoration deco;
    final Color fg;
    if (hold) {
      deco = BoxDecoration(
        color: t.highContrast ? t.paper : const Color(0xFFE4EAF3),
        borderRadius: _radius(me),
        border: Border.all(color: t.highContrast ? t.ink : const Color(0xFFB9C5D8)),
      );
      fg = t.ink2;
    } else if (me) {
      deco = BoxDecoration(
        gradient: t.grad,
        borderRadius: _radius(me),
        boxShadow: t.highContrast
            ? const []
            : [
                BoxShadow(
                  color: t.blue.withValues(alpha: 0.45),
                  offset: const Offset(0, 10),
                  blurRadius: 22,
                  spreadRadius: -10,
                ),
              ],
      );
      fg = Colors.white;
    } else {
      deco = BoxDecoration(color: t.paper, borderRadius: _radius(me), border: t.outline, boxShadow: t.raiseSm);
      fg = t.ink;
    }

    return Align(
      alignment: me ? Alignment.centerRight : Alignment.centerLeft,
      child: ConstrainedBox(
        constraints: BoxConstraints(maxWidth: MediaQuery.sizeOf(context).width * 0.8),
        child: Container(
          margin: const EdgeInsets.only(bottom: 12),
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 10),
          decoration: deco,
          child: Column(
            crossAxisAlignment: me ? CrossAxisAlignment.end : CrossAxisAlignment.start,
            children: [
              Text(
                entry.text,
                style: TextStyle(
                  color: fg,
                  fontSize: 22,
                  fontWeight: FontWeight.w800,
                  letterSpacing: -0.3,
                  fontStyle: hold ? FontStyle.italic : FontStyle.normal,
                ),
              ),
              const SizedBox(height: 6),
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (entry.spoken) ...[
                    Icon(Icons.volume_up_rounded, size: 13, color: fg.withValues(alpha: 0.85)),
                    const SizedBox(width: 4),
                  ],
                  Flexible(
                    child: Text(
                      meta,
                      style: TextStyle(
                        fontFamily: fontMono,
                        fontSize: 10,
                        fontWeight: FontWeight.w600,
                        letterSpacing: 0.6,
                        color: me && !hold ? Colors.white.withValues(alpha: 0.85) : t.muted,
                      ),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _SpellingBubble extends StatelessWidget {
  const _SpellingBubble({required this.talk});

  final TalkController talk;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final letters = [for (final c in talk.spelling) c.label];
    Widget action(String key, IconData icon, String label, VoidCallback onTap) => TextButton.icon(
      key: Key(key),
      onPressed: onTap,
      icon: Icon(icon, size: 16),
      label: Text(label),
      style: TextButton.styleFrom(
        foregroundColor: t.deep,
        visualDensity: VisualDensity.compact,
        textStyle: const TextStyle(fontFamily: fontSans, fontWeight: FontWeight.w700, fontSize: 12.5),
      ),
    );
    Widget cell(String s, {bool cursor = false}) => Container(
      width: 34,
      height: 40,
      alignment: Alignment.center,
      decoration: BoxDecoration(
        color: cursor ? null : t.paper,
        borderRadius: BorderRadius.circular(10),
        border: cursor ? Border.all(color: t.blue.withValues(alpha: 0.4)) : t.outline,
        boxShadow: cursor ? const [] : t.raiseSm,
      ),
      child: Text(
        s,
        style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: cursor ? t.blue : t.deep),
      ),
    );
    return Align(
      key: const Key('spelling_row'),
      alignment: Alignment.centerRight,
      child: Container(
        margin: const EdgeInsets.only(bottom: 12),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: t.blue.withValues(alpha: 0.06),
          borderRadius: BorderRadius.circular(20),
          border: Border.all(color: t.blue.withValues(alpha: 0.5), width: 1.5),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Text(
              'MENGEJA…',
              style: TextStyle(
                fontFamily: fontMono,
                fontSize: 10,
                fontWeight: FontWeight.w600,
                letterSpacing: 0.6,
                color: t.blue,
              ),
            ),
            const SizedBox(height: 8),
            Wrap(spacing: 6, runSpacing: 6, children: [for (final l in letters) cell(l), cell('_', cursor: true)]),
            const SizedBox(height: 2),
            Wrap(
              alignment: WrapAlignment.end,
              children: [
                action('spell_delete', Icons.backspace_outlined, 'Hapus huruf', talk.removeLastLetter),
                action('spell_done', Icons.check_rounded, 'Selesai', talk.finishSpelling),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

/// Partner speech while it is being heard, or why listening failed.
class _ListenStrip extends StatelessWidget {
  const _ListenStrip({required this.listen});

  final ListenController listen;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final msg = listen.message;
    if (!listen.listening && msg == null) return const SizedBox.shrink();
    final heard = listen.partial.trim();
    return Padding(
      padding: const EdgeInsets.fromLTRB(20, 6, 20, 0),
      child: InsetBox(
        key: const Key('listen_strip'),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        child: Row(
          children: [
            Icon(
              listen.listening ? Icons.graphic_eq_rounded : Icons.info_outline_rounded,
              color: listen.listening ? t.blue : t.warn,
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                listen.listening ? (heard.isEmpty ? 'Mendengarkan lawan bicara…' : heard) : msg!,
                key: const Key('listen_text'),
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  fontSize: heard.isEmpty ? 13.5 : 17,
                  fontWeight: heard.isEmpty ? FontWeight.w600 : FontWeight.w800,
                  color: heard.isEmpty ? t.ink2 : t.ink,
                ),
              ),
            ),
            if (!listen.listening)
              TextButton(
                key: const Key('listen_type'),
                onPressed: () => typePartner(context, listen),
                style: TextButton.styleFrom(
                  foregroundColor: t.deep,
                  textStyle: const TextStyle(fontFamily: fontSans, fontWeight: FontWeight.w700),
                ),
                child: const Text('Ketik'),
              ),
          ],
        ),
      ),
    );
  }
}

/// Type what the partner said (no recogniser, noisy room). Also: long-press "Dengarkan".
Future<void> typePartner(BuildContext context, ListenController listen) async {
  final ctrl = TextEditingController();
  final text = await showDialog<String>(
    context: context,
    builder: (context) => AlertDialog(
      title: const Text('Ucapan lawan bicara'),
      content: TextField(
        key: const Key('partner_field'),
        controller: ctrl,
        autofocus: true,
        textCapitalization: TextCapitalization.sentences,
        onSubmitted: (v) => Navigator.pop(context, v),
      ),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Batal')),
        FilledButton(
          key: const Key('partner_ok'),
          onPressed: () => Navigator.pop(context, ctrl.text),
          child: const Text('Tambahkan'),
        ),
      ],
    ),
  );
  if (text != null) listen.addTyped(text);
}

class _Composer extends StatelessWidget {
  const _Composer({required this.talk, required this.listen});

  final TalkController talk;
  final ListenController listen;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(20, 8, 20, 4),
      child: Row(
        children: [
          NeuIconButton(
            key: const Key('repeat_last'),
            icon: Icons.replay_rounded,
            tooltip: 'Ulang ucapan terakhir',
            onPressed: talk.lastSpoken == null ? null : talk.repeatLast,
          ),
          const SizedBox(width: 12),
          Expanded(
            child: GestureDetector(
              onLongPress: () => typePartner(context, listen),
              child: GradientButton(
                key: const Key('listen_button'),
                label: listen.listening ? 'Selesai' : 'Dengarkan',
                icon: listen.listening ? Icons.stop_rounded : Icons.mic_rounded,
                expand: true,
                height: 56,
                onPressed: listen.state == ListenState.starting ? null : listen.toggle,
              ),
            ),
          ),
          const SizedBox(width: 12),
          NeuIconButton(
            key: const Key('remove_last'),
            icon: Icons.backspace_outlined,
            tooltip: 'Hapus terakhir',
            onPressed: talk.entries.isEmpty && talk.spelling.isEmpty ? null : talk.removeLast,
          ),
        ],
      ),
    );
  }
}

/// Bottom sheet for Confirm: big question, candidate chips, countdown, YA / BUKAN.
class _ConfirmSheet extends StatelessWidget {
  const _ConfirmSheet({super.key, required this.talk, required this.timeout});

  final TalkController talk;
  final Duration timeout;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final p = talk.pending!;
    final c = p.current;
    final cands = p.spelled ? [c] : p.recognition.candidates.take(3).toList();
    final hasNext = !p.spelled && p.index + 1 < p.recognition.candidates.length;
    return Positioned.fill(
      child: ColoredBox(
        color: t.ink.withValues(alpha: 0.18),
        child: Align(
          alignment: Alignment.bottomCenter,
          child: SingleChildScrollView(
            child: Container(
              width: double.infinity,
              padding: const EdgeInsets.fromLTRB(22, 14, 22, 22 + tabBarClearance),
              decoration: BoxDecoration(
                color: t.bg,
                borderRadius: const BorderRadius.vertical(top: Radius.circular(30)),
                border: t.outline,
                boxShadow: [
                  BoxShadow(
                    color: t.deep.withValues(alpha: 0.25),
                    offset: const Offset(0, -16),
                    blurRadius: 40,
                    spreadRadius: -16,
                  ),
                ],
              ),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Center(
                    child: Container(
                      width: 40,
                      height: 4,
                      decoration: BoxDecoration(color: t.line, borderRadius: BorderRadius.circular(2)),
                    ),
                  ),
                  const SizedBox(height: 14),
                  Row(
                    children: [
                      Flexible(
                        child: MonoChip('Perlu konfirmasi', color: t.warn, dot: t.warn),
                      ),
                      const SizedBox(width: 12),
                      const Spacer(),
                      Text(
                        '${(c.confidence * 100).round()}%',
                        style: TextStyle(fontFamily: fontMono, fontWeight: FontWeight.w600, color: t.ink2),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  Text(
                    p.spelled ? 'Apakah ejaan Anda' : 'Apakah maksud Anda',
                    style: TextStyle(fontSize: 13.5, color: t.ink2, fontWeight: FontWeight.w600),
                  ),
                  FittedBox(
                    fit: BoxFit.scaleDown,
                    alignment: Alignment.centerLeft,
                    child: GradientText(
                      '${c.label.toUpperCase()}?',
                      style: const TextStyle(fontSize: 42, fontWeight: FontWeight.w800, letterSpacing: -1.2),
                    ),
                  ),
                  const SizedBox(height: 10),
                  Wrap(
                    spacing: 6,
                    runSpacing: 6,
                    children: [
                      for (final k in cands)
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                          decoration: BoxDecoration(
                            color: identical(k, c) ? t.blue : t.blue.withValues(alpha: 0.07),
                            borderRadius: BorderRadius.circular(10),
                          ),
                          child: Text(
                            '${k.label} ${(k.confidence * 100).round()}%',
                            style: TextStyle(
                              fontFamily: fontMono,
                              fontSize: 11,
                              fontWeight: FontWeight.w600,
                              color: identical(k, c) ? Colors.white : t.ink2,
                            ),
                          ),
                        ),
                    ],
                  ),
                  const SizedBox(height: 14),
                  // time left before the card falls back to Hold; restarts for every candidate
                  TweenAnimationBuilder<double>(
                    key: ValueKey(p.index),
                    tween: Tween(begin: 1, end: 0),
                    duration: timeout,
                    builder: (context, v, _) => ClipRRect(
                      borderRadius: BorderRadius.circular(2),
                      child: LinearProgressIndicator(
                        value: v,
                        minHeight: 4,
                        color: t.blue,
                        backgroundColor: t.insetFill,
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),
                  if (p.spelled) ...[
                    Align(
                      alignment: Alignment.centerLeft,
                      child: TextButton.icon(
                        key: const Key('confirm_edit'),
                        onPressed: () => _editSpelling(context, talk, c.label),
                        icon: const Icon(Icons.edit_rounded, size: 18),
                        label: const Text('Ubah ejaan'),
                        style: TextButton.styleFrom(
                          foregroundColor: t.deep,
                          textStyle: const TextStyle(fontFamily: fontSans, fontWeight: FontWeight.w700),
                        ),
                      ),
                    ),
                    const SizedBox(height: 6),
                  ],
                  Row(
                    children: [
                      Expanded(
                        flex: 10,
                        child: SoftButton(
                          key: const Key('confirm_no'),
                          label: hasNext ? 'Bukan, lain' : 'Bukan',
                          onPressed: talk.confirmNo,
                          expand: true,
                          height: 56,
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        flex: 13,
                        child: GradientButton(
                          key: const Key('confirm_yes'),
                          label: 'Ya, ucapkan',
                          icon: Icons.volume_up_rounded,
                          onPressed: talk.confirmYes,
                          expand: true,
                          height: 56,
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Type the intended word over a misread spelling, then speak it. The timeout stops while typing; a new
/// sign still closes the card (and this dialog).
Future<void> _editSpelling(BuildContext context, TalkController talk, String initial) async {
  final pending = talk.pending;
  final ctrl = TextEditingController(text: initial);
  void closeIfGone() {
    if (!identical(talk.pending, pending) && context.mounted) Navigator.of(context, rootNavigator: true).maybePop();
  }

  talk.keepOpen();
  talk.addListener(closeIfGone);
  final text = await showDialog<String>(
    context: context,
    builder: (context) => AlertDialog(
      title: const Text('Ubah ejaan'),
      content: TextField(
        key: const Key('edit_spelling_field'),
        controller: ctrl,
        autofocus: true,
        textCapitalization: TextCapitalization.characters,
        // the watch says a spelled word letter by letter: only A–Z have a recording
        inputFormatters: [
          FilteringTextInputFormatter.allow(RegExp('[A-Za-z]')),
          TextInputFormatter.withFunction((_, v) => v.copyWith(text: v.text.toUpperCase())),
        ],
        decoration: const InputDecoration(helperText: 'Huruf A–Z saja'),
        onSubmitted: (v) => Navigator.pop(context, v),
      ),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Batal')),
        FilledButton(
          key: const Key('edit_spelling_ok'),
          onPressed: () => Navigator.pop(context, ctrl.text),
          child: const Text('Ucapkan'),
        ),
      ],
    ),
  );
  talk.removeListener(closeIfGone);
  if (text != null && identical(talk.pending, pending)) talk.confirmEdited(text);
}

/// Fake recognitions to try the flow before the recognisers exist (glove tiruan / developer mode).
class _SimulationTray extends StatelessWidget {
  const _SimulationTray({required this.talk, required this.vocabulary});

  final TalkController talk;
  final Vocabulary vocabulary;
  static final _rng = Random();
  static const _partnerLines = ['Mau makan apa?', 'Baik, tunggu sebentar ya.', 'Namamu siapa?', 'Terima kasih!'];

  // without exported model metadata the tray still works with a few placeholder signs
  List<SignEntry> get _words => vocabulary.words.length >= 3
      ? vocabulary.words
      : const [
          SignEntry('Makan', SignKind.word, source: '-'),
          SignEntry('Minum', SignKind.word, source: '-'),
          SignEntry('Saya', SignKind.word, source: '-'),
        ];
  List<SignEntry> get _letters =>
      vocabulary.letters.isNotEmpty ? vocabulary.letters : const [SignEntry('A', SignKind.letter, source: '-')];

  Recognition _word(double top) {
    final pool = List.of(_words)..shuffle(_rng);
    final rest = 1 - top;
    return Recognition(SignKind.word, [
      Candidate(pool[0].label, top),
      Candidate(pool[1].label, rest * 0.6),
      Candidate(pool[2].label, rest * 0.3),
    ]);
  }

  Recognition _letter(double conf) =>
      Recognition(SignKind.letter, [Candidate(_letters[_rng.nextInt(_letters.length)].label, conf)]);

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    Widget chip(String key, String label, VoidCallback onTap) => Padding(
      padding: const EdgeInsets.only(right: 8),
      child: ActionChip(
        key: Key(key),
        label: Text(label),
        onPressed: onTap,
        labelStyle: TextStyle(fontWeight: FontWeight.w700, fontSize: 12, color: t.deep),
        backgroundColor: t.paper,
        side: BorderSide(color: t.blue.withValues(alpha: 0.2)),
        shape: const StadiumBorder(),
        visualDensity: VisualDensity.compact,
      ),
    );
    return Padding(
      padding: const EdgeInsets.only(top: 4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 20),
            child: MonoChip('Simulasi perangkat tiruan', color: t.muted),
          ),
          SizedBox(
            height: 48,
            child: ListView(
              key: const Key('sim_tray'),
              scrollDirection: Axis.horizontal,
              padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 6),
              children: [
                chip('sim_speak', 'Kata yakin', () => talk.submit(_word(0.93))),
                chip('sim_confirm', 'Kata ragu', () => talk.submit(_word(0.71))),
                chip('sim_hold', 'Kata tidak yakin', () => talk.submit(_word(0.42))),
                chip('sim_letter', 'Huruf', () => talk.submit(_letter(0.9))),
                chip('sim_letter_unsure', 'Huruf ragu', () => talk.submit(_letter(0.65))),
                chip('sim_end_spelling', 'Selesai eja', talk.finishSpelling),
                chip(
                  'sim_partner',
                  'Lawan bicara',
                  () => talk.addPartner(_partnerLines[_rng.nextInt(_partnerLines.length)]),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// Jump to this tab from elsewhere.
void goToTalk(BuildContext context) => HomeShell.goTo(context, Tabs.talk);

/// What the recognisers are doing right now ("huruf: diam 60% | kata: gerak 1.2 s").
class EngineStatus extends StatelessWidget {
  const EngineStatus({super.key});

  @override
  Widget build(BuildContext context) {
    final engine = AppScope.of(context).engine;
    final t = SignovaTokens.of(context);
    return ListenableBuilder(
      listenable: engine,
      builder: (context, _) => Text(
        engine.error != null ? 'Model gagal dimuat: ${engine.error}' : engine.status,
        key: const Key('engine_status'),
        maxLines: 2,
        overflow: TextOverflow.ellipsis,
        style: TextStyle(
          fontFamily: fontMono,
          fontSize: 11,
          color: engine.error != null ? const Color(0xFFE5484D) : t.ink2,
        ),
      ),
    );
  }
}
