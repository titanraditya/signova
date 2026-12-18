import 'package:flutter/material.dart';

import '../screens/glove_screen.dart';
import '../state/app_scope.dart';
import '../ui/tokens.dart';
import '../watch/protocol.dart' show batteryLowPercent;

/// (dot colour, label) of the current glove state.
(Color, String) gloveStatusLabel(GloveState glove, SignovaTokens t) => switch ((glove.status, glove.source)) {
  (GloveStatus.connected, GloveSource.glove) =>
    !glove.calibrated
        ? (t.warn, 'Wristband: kalibrasi…')
        : (t.ok, (glove.hub?.twoHands ?? false) ? 'Wristband kanan + kiri' : 'Wristband kanan'),
  (GloveStatus.connected, GloveSource.replay) => (t.cyan, 'Replay'),
  (GloveStatus.connected, _) => (t.cyan, 'Perangkat tiruan'),
  (GloveStatus.connecting, _) => (t.warn, 'Menyambung…'),
  _ => (const Color(0xFFE5484D), 'Wristband belum tersambung'),
};

String _short(GloveState g) => switch ((g.status, g.source)) {
  (GloveStatus.connected, GloveSource.glove) => (g.hub?.twoHands ?? false) ? 'Wristband 2' : 'Wristband',
  (GloveStatus.connected, GloveSource.replay) => 'Replay',
  (GloveStatus.connected, _) => 'Tiruan',
  (GloveStatus.connecting, _) => 'Sambung…',
  _ => 'Belum ada',
};

void openGloveScreen(BuildContext context) =>
    Navigator.of(context).push(MaterialPageRoute(builder: (_) => const GloveScreen()));

/// Status pill shown in page headers; tap → connect / calibrate screen.
class GloveStatusChip extends StatelessWidget {
  const GloveStatusChip({super.key, this.compact = false});

  /// Dot only (narrow headers); the label stays available as tooltip.
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final glove = AppScope.of(context).glove;
    return ListenableBuilder(
      listenable: glove,
      builder: (context, _) {
        final t = SignovaTokens.of(context);
        final (color, text) = gloveStatusLabel(glove, t);
        final pct = glove.batteryPercent;
        return Tooltip(
          message: pct == null ? text : '$text · baterai $pct%${glove.batteryLow ? ' (lemah, segera isi ulang)' : ''}',
          child: GestureDetector(
            key: const Key('glove_chip'),
            onTap: () => openGloveScreen(context),
            child: Container(
              padding: EdgeInsets.symmetric(horizontal: compact ? 10 : 12, vertical: 8),
              decoration: BoxDecoration(
                color: t.paper,
                borderRadius: BorderRadius.circular(999),
                border: t.outline,
                boxShadow: t.raiseSm,
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Container(
                    width: 8,
                    height: 8,
                    decoration: BoxDecoration(
                      color: color,
                      shape: BoxShape.circle,
                      boxShadow: [BoxShadow(color: color.withValues(alpha: 0.7), blurRadius: 8)],
                    ),
                  ),
                  ...[
                    const SizedBox(width: 8),
                    ConstrainedBox(
                      constraints: BoxConstraints(maxWidth: compact ? 72 : 120),
                      child: Text(
                        compact ? _short(glove) : text,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontWeight: FontWeight.w700, fontSize: 12, color: t.ink),
                      ),
                    ),
                  ],
                  if (glove.batteryPercent != null) ...[
                    const SizedBox(width: 8),
                    BatteryBadge(percent: glove.batteryPercent!),
                  ],
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}

/// Battery icon + percent; red with a warning icon at or below [batteryLowPercent].
class BatteryBadge extends StatelessWidget {
  const BatteryBadge({super.key, required this.percent, this.size = 12});

  final int percent;
  final double size;

  static IconData iconFor(int pct) => pct <= batteryLowPercent
      ? Icons.battery_alert_rounded
      : pct >= 90
      ? Icons.battery_full_rounded
      : pct >= 60
      ? Icons.battery_5_bar_rounded
      : pct >= 35
      ? Icons.battery_3_bar_rounded
      : Icons.battery_1_bar_rounded;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final low = percent <= batteryLowPercent;
    final color = low ? const Color(0xFFE5484D) : t.muted;
    return Row(
      key: const Key('battery_badge'),
      mainAxisSize: MainAxisSize.min,
      children: [
        Icon(iconFor(percent), size: size + 3, color: color),
        const SizedBox(width: 2),
        Text(
          '$percent%',
          style: TextStyle(fontFamily: fontMono, fontWeight: FontWeight.w700, fontSize: size - 1, color: color),
        ),
      ],
    );
  }
}
