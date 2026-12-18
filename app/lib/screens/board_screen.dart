import 'package:flutter/material.dart';

import '../state/app_scope.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';
import '../widgets/glove_status_bar.dart';
import 'home_shell.dart';

/// Communication board: tap a phrase → spoken (spec §3.5). Works without a glove.
class BoardScreen extends StatefulWidget {
  const BoardScreen({super.key});

  @override
  State<BoardScreen> createState() => _BoardScreenState();
}

class _BoardScreenState extends State<BoardScreen> {
  bool _editing = false;
  String? _playing;

  /// Put a hidden phrase back: only phrases recorded on the watch can be on the board.
  Future<void> _addPhrase() async {
    final store = AppScope.of(context).phrases;
    final hidden = store.hidden;
    final phrase = await showDialog<String>(
      context: context,
      builder: (context) => SimpleDialog(
        title: const Text('Tambah frasa'),
        children: [
          if (hidden.isEmpty)
            const Padding(
              padding: EdgeInsets.fromLTRB(24, 8, 24, 16),
              child: Text('Semua frasa yang ada suaranya di wristband sudah ada di papan.'),
            ),
          for (final p in hidden)
            SimpleDialogOption(
              key: ValueKey('add_phrase_$p'),
              onPressed: () => Navigator.pop(context, p),
              child: Text(p),
            ),
        ],
      ),
    );
    if (phrase != null) await store.add(phrase);
  }

  void _speak(String phrase) {
    AppScope.of(context).speaker.speak(phrase);
    setState(() => _playing = phrase);
    Future.delayed(const Duration(milliseconds: 900), () {
      if (mounted && _playing == phrase) setState(() => _playing = null);
    });
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final t = SignovaTokens.of(context);
    return SafeArea(
      bottom: false,
      child: Column(
        children: [
          PageHeader(
            title: 'Papan',
            subtitle: _editing ? 'Seret untuk mengurutkan' : 'Ketuk untuk diucapkan',
            trailing: [
              const GloveStatusChip(compact: true),
              const SizedBox(width: 8),
              NeuIconButton(
                key: const Key('board_edit'),
                size: 40,
                icon: _editing ? Icons.check_rounded : Icons.edit_outlined,
                tooltip: _editing ? 'Selesai' : 'Ubah frasa',
                onPressed: () => setState(() => _editing = !_editing),
              ),
            ],
          ),
          Expanded(
            child: ListenableBuilder(
              listenable: app.phrases,
              builder: (context, _) {
                final items = app.phrases.items;
                if (_editing) {
                  return ReorderableListView.builder(
                    padding: const EdgeInsets.fromLTRB(20, 4, 20, tabBarClearance),
                    itemCount: items.length,
                    onReorderItem: app.phrases.move,
                    proxyDecorator: (child, _, _) => Material(type: MaterialType.transparency, child: child),
                    footer: Padding(
                      padding: const EdgeInsets.only(top: 8),
                      child: SoftButton(
                        key: const Key('board_add'),
                        label: 'Tambah frasa',
                        icon: Icons.add_rounded,
                        expand: true,
                        onPressed: _addPhrase,
                      ),
                    ),
                    itemBuilder: (context, i) => Padding(
                      key: ValueKey(items[i]),
                      padding: const EdgeInsets.only(bottom: 10),
                      child: NeuBox(
                        small: true,
                        radius: Radii.md,
                        padding: const EdgeInsets.fromLTRB(14, 6, 6, 6),
                        child: Row(
                          children: [
                            Icon(Icons.drag_indicator_rounded, color: t.muted),
                            const SizedBox(width: 10),
                            Expanded(
                              child: Text(
                                items[i],
                                style: TextStyle(fontWeight: FontWeight.w700, color: t.ink),
                              ),
                            ),
                            IconButton(
                              tooltip: 'Hapus dari papan',
                              icon: Icon(Icons.delete_outline_rounded, color: t.muted),
                              onPressed: () => app.phrases.removeAt(i),
                            ),
                          ],
                        ),
                      ),
                    ),
                  );
                }
                return GridView.builder(
                  padding: const EdgeInsets.fromLTRB(20, 4, 20, tabBarClearance),
                  gridDelegate: const SliverGridDelegateWithMaxCrossAxisExtent(
                    maxCrossAxisExtent: 200,
                    childAspectRatio: 1.7,
                    mainAxisSpacing: 14,
                    crossAxisSpacing: 14,
                  ),
                  itemCount: items.length,
                  itemBuilder: (context, i) {
                    final playing = _playing == items[i];
                    return NeuBox(
                      radius: 22,
                      aura: playing,
                      padding: const EdgeInsets.all(14),
                      onTap: () => _speak(items[i]),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Expanded(
                            child: Text(
                              items[i],
                              overflow: TextOverflow.fade,
                              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 15.5, height: 1.25, color: t.ink),
                            ),
                          ),
                          Align(
                            alignment: Alignment.bottomRight,
                            child: AnimatedContainer(
                              duration: const Duration(milliseconds: 200),
                              width: 30,
                              height: 30,
                              decoration: BoxDecoration(
                                gradient: playing ? t.grad : null,
                                color: playing ? null : t.blue.withValues(alpha: 0.08),
                                shape: BoxShape.circle,
                              ),
                              child: Icon(Icons.volume_up_rounded, size: 16, color: playing ? Colors.white : t.blue),
                            ),
                          ),
                        ],
                      ),
                    );
                  },
                );
              },
            ),
          ),
        ],
      ),
    );
  }
}
