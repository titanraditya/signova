import 'package:flutter/material.dart';

import '../ml/classifier.dart';
import '../ml/parity.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';

/// Runs the bundled reference inputs through ONNX Runtime on this phone and compares with the
/// probabilities Python produced (assets/models/parity.json). M1 acceptance check.
class ModelCheckScreen extends StatefulWidget {
  const ModelCheckScreen({super.key, this.loader, this.bundle});

  /// Injected in tests; defaults to ONNX Runtime and the app's asset bundle.
  final ClassifierLoader? loader;
  final AssetBundle? bundle;

  @override
  State<ModelCheckScreen> createState() => _ModelCheckScreenState();
}

class _ModelCheckScreenState extends State<ModelCheckScreen> {
  List<ParityResult>? _results;
  bool _running = false;
  Object? _error;

  Future<void> _run() async {
    setState(() {
      _running = true;
      _error = null;
    });
    try {
      final r = await runParity(loader: widget.loader ?? OrtClassifier.load, bundle: widget.bundle);
      if (mounted) setState(() => _results = r);
    } catch (e) {
      if (mounted) setState(() => _error = e);
    } finally {
      if (mounted) setState(() => _running = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final results = _results;
    final allOk = results != null && results.isNotEmpty && results.every((r) => r.ok);
    return Scaffold(
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 32),
          children: [
            PageHeader(
              padding: const EdgeInsets.fromLTRB(0, 12, 0, 14),
              title: 'Cek model',
              subtitle: 'ONNX di HP vs Python',
              leading: NeuIconButton(
                icon: Icons.arrow_back_rounded,
                tooltip: 'Kembali',
                size: 42,
                onPressed: () => Navigator.of(context).maybePop(),
              ),
            ),
            NeuBox(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    'Input acuan dijalankan di HP ini, lalu probabilitasnya dibandingkan dengan hasil Python. '
                    'Lulus jika selisih terbesar < 0,0001 dan kelas teratas sama.',
                    style: TextStyle(fontSize: 13.5, color: t.ink2, fontWeight: FontWeight.w500),
                  ),
                  const SizedBox(height: 14),
                  GradientButton(
                    key: const Key('run_parity'),
                    label: _running ? 'Menjalankan…' : 'Jalankan cek',
                    icon: Icons.play_arrow_rounded,
                    expand: true,
                    onPressed: _running ? null : _run,
                  ),
                ],
              ),
            ),
            if (_error != null) ...[
              const SizedBox(height: 16),
              Text(
                'Gagal: $_error',
                style: const TextStyle(color: Color(0xFFE5484D), fontWeight: FontWeight.w600),
              ),
            ],
            if (results != null) ...[
              SectionTitle(allOk ? 'Semua model sama dengan Python' : 'Hasil'),
              for (final r in results) ...[_ResultCard(result: r), const SizedBox(height: 12)],
            ],
          ],
        ),
      ),
    );
  }
}

class _ResultCard extends StatelessWidget {
  const _ResultCard({required this.result});

  final ParityResult result;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final r = result;
    String ms(Duration d) => '${(d.inMicroseconds / 1000).toStringAsFixed(1)} ms';
    return NeuBox(
      small: true,
      radius: Radii.md,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  r.model,
                  style: TextStyle(fontWeight: FontWeight.w800, color: t.ink, fontSize: 14),
                ),
              ),
              MonoChip(r.ok ? 'lulus' : 'gagal', color: r.ok ? t.ok : const Color(0xFFE5484D), dot: r.ok ? t.ok : null),
            ],
          ),
          const SizedBox(height: 8),
          if (r.error != null)
            Text('${r.error}', style: TextStyle(fontSize: 12, color: t.ink2))
          else
            Text(
              'selisih maks ${r.maxAbsDiff.toStringAsExponential(1)} · kelas teratas ${r.sameTopClass ? 'sama' : 'BEDA'}\n'
              'muat ${ms(r.loadTime)} · jalankan ${r.batch} sampel ${ms(r.runTime)}',
              style: TextStyle(fontFamily: fontMono, fontSize: 11.5, color: t.ink2, height: 1.5),
            ),
        ],
      ),
    );
  }
}
