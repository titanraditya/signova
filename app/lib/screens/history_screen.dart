import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../state/app_scope.dart';
import '../state/history.dart';
import '../state/talk_controller.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';

const _months = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des'];

String _two(int n) => n.toString().padLeft(2, '0');
String formatTime(DateTime d) => '${_two(d.hour)}.${_two(d.minute)}';
String formatDay(DateTime d) => '${d.day} ${_months[d.month - 1]} ${d.year}';
String formatDate(DateTime d) => '${formatDay(d)}, ${formatTime(d)}';

void openHistory(BuildContext context) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => const HistoryScreen()));

Widget _backButton(BuildContext context) => NeuIconButton(
  icon: Icons.arrow_back_rounded,
  tooltip: 'Kembali',
  size: 42,
  onPressed: () => Navigator.of(context).maybePop(),
);

Future<bool> _ask(BuildContext context, String title, String body) async =>
    await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(title),
        content: Text(body),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('Batal')),
          FilledButton(
            key: const Key('confirm_delete'),
            onPressed: () => Navigator.pop(context, true),
            child: const Text('Hapus'),
          ),
        ],
      ),
    ) ??
    false;

/// Saved conversations (spec §3.7), newest first.
class HistoryScreen extends StatelessWidget {
  const HistoryScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final store = app.history;
    final t = SignovaTokens.of(context);
    if (store == null) return const Scaffold(body: Center(child: Text('Riwayat tidak aktif')));
    return Scaffold(
      body: SafeArea(
        child: ListenableBuilder(
          listenable: store,
          builder: (context, _) {
            final sessions = store.sessions;
            return ListView(
              padding: const EdgeInsets.fromLTRB(20, 0, 20, 32),
              children: [
                PageHeader(
                  padding: const EdgeInsets.fromLTRB(0, 12, 0, 14),
                  title: 'Riwayat',
                  subtitle: '${sessions.length} percakapan, hanya di HP ini',
                  leading: _backButton(context),
                  trailing: [
                    NeuIconButton(
                      key: const Key('history_clear'),
                      icon: Icons.delete_sweep_outlined,
                      tooltip: 'Hapus semua',
                      size: 40,
                      onPressed: sessions.isEmpty
                          ? null
                          : () async {
                              if (await _ask(context, 'Hapus semua riwayat?', 'Semua percakapan tersimpan dihapus.')) {
                                store.clear();
                              }
                            },
                    ),
                  ],
                ),
                if (sessions.isEmpty)
                  Padding(
                    padding: const EdgeInsets.only(top: 60),
                    child: Text(
                      'Belum ada percakapan tersimpan.',
                      textAlign: TextAlign.center,
                      style: TextStyle(color: t.muted, fontWeight: FontWeight.w600),
                    ),
                  ),
                for (final s in sessions)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: SessionCard(
                      session: s,
                      current: s.id == app.talk.sessionId,
                      onTap: () => Navigator.of(
                        context,
                      ).push(MaterialPageRoute(builder: (_) => SessionScreen(sessionId: s.id))),
                    ),
                  ),
              ],
            );
          },
        ),
      ),
    );
  }
}

class SessionCard extends StatelessWidget {
  const SessionCard({super.key, required this.session, this.current = false, this.onTap});

  final ConversationSession session;
  final bool current;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final preview = session.entries.take(4).map((e) => e.text).join(' · ');
    return GestureDetector(
      key: Key('session_${session.id}'),
      onTap: onTap,
      child: NeuBox(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    formatDate(session.start),
                    style: TextStyle(fontWeight: FontWeight.w800, color: t.ink),
                  ),
                ),
                if (current) MonoChip('Sedang berjalan', color: t.blue, dot: t.blue),
              ],
            ),
            const SizedBox(height: 4),
            Text(
              preview,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 13.5, color: t.ink2, fontWeight: FontWeight.w600),
            ),
            const SizedBox(height: 8),
            Text(
              '${session.signed} isyarat · ${session.entries.length - session.signed} balasan · '
              '${session.corrections} koreksi',
              style: TextStyle(fontFamily: fontMono, fontSize: 11, color: t.muted, fontWeight: FontWeight.w600),
            ),
          ],
        ),
      ),
    );
  }
}

