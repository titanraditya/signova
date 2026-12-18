import 'package:flutter_test/flutter_test.dart';
import 'package:signova_app/screens/glove_screen.dart';

void main() {
  test('glove screen names the letter model in use', () {
    expect(letterModelLabel(null), isNull);
    expect(letterModelLabel('letters_one10_glove'), contains('hasil latih smart ring & wristband'));
    expect(letterModelLabel('letters_two26_glove'), contains('26 huruf'));
    expect(letterModelLabel('letters_one10'), contains('belum dilatih dengan smart ring & wristband'));
  });
}
