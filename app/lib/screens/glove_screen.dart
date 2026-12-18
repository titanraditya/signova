import 'package:flutter/material.dart';

import '../state/app_scope.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';
import '../sources/replay.dart';
import '../watch/glove_hub.dart';
import '../watch/link.dart';
import '../watch/protocol.dart';
import '../watch/watch_connection.dart';
import '../widgets/glove_status_bar.dart' show BatteryBadge;

const sensorNames = ['Palm', 'Jempol', 'Telunjuk', 'Tengah', 'Manis', 'Kelingking'];

/// Connect + calibrate the watches (spec §3.2, §3.3).
class GloveScreen extends StatelessWidget {
  const GloveScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final glove = AppScope.of(context).glove;
    final hub = glove.hub;
    return Scaffold(
      body: SafeArea(
        child: ListenableBuilder(
          listenable: Listenable.merge([glove, ?hub, AppScope.of(context).engine]),
          builder: (context, _) {
            final t = SignovaTokens.of(context);
            return ListView(
              padding: const EdgeInsets.fromLTRB(20, 0, 20, 32),
              children: [
                PageHeader(
                  padding: const EdgeInsets.fromLTRB(0, 12, 0, 14),
                  title: 'Smart ring & wristband',
                  subtitle: 'Wristband kanan & kiri',
                  leading: NeuIconButton(
                    icon: Icons.arrow_back_rounded,
                    tooltip: 'Kembali',
                    size: 42,
                    onPressed: () => Navigator.of(context).maybePop(),
                  ),
                ),
                if (hub == null)
                  NeuBox(
                    child: Text(
                      'Bluetooth tidak tersedia di build ini.',
                      style: TextStyle(color: t.ink2, fontWeight: FontWeight.w600),
                    ),
                  )
                else ...[
                  _AdapterBanner(hub: hub),
                  _WatchCard(conn: hub.right, title: 'Wristband kanan'),
                  const SizedBox(height: 12),
                  _WatchCard(conn: hub.left, title: 'Wristband kiri'),
                  const SizedBox(height: 16),
                  _ScanCard(hub: hub),
                  if (hub.right.streaming || hub.left.streaming) ...[
                    const SectionTitle('Kalibrasi'),
                    _CalibrationCard(hub: hub),
                  ],
                ],
                const SectionTitle('Tanpa smart ring & wristband'),
                NeuBox(
                  child: SoftButton(
                    key: const Key('use_mock'),
                    label: 'Coba dengan perangkat tiruan',
                    icon: Icons.science_outlined,
                    expand: true,
                    onPressed: glove.source == GloveSource.mock ? null : () => glove.useDemo(GloveSource.mock),
                  ),
                ),
                const SectionTitle('Putar ulang data'),
                const ReplayCard(),
              ],
            );
          },
        ),
      ),
    );
  }
}

String _phaseText(WatchConnection c) => switch (c.phase) {
  WatchPhase.idle => 'Belum tersambung',
  WatchPhase.connecting => 'Menyambung…',
  WatchPhase.starting => 'Memulai…',
  WatchPhase.streaming => c.stream.ready ? 'Tersambung' : 'Tersambung, belum dikalibrasi',
  WatchPhase.reconnecting => 'Menyambung ulang…',
  WatchPhase.failed => 'Gagal',
};

/// Bluetooth off / no permission.
class _AdapterBanner extends StatelessWidget {
  const _AdapterBanner({required this.hub});

