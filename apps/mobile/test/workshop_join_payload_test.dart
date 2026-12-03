import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_join_payload.dart';

const _code = 'join-token-0123456789abcdef';
const _api = 'http://192.168.1.20:8770/';

String _encoded({
  String scheme = 'crabit-workshop',
  String host = 'join',
  String? v = '1',
  String? url = _api,
  String? code = _code,
  String extra = '',
}) {
  final parts = <String>[
    if (v != null) 'v=$v',
    if (url != null) 'url=${Uri.encodeComponent(url)}',
    if (code != null) 'code=${Uri.encodeComponent(code)}',
    if (extra.isNotEmpty) extra,
  ];
  return '$scheme://$host?${parts.join('&')}';
}

void _expectRejected(String raw, {String? secret}) {
  try {
    decodeWorkshopJoinPayload(raw);
  } on FormatException catch (error) {
    if (secret != null) {
      expect(
        error.toString().contains(secret),
        isFalse,
        reason: '错误信息不应包含凭据',
      );
    }
    return;
  }
  fail('payload was accepted');
}

void main() {
  test('encodes the documented join URI', () {
    final encoded = encodeWorkshopJoinPayload(
      api: Uri.parse(_api),
      code: _code,
    );

    expect(
      encoded.startsWith('crabit-workshop://join?v=1&url='),
      isTrue,
    );
    expect(encoded.contains('&code='), isTrue);
    expect(
      encoded.contains('url=http%3A%2F%2F192.168.1.20%3A8770%2F'),
      isTrue,
    );
  });

  test('decodes a payload back to the same address and credential', () {
    final payload = decodeWorkshopJoinPayload(_encoded());

    expect(payload.api == Uri.parse(_api), isTrue);
    expect(payload.code == _code, isTrue);
  });

  test('round-trips credentials with query characters', () {
    const code = 'a+b%c&d=e0123456789';
    final payload = decodeWorkshopJoinPayload(
      encodeWorkshopJoinPayload(api: Uri.parse(_api), code: code),
    );

    expect(payload.code == code, isTrue);
    expect(payload.api == Uri.parse(_api), isTrue);
  });

  test('normalises an address without a trailing slash', () {
    final raw = _encoded(url: 'http://192.168.1.20:8770');
    final payload = decodeWorkshopJoinPayload(raw);

    expect(payload.api.toString(), 'http://192.168.1.20:8770/');
  });

  test('rejects a wrong scheme, host, version or parameter set', () {
    _expectRejected(_encoded(scheme: 'https'), secret: _code);
    _expectRejected(_encoded(host: 'other'), secret: _code);
    _expectRejected(_encoded(v: '2'), secret: _code);
    _expectRejected(_encoded(v: null), secret: _code);
    _expectRejected(_encoded(extra: 'x=1'), secret: _code);
    _expectRejected('${_encoded()}&v=1', secret: _code);
    _expectRejected('${_encoded()}&code=$_code', secret: _code);
    _expectRejected(_encoded(code: null), secret: _code);
    _expectRejected(_encoded(code: ''), secret: _code);
    _expectRejected('crabit-workshop://join:81?${_encoded().split('?').last}',
        secret: _code);
    _expectRejected('crabit-workshop://join/join?${_encoded().split('?').last}',
        secret: _code);
    _expectRejected('${_encoded()}#fragment', secret: _code);
  });

  test('rejects an invalid backend URL', () {
    for (final url in [
      'https://192.168.1.20:8770/',
      'http://192.168.1.20/',
      'http://192.168.1.20:8770/path',
      'http://192.168.1.20:8770/?x=1',
      'http://user@192.168.1.20:8770/',
      '192.168.1.20:8770',
    ]) {
      _expectRejected(_encoded(url: url), secret: _code);
    }
  });

  test('rejects credentials outside the LAN rule', () {
    _expectRejected(_encoded(code: 'short'), secret: 'short');
    _expectRejected(_encoded(code: 'a' * 65), secret: 'a' * 65);
    _expectRejected(_encoded(code: '密码密码密码密码密码密码密码密'), secret: '密码');
    _expectRejected(_encoded(code: 'has space 0123456789'),
        secret: 'has space');
    _expectRejected(_encoded().replaceFirst('code=', 'code=%ZZ'),
        secret: _code);
  });

  test('rejects encoding an invalid input', () {
    expect(
      () => encodeWorkshopJoinPayload(
        api: Uri.parse('https://192.168.1.20:8770/'),
        code: _code,
      ),
      throwsFormatException,
    );
    expect(
      () => encodeWorkshopJoinPayload(
        api: Uri.parse('http://192.168.1.20/'),
        code: _code,
      ),
      throwsFormatException,
    );
    expect(
      () => encodeWorkshopJoinPayload(
        api: Uri.parse('http://192.168.1.20:8770/path'),
        code: _code,
      ),
      throwsFormatException,
    );
    expect(
      () => encodeWorkshopJoinPayload(
        api: Uri.parse(_api),
        code: 'short',
      ),
      throwsFormatException,
    );
  });

  test('rejects malformed percent escapes without echoing them', () {
    _expectRejected('crabit-workshop://join?v=1&url=%ZZ&code=$_code',
        secret: _code);
    _expectRejected(
        'crabit-workshop://join?v=1&url=${Uri.encodeComponent(_api)}',
        secret: _code);
    _expectRejected('crabit-workshop://join?v=1&url', secret: _code);
  });
}
