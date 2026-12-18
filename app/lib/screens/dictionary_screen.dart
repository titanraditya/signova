import 'package:flutter/material.dart';

import '../data/vocabulary.dart';
import '../state/app_scope.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';
import '../widgets/glove_status_bar.dart';
import 'home_shell.dart';
import 'practice_screen.dart';

/// Signs the models know, with search and practice (spec §3.6). Reference videos: decision §9.5 still open.
class DictionaryScreen extends StatefulWidget {
  const DictionaryScreen({super.key});

  @override
  State<DictionaryScreen> createState() => _DictionaryScreenState();
}

class _DictionaryScreenState extends State<DictionaryScreen> {
  String _query = '';
  SignKind _kind = SignKind.word;

  bool _match(SignEntry e) => e.label.toLowerCase().contains(_query.trim().toLowerCase());

  void _open(SignEntry e) => Navigator.of(context).push(MaterialPageRoute(builder: (_) => SignDetailScreen(entry: e)));

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final vocab = AppScope.of(context).vocabulary;
    final words = vocab.words, letters = vocab.letters;
    final list = (_kind == SignKind.word ? words : letters).where(_match).toList();
    return SafeArea(
      bottom: false,
      child: Column(
        children: [
          const PageHeader(
            title: 'Kamus',
            subtitle: 'Isyarat yang dikenali Signova',
            trailing: [GloveStatusChip(compact: true)],
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 20),
            child: Column(
              children: [
                SegControl<SignKind>(
                  values: const [SignKind.word, SignKind.letter],
                  labels: ['Kata · ${words.length}', 'Huruf · ${letters.length}'],
                  selected: _kind,
                  onChanged: (k) => setState(() => _kind = k),
                ),
                const SizedBox(height: 12),
                InsetBox(
                  padding: const EdgeInsets.symmetric(horizontal: 14),
                  child: TextField(
                    key: const Key('dictionary_search'),
                    style: TextStyle(fontWeight: FontWeight.w600, color: t.ink),
                    decoration: InputDecoration(
                      icon: Icon(Icons.search_rounded, color: t.muted),
                      hintText: 'Cari ${_kind == SignKind.word ? 'kata' : 'huruf'}',
                      hintStyle: TextStyle(color: t.muted, fontWeight: FontWeight.w600),
                      border: InputBorder.none,
                    ),
                    onChanged: (v) => setState(() => _query = v),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 8),
          Expanded(
            child: list.isEmpty
                ? Center(
                    child: Text(
                      'Tidak ditemukan',
                      style: TextStyle(color: t.muted, fontWeight: FontWeight.w600),
                    ),
                  )
                : _kind == SignKind.letter
                ? GridView.builder(
                    padding: const EdgeInsets.fromLTRB(20, 12, 20, tabBarClearance),
                    gridDelegate: const SliverGridDelegateWithMaxCrossAxisExtent(
                      maxCrossAxisExtent: 90,
                      mainAxisSpacing: 14,
                      crossAxisSpacing: 14,
                    ),
                    itemCount: list.length,
                    itemBuilder: (context, i) => _LetterTile(entry: list[i], onTap: () => _open(list[i])),
                  )
                : ListView.separated(
                    padding: const EdgeInsets.fromLTRB(20, 12, 20, tabBarClearance),
                    itemCount: list.length,
                    separatorBuilder: (_, _) => const SizedBox(height: 10),
                    itemBuilder: (context, i) => _WordRow(entry: list[i], onTap: () => _open(list[i])),
                  ),
          ),
        ],
      ),
    );
  }
}

class _WordRow extends StatelessWidget {
  const _WordRow({required this.entry, required this.onTap});

  final SignEntry entry;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return NeuBox(
      small: true,
      radius: Radii.md,
      padding: const EdgeInsets.fromLTRB(16, 12, 10, 12),
      onTap: onTap,
      child: Row(
        children: [
          Container(
            width: 38,
            height: 38,
            alignment: Alignment.center,
            decoration: BoxDecoration(color: t.blue.withValues(alpha: 0.08), borderRadius: BorderRadius.circular(12)),
            child: Text(
              entry.label[0],
              style: TextStyle(fontWeight: FontWeight.w800, color: t.deep, fontSize: 16),
            ),
          ),
          const SizedBox(width: 14),
          Expanded(
            child: Text(
              entry.label,
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 15.5, color: t.ink),
            ),
          ),
          if (entry.twoHanded) MonoChip('2 tangan', color: t.warn),
          Icon(Icons.chevron_right_rounded, color: t.muted),
        ],
      ),
    );
  }
}

