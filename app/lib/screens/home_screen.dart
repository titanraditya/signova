import 'package:flutter/material.dart';

import '../state/app_scope.dart';
import '../state/settings.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';
import '../widgets/glove_status_bar.dart';
import 'home_shell.dart';

String greeting(DateTime now) => switch (now.hour) {
  < 11 => 'Selamat pagi',
  < 15 => 'Selamat siang',
  < 18 => 'Selamat sore',
  _ => 'Selamat malam',
};

const _modeName = {RecognitionMode.letter: 'Huruf', RecognitionMode.word: 'Kata', RecognitionMode.auto: 'Otomatis'};

/// Dashboard: hero card, glove status, quick phrases.
class HomeScreen extends StatelessWidget {
  const HomeScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final t = SignovaTokens.of(context);
    return SafeArea(
      bottom: false,
      child: ListenableBuilder(
        listenable: Listenable.merge([app.glove, app.settings, app.phrases]),
        builder: (context, _) {
          final ready = app.glove.status == GloveStatus.connected;
          return ListView(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, tabBarClearance),
            children: [
              Padding(
                padding: const EdgeInsets.fromLTRB(0, 12, 0, 18),
                child: Row(
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            greeting(DateTime.now()),
                            style: TextStyle(color: t.muted, fontWeight: FontWeight.w600, fontSize: 13),
                          ),
                          const Padding(
                            padding: EdgeInsets.only(top: 4),
                            child: SignovaLogo(height: 44, slogan: false),
                          ),
                        ],
                      ),
                    ),
                    NeuIconButton(
                      icon: Icons.settings_outlined,
                      tooltip: 'Pengaturan',
                      onPressed: () => HomeShell.goTo(context, Tabs.more),
                    ),
                  ],
                ),
              ),
              _HeroCard(ready: ready),
              const SizedBox(height: 18),
              Row(
                children: [
                  Expanded(child: _GloveTile(right: true, glove: app.glove)),
                  const SizedBox(width: 14),
                  Expanded(child: _GloveTile(right: false, glove: app.glove)),
                ],
              ),
              if (!ready) ...[
                const SizedBox(height: 16),
                _Alert(
                  title: 'Wristband belum tersambung',
                  body: 'Ketuk untuk menghubungkan, atau coba dulu dengan perangkat tiruan.',
                  onTap: () => openGloveScreen(context),
                ),
              ],
              SectionTitle('Frasa cepat', action: 'Semua', onAction: () => HomeShell.goTo(context, Tabs.board)),
              SizedBox(
                height: 56,
                child: ListView.separated(
                  scrollDirection: Axis.horizontal,
                  clipBehavior: Clip.none,
                  itemCount: app.phrases.items.length.clamp(0, 8),
                  separatorBuilder: (_, _) => const SizedBox(width: 10),
                  itemBuilder: (context, i) {
                    final p = app.phrases.items[i];
                    return NeuBox(
                      small: true,
                      radius: 18,
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                      onTap: () => app.speaker.speak(p),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(Icons.volume_up_rounded, size: 16, color: t.blue),
                          const SizedBox(width: 6),
                          Text(
                            p,
                            style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13.5, color: t.ink),
                          ),
                        ],
                      ),
                    );
                  },
                ),
              ),
              const SectionTitle('Pengenalan'),
              NeuBox(
                child: Column(
                  children: [
                    _InfoLine(label: 'Mode', value: _modeName[app.settings.mode]!),
                    _InfoLine(
                      label: 'Langsung diucapkan',
                      value: 'min. ${(app.settings.speakThreshold * 100).round()}%',
                    ),
                    _InfoLine(label: 'Tanya dulu', value: 'min. ${(app.settings.confirmThreshold * 100).round()}%'),
                    const _InfoLine(label: 'Kosakata', value: '63 kata · 26 huruf', last: true),
                  ],
                ),
              ),
            ],
          );
        },
      ),
    );
  }
}

class _HeroCard extends StatelessWidget {
  const _HeroCard({required this.ready});