  final GloveHub hub;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return StreamBuilder<AdapterState>(
      stream: hub.transport.adapter,
      builder: (context, snap) {
        final s = snap.data;
        if (s == null || s == AdapterState.on || s == AdapterState.unknown) return const SizedBox.shrink();
        final text = switch (s) {
          AdapterState.off => 'Bluetooth HP mati.',
          AdapterState.unauthorized => 'Izin Bluetooth belum diberikan. Izinkan "Perangkat di sekitar" untuk Signova.',
          _ => 'HP ini tidak mendukung Bluetooth LE.',
        };
        return Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: NeuBox(
            key: const Key('adapter_banner'),
            child: Row(
              children: [
                Icon(Icons.bluetooth_disabled_rounded, color: t.warn),
                const SizedBox(width: 12),
                Expanded(
                  child: Text(text, style: TextStyle(color: t.ink, fontWeight: FontWeight.w700)),
                ),
                if (s == AdapterState.off)
                  TextButton(onPressed: hub.transport.turnOn, child: const Text('Nyalakan')),
              ],
            ),
          ),
        );
      },
    );
  }
}

/// One watch: state, sensors, live finger bends.
class _WatchCard extends StatelessWidget {
  const _WatchCard({required this.conn, required this.title});

  final WatchConnection conn;
  final String title;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final c = conn;
    final raw = c.lastRaw;
    final flex = c.stream.flexion();
    final dot = switch (c.phase) {
      WatchPhase.streaming => c.stream.ready ? t.ok : t.warn,
      WatchPhase.connecting || WatchPhase.starting || WatchPhase.reconnecting => t.warn,
      WatchPhase.failed => const Color(0xFFE5484D),
      WatchPhase.idle => t.muted,
    };
    final side = c.side == WatchSide.right ? 'right' : 'left';
    return NeuBox(
      key: Key('watch_$side'),
      aura: c.ready,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Icon(Icons.watch_rounded, color: c.streaming ? t.blue : t.muted, size: 30),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(title, style: TextStyle(fontWeight: FontWeight.w800, fontSize: 17, color: t.ink)),
                    const SizedBox(height: 4),
                    MonoChip(_phaseText(c), color: dot, dot: dot),
                  ],
                ),
              ),
              if (c.wanted || c.phase == WatchPhase.failed)
                TextButton(
                  key: Key('disconnect_$side'),
                  onPressed: c.disconnect,
                  child: Text(c.wanted ? 'Putuskan' : 'Tutup'),
                ),
            ],
          ),
          if (c.error != null) ...[
            const SizedBox(height: 8),
            Text(
              c.error!,
              key: Key('watch_error_$side'),
              style: TextStyle(fontSize: 12.5, color: t.warn, fontWeight: FontWeight.w700),
            ),
          ],
          if (c.batteryPercent != null) ...[
            const SizedBox(height: 10),
            _BatteryLine(percent: c.batteryPercent!, side: side),
          ],
          if (c.streaming && raw != null) ...[
            const SizedBox(height: 10),
            Text(
              [
                '${c.fps.toStringAsFixed(0)} fps',
                'hilang ${c.lost}',
                if (c.hello != null) 'fw ${c.hello!.fw}',
                if (raw.flags & ffGyroBiasOk == 0) 'gyro belum dikalibrasi',
              ].join(' · '),
              style: TextStyle(fontFamily: fontMono, fontSize: 11, color: t.muted),
            ),
            const SizedBox(height: 10),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              children: [
                for (var i = 0; i < 6; i++)
                  _SensorPill(
                    name: sensorNames[i],
                    ok: raw.ok(i),
                    bend: i == 0 || flex == null ? null : flex[i - 1],
                  ),
              ],
            ),
          ],
        ],
      ),
    );
  }
}

class _BatteryLine extends StatelessWidget {
  const _BatteryLine({required this.percent, required this.side});

  final int percent;
  final String side;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final low = percent <= batteryLowPercent;
    final color = low ? const Color(0xFFE5484D) : t.muted;
    return Row(
      key: Key('battery_$side'),
      children: [
        Icon(BatteryBadge.iconFor(percent), size: 18, color: color),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            'Baterai $percent%${low ? ' · lemah, segera isi ulang' : ''}',
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: color),
          ),
        ),
      ],
    );
  }
}

class _SensorPill extends StatelessWidget {
  const _SensorPill({required this.name, required this.ok, this.bend});

