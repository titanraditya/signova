import 'package:flutter/material.dart';

import '../state/app_scope.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';

class _Intro {
  final IconData icon;
  final String tag, title, body;
  const _Intro(this.icon, this.tag, this.title, this.body);
}

const _intro = [
  _Intro(
    Icons.sign_language_rounded,
    'Isyarat ke suara',
    'Isyarat jadi suara',
    'Signova membaca gerakan tangan dari smart ring & wristband, mengenali huruf dan kata BISINDO, lalu menampilkannya sebagai '
        'teks dan mengucapkannya ke lawan bicara.',
  ),
  _Intro(
    Icons.fact_check_rounded,
    'Ucap · tanya · tahan',
    'Anda yang memegang kendali',
    'Jika sistem yakin, kata langsung diucapkan. Jika ragu, Anda ditanya dulu. Jika tidak yakin, kata hanya '
        'tampil untuk Anda.',
  ),
  _Intro(
    Icons.forum_rounded,
    'Dua arah',
    'Percakapan dua arah',
    'Ucapan lawan bicara tampil sebagai teks. Papan komunikasi berisi frasa cepat yang bisa diketuk kapan saja, '
        'juga tanpa smart ring & wristband.',
  ),
];

class OnboardingScreen extends StatefulWidget {
  const OnboardingScreen({super.key});

  @override
  State<OnboardingScreen> createState() => _OnboardingScreenState();
}

class _OnboardingScreenState extends State<OnboardingScreen> {
  final _pages = PageController();
  int _page = 0;
  bool _consent = false;

  int get _count => _intro.length + 1;

  @override
  void dispose() {
    _pages.dispose();
    super.dispose();
  }

  void _finish() {
    final s = AppScope.of(context).settings;
    s.dataConsent = _consent;
    s.onboardingDone = true;
  }

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final last = _page == _count - 1;
    return Scaffold(
      body: SafeArea(
        child: Column(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 12, 12, 0),
              child: Row(
                children: [
                  const SignovaLogo(height: 40),
                  const Spacer(),
                  TextButton(
                    onPressed: last ? null : () => _pages.jumpToPage(_count - 1),
                    child: Text(
                      'Lewati',
                      style: TextStyle(color: last ? Colors.transparent : t.muted, fontWeight: FontWeight.w700),
                    ),
                  ),
                ],
              ),
            ),
            Expanded(
              child: PageView(
                controller: _pages,
                onPageChanged: (i) => setState(() => _page = i),
                children: [
                  for (final p in _intro)
                    _Page(
                      icon: p.icon,
                      tag: p.tag,
                      title: p.title,
                      child: Text(
                        p.body,
                        textAlign: TextAlign.center,
                        style: TextStyle(fontSize: 15, height: 1.5, color: t.ink2, fontWeight: FontWeight.w500),
                      ),
                    ),
                  _Page(
                    icon: Icons.lock_rounded,
                    tag: 'Privasi',
                    title: 'Data Anda tetap di HP',
                    child: Column(
                      children: [
                        Text(
                          'Semua pengenalan berjalan di HP ini, tanpa internet. Boleh simpan rekaman gerakan saat Anda '
                          'mengoreksi atau berlatih? Rekaman membantu model belajar gaya isyarat Anda dan bisa dihapus kapan saja.',
                          textAlign: TextAlign.center,
                          style: TextStyle(fontSize: 14.5, height: 1.5, color: t.ink2, fontWeight: FontWeight.w500),
                        ),
                        const SizedBox(height: 18),
                        NeuBox(
                          small: true,
                          radius: Radii.md,
                          padding: const EdgeInsets.fromLTRB(16, 6, 8, 6),
                          child: Row(
                            children: [
                              Expanded(
                                child: Text(
                                  'Simpan rekaman untuk personalisasi',
                                  style: TextStyle(fontWeight: FontWeight.w700, color: t.ink),
                                ),
                              ),
                              Switch(
                                key: const Key('consent_switch'),
                                value: _consent,
                                onChanged: (v) => setState(() => _consent = v),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(24, 8, 24, 24),
              child: Row(
                children: [
                  for (var i = 0; i < _count; i++)
                    AnimatedContainer(
                      duration: const Duration(milliseconds: 250),
                      margin: const EdgeInsets.only(right: 6),
                      width: i == _page ? 22 : 8,
                      height: 8,
                      decoration: BoxDecoration(
                        gradient: i == _page ? t.grad : null,
                        color: i == _page ? null : t.insetFill,
                        borderRadius: BorderRadius.circular(4),
                      ),
                    ),
                  const Spacer(),
                  GradientButton(
                    key: const Key('onboarding_next'),
                    label: last ? 'Mulai' : 'Lanjut',
                    icon: Icons.arrow_forward_rounded,
                    onPressed: last
                        ? _finish
                        : () =>
                              _pages.nextPage(duration: const Duration(milliseconds: 300), curve: Curves.easeOutCubic),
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

class _Page extends StatelessWidget {
  const _Page({required this.icon, required this.tag, required this.title, required this.child});

  final IconData icon;
  final String tag, title;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(28),
        child: Column(
          children: [
            Container(
              width: 180,
              height: 180,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: t.bg,
                border: t.outline,
                boxShadow: [...t.aura, ...t.raise],
              ),
              alignment: Alignment.center,
              child: IconOrb(icon, size: 96),
            ),
            const SizedBox(height: 32),
            MonoChip(tag, dot: t.cyan),
            const SizedBox(height: 12),
            Text(
              title,
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 26, fontWeight: FontWeight.w800, letterSpacing: -0.7, color: t.ink),
            ),
            const SizedBox(height: 12),
            child,
          ],
        ),
      ),
    );
  }
}