class _LetterTile extends StatelessWidget {
  const _LetterTile({required this.entry, required this.onTap});

  final SignEntry entry;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return NeuBox(
      radius: Radii.md,
      padding: EdgeInsets.zero,
      onTap: onTap,
      child: Stack(
        children: [
          Center(
            child: Text(
              entry.label,
              style: TextStyle(fontSize: 30, fontWeight: FontWeight.w800, color: t.deep),
            ),
          ),
          Positioned(
            right: 8,
            top: 8,
            child: Container(
              width: 7,
              height: 7,
              decoration: BoxDecoration(shape: BoxShape.circle, color: entry.twoHanded ? t.warn : t.ok),
            ),
          ),
        ],
      ),
    );
  }
}

class SignDetailScreen extends StatelessWidget {
  const SignDetailScreen({super.key, required this.entry});

  final SignEntry entry;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    Widget info(IconData icon, String title, String body) => Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: NeuBox(
        small: true,
        radius: Radii.md,
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(icon, color: t.blue),
            const SizedBox(width: 14),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title,
                    style: TextStyle(fontWeight: FontWeight.w800, color: t.ink),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    body,
                    style: TextStyle(fontSize: 13, color: t.ink2, fontWeight: FontWeight.w500),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
    return Scaffold(
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.fromLTRB(0, 0, 0, 24),
          children: [
            PageHeader(
              title: entry.label,
              subtitle: entry.kind == SignKind.word ? 'Kata' : 'Huruf',
              leading: NeuIconButton(
                icon: Icons.arrow_back_rounded,
                tooltip: 'Kembali',
                size: 42,
                onPressed: () => Navigator.of(context).maybePop(),
              ),
            ),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 20),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  AspectRatio(
                    aspectRatio: 4 / 3,
                    child: Container(
                      decoration: BoxDecoration(
                        borderRadius: BorderRadius.circular(Radii.lg),
                        gradient: t.highContrast
                            ? null
                            : const LinearGradient(
                                begin: Alignment.topLeft,
                                end: Alignment.bottomRight,
                                colors: [Colors.white, Color(0xFFE2ECFB)],
                              ),
                        color: t.highContrast ? t.paper : null,
                        border: t.outline,
                        boxShadow: [...t.aura, ...t.raise],
                      ),
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          GradientText(
                            entry.kind == SignKind.letter ? entry.label : entry.label.toUpperCase(),
                            style: TextStyle(
                              fontSize: entry.kind == SignKind.letter ? 96 : 36,
                              fontWeight: FontWeight.w800,
                              letterSpacing: -1,
                            ),
                          ),
                          const SizedBox(height: 8),
                          MonoChip('Video acuan menyusul', color: t.muted),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(height: 20),
                  info(
                    entry.twoHanded ? Icons.sign_language_rounded : Icons.back_hand_rounded,
                    entry.twoHanded ? 'Dua tangan' : 'Satu tangan (kanan)',
                    entry.twoHanded ? 'Dikenali paling baik setelah wristband kiri tersedia.' : 'Cukup dengan wristband kanan.',
                  ),
                  info(Icons.dataset_outlined, 'Dipelajari dari', entry.source),
                  info(
                    Icons.public_rounded,
                    'Varian daerah',
                    'Bentuk isyarat bisa berbeda antar daerah. Model mengikuti bentuk di data latihnya.',
                  ),
                  ListenableBuilder(
                    listenable: AppScope.of(context).practice,
                    builder: (context, _) {
                      final (attempts, correct) = AppScope.of(context).practice.of(entry);
                      return info(
                        Icons.emoji_events_outlined,
                        'Latihan',
                        attempts == 0 ? 'Belum pernah dilatih' : '$correct dari $attempts percobaan benar',
                      );
                    },
                  ),
                  const SizedBox(height: 8),
                  GradientButton(
                    key: const Key('open_practice'),
                    label: 'Latihan',
                    icon: Icons.fitness_center_rounded,
                    expand: true,
                    onPressed: () => openPractice(context, entry),
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}