  final String name;
  final bool ok;
  final double? bend;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final b = bend;
    final value = !ok
        ? 'mati'
        : b == null || b.isNaN
        ? 'ok'
        : '${b.round()}°';
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: ok ? t.ok.withValues(alpha: 0.1) : const Color(0x22E5484D),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Text(
        '$name $value',
        style: TextStyle(
          fontFamily: fontMono,
          fontSize: 11,
          fontWeight: FontWeight.w600,
          color: ok ? t.ink : const Color(0xFFE5484D),
        ),
      ),
    );
  }
}

/// Search and connect.
class _ScanCard extends StatelessWidget {
  const _ScanCard({required this.hub});

  final GloveHub hub;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final both = hub.right.wanted && hub.left.wanted;
    final others = [for (final w in hub.found) if (w.side != null && !hub.of(w.side!).wanted) w];
    return NeuBox(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            'Nyalakan wristband. Wristband kanan wajib; wristband kiri menambah huruf dua tangan. '
            'Wristband yang pernah tersambung tersambung sendiri saat app dibuka.',
            style: TextStyle(fontSize: 13, color: t.ink2, fontWeight: FontWeight.w500),
          ),
          const SizedBox(height: 14),
          GradientButton(
            key: const Key('scan_watches'),
            label: hub.scanning ? 'Mencari…' : 'Cari & sambungkan wristband',
            icon: Icons.bluetooth_searching_rounded,
            expand: true,
            onPressed: hub.scanning || both ? null : hub.scanAndConnect,
          ),
          if (hub.scanError != null) ...[
            const SizedBox(height: 8),
            Text(hub.scanError!, style: TextStyle(color: t.warn, fontWeight: FontWeight.w700, fontSize: 12.5)),
          ],
          if (!hub.scanning && hub.found.isEmpty && hub.scanError == null && !both && _searched(hub)) ...[
            const SizedBox(height: 8),
            Text(
              'Tidak ada wristband ditemukan. Pastikan wristband menyala dan tidak sedang tersambung ke laptop.',
              style: TextStyle(color: t.muted, fontWeight: FontWeight.w600, fontSize: 12.5),
            ),
          ],
          for (final w in others)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Row(
                children: [
                  Expanded(
                    child: Text(
                      '${w.name}  ${w.rssi} dBm',
                      style: TextStyle(fontFamily: fontMono, fontSize: 12, color: t.ink),
                    ),
                  ),
                  TextButton(onPressed: () => hub.connect(w), child: const Text('Sambung')),
                ],
              ),
            ),
        ],
      ),
    );
  }

  static bool _searched(GloveHub h) => h.searchedOnce;
}

/// Pose calibration (both watches) and gyro calibration.
/// Which letter model recognises the glove: fine-tuned on glove recordings or still the video model.
String? letterModelLabel(String? name) => switch (name) {
  null => null,
  final n when n.endsWith('_glove') => 'Model huruf: hasil latih smart ring & wristband (${n.contains('two26') ? '26 huruf' : '10 huruf satu tangan'})',
  final n => 'Model huruf: dari video, belum dilatih dengan smart ring & wristband (${n.contains('two26') ? '26 huruf' : '10 huruf'})',
};

class _CalibrationCard extends StatelessWidget {
  const _CalibrationCard({required this.hub});

