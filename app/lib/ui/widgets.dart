import 'package:flutter/material.dart';

import 'tokens.dart';

/// Raised soft surface (card, tile, button background).
class NeuBox extends StatelessWidget {
  const NeuBox({
    super.key,
    required this.child,
    this.padding = const EdgeInsets.all(16),
    this.radius = Radii.lg,
    this.small = false,
    this.color,
    this.gradient,
    this.aura = false,
    this.onTap,
  });

  final Widget child;
  final EdgeInsetsGeometry padding;
  final double radius;
  final bool small, aura;
  final Color? color;
  final Gradient? gradient;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final shape = BorderRadius.circular(radius);
    final box = Container(
      decoration: BoxDecoration(
        color: gradient == null ? (color ?? t.bg) : null,
        gradient: gradient,
        borderRadius: shape,
        border: t.outline,
        boxShadow: [...(aura ? t.aura : const []), ...(small ? t.raiseSm : t.raise)],
      ),
      child: Material(
        type: MaterialType.transparency,
        child: InkWell(
          borderRadius: shape,
          onTap: onTap,
          child: Padding(padding: padding, child: child),
        ),
      ),
    );
    return onTap == null ? box : _PressScale(child: box);
  }
}

/// Sunken surface (segmented control track, search field).
class InsetBox extends StatelessWidget {
  const InsetBox({super.key, required this.child, this.padding = const EdgeInsets.all(4), this.radius = 16});

  final Widget child;
  final EdgeInsetsGeometry padding;
  final double radius;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Container(
      padding: padding,
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(radius),
        border: t.outline,
        gradient: t.highContrast
            ? null
            : LinearGradient(begin: Alignment.topLeft, end: Alignment.bottomRight, colors: [t.insetFill, t.bg2]),
        color: t.highContrast ? t.insetFill : null,
      ),
      child: child,
    );
  }
}

/// Slight shrink while pressed.
class _PressScale extends StatefulWidget {
  const _PressScale({required this.child});

  final Widget child;

  @override
  State<_PressScale> createState() => _PressScaleState();
}

class _PressScaleState extends State<_PressScale> {
  bool _down = false;

  @override
  Widget build(BuildContext context) => Listener(
    onPointerDown: (_) => setState(() => _down = true),
    onPointerUp: (_) => setState(() => _down = false),
    onPointerCancel: (_) => setState(() => _down = false),
    child: AnimatedScale(scale: _down ? 0.97 : 1, duration: const Duration(milliseconds: 120), child: widget.child),
  );
}

/// Pill-shaped segmented control on an inset track (mode selector, tabs).
class SegControl<T> extends StatelessWidget {
  const SegControl({
    super.key,
    required this.values,
    required this.labels,
    required this.selected,
    required this.onChanged,
  });

