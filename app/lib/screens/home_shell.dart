import 'dart:ui';

import 'package:flutter/material.dart';

import '../ui/tokens.dart';
import 'board_screen.dart';
import 'dictionary_screen.dart';
import 'home_screen.dart';
import 'more_screen.dart';
import 'talk_screen.dart';

class _Tab {
  final IconData icon, activeIcon;
  final String label;
  const _Tab(this.icon, this.activeIcon, this.label);
}

const _tabs = [
  _Tab(Icons.home_outlined, Icons.home_rounded, 'Beranda'),
  _Tab(Icons.forum_outlined, Icons.forum_rounded, 'Bicara'),
  _Tab(Icons.grid_view_outlined, Icons.grid_view_rounded, 'Papan'),
  _Tab(Icons.menu_book_outlined, Icons.menu_book_rounded, 'Kamus'),
  _Tab(Icons.more_horiz, Icons.more_horiz, 'Lainnya'),
];

/// Tab indices, for [HomeShell.goTo].
class Tabs {
  static const home = 0, talk = 1, board = 2, dictionary = 3, more = 4;
}

/// Bottom-padding every tab page needs so content clears the floating tab bar.
const tabBarClearance = 96.0;

class HomeShell extends StatefulWidget {
  const HomeShell({super.key});

  /// Switch tab from anywhere below the shell.
  static void goTo(BuildContext context, int index) =>
      context.findAncestorStateOfType<_HomeShellState>()?._select(index);

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _index = Tabs.home;

  void _select(int i) => setState(() => _index = i);

  static const _screens = [HomeScreen(), TalkScreen(), BoardScreen(), DictionaryScreen(), MoreScreen()];

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      extendBody: true,
      body: IndexedStack(index: _index, children: _screens),
      bottomNavigationBar: _GlassTabBar(index: _index, onSelect: _select),
    );
  }
}

class _GlassTabBar extends StatelessWidget {
  const _GlassTabBar({required this.index, required this.onSelect});

  final int index;
  final ValueChanged<int> onSelect;

  @override
  Widget build(BuildContext context) {
    final t = SignovaTokens.of(context);
    return SafeArea(
      minimum: const EdgeInsets.fromLTRB(14, 0, 14, 14),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(26),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 18, sigmaY: 18),
          child: Container(
            padding: const EdgeInsets.all(6),
            decoration: BoxDecoration(
              color: t.highContrast ? t.paper : Colors.white.withValues(alpha: 0.78),
              borderRadius: BorderRadius.circular(26),
              border: t.outline ?? Border.all(color: Colors.white),
            ),
            child: Row(
              children: [
                for (var i = 0; i < _tabs.length; i++)
                  Expanded(
                    child: Semantics(
                      selected: i == index,
                      button: true,
                      child: GestureDetector(
                        behavior: HitTestBehavior.opaque,
                        onTap: () => onSelect(i),
                        child: AnimatedContainer(
                          duration: const Duration(milliseconds: 250),
                          padding: const EdgeInsets.symmetric(vertical: 7),
                          decoration: BoxDecoration(
                            color: i == index ? t.blue.withValues(alpha: 0.10) : Colors.transparent,
                            borderRadius: BorderRadius.circular(18),
                          ),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(
                                i == index ? _tabs[i].activeIcon : _tabs[i].icon,
                                size: 22,
                                color: i == index ? t.deep : t.muted,
                              ),
                              const SizedBox(height: 2),
                              Text(
                                _tabs[i].label,
                                maxLines: 1,
                                overflow: TextOverflow.fade,
                                softWrap: false,
                                style: TextStyle(
                                  fontSize: 10.5,
                                  fontWeight: FontWeight.w700,
                                  color: i == index ? t.deep : t.muted,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
