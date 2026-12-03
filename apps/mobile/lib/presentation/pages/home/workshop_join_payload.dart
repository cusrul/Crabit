import 'remote_workshop_runtime.dart';

const workshopJoinScheme = 'crabit-workshop';
const workshopJoinHost = 'join';

final _codePattern = RegExp(r'^[\x21-\x7E]{16,64}$');

/// The address and credential carried by a PC workshop QR code.
class WorkshopJoinPayload {
  const WorkshopJoinPayload({required this.api, required this.code});

  final Uri api;
  final String code;
}

/// Builds the one QR payload shape the phone accepts.
String encodeWorkshopJoinPayload({
  required Uri api,
  required String code,
}) {
  if (!_codePattern.hasMatch(code)) {
    throw const FormatException('二维码凭据格式无效。');
  }
  final base = _validatedApi(api);
  final url = Uri.encodeComponent(base.toString());
  final encodedCode = Uri.encodeComponent(code);
  return '$workshopJoinScheme://$workshopJoinHost'
      '?v=1&url=$url&code=$encodedCode';
}

/// Rejects anything except the exact join query.
WorkshopJoinPayload decodeWorkshopJoinPayload(String raw) {
  final uri = Uri.tryParse(raw);
  if (uri == null ||
      uri.scheme != workshopJoinScheme ||
      uri.host != workshopJoinHost ||
      uri.userInfo.isNotEmpty ||
      uri.hasPort ||
      uri.path.isNotEmpty ||
      uri.hasFragment ||
      uri.query.isEmpty) {
    throw const FormatException('二维码不是有效的工坊连接。');
  }
  final question = raw.indexOf('?');
  if (question < 0) {
    throw const FormatException('二维码不是有效的工坊连接。');
  }
  final query = raw.substring(question + 1);
  final parts = query.split('&');
  if (parts.length != 3) {
    throw const FormatException('二维码不是有效的工坊连接。');
  }
  final values = <String, String>{};
  for (final part in parts) {
    _checkPercentEscapes(part);
    final separator = part.indexOf('=');
    if (separator <= 0 || separator == part.length - 1) {
      throw const FormatException('二维码不是有效的工坊连接。');
    }
    final key = part.substring(0, separator);
    if (values.containsKey(key)) {
      throw const FormatException('二维码不是有效的工坊连接。');
    }
    try {
      values[key] = Uri.decodeComponent(part.substring(separator + 1));
    } on FormatException {
      throw const FormatException('二维码不是有效的工坊连接。');
    } on ArgumentError {
      throw const FormatException('二维码不是有效的工坊连接。');
    }
  }
  if (values.length != 3 ||
      values['v'] != '1' ||
      !values.containsKey('url') ||
      !values.containsKey('code')) {
    throw const FormatException('二维码不是有效的工坊连接。');
  }
  final code = values['code']!;
  if (!_codePattern.hasMatch(code)) {
    throw const FormatException('二维码凭据格式无效。');
  }
  return WorkshopJoinPayload(
    api: _decodeApi(values['url']!),
    code: code,
  );
}

void _checkPercentEscapes(String value) {
  for (var index = 0; index < value.length; index++) {
    if (value.codeUnitAt(index) != 0x25) continue;
    if (index + 2 >= value.length ||
        !_isHex(value.codeUnitAt(index + 1)) ||
        !_isHex(value.codeUnitAt(index + 2))) {
      throw const FormatException('二维码不是有效的工坊连接。');
    }
    index += 2;
  }
}

bool _isHex(int codeUnit) =>
    (codeUnit >= 0x30 && codeUnit <= 0x39) ||
    (codeUnit >= 0x41 && codeUnit <= 0x46) ||
    (codeUnit >= 0x61 && codeUnit <= 0x66);

Uri _validatedApi(Uri api) {
  if (api.scheme.toLowerCase() != 'http' || api.host.isEmpty || !api.hasPort) {
    throw const FormatException('二维码地址必须是带端口的 http 地址。');
  }
  try {
    return parseWorkshopBackendUri(api.toString());
  } on FormatException {
    throw const FormatException('二维码地址无效。');
  }
}

Uri _decodeApi(String text) {
  final uri = Uri.tryParse(text);
  if (uri == null ||
      uri.scheme.toLowerCase() != 'http' ||
      uri.host.isEmpty ||
      !uri.hasPort) {
    throw const FormatException('二维码里的后端地址无效。');
  }
  try {
    return parseWorkshopBackendUri(text);
  } on FormatException {
    throw const FormatException('二维码里的后端地址无效。');
  }
}
