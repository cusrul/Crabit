import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/scripts/workshop_client_identity.dart';

void main() {
  test('two clients on one platform stay distinguishable', () {
    final first = workshopClientName(
      'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
      'windows',
    );
    final second = workshopClientName(
      'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
      'windows',
    );
    expect(first, isNot(second));
    expect(first, contains('aaaaaa'));
    expect(second, contains('bbbbbb'));
    expect(first, contains('windows'));
    expect(first.length, lessThanOrEqualTo(64));
  });
}
