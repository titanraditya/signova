import 'package:flutter/material.dart';

import '../data/vocabulary.dart';
import '../state/app_scope.dart';
import '../state/practice.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';

void openPractice(BuildContext context, SignEntry entry) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => PracticeScreen(entry: entry)));

const _sourceLabels = {
  PracticeSource.glove: 'Wristband',
  PracticeSource.demo: 'Contoh',
  PracticeSource.simulation: 'Simulasi',
};

/// "Peragakan" (spec §3.6): sign it, see what the recogniser reads.
class PracticeScreen extends StatefulWidget {
  const PracticeScreen({super.key, required this.entry});

  final SignEntry entry;

  @override
  State<PracticeScreen> createState() => _PracticeScreenState();
}

class _PracticeScreenState extends State<PracticeScreen> {
  PracticeController? _c;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_c != null) return;
    final app = AppScope.of(context);
    _c = PracticeController(
      target: widget.entry,
      engine: app.engine,
      stats: app.practice,
      replay: app.replay,
      gloveFrames: app.glove.source == GloveSource.glove ? app.glove.frames : null,
    )..open();
  }

  @override
  void dispose() {
    _c?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = _c!;
    final t = SignovaTokens.of(context);
    final e = widget.entry;
    return Scaffold(
      body: SafeArea(
        child: ListenableBuilder(
          listenable: Listenable.merge([c, c.stats]),
          builder: (context, _) {
            final (attempts, correct) = c.stats.of(e);
            return ListView(
              padding: const EdgeInsets.fromLTRB(20, 0, 20, 32),
              children: [
                PageHeader(
                  padding: const EdgeInsets.fromLTRB(0, 12, 0, 14),
                  title: 'Latihan',
                  subtitle: e.kind == SignKind.letter ? 'Huruf ${e.label}' : 'Kata ${e.label}',
                  leading: NeuIconButton(
                    icon: Icons.arrow_back_rounded,
                    tooltip: 'Kembali',
                    size: 42,
                    onPressed: () => Navigator.of(context).maybePop(),
                  ),
                ),
                NeuBox(
                  aura: true,
                  padding: const EdgeInsets.symmetric(vertical: 22, horizontal: 16),
                  child: Column(
                    children: [
                      Text(
                        'PERAGAKAN',
                        style: TextStyle(
                          fontFamily: fontMono,
                          fontSize: 11,
                          letterSpacing: 1.2,
                          fontWeight: FontWeight.w600,
                          color: t.muted,
                        ),
                      ),
                      const SizedBox(height: 4),
                      FittedBox(
                        fit: BoxFit.scaleDown,
                        child: GradientText(
                          e.kind == SignKind.letter ? e.label : e.label.toUpperCase(),
                          style: TextStyle(
                            fontSize: e.kind == SignKind.letter ? 72 : 38,
                            fontWeight: FontWeight.w800,
                            letterSpacing: -1,
                          ),
                        ),
                      ),
                      const SizedBox(height: 6),
                      Text(
                        attempts == 0 ? 'Belum pernah dilatih' : '$correct dari $attempts percobaan benar',
                        key: const Key('practice_score'),
                        style: TextStyle(fontWeight: FontWeight.w700, color: t.ink2),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 16),
                if (c.phase != PracticePhase.loading && c.phase != PracticePhase.failed) ...[
                  if (c.sources.length > 1)
                    SegControl<PracticeSource>(
                      key: const Key('practice_source'),
                      values: c.sources,
                      labels: [for (final s in c.sources) _sourceLabels[s]!],
                      selected: c.source,
                      onChanged: c.selectSource,
                    ),
                  const SizedBox(height: 10),
                  Text(
                    switch (c.source) {
                      PracticeSource.glove => 'Tekan Mulai, lalu peragakan isyarat dengan smart ring & wristband dalam 8 detik.',
                      PracticeSource.demo =>
                        'Memutar rekaman contoh isyarat ini (data latih) ke pengenal: begini peragaan yang '
                            'dikenali. Latihan sungguhan memakai smart ring & wristband.',
                      PracticeSource.simulation => 'Tanpa smart ring & wristband: pilih hasil yang ingin dicoba untuk melihat alurnya.',
                    },
                    style: TextStyle(fontSize: 13, color: t.ink2, fontWeight: FontWeight.w500),
                  ),
                  if (e.twoHanded) ...[
                    const SizedBox(height: 8),
                    Text(
                      'Isyarat dua tangan: dengan wristband kanan saja hasilnya bisa meleset.',
                      style: TextStyle(fontSize: 12.5, color: t.warn, fontWeight: FontWeight.w700),
                    ),
                  ],
                  const SizedBox(height: 16),
                ],
                _Status(c: c),
                const SizedBox(height: 16),
                if (c.phase == PracticePhase.waiting && c.source == PracticeSource.simulation)
                  Row(
                    children: [
                      Expanded(
                        child: SoftButton(
                          key: const Key('practice_sim_wrong'),
                          label: 'Terbaca salah',
                          expand: true,
                          onPressed: () => c.simulate(correct: false, wrongLabel: _otherSign(context, e), confidence: 0.64),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: GradientButton(
                          key: const Key('practice_sim_ok'),
                          label: 'Terbaca benar',
                          expand: true,
                          onPressed: () => c.simulate(correct: true, confidence: 0.91),
                        ),
                      ),
                    ],
                  )
                else
                  GradientButton(
                    key: const Key('practice_start'),
                    label: c.phase == PracticePhase.result ? 'Coba lagi' : 'Mulai',
                    icon: Icons.play_arrow_rounded,
                    expand: true,
                    height: 56,
                    onPressed: c.phase == PracticePhase.ready || c.phase == PracticePhase.result ? c.start : null,
                  ),
                if (attempts > 0) ...[
                  const SizedBox(height: 8),
                  Center(
                    child: TextButton(
                      key: const Key('practice_reset'),
                      onPressed: () => c.stats.reset(e),
                      style: TextButton.styleFrom(
                        foregroundColor: t.muted,
                        textStyle: const TextStyle(fontFamily: fontSans, fontWeight: FontWeight.w700),
                      ),
                      child: const Text('Hapus skor'),
                    ),
                  ),
                ],
              ],
            );
          },
        ),
      ),
    );
  }

  /// A plausible wrong reading for the simulation.
  String _otherSign(BuildContext context, SignEntry e) {
    final v = AppScope.of(context).vocabulary;
    final pool = (e.kind == SignKind.letter ? v.letters : v.words).where((x) => x.label != e.label).toList();
    if (pool.isEmpty) return '?';
    return pool[(e.label.hashCode & 0x7fffffff) % pool.length].label;
  }
}

class _Status extends StatelessWidget {
  const _Status({required this.c});

  final PracticeController c;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    Widget box(Widget child, {Color? border}) => Container(
      key: const Key('practice_status'),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: t.paper,
        borderRadius: BorderRadius.circular(Radii.md),
        border: Border.all(color: border ?? t.line, width: border == null ? 1 : 2),
      ),
      child: child,
    );
    TextStyle big(Color color) => TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: color);
    switch (c.phase) {
      case PracticePhase.loading:
        return box(const Center(child: CircularProgressIndicator()));
      case PracticePhase.failed:
        return box(Text(c.status, style: big(t.warn)));
      case PracticePhase.ready:
        return box(
          Text(
            'Tekan Mulai untuk mencoba.',
            style: TextStyle(color: t.ink2, fontWeight: FontWeight.w600),
          ),
        );
      case PracticePhase.waiting:
        return box(
          Row(
            children: [
              const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5)),
              const SizedBox(width: 14),
              Expanded(
                child: Text(
                  c.status,
                  style: TextStyle(color: t.ink2, fontWeight: FontWeight.w700),
                ),
              ),
            ],
          ),
        );
      case PracticePhase.result:
        final r = c.result!;
        final color = r.correct ? t.ok : t.warn;
        return box(
          border: color,
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Icon(r.correct ? Icons.check_circle_rounded : Icons.refresh_rounded, color: color, size: 28),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text(
                      r.label == null
                          ? 'Tidak terbaca, coba lagi'
                          : r.correct
                          ? 'Terbaca: ${r.label}'
                          : 'Terbaca: ${r.label}, coba lagi',
                      key: const Key('practice_result'),
                      style: big(t.ink),
                    ),
                  ),
                  if (r.label != null)
                    Text(
                      '${(r.confidence * 100).round()}%',
                      style: TextStyle(fontFamily: fontMono, fontWeight: FontWeight.w600, color: t.ink2),
                    ),
                ],
              ),
              if (r.candidates.length > 1) ...[
                const SizedBox(height: 10),
                Wrap(
                  spacing: 6,
                  runSpacing: 6,
                  children: [
                    for (final (l, p) in r.candidates)
                      MonoChip('$l ${(p * 100).round()}%', color: l == c.target.label ? t.ok : t.muted),
                  ],
                ),
              ],
            ],
          ),
        );
    }
  }
}