  final bool ready;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(Radii.lg),
        border: t.outline,
        gradient: t.highContrast
            ? null
            : const LinearGradient(
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
                colors: [Colors.white, Color(0xFFE7EFFB)],
              ),
        color: t.highContrast ? t.paper : null,
        boxShadow: [...t.aura, ...t.raise],
      ),
      child: Stack(
        children: [
          if (!t.highContrast)
            Positioned(
              right: -70,
              top: -60,
              child: Container(
                width: 260,
                height: 260,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  gradient: RadialGradient(colors: [t.cyan.withValues(alpha: 0.35), t.cyan.withValues(alpha: 0)]),
                ),
              ),
            ),
          Positioned(
            right: -18,
            bottom: -22,
            child: Icon(
              Icons.sign_language_rounded,
              size: 150,
              color: t.blue.withValues(alpha: t.highContrast ? 0.15 : 0.13),
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(22),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                MonoChip('BISINDO · wristband', dot: t.cyan),
                const SizedBox(height: 14),
                Text(
                  ready ? 'Siap menerjemahkan' : 'Mulai percakapan',
                  style: TextStyle(fontSize: 22, fontWeight: FontWeight.w800, letterSpacing: -0.5, color: t.ink),
                ),
                const SizedBox(height: 6),
                ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 220),
                  child: Text(
                    ready
                        ? 'Berisyaratlah, Signova mengubahnya menjadi teks dan suara.'
                        : 'Hubungkan wristband, lalu isyarat Anda diubah menjadi teks dan suara.',
                    style: TextStyle(fontSize: 13, color: t.ink2, fontWeight: FontWeight.w600, height: 1.4),
                  ),
                ),
                const SizedBox(height: 18),
                ready
                    ? GradientButton(
                        key: const Key('home_start'),
                        label: 'Mulai bicara',
                        icon: Icons.arrow_forward_rounded,
                        onPressed: () => HomeShell.goTo(context, Tabs.talk),
                      )
                    : GradientButton(
                        key: const Key('home_connect'),
                        label: 'Hubungkan wristband',
                        icon: Icons.bluetooth_rounded,
                        onPressed: () => openGloveScreen(context),
                      ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _GloveTile extends StatelessWidget {
  const _GloveTile({required this.right, required this.glove});

  final bool right;
  final GloveState glove;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final hub = glove.source == GloveSource.glove ? glove.hub : null;
    // real watches: each tile follows its own watch; replay / mock device: both hands follow the source
    final watch = hub == null ? null : (right ? hub.right : hub.left);
    final connected = watch != null ? watch.streaming : glove.status == GloveStatus.connected;
    final calibrated = watch != null ? watch.ready : glove.calibrated;
    final connecting = watch != null ? watch.wanted && !watch.streaming : glove.status == GloveStatus.connecting;
    final color = hub == null
        ? gloveStatusLabel(glove, t).$1
        : connected
        ? (calibrated ? t.ok : t.warn)
        : connecting
        ? t.warn
        : const Color(0xFFE5484D);
    final battery = watch?.batteryPercent;
    final active = connected || right;
    return NeuBox(
      padding: const EdgeInsets.all(16),
      onTap: () => openGloveScreen(context),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                width: 40,
                height: 40,
                decoration: BoxDecoration(
                  color: (active ? t.blue : t.muted).withValues(alpha: 0.10),
                  borderRadius: BorderRadius.circular(12),
                ),
                child: Transform.flip(
                  flipX: !right,
                  child: Icon(Icons.back_hand_rounded, color: active ? t.blue : t.muted, size: 22),
                ),
              ),
              Expanded(
                child: battery == null
                    ? const SizedBox.shrink()
                    : Align(
                        alignment: Alignment.centerRight,
                        child: FittedBox(fit: BoxFit.scaleDown, child: BatteryBadge(percent: battery)),
                      ),
              ),
              const SizedBox(width: 8),
              Icon(Icons.circle, size: 10, color: color),
            ],
          ),
          const SizedBox(height: 12),
          Text(
            right ? 'Wristband kanan' : 'Wristband kiri',
            style: TextStyle(fontWeight: FontWeight.w800, fontSize: 15, color: active ? t.ink : t.muted),
          ),
          const SizedBox(height: 2),
          Text(
            connected
                ? (calibrated ? 'Tersambung · terkalibrasi' : 'Tersambung')
                : connecting
                ? 'Menyambung…'
                : 'Belum tersambung',
            style: TextStyle(fontSize: 12, color: t.muted, fontWeight: FontWeight.w600),
          ),
        ],
      ),
    );
  }
}

class _Alert extends StatelessWidget {
  const _Alert({required this.title, required this.body, this.onTap});

  final String title, body;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return GestureDetector(
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: t.warn.withValues(alpha: 0.09),
          borderRadius: BorderRadius.circular(18),
          border: Border.all(color: t.warn.withValues(alpha: t.highContrast ? 1 : 0.28)),
        ),
        child: Row(
          children: [
            Container(
              width: 30,
              height: 30,
              decoration: BoxDecoration(color: t.warn, borderRadius: BorderRadius.circular(10)),
              child: const Icon(Icons.priority_high_rounded, color: Colors.white, size: 18),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title,
                    style: TextStyle(fontWeight: FontWeight.w800, fontSize: 13.5, color: t.ink),
                  ),
                  Text(
                    body,
                    style: TextStyle(fontSize: 12, color: t.ink2, fontWeight: FontWeight.w500),
                  ),
                ],
              ),
            ),
            Icon(Icons.chevron_right_rounded, color: t.muted),
          ],
        ),
      ),
    );
  }
}

class _InfoLine extends StatelessWidget {
  const _InfoLine({required this.label, required this.value, this.last = false});

  final String label, value;
  final bool last;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(vertical: 10),
      decoration: BoxDecoration(
        border: last ? null : Border(bottom: BorderSide(color: t.line)),
      ),
      child: Row(
        children: [
          Expanded(
            child: Text(
              label,
              style: TextStyle(fontSize: 13.5, color: t.ink2, fontWeight: FontWeight.w600),
            ),
          ),
          Text(
            value,
            style: TextStyle(fontFamily: fontMono, fontSize: 12.5, color: t.deep, fontWeight: FontWeight.w600),
          ),
        ],
      ),
    );
  }
}
