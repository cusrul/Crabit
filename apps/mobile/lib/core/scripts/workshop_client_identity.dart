import 'dart:io';
import 'dart:math';

String? _processClientId;
String? _processDeviceClientId;

String workshopProcessClientId() {
  final existing = _processClientId;
  if (existing != null) return existing;
  final random = Random.secure();
  final value = [
    for (var i = 0; i < 16; i++)
      random.nextInt(256).toRadixString(16).padLeft(2, '0'),
  ].join();
  _processClientId = value;
  return value;
}

String workshopProcessDeviceClientId() {
  return _processDeviceClientId ??= workshopProcessClientId();
}

void setWorkshopProcessDeviceClientId(String value) {
  _processDeviceClientId = value;
}

String workshopClientName(String clientId, String platform) {
  var host = '';
  try {
    host = Platform.localHostname.trim();
  } on Object {
    host = '';
  }
  if (host.isEmpty || host == '.' || host.toLowerCase() == 'localhost') {
    host = switch (platform) {
      'android' => 'Android 手机',
      'windows' => 'Windows 电脑',
      'linux' => 'Linux 电脑',
      'macos' => 'Mac 电脑',
      _ => 'Flutter 客户端',
    };
  }
  if (host.length > 36) host = host.substring(0, 36);
  final short = clientId.length > 6 ? clientId.substring(0, 6) : clientId;
  return '$host · $platform · $short';
}
