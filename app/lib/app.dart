import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'screens/home_shell.dart';
import 'screens/onboarding_screen.dart';
import 'state/app_scope.dart';
import 'ui/tokens.dart';

class SignovaApp extends StatelessWidget {
  const SignovaApp({super.key, required this.services});

  final AppServices services;

  @override
  Widget build(BuildContext context) {
    return AppScope(
      services: services,
      child: ListenableBuilder(
        listenable: services.settings,
        builder: (context, _) {
          final s = services.settings;
          return AnnotatedRegion<SystemUiOverlayStyle>(
            value: SystemUiOverlayStyle.dark.copyWith(statusBarColor: Colors.transparent),
            child: MaterialApp(
              title: 'Signova',
              debugShowCheckedModeBanner: false,
              theme: buildTheme(highContrast: s.highContrast),
              builder: (context, child) => MediaQuery(
                data: MediaQuery.of(context).copyWith(textScaler: TextScaler.linear(s.textScale)),
                child: child!,
              ),
              home: s.onboardingDone ? const HomeShell() : const OnboardingScreen(),
            ),
          );
        },
      ),
    );
  }
}