  final List<T> values;
  final List<String> labels;
  final T selected;
  final ValueChanged<T> onChanged;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return InsetBox(
      child: Row(
        children: [
          for (var i = 0; i < values.length; i++)
            Expanded(
              child: GestureDetector(
                behavior: HitTestBehavior.opaque,
                onTap: () => onChanged(values[i]),
                child: AnimatedContainer(
                  duration: const Duration(milliseconds: 250),
                  curve: Curves.easeOutCubic,
                  padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 4),
                  decoration: BoxDecoration(
                    color: values[i] == selected ? t.paper : Colors.transparent,
                    borderRadius: BorderRadius.circular(12),
                    border: values[i] == selected ? t.outline : null,
                    boxShadow: values[i] == selected ? t.raiseSm : const [],
                  ),
                  child: Text(
                    labels[i],
                    textAlign: TextAlign.center,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 13,
                      color: values[i] == selected ? t.deep : t.ink2,
                    ),
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

/// Primary action: blue gradient pill.
class GradientButton extends StatelessWidget {
  const GradientButton({
    super.key,
    required this.label,
    this.icon,
    this.onPressed,
    this.expand = false,
    this.height = 52,
  });

  final String label;
  final IconData? icon;
  final VoidCallback? onPressed;
  final bool expand;
  final double height;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final enabled = onPressed != null;
    final content = Row(
      mainAxisSize: expand ? MainAxisSize.max : MainAxisSize.min,
      mainAxisAlignment: MainAxisAlignment.center,
      children: [
        Flexible(
          child: Text(
            label,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 15),
          ),
        ),
        if (icon != null) ...[const SizedBox(width: 8), Icon(icon, color: Colors.white, size: 20)],
      ],
    );
    return Opacity(
      opacity: enabled ? 1 : 0.45,
      child: _PressScale(
        child: Container(
          height: height,
          decoration: BoxDecoration(
            gradient: t.grad,
            borderRadius: BorderRadius.circular(999),
            boxShadow: enabled && !t.highContrast
                ? [
                    BoxShadow(
                      color: t.blue.withValues(alpha: 0.5),
                      offset: const Offset(0, 12),
                      blurRadius: 26,
                      spreadRadius: -8,
                    ),
                  ]
                : const [],
          ),
          child: Material(
            type: MaterialType.transparency,
            child: InkWell(
              borderRadius: BorderRadius.circular(999),
              onTap: onPressed,
              child: Padding(padding: const EdgeInsets.symmetric(horizontal: 22), child: content),
            ),
          ),
        ),
      ),
    );
  }
}

/// Secondary action: raised soft pill.
class SoftButton extends StatelessWidget {
  const SoftButton({super.key, required this.label, this.icon, this.onPressed, this.expand = false, this.height = 52});

  final String label;
  final IconData? icon;
  final VoidCallback? onPressed;
  final bool expand;
  final double height;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Opacity(
      opacity: onPressed == null ? 0.45 : 1,
      child: SizedBox(
        height: height,
        child: NeuBox(
          small: true,
          radius: 999,
          padding: const EdgeInsets.symmetric(horizontal: 20),
          onTap: onPressed,
          child: Row(
            mainAxisSize: expand ? MainAxisSize.max : MainAxisSize.min,
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              if (icon != null) ...[Icon(icon, color: t.deep, size: 20), const SizedBox(width: 8)],
              Flexible(
                child: Text(
                  label,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 15, color: t.ink),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Round raised icon button.
class NeuIconButton extends StatelessWidget {
  const NeuIconButton({super.key, required this.icon, this.onPressed, this.tooltip, this.size = 46});

  final IconData icon;
  final VoidCallback? onPressed;
  final String? tooltip;
  final double size;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final btn = Opacity(
      opacity: onPressed == null ? 0.4 : 1,
      child: SizedBox.square(
        dimension: size,
        child: NeuBox(
          small: true,
          radius: size / 2,
          padding: EdgeInsets.zero,
          onTap: onPressed,
          child: Center(
            child: Icon(icon, color: t.ink2, size: size * 0.46),
          ),
        ),
      ),
    );
    return tooltip == null ? btn : Tooltip(message: tooltip!, child: btn);
  }
}

/// Small uppercase monospace label, optionally with a glowing dot.
class MonoChip extends StatelessWidget {
  const MonoChip(this.text, {super.key, this.color, this.dot, this.filled = false});

  final String text;
  final Color? color;
  final Color? dot;
  final bool filled;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    final c = color ?? t.deep;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: filled ? c : c.withValues(alpha: 0.09),
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: c.withValues(alpha: t.highContrast ? 1 : 0.18)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (dot != null) ...[
            Container(
              width: 6,
              height: 6,
              decoration: BoxDecoration(
                color: dot,
                shape: BoxShape.circle,
                boxShadow: [BoxShadow(color: dot!.withValues(alpha: 0.8), blurRadius: 8)],
              ),
            ),
            const SizedBox(width: 6),
          ],
          Flexible(
            child: Text(
              text.toUpperCase(),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontFamily: fontMono,
                fontWeight: FontWeight.w600,
                fontSize: 10.5,
                letterSpacing: 1.0,
                color: filled ? Colors.white : c,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// Screen title block: big bold title, small muted subtitle, trailing widgets.
class PageHeader extends StatelessWidget {
  const PageHeader({
    super.key,
    required this.title,
    this.subtitle,
    this.trailing = const [],
    this.leading,
    this.padding = const EdgeInsets.fromLTRB(20, 12, 20, 14),
  });

  final String title;
  final String? subtitle;
  final List<Widget> trailing;
  final Widget? leading;
  final EdgeInsetsGeometry padding;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Padding(
      padding: padding,
      child: Row(
        children: [
          if (leading != null) ...[leading!, const SizedBox(width: 12)],
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (subtitle != null)
                  Text(
                    subtitle!,
                    style: TextStyle(color: t.muted, fontWeight: FontWeight.w600, fontSize: 13),
                  ),
                Text(
                  title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 26, fontWeight: FontWeight.w800, letterSpacing: -0.8, color: t.ink),
                ),
              ],
            ),
          ),
          ...trailing,
        ],
      ),
    );
  }
}

class SectionTitle extends StatelessWidget {
  const SectionTitle(this.text, {super.key, this.action, this.onAction});

  final String text;
  final String? action;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Padding(
      padding: const EdgeInsets.fromLTRB(4, 20, 4, 10),
      child: Row(
        children: [
          Expanded(
            child: Text(
              text,
              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16, color: t.ink),
            ),
          ),
          if (action != null)
            GestureDetector(
              onTap: onAction,
              child: Text(
                action!,
                style: TextStyle(color: t.blue, fontWeight: FontWeight.w700, fontSize: 13),
              ),
            ),
        ],
      ),
    );
  }
}

/// Text painted with the cyan→blue gradient.
class GradientText extends StatelessWidget {
  const GradientText(this.text, {super.key, required this.style});

  final String text;
  final TextStyle style;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return ShaderMask(
      blendMode: BlendMode.srcIn,
      shaderCallback: (r) => t.gradCyan.createShader(r),
      child: Text(text, style: style),
    );
  }
}

/// Round gradient badge with an icon (feature / empty-state illustration).
class IconOrb extends StatelessWidget {
  const IconOrb(this.icon, {super.key, this.size = 72});

  final IconData icon;
  final double size;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return Container(
      width: size,
      height: size,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        gradient: t.grad,
        boxShadow: t.highContrast
            ? const []
            : [
                BoxShadow(
                  color: t.blue.withValues(alpha: 0.45),
                  offset: const Offset(0, 14),
                  blurRadius: 30,
                  spreadRadius: -8,
                ),
              ],
      ),
      child: Icon(icon, color: Colors.white, size: size * 0.46),
    );
  }
}

/// One settings row: label (+ hint) and a control.
class SettingRow extends StatelessWidget {
  const SettingRow({
    super.key,
    required this.label,
    this.hint,
    this.trailing,
    this.below,
    this.onTap,
    this.last = false,
  });

  final String label;
  final String? hint;
  final Widget? trailing;
  final Widget? below;
  final VoidCallback? onTap;
  final bool last;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return InkWell(
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 4),
        decoration: BoxDecoration(
          border: last ? null : Border(bottom: BorderSide(color: t.line)),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        label,
                        style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14.5, color: t.ink),
                      ),
                      if (hint != null)
                        Padding(
                          padding: const EdgeInsets.only(top: 2),
                          child: Text(
                            hint!,
                            style: TextStyle(fontSize: 12, color: t.muted, fontWeight: FontWeight.w600),
                          ),
                        ),
                    ],
                  ),
                ),
                ?trailing,
              ],
            ),
            ?below,
          ],
        ),
      ),
    );
  }
}


/// The Signova logo (assets/brand, made by tools/make_app_icons.py).
class SignovaLogo extends StatelessWidget {
  const SignovaLogo({super.key, this.height = 44, this.slogan = true});

  final double height;

  /// With the line "Beyond Words, …" under SIGNOVA.
  final bool slogan;

  @override
  Widget build(BuildContext context) => Image.asset(
    slogan ? 'assets/brand/signova_logo.png' : 'assets/brand/signova_logo_noslogan.png',
    height: height,
    fit: BoxFit.contain,
    alignment: Alignment.centerLeft,
    semanticLabel: 'Signova',
    filterQuality: FilterQuality.medium,
  );
}
