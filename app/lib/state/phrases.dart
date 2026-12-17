import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Quick phrases of the communication board. Only phrases with a recorded file on the watch
/// ([available], the audio catalogue's board list) can be shown; the user picks, hides and orders them.
class PhraseStore extends ChangeNotifier {
  PhraseStore(this._prefs, {required List<String> available})
    : available = List.unmodifiable(available),
      _items = _initial(_prefs, available);

  static const _key = 'board_phrases';
  final SharedPreferences _prefs;

  /// Every phrase the watch can say, in default order.
  final List<String> available;
  final List<String> _items;

  /// Saved order, without phrases the watch cannot say (e.g. typed in an older app version).
  static List<String> _initial(SharedPreferences prefs, List<String> available) {
    final saved = prefs.getStringList(_key);
    if (saved == null) return List.of(available);
    return [for (final p in saved) if (available.contains(p)) p];
  }

  List<String> get items => List.unmodifiable(_items);

  /// Available phrases not on the board (to add back).
  List<String> get hidden => [for (final p in available) if (!_items.contains(p)) p];

  Future<void> _save() async {
    await _prefs.setStringList(_key, _items);
    notifyListeners();
  }

  Future<void> add(String phrase) async {
    if (!available.contains(phrase) || _items.contains(phrase)) return;
    _items.add(phrase);
    await _save();
  }

  Future<void> removeAt(int index) async {
    _items.removeAt(index);
    await _save();
  }

  /// `newIndex` = final position (ReorderableListView.onReorderItem semantics).
  Future<void> move(int oldIndex, int newIndex) async {
    _items.insert(newIndex, _items.removeAt(oldIndex));
    await _save();
  }

  Future<void> resetToDefault() async {
    _items
      ..clear()
      ..addAll(available);
    await _save();
  }
}
