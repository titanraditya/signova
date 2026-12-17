import 'package:flutter/material.dart';

import '../screens/glove_screen.dart';
import '../state/app_scope.dart';
import '../ui/tokens.dart';

/// (dot colour, label) of the current glove state.
(Color, String) gloveStatusLabel(GloveState glove, SignovaTokens t) => switch ((glove.status, glove.source)) {
  (GloveStatus.connected, GloveSource.glove) =>
    !glove.calibrated
        ? (t.warn, 'Jam: kalibrasi…')
        : (t.ok, (glove.hub?.twoHands ?? false) ? 'Jam kanan + kiri' : 'Jam kanan'),
  (GloveStatus.connected, GloveSource.replay) => (t.cyan, 'Replay'),
  (GloveStatus.connected, _) => (t.cyan, 'Glove tiruan'),
  (GloveStatus.connecting, _) => (t.warn, 'Menyambung…'),
  _ => (const Color(0xFFE5484D), 'Glove belum tersambung'),
};

String _short(GloveState g) => switch ((g.status, g.source)) {
  (GloveStatus.connected, GloveSource.glove) => (g.hub?.twoHands ?? false) ? 'Jam 2' : 'Jam',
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
        return Tooltip(
          message: text,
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
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}
