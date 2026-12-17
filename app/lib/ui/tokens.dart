import 'package:flutter/material.dart';

/// Signova design tokens (light, soft "raised" surfaces, blue gradient), after the signova-id.web.app demo.
/// A high-contrast variant drops the soft shadows and uses stronger ink.
@immutable
class SignovaTokens extends ThemeExtension<SignovaTokens> {
  const SignovaTokens({
    required this.bg,
    required this.bg2,
    required this.paper,
    required this.ink,
    required this.ink2,
    required this.muted,
    required this.line,
    required this.blue,
    required this.deep,
    required this.cyan,
    required this.ice,
    required this.ok,
    required this.warn,
    required this.hold,
    required this.insetFill,
    required this.raise,
    required this.raiseSm,
    required this.aura,
    required this.highContrast,
  });

  final Color bg, bg2, paper, ink, ink2, muted, line, blue, deep, cyan, ice, ok, warn, hold, insetFill;
  final List<BoxShadow> raise, raiseSm, aura;
  final bool highContrast;

  static const _shade = Color(0x52A0B4D2); // rgba(140,160,200,.32)
  static const _light = Color(0xF2FFFFFF);

  static const soft = SignovaTokens(
    bg: Color(0xFFF0F4FA),
    bg2: Color(0xFFF8FAFD),
    paper: Colors.white,
    ink: Color(0xFF0E162C),
    ink2: Color(0xFF4A5876),
    muted: Color(0xFF8392AE),
    line: Color(0x140E162C),
    blue: Color(0xFF2F7BFF),
    deep: Color(0xFF1646D6),
    cyan: Color(0xFF40D0FF),
    ice: Color(0xFFDDEBFF),
    ok: Color(0xFF19B97A),
    warn: Color(0xFFF5A524),
    hold: Color(0xFF8392AE),
    insetFill: Color(0xFFE6ECF5),
    raise: [
      BoxShadow(color: _shade, offset: Offset(8, 8), blurRadius: 22),
      BoxShadow(color: _light, offset: Offset(-8, -8), blurRadius: 20),
    ],
    raiseSm: [
      BoxShadow(color: _shade, offset: Offset(4, 4), blurRadius: 12),
      BoxShadow(color: _light, offset: Offset(-4, -4), blurRadius: 10),
    ],
    aura: [BoxShadow(color: Color(0x4D2F7BFF), offset: Offset(0, 20), blurRadius: 48, spreadRadius: -12)],
    highContrast: false,
  );

  static const contrast = SignovaTokens(
    bg: Colors.white,
    bg2: Colors.white,
    paper: Colors.white,
    ink: Colors.black,
    ink2: Color(0xFF1B1F2A),
    muted: Color(0xFF3B4252),
    line: Color(0xFF000000),
    blue: Color(0xFF0040C0),
    deep: Color(0xFF002A80),
    cyan: Color(0xFF0040C0),
    ice: Color(0xFFDDE6FF),
    ok: Color(0xFF006B3F),
    warn: Color(0xFF8A5000),
    hold: Color(0xFF3B4252),
    insetFill: Color(0xFFF0F0F0),
    raise: [],
    raiseSm: [],
    aura: [],
    highContrast: true,
  );

  LinearGradient get grad => LinearGradient(
    begin: Alignment.topLeft,
    end: Alignment.bottomRight,
    colors: highContrast ? [deep, deep] : [blue, deep],
  );

  LinearGradient get gradCyan => LinearGradient(
    begin: Alignment.centerLeft,
    end: Alignment.centerRight,
    colors: highContrast ? [deep, deep, deep] : [cyan, blue, deep],
    stops: const [0, 0.55, 1],
  );

  /// Border used instead of shadows in high-contrast mode.
  Border? get outline => highContrast ? Border.all(color: ink, width: 1.5) : null;

  static SignovaTokens of(BuildContext context) => Theme.of(context).extension<SignovaTokens>()!;

  @override
  SignovaTokens copyWith() => this;

  @override
  SignovaTokens lerp(SignovaTokens? other, double t) => t < 0.5 || other == null ? this : other;
}

class Radii {
  static const xl = 36.0, lg = 28.0, md = 20.0, sm = 14.0;
}

const fontSans = 'PlusJakartaSans';
const fontMono = 'JetBrainsMono';

ThemeData buildTheme({required bool highContrast}) {
  final t = highContrast ? SignovaTokens.contrast : SignovaTokens.soft;
  final scheme = ColorScheme.fromSeed(
    seedColor: t.blue,
    primary: t.blue,
    onPrimary: Colors.white,
    secondary: t.deep,
    surface: t.bg,
    onSurface: t.ink,
    error: const Color(0xFFE5484D),
  );
  final base = ThemeData(useMaterial3: true, colorScheme: scheme, fontFamily: fontSans);
  final text = base.textTheme.apply(bodyColor: t.ink, displayColor: t.ink);
  return base.copyWith(
    scaffoldBackgroundColor: t.bg,
    extensions: [t],
    textTheme: text.copyWith(
      headlineLarge: text.headlineLarge?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.8),
      headlineMedium: text.headlineMedium?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.6),
      headlineSmall: text.headlineSmall?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.4),
      titleLarge: text.titleLarge?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.3),
      titleMedium: text.titleMedium?.copyWith(fontWeight: FontWeight.w700),
      titleSmall: text.titleSmall?.copyWith(fontWeight: FontWeight.w700),
      bodyLarge: text.bodyLarge?.copyWith(fontWeight: FontWeight.w500, color: t.ink2),
      bodyMedium: text.bodyMedium?.copyWith(fontWeight: FontWeight.w500, color: t.ink2),
      bodySmall: text.bodySmall?.copyWith(fontWeight: FontWeight.w600, color: t.muted),
      labelLarge: text.labelLarge?.copyWith(fontWeight: FontWeight.w700),
    ),
    sliderTheme: SliderThemeData(
      activeTrackColor: t.blue,
      inactiveTrackColor: t.insetFill,
      thumbColor: t.blue,
      overlayColor: t.blue.withValues(alpha: 0.12),
      activeTickMarkColor: Colors.transparent,
      inactiveTickMarkColor: Colors.transparent,
      thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 10, elevation: 2),
      trackShape: const RoundedRectSliderTrackShape(),
      trackHeight: 6,
    ),
    switchTheme: SwitchThemeData(
      thumbColor: WidgetStatePropertyAll(t.paper),
      trackColor: WidgetStateProperty.resolveWith((s) => s.contains(WidgetState.selected) ? t.blue : t.insetFill),
      trackOutlineColor: WidgetStatePropertyAll(t.highContrast ? t.ink : Colors.transparent),
    ),
    dialogTheme: DialogThemeData(
      backgroundColor: t.bg,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(Radii.lg)),
    ),
    snackBarTheme: SnackBarThemeData(
      behavior: SnackBarBehavior.floating,
      backgroundColor: t.ink,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(Radii.sm)),
    ),
    pageTransitionsTheme: const PageTransitionsTheme(
      builders: {TargetPlatform.android: FadeForwardsPageTransitionsBuilder()},
    ),
  );
}