  final GloveHub hub;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final busy = [hub.right, hub.left].any((c) => c.streaming && (c.stream.calibrating || c.stream.calAt != null));
    final msgs = [
      for (final c in [hub.right, hub.left])
        if (c.streaming) '${c.side == WatchSide.right ? 'Kanan' : 'Kiri'}: ${c.stream.message}',
    ];
    return NeuBox(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Container(
                width: 48,
                height: 48,
                decoration: BoxDecoration(
                  color: t.blue.withValues(alpha: 0.08),
                  borderRadius: BorderRadius.circular(14),
                ),
                child: Icon(Icons.front_hand_outlined, color: t.blue),
              ),
              const SizedBox(width: 14),
              Expanded(
                child: Text(
                  'Tangan datar (mis. di meja), telapak ke bawah, jari lurus ke depan, lalu diam sebentar (±1 detik). '
                  'Selama tangan miring atau bergerak, kalibrasi menunggu dan menampilkan alasannya. '
                  'Di wristband kanan: tahan tombol B1.',
                  style: TextStyle(fontSize: 13.5, color: t.ink2, fontWeight: FontWeight.w500),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          for (final m in msgs)
            Text(m, style: TextStyle(fontSize: 12.5, color: t.ink, fontWeight: FontWeight.w700)),
          if (letterModelLabel(AppScope.of(context).engine.letterModelName) case final m?)
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: Text(
                m,
                key: const Key('letter_model'),
                style: TextStyle(fontSize: 12, color: t.ink2, fontWeight: FontWeight.w500),
              ),
            ),
          const SizedBox(height: 12),
          SoftButton(
            key: const Key('calibrate_pose'),
            label: busy ? 'Mengkalibrasi…' : 'Kalibrasi pose',
            icon: Icons.pan_tool_alt_outlined,
            expand: true,
            onPressed: busy ? null : hub.recalibrate,
          ),
          const SizedBox(height: 8),
          TextButton(
            key: const Key('calibrate_gyro'),
            onPressed: () {
              for (final c in [hub.right, hub.left]) {
                if (c.streaming) c.calibrateGyro();
              }
            },
            child: const Text('Kalibrasi gyro (diamkan tangan 1 detik)'),
          ),
        ],
      ),
    );
  }
}

/// Replay bundled virtual-IMU clips as if a glove were streaming (development source, M1).
class ReplayCard extends StatelessWidget {
  const ReplayCard({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final glove = app.glove;
    final t = SignovaTokens.of(context);
    final words = app.replay.of('word').length, letters = app.replay.of('letter').length;
    return ListenableBuilder(
      listenable: glove,
      builder: (context, _) => NeuBox(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              app.replay.entries.isEmpty
                  ? 'Belum ada klip. Jalankan tools/export_app_assets.py lalu build ulang app.'
                  : 'Klip IMU virtual dari video diputar 50 Hz seolah-olah dari smart ring & wristband.',
              style: TextStyle(fontSize: 13.5, color: t.ink2, fontWeight: FontWeight.w500),
            ),
            const SizedBox(height: 14),
            Row(
              children: [
                Expanded(
                  child: SoftButton(
                    key: const Key('replay_word'),
                    label: 'Kata · $words',
                    icon: Icons.play_arrow_rounded,
                    expand: true,
                    onPressed: words == 0 ? null : () => glove.startReplay(app.replay, 'word'),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: SoftButton(
                    key: const Key('replay_letter'),
                    label: 'Huruf · $letters',
                    icon: Icons.play_arrow_rounded,
                    expand: true,
                    onPressed: letters == 0 ? null : () => glove.startReplay(app.replay, 'letter'),
                  ),
                ),
              ],
            ),
            if (glove.player != null) ...[const SizedBox(height: 14), ReplayStatus(player: glove.player!)],
          ],
        ),
      ),
    );
  }
}

/// "▶ Kata WL-BISINDO · Makan · 12,3 s" live line for an active replay.
class ReplayStatus extends StatelessWidget {
  const ReplayStatus({super.key, required this.player});

  final ReplayPlayer player;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return ListenableBuilder(
      listenable: player,
      builder: (context, _) => Row(
        children: [
          Icon(player.playing ? Icons.graphic_eq_rounded : Icons.pause_rounded, color: t.blue, size: 18),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              '${player.title} · ${player.currentLabel ?? 'jeda'}',
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontWeight: FontWeight.w700, color: t.ink, fontSize: 13),
            ),
          ),
          Text(
            '${player.position.toStringAsFixed(1)} / ${player.stream.duration.toStringAsFixed(0)} s',
            style: TextStyle(fontFamily: fontMono, fontSize: 11.5, color: t.muted),
          ),
        ],
      ),
    );
  }
}