/// One saved conversation, read-only.
class SessionScreen extends StatelessWidget {
  const SessionScreen({super.key, required this.sessionId});

  final String sessionId;

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final store = app.history!;
    final t = SignovaTokens.of(context);
    return Scaffold(
      body: SafeArea(
        child: ListenableBuilder(
          listenable: store,
          builder: (context, _) {
            final s = store.byId(sessionId);
            if (s == null) return const SizedBox.shrink();
            return ListView(
              padding: const EdgeInsets.fromLTRB(20, 0, 20, 32),
              children: [
                PageHeader(
                  padding: const EdgeInsets.fromLTRB(0, 12, 0, 14),
                  title: formatDay(s.start),
                  subtitle: 'Pukul ${formatTime(s.start)} · ${s.entries.length} pesan · ${s.corrections} koreksi',
                  leading: _backButton(context),
                  trailing: [
                    NeuIconButton(
                      key: const Key('session_copy'),
                      icon: Icons.copy_rounded,
                      tooltip: 'Salin teks',
                      size: 40,
                      onPressed: () {
                        Clipboard.setData(ClipboardData(text: s.toPlainText()));
                        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Teks disalin')));
                      },
                    ),
                    const SizedBox(width: 8),
                    NeuIconButton(
                      key: const Key('session_delete'),
                      icon: Icons.delete_outline_rounded,
                      tooltip: 'Hapus percakapan',
                      size: 40,
                      onPressed: () async {
                        if (await _ask(context, 'Hapus percakapan ini?', formatDate(s.start)) && context.mounted) {
                          if (s.id == app.talk.sessionId) app.talk.clear();
                          store.delete(s.id);
                          Navigator.of(context).maybePop();
                        }
                      },
                    ),
                  ],
                ),
                for (final e in s.entries) _Line(entry: e),
                if (s.entries.isEmpty) Text('Kosong', style: TextStyle(color: t.muted)),
              ],
            );
          },
        ),
      ),
    );
  }
}

class _Line extends StatelessWidget {
  const _Line({required this.entry});

  final TranscriptEntry entry;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final me = !entry.fromPartner;
    final held = me && entry.tier == Tier.hold;
    final meta = [
      formatTime(entry.at),
      if (!me) 'lawan bicara',
      if (entry.spelled) 'ejaan',
      if (me) switch (entry.tier) {
        Tier.speak => 'diucapkan',
        Tier.confirm => 'dikonfirmasi',
        Tier.hold => 'tidak diucapkan',
      },
      if (entry.corrections > 0) '${entry.corrections} koreksi',
    ].join(' · ');
    return Align(
      alignment: me ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.only(bottom: 10),
        padding: const EdgeInsets.fromLTRB(14, 10, 14, 8),
        constraints: BoxConstraints(maxWidth: MediaQuery.sizeOf(context).width * 0.8),
        decoration: BoxDecoration(
          color: me && !held ? t.blue.withValues(alpha: 0.1) : t.paper,
          borderRadius: BorderRadius.circular(16),
          border: t.outline,
        ),
        child: Column(
          crossAxisAlignment: me ? CrossAxisAlignment.end : CrossAxisAlignment.start,
          children: [
            Text(
              entry.text,
              style: TextStyle(
                fontSize: 18,
                fontWeight: FontWeight.w800,
                color: held ? t.ink2 : t.ink,
                fontStyle: held ? FontStyle.italic : FontStyle.normal,
              ),
            ),
            const SizedBox(height: 4),
            Text(
              meta,
              style: TextStyle(fontFamily: fontMono, fontSize: 10.5, color: t.muted, fontWeight: FontWeight.w600),
            ),
          ],
        ),
      ),
    );
  }
}
