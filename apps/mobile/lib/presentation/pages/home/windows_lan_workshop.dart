import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:flutter/foundation.dart';

/// The Windows App one-click LAN workshop controller.
///
/// This file deliberately owns only the App-side launch/stop state.  The
/// backend itself stays the existing `sdk/workshop/backend.py serve --lan`:
/// one explicit private address, one pinned image and one App-generated token
/// on stdin.  Authoring is a separate, default-off opt-in passed as
/// `--authoring`; by default the LAN backend keeps no OpenCode routes, and the
/// opt-in adds only authenticated text chat through the one backend port.  No
/// firewall, WSL, SDK or global tool is changed here.

const int lanWorkshopDefaultPort = 8770;
const Duration lanWorkshopStartTimeout = Duration(seconds: 90);
const Duration lanWorkshopStopTimeout = Duration(seconds: 15);
const Duration lanWorkshopExitTimeout = Duration(seconds: 4);

final _tokenPattern = RegExp(r'^[\x21-\x7E]{16,64}$');

/// One IPv4 address that the operator may expose the workshop on.
@immutable
class LanWorkshopAddress {
  const LanWorkshopAddress({
    required this.address,
    required this.interfaceName,
    required this.likelyVpn,
  });

  final String address;
  final String interfaceName;

  /// True for common VPN/virtual adapters.  Such an address is listed but is
  /// never selected automatically, so a phone is not pointed at a VPN by
  /// accident.
  final bool likelyVpn;

  String get label => likelyVpn
      ? '$address · $interfaceName（VPN/虚拟网卡）'
      : '$address · $interfaceName';
}

/// What the Windows local launcher found before it starts the backend.
@immutable
class LanWorkshopPrerequisites {
  const LanWorkshopPrerequisites({
    required this.stagePath,
    required this.commit,
    required this.image,
    required this.stageExists,
  });

  final String stagePath;
  final String commit;
  final String image;
  final bool stageExists;

  String get shortCommit =>
      commit.length <= 12 ? commit : commit.substring(0, 12);
}

/// A launcher that owns one backend process.
abstract interface class LanWorkshopLauncher {
  /// Reads or prepares the local project stage.  It must not start Docker or
  /// change any host setting.
  Future<LanWorkshopPrerequisites> check();

  /// Starts the backend and writes the App-generated token to its stdin.
  ///
  /// [authoring] must be an explicit operator choice.  It adds only the scoped
  /// per-draft text chat on the same private address; the OpenCode container
  /// stays on loopback.
  Future<LanWorkshopStart> begin({
    required String host,
    required int port,
    bool authoring = false,
  });
}

/// A process that has been started but has not necessarily printed its start
/// line yet.  Keeping the abort path separate lets the UI cancel a bounded
/// startup instead of waiting for it to finish.
abstract interface class LanWorkshopStart {
  Future<LanWorkshopRun> get ready;
  Future<void> abort();
}

/// One running LAN backend owned by the App.
abstract interface class LanWorkshopRun {
  Uri get api;
  String get token;
  Future<int> get exitCode;
  Future<void> stop();
}

/// Starts the one loopback owner that serves the desktop entry even with LAN
/// sharing off.  It owns the one OpenCode session until the process stops.
abstract interface class SingleOwnerLauncher {
  Future<LanWorkshopPrerequisites> check();

  Future<SingleOwnerStart> beginOwner({required int port});
}

abstract interface class SingleOwnerStart {
  Future<SingleOwnerRun> get ready;
  Future<void> abort();
}

/// One running loopback owner plus its independently attached LAN listener.
abstract interface class SingleOwnerRun {
  Uri get localApi;
  String get localToken;
  bool get authorWebAvailable;
  Future<int> get exitCode;

  /// Attaches the private LAN listener on the same owner/session.
  Future<Uri> attachSharing({
    required String host,
    required int port,
    required String token,
  });

  /// Closes the LAN listener and revokes mobile access; the owner stays alive.
  Future<void> detachSharing();

  /// Asks the owner child to open the official local pairing page.
  Future<void> openAuthorSetup();

  /// Seals the host against new work. Returns null only after it is idle.
  Future<String?> prepareShutdown();

  /// Restores the host gate after a cancelled or failed shutdown.
  Future<void> cancelShutdown();

  Future<void> stop();

  /// Confirms the child exited; it never kills a timed-out child.
  Future<void> stopForShutdown();
}

/// Narrow process interface so launch/stop behaviour can be tested without a
/// real `python.exe`, Docker daemon or LAN socket.
abstract interface class LanProcess {
  Future<String> readLine(Duration timeout);
  Future<void> writeLine(String line);
  Future<void> closeInput();
  Future<int> get exitCode;
  String get diagnostics;
  void kill();
}

typedef LanProcessStarter = Future<LanProcess> Function(
  String executable,
  List<String> arguments,
);

typedef LanCommandBuilder
    = Future<({String executable, List<String> arguments})>
        Function(String host, int port, {bool authoring});

typedef OwnerCommandBuilder
    = Future<({String executable, List<String> arguments})> Function(int port);

/// The production Windows native launcher.
///
/// The existing local runtime supplies the Windows Python, repository path,
/// fixed image and Windows-local stage.  It never starts WSL and never copies
/// a WSL session.
class WindowsNativeLanLauncher implements LanWorkshopLauncher {
  WindowsNativeLanLauncher({
    required this.command,
    required this.startProcess,
    required this.checkPrerequisites,
    this.tokenGenerator = generateLanWorkshopToken,
    this.startTimeout = lanWorkshopStartTimeout,
    this.stopTimeout = lanWorkshopStopTimeout,
  });

  final LanCommandBuilder command;
  final LanProcessStarter startProcess;
  final Future<LanWorkshopPrerequisites> Function() checkPrerequisites;
  final String Function() tokenGenerator;
  final Duration startTimeout;
  final Duration stopTimeout;

  @override
  Future<LanWorkshopPrerequisites> check() => checkPrerequisites();

  @override
  Future<LanWorkshopStart> begin({
    required String host,
    required int port,
    bool authoring = false,
  }) async {
    final token = tokenGenerator();
    if (!_tokenPattern.hasMatch(token)) {
      throw StateError('生成的配对凭据不符合长度和字符要求。');
    }
    final commandLine = await command(host, port, authoring: authoring);
    // The long token belongs only on the private stdin pipe.  A command line
    // containing it would leak it to process listings and diagnostics.
    if (commandLine.arguments.any((value) => value.contains(token))) {
      throw StateError('拒绝把配对凭据放进命令行。');
    }
    final process = await startProcess(
      commandLine.executable,
      commandLine.arguments,
    );
    try {
      await process.writeLine(jsonEncode({'pair_code': token}));
      return _WindowsLanStart(
        process,
        host,
        port,
        token,
        authoring,
        startTimeout,
        stopTimeout,
      );
    } catch (_) {
      await _stopProcess(process, timeout: const Duration(seconds: 4));
      rethrow;
    }
  }
}

class WindowsNativeSingleOwnerLauncher
    implements LanWorkshopLauncher, SingleOwnerLauncher {
  WindowsNativeSingleOwnerLauncher({
    required this.ownerCommand,
    required this.startProcess,
    required this.checkPrerequisites,
    this.tokenGenerator = generateLanWorkshopToken,
    this.startTimeout = lanWorkshopStartTimeout,
    this.stopTimeout = lanWorkshopStopTimeout,
    this.statusReader = readOwnerLanStatus,
    this.pollInterval = const Duration(milliseconds: 100),
    this.attachTimeout = const Duration(seconds: 15),
  });

  final OwnerCommandBuilder ownerCommand;
  final LanProcessStarter startProcess;
  final Future<LanWorkshopPrerequisites> Function() checkPrerequisites;
  final String Function() tokenGenerator;
  final Duration startTimeout;
  final Duration stopTimeout;
  final OwnerLanStatusReader statusReader;
  final Duration pollInterval;
  final Duration attachTimeout;

  @override
  Future<LanWorkshopPrerequisites> check() => checkPrerequisites();

  @override
  Future<LanWorkshopStart> begin({
    required String host,
    required int port,
    bool authoring = false,
  }) {
    throw UnsupportedError('单实例模式只启动本机 owner，不重建另一个后端。');
  }

  @override
  Future<SingleOwnerStart> beginOwner({required int port}) async {
    final token = tokenGenerator();
    if (!_tokenPattern.hasMatch(token)) {
      throw StateError('生成的配对凭据不符合长度和字符要求。');
    }
    final commandLine = await ownerCommand(port);
    if (commandLine.arguments.any((value) => value.contains(token))) {
      throw StateError('拒绝把配对凭据放进命令行。');
    }
    final process = await startProcess(
      commandLine.executable,
      commandLine.arguments,
    );
    try {
      await process.writeLine(jsonEncode({'pair_code': token}));
      return _WindowsOwnerStart(
        process,
        port,
        token,
        startTimeout,
        stopTimeout,
        statusReader,
        pollInterval,
        attachTimeout,
      );
    } catch (_) {
      await _stopProcess(process, timeout: const Duration(seconds: 4));
      rethrow;
    }
  }
}

class _WindowsOwnerStart implements SingleOwnerStart {
  _WindowsOwnerStart(
    this._process,
    this._port,
    this._token,
    this._timeout,
    this._stopTimeout,
    this._statusReader,
    this._pollInterval,
    this._attachTimeout,
  );

  final LanProcess _process;
  final int _port;
  final String _token;
  final Duration _timeout;
  final Duration _stopTimeout;
  final OwnerLanStatusReader _statusReader;
  final Duration _pollInterval;
  final Duration _attachTimeout;
  late final Future<SingleOwnerRun> _ready = _read(_timeout);
  Future<void>? _aborting;
  bool _aborted = false;

  @override
  Future<SingleOwnerRun> get ready => _ready;

  Future<SingleOwnerRun> _read(Duration timeout) async {
    final line = await _process.readLine(timeout);
    if (_aborted) throw StateError('本机工坊启动已取消。');
    final data = _decodeStartLine(line);
    final api = _validatedLocalApi(data);
    return _WindowsOwnerRun(
      _process,
      api,
      _token,
      _stopTimeout,
      _statusReader,
      _pollInterval,
      _attachTimeout,
    );
  }

  Map<String, dynamic> _decodeStartLine(String line) {
    try {
      final value = jsonDecode(line);
      if (value is Map) return value.cast<String, dynamic>();
    } on FormatException {
      // Fall through to one redacted error.
    }
    throw StateError('本机工坊没有返回有效启动信息。');
  }

  Uri _validatedLocalApi(Map<String, dynamic> data) {
    if (data['ok'] != true) {
      final error = data['error'];
      throw StateError(
        _redact(error is String && error.isNotEmpty ? error : '本机工坊后端没有启动。'),
      );
    }
    final features = data['features'];
    if (data['app'] != 'crabit-workshop' ||
        data['mode'] != 'local' ||
        data['authoring'] != true ||
        data['code'] != '***' ||
        data.containsKey('opencode') ||
        data['version'] != 1 ||
        features is! List ||
        !features.contains('author-web') ||
        !features.contains('authoring')) {
      throw StateError('本机工坊启动行不是单实例 owner，已拒绝连接。');
    }
    final raw = data['api'];
    final uri = raw is String ? Uri.tryParse(raw) : null;
    if (uri == null ||
        (uri.scheme != 'http' && uri.scheme != 'https') ||
        uri.userInfo.isNotEmpty ||
        !_isLoopbackHost(uri.host) ||
        uri.port != _port ||
        (uri.path.isNotEmpty && uri.path != '/') ||
        uri.hasQuery ||
        uri.hasFragment) {
      throw StateError('本机工坊启动行返回了不一致的地址。');
    }
    return uri;
  }

  String _redact(String text) {
    final diagnostics = _process.diagnostics.trim();
    final combined = diagnostics.isEmpty ? text : '$text\n$diagnostics';
    final safe =
        _token.isEmpty ? combined : combined.replaceAll(_token, '******');
    return safe.length <= 2000 ? safe : safe.substring(0, 2000);
  }

  @override
  Future<void> abort() => _aborting ??= _abort();

  Future<void> _abort() async {
    _aborted = true;
    await _stopProcess(_process, timeout: lanWorkshopExitTimeout);
  }
}

/// Reads the loopback owner's sharing status without exposing its token.
typedef OwnerLanStatusReader = Future<Map<String, dynamic>> Function(
  Uri localApi,
  String token,
);

Future<Map<String, dynamic>> readOwnerLanStatus(
  Uri localApi,
  String token,
) async {
  final client = HttpClient();
  try {
    final uri = localApi.resolve('/api/owner/lan');
    final request =
        await client.getUrl(uri).timeout(const Duration(seconds: 5));
    request.headers.set('x-crabit-code', token);
    final response = await request.close().timeout(const Duration(seconds: 5));
    final text = await response
        .transform(const Utf8Decoder(allowMalformed: true))
        .join()
        .timeout(const Duration(seconds: 5));
    final value = jsonDecode(text);
    if (value is! Map) throw const FormatException('status is not an object');
    return value.cast<String, dynamic>();
  } finally {
    client.close(force: true);
  }
}

class _WindowsOwnerRun implements SingleOwnerRun {
  _WindowsOwnerRun(
    this._process,
    this.localApi,
    this.localToken,
    this._stopTimeout,
    this._statusReader,
    this._pollInterval,
    this._attachTimeout,
  );

  final LanProcess _process;
  final OwnerLanStatusReader _statusReader;
  final Duration _stopTimeout;
  final Duration _pollInterval;
  final Duration _attachTimeout;
  Future<void>? _stopping;
  @override
  final Uri localApi;
  @override
  final String localToken;

  @override
  bool get authorWebAvailable => true;

  @override
  Future<void> openAuthorSetup() async {
    await _process.writeLine(jsonEncode(const {'command': 'author-setup'}));
  }

  Future<Map<String, dynamic>> _status() async {
    return _statusReader(localApi, localToken);
  }

  Future<Map<String, dynamic>> _waitForSharing(bool attached) async {
    final deadline = DateTime.now().add(_attachTimeout);
    while (true) {
      final status = await _status();
      final error = status['error'];
      if (status['attached'] == attached) return status;
      if (error is String && error.isNotEmpty) {
        throw StateError(_redact(error));
      }
      if (DateTime.now().isAfter(deadline)) {
        throw StateError(attached ? '局域网共享没有在限定时间内开启。' : '局域网共享没有在限定时间内关闭。');
      }
      await Future<void>.delayed(_pollInterval);
    }
  }

  @override
  Future<Uri> attachSharing({
    required String host,
    required int port,
    required String token,
  }) async {
    await _process.writeLine(jsonEncode({
      'command': 'lan-open',
      'host': host,
      'port': port,
      'pair_code': token,
    }));
    await _waitForSharing(true);
    return Uri.parse('http://$host:$port/');
  }

  @override
  Future<void> detachSharing() async {
    await _process.writeLine(jsonEncode(const {'command': 'lan-close'}));
    await _waitForSharing(false);
  }

  String _redact(String text) =>
      localToken.isEmpty ? text : text.replaceAll(localToken, '******');

  @override
  Future<int> get exitCode => _process.exitCode;

  @override
  Future<String?> prepareShutdown() => _shutdownRequest('api/shutdown/prepare');

  @override
  Future<void> cancelShutdown() async {
    await _shutdownRequest('api/shutdown/cancel');
  }

  Future<String?> _shutdownRequest(String path) async {
    final client = HttpClient();
    try {
      final request =
          await client.postUrl(localApi.resolve(path)).timeout(_attachTimeout);
      request.headers.set('x-crabit-code', localToken);
      request.headers.contentType = ContentType.json;
      request.write('{}');
      final response = await request.close().timeout(_attachTimeout);
      final text = await utf8.decoder.bind(response).join();
      Map<String, dynamic>? value;
      if (text.isNotEmpty) {
        try {
          final decoded = jsonDecode(text);
          if (decoded is Map) value = decoded.cast<String, dynamic>();
        } on FormatException {
          value = null;
        }
      }
      if (response.statusCode == 200 && value?['ok'] == true) return null;
      final error = value?['error'];
      if (error is String && error.isNotEmpty) return _redact(error);
      return '本机工坊拒绝关闭（HTTP ${response.statusCode}）。';
    } on TimeoutException {
      return '本机工坊没有及时响应关闭检查。';
    } catch (error) {
      return '本机工坊关闭检查失败：${_redact('$error')}';
    } finally {
      client.close(force: true);
    }
  }

  @override
  Future<void> stop() => _stopping ??= _stop();

  Future<void> _stop() => _stopProcess(_process, timeout: _stopTimeout);

  @override
  Future<void> stopForShutdown() async {
    await _stopProcessStrict(_process, timeout: _stopTimeout);
  }
}

bool _isLoopbackHost(String host) {
  final address = InternetAddress.tryParse(host);
  if (address != null) return address.isLoopback;
  return host == 'localhost';
}

class _WindowsLanStart implements LanWorkshopStart {
  _WindowsLanStart(
    this._process,
    this._host,
    this._port,
    this._token,
    this._authoring,
    this._timeout,
    this._stopTimeout,
  );

  final LanProcess _process;
  final String _host;
  final int _port;
  final String _token;
  final bool _authoring;
  final Duration _timeout;
  final Duration _stopTimeout;
  late final Future<LanWorkshopRun> _ready = _read(_timeout);
  Future<void>? _aborting;
  bool _aborted = false;
  bool _authorWeb = false;
  @override
  Future<LanWorkshopRun> get ready => _ready;

  Future<LanWorkshopRun> _read(Duration timeout) async {
    final line = await _process.readLine(timeout);
    if (_aborted) throw StateError('局域网工坊启动已取消。');
    final data = _decodeStartLine(line);
    final api = _validatedApi(data);
    if (_aborted) throw StateError('局域网工坊启动已取消。');
    return _WindowsLanRun(
      _process,
      api,
      _token,
      _stopTimeout,
      authorWeb: _authorWeb,
    );
  }

  Uri _validatedApi(Map<String, dynamic> data) {
    if (data['ok'] != true) {
      final error = data['error'];
      throw StateError(
        _redact(error is String && error.isNotEmpty ? error : '局域网工坊后端没有启动。'),
      );
    }
    if (data['app'] != 'crabit-workshop' ||
        data['mode'] != 'lan' ||
        data['authoring'] != _authoring ||
        data['code'] != '***' ||
        data.containsKey('opencode') ||
        data['version'] != 1) {
      throw StateError('局域网工坊启动行不是受限 LAN 模式，已拒绝连接。');
    }
    final features = data['features'];
    if (features is! List ||
        !features.contains('preview') ||
        !features.contains('freeze') ||
        !features.contains('local-release') ||
        features.contains('authoring') != _authoring) {
      throw StateError('局域网工坊启动行没有声明选中范围的能力。');
    }
    _authorWeb = features.contains('author-web');
    if (_authorWeb && !_authoring) {
      throw StateError('局域网工坊启动行在未选择创作时声明了共享创作能力。');
    }
    final raw = data['api'];
    final uri = raw is String ? Uri.tryParse(raw) : null;
    if (uri == null ||
        (uri.scheme != 'http' && uri.scheme != 'https') ||
        uri.userInfo.isNotEmpty ||
        uri.host != _host ||
        uri.port != _port ||
        (uri.path.isNotEmpty && uri.path != '/') ||
        uri.hasQuery ||
        uri.hasFragment) {
      throw StateError('局域网工坊启动行返回了不一致的地址。');
    }
    return uri;
  }

  Map<String, dynamic> _decodeStartLine(String line) {
    try {
      final value = jsonDecode(line);
      if (value is Map) return value.cast<String, dynamic>();
    } on FormatException {
      // Fall through to one redacted error.
    }
    throw StateError('局域网工坊没有返回有效启动信息。');
  }

  String _redact(String text) {
    final diagnostics = _process.diagnostics.trim();
    final combined = diagnostics.isEmpty ? text : '$text\n$diagnostics';
    final safe =
        _token.isEmpty ? combined : combined.replaceAll(_token, '******');
    return safe.length <= 2000 ? safe : safe.substring(0, 2000);
  }

  @override
  Future<void> abort() => _aborting ??= _abort();

  Future<void> _abort() async {
    _aborted = true;
    await _stopProcess(_process, timeout: lanWorkshopExitTimeout);
  }
}

/// Optional run capability for the backend-issued shared authoring page.
///
/// The setup command travels only over the App-owned child stdin pipe; it is
/// never exposed on the LAN and never reads or relays credentials.
abstract interface class LanWorkshopAuthorWebRun {
  bool get authorWebAvailable;

  /// Asks the Windows child to open the official local pairing page.
  Future<void> openAuthorSetup();
}

class _WindowsLanRun implements LanWorkshopRun, LanWorkshopAuthorWebRun {
  _WindowsLanRun(
    this._process,
    this.api,
    this.token,
    this._stopTimeout, {
    required bool authorWeb,
  }) : _authorWeb = authorWeb;

  final LanProcess _process;
  final Duration _stopTimeout;
  final bool _authorWeb;
  @override
  final Uri api;
  @override
  final String token;
  Future<void>? _stopping;

  @override
  bool get authorWebAvailable => _authorWeb;

  @override
  Future<void> openAuthorSetup() async {
    if (!_authorWeb) {
      throw StateError('这次局域网工坊没有开放共享创作网页。');
    }
    await _process.writeLine(jsonEncode(const {'command': 'author-setup'}));
  }

  @override
  Future<int> get exitCode => _process.exitCode;

  @override
  Future<void> stop() => _stopping ??= _stop();

  Future<void> _stop() => _stopProcess(_process, timeout: _stopTimeout);
}

/// Confirms an already-quiesced owner exited.  A timeout is reported; the
/// child is not killed and the owner remains the caller's responsibility.
Future<void> _stopProcessStrict(
  LanProcess process, {
  required Duration timeout,
}) async {
  try {
    await process.writeLine(jsonEncode(const {'command': 'shutdown'}));
  } catch (_) {
    // The child may already be gone; exitCode still decides below.
  }
  try {
    await process.closeInput();
  } catch (_) {
    // The pipe may already be closed by the child.
  }
  await process.exitCode.timeout(timeout);
}

/// Sends the owned stdin control command, waits, and only then uses a bounded
/// hard kill as the last resort.  The normal path never relies on
/// `Process.kill()`, which is a hard termination on Windows.
Future<void> _stopProcess(
  LanProcess process, {
  required Duration timeout,
}) async {
  try {
    await process.writeLine(jsonEncode(const {'command': 'shutdown'}));
  } catch (_) {
    // The child may already be gone; EOF and exitCode still settle below.
  }
  try {
    await process.closeInput();
  } catch (_) {
    // The pipe may already be closed by the child.
  }
  try {
    await process.exitCode.timeout(timeout);
    return;
  } on TimeoutException {
    // Fall through to one bounded fallback.
  } catch (_) {
    return;
  }
  process.kill();
  try {
    await process.exitCode.timeout(lanWorkshopExitTimeout);
  } catch (_) {
    // The UI remains bounded even if the OS refuses to reap the process.
  }
}

/// Generates a long, header-safe token for `--pair-code-stdin`.
String generateLanWorkshopToken({Random? random}) {
  final source = random ?? Random.secure();
  final bytes = List<int>.generate(32, (_) => source.nextInt(256));
  return base64UrlEncode(bytes).replaceAll('=', '');
}

/// Lists this machine's private IPv4 addresses.
Future<List<LanWorkshopAddress>> listLanWorkshopAddresses() async {
  final interfaces = await NetworkInterface.list(
    type: InternetAddressType.IPv4,
    includeLoopback: false,
  );
  final found = <String, LanWorkshopAddress>{};
  for (final interface in interfaces) {
    for (final address in interface.addresses) {
      if (!_isPrivateIpv4(address.address)) continue;
      found.putIfAbsent(
        address.address,
        () => LanWorkshopAddress(
          address: address.address,
          interfaceName: interface.name,
          likelyVpn: _looksLikeVpnInterface(interface.name),
        ),
      );
    }
  }
  final values = found.values.toList()
    ..sort((a, b) {
      if (a.likelyVpn != b.likelyVpn) return a.likelyVpn ? 1 : -1;
      return a.address.compareTo(b.address);
    });
  return values;
}

bool _isPrivateIpv4(String address) {
  final parts = address.split('.');
  if (parts.length != 4) return false;
  final values = <int>[];
  for (final part in parts) {
    final value = int.tryParse(part);
    if (value == null || value < 0 || value > 255) return false;
    values.add(value);
  }
  if (values[0] == 10) return true;
  if (values[0] == 172 && values[1] >= 16 && values[1] <= 31) return true;
  if (values[0] == 192 && values[1] == 168) return true;
  // CGNAT includes Tailscale.  It is private enough for the backend but is
  // not auto-selected because it is normally a VPN.
  if (values[0] == 100 && values[1] >= 64 && values[1] <= 127) return true;
  return false;
}

bool _looksLikeVpnInterface(String name) {
  final value = name.toLowerCase();
  return const [
    'vpn',
    'tailscale',
    'wireguard',
    'openvpn',
    'zerotier',
    'wintun',
    'clash',
    'v2ray',
    'wsl',
    'vethernet',
    'hyper-v',
    'virtualbox',
    'vmware',
    'docker',
  ].any(value.contains);
}

enum LanWorkshopState { off, starting, running, stopping, failed }

/// State machine for one App-owned LAN backend.
///
/// `starting` and `stopping` are explicitly cancellable/bounded.  The default
/// state is `off`; nothing is launched until the user presses the button.
class LanWorkshopController extends ChangeNotifier {
  LanWorkshopController({
    required this.launcher,
    this.ownerLauncher,
    this.addressProvider = listLanWorkshopAddresses,
    this.port = lanWorkshopDefaultPort,
    this.startTimeout = lanWorkshopStartTimeout,
    this.stopTimeout = const Duration(seconds: 5),
    this.tokenGenerator = generateLanWorkshopToken,
  });

  final LanWorkshopLauncher launcher;
  final SingleOwnerLauncher? ownerLauncher;
  final Future<List<LanWorkshopAddress>> Function() addressProvider;
  final int port;
  final Duration startTimeout;
  final Duration stopTimeout;
  final String Function() tokenGenerator;

  LanWorkshopState _state = LanWorkshopState.off;
  List<LanWorkshopAddress> _addresses = const [];
  LanWorkshopPrerequisites? _prerequisites;
  String? _selectedHost;
  bool _authoring = false;
  bool _loadingAddresses = false;
  bool _loadingPrerequisites = false;
  String? _addressError;
  String? _prerequisiteError;
  String? _error;
  String? _notice;
  LanWorkshopRun? _run;
  LanWorkshopStart? _pendingStart;
  SingleOwnerStart? _pendingOwner;
  SingleOwnerRun? _ownerRun;
  String? _sharingToken;
  Uri? _sharingApi;
  Future<void>? _starting;
  Future<void>? _ownerStarting;
  bool _stopRequested = false;
  bool _disposed = false;

  bool get singleOwner => ownerLauncher != null;
  LanWorkshopState get state => _state;
  List<LanWorkshopAddress> get addresses => _addresses;
  LanWorkshopPrerequisites? get prerequisites => _prerequisites;
  String? get selectedHost => _selectedHost;
  bool get authoring => _authoring;
  bool get loadingAddresses => _loadingAddresses;
  bool get loadingPrerequisites => _loadingPrerequisites;
  String? get addressError => _addressError;
  String? get prerequisiteError => _prerequisiteError;
  String? get error => _error;
  String? get notice => _notice;
  bool get sharing => _sharingApi != null;
  Uri? get localApi => _ownerRun?.localApi;
  String? get localToken => _ownerRun?.localToken;
  Uri? get api => _sharingApi ?? _ownerRun?.localApi ?? _run?.api;
  String? get token => _sharingToken ?? _ownerRun?.localToken ?? _run?.token;
  bool get authorWebAvailable {
    final owner = _ownerRun;
    if (owner != null) return owner.authorWebAvailable;
    final run = _run;
    return run is LanWorkshopAuthorWebRun
        ? (run as LanWorkshopAuthorWebRun).authorWebAvailable
        : false;
  }

  bool get busy =>
      _state == LanWorkshopState.starting ||
      _state == LanWorkshopState.stopping ||
      _starting != null ||
      _ownerStarting != null ||
      _pendingOwner != null;
  bool get canStart =>
      !busy &&
      _starting == null &&
      !_loadingPrerequisites &&
      !_loadingAddresses &&
      _state != LanWorkshopState.running &&
      _selectedHost != null &&
      _prerequisiteError == null;

  /// Loads the local project snapshot description and network addresses.
  /// It never starts the backend.
  Future<void> prepare() async {
    if (_loadingPrerequisites) return;
    _loadingPrerequisites = true;
    _notify();
    try {
      final owner = ownerLauncher;
      _prerequisites = await (owner != null ? owner.check() : launcher.check());
      _prerequisiteError = null;
    } catch (error) {
      _prerequisites = null;
      _prerequisiteError = '$error';
    } finally {
      _loadingPrerequisites = false;
      _notify();
    }
    await loadAddresses();
  }

  Future<void> loadAddresses() async {
    if (_loadingAddresses) return;
    _loadingAddresses = true;
    _addressError = null;
    _notify();
    try {
      final values = await addressProvider();
      _addresses = values;
      if (_selectedHost == null ||
          !values.any((value) => value.address == _selectedHost)) {
        final automatic =
            values.where((value) => !value.likelyVpn).toList(growable: false);
        // One unambiguous physical private address may be selected.  If more
        // than one address exists, or the only candidates are VPN/virtual,
        // the operator must choose explicitly.
        _selectedHost = values.length == 1 && automatic.length == 1
            ? automatic.single.address
            : null;
      }
    } catch (error) {
      _addresses = const [];
      _selectedHost = null;
      _addressError = '无法读取本机网络地址：$error';
    } finally {
      _loadingAddresses = false;
      _notify();
    }
  }

  void selectHost(String? host) {
    if (busy || _state == LanWorkshopState.running) return;
    _selectedHost = host;
    _error = null;
    _notify();
  }

  /// Off by default.  Turning it on is the explicit desktop opt-in to the
  /// scoped per-draft OpenCode pane; default LAN stays preview/freeze/package.
  void setAuthoring(bool value) {
    if (busy || _state == LanWorkshopState.running || _authoring == value) {
      return;
    }
    _authoring = value;
    _error = null;
    _notify();
  }

  /// Asks the already running child to open the official local pairing page.
  /// The command uses the private stdin pipe; it is not a LAN route.
  Future<void> openAuthorSetup() async {
    final owner = _ownerRun;
    if (owner != null) {
      try {
        await owner.openAuthorSetup();
        _error = null;
        _notice = '已请求电脑打开 OpenCode 模型账号连接页；App 不读取账号或凭据。';
        _notify();
      } catch (error) {
        _error = '无法打开模型账号连接页：$error';
        _notify();
      }
      return;
    }
    final run = _run;
    if (_state != LanWorkshopState.running || run is! LanWorkshopAuthorWebRun) {
      _error = '这次局域网工坊没有开放共享创作网页。';
      _notify();
      return;
    }
    final setup = run as LanWorkshopAuthorWebRun;
    if (!setup.authorWebAvailable) {
      _error = '这次局域网工坊没有开放共享创作网页。';
      _notify();
      return;
    }
    try {
      await setup.openAuthorSetup();
      _error = null;
      _notice = '已请求电脑打开 OpenCode 模型账号连接页；App 不读取账号或凭据。';
      _notify();
    } catch (error) {
      _error = '无法打开模型账号连接页：$error';
      _notify();
    }
  }

  Future<void> start() async {
    if (busy || _starting != null || _state == LanWorkshopState.running) return;
    final host = _selectedHost;
    if (host == null) {
      _error = '请选择要开放的网络地址。';
      _notify();
      return;
    }
    if (_prerequisiteError != null) {
      _error = _prerequisiteError;
      _notify();
      return;
    }
    _error = null;
    _notice = null;
    _stopRequested = false;
    _state = LanWorkshopState.starting;
    _notify();
    final starting = _starting = _startMode(host);
    try {
      await starting;
    } finally {
      if (identical(_starting, starting)) {
        _starting = null;
        _notify();
      }
    }
  }

  Future<void> _startMode(String host) async {
    final owner = ownerLauncher;
    if (owner != null) {
      await _startOwner(host, owner);
      return;
    }
    await _startLegacy(host);
  }

  Future<void> _startOwner(String host, SingleOwnerLauncher owner) async {
    try {
      await ensureOwner();
      final run = _ownerRun;
      if (run == null) throw StateError('本机工坊 owner 没有启动。');
      if (_disposed || _stopRequested) {
        await run.stop();
        _ownerRun = null;
        if (!_disposed) {
          _state = LanWorkshopState.off;
          _notify();
        }
        return;
      }
      final shareToken = tokenGenerator();
      if (!_tokenPattern.hasMatch(shareToken)) {
        throw StateError('生成的局域网凭据不符合长度和字符要求。');
      }
      final api =
          await run.attachSharing(host: host, port: port, token: shareToken);
      if (_disposed || _stopRequested) {
        await run.detachSharing();
        if (!_disposed) {
          _state = LanWorkshopState.off;
          _notify();
        }
        return;
      }
      _sharingToken = shareToken;
      _sharingApi = api;
      _state = LanWorkshopState.running;
      _notice = '已把同一个工坊会话开放到 $host；关闭共享不会停止电脑上的创作会话。';
      _notify();
    } on TimeoutException {
      await _abortPendingOwner();
      if (!_disposed) {
        if (_stopRequested) {
          _state = LanWorkshopState.off;
          _notice = '已取消开启局域网共享。';
        } else {
          _state = LanWorkshopState.failed;
          _error = '本机工坊在 ${startTimeout.inSeconds} 秒内没有完成启动。';
        }
        _notify();
      }
    } catch (error) {
      await _abortPendingOwner();
      if (!_disposed) {
        if (_stopRequested) {
          _state = LanWorkshopState.off;
          _notice = '已取消开启局域网共享。';
        } else {
          _state = LanWorkshopState.failed;
          _error = '$error';
        }
        _notify();
      }
    } finally {
      _pendingOwner = null;
    }
  }

  Future<void> _abortPendingOwner() async {
    final pending = _pendingOwner;
    _pendingOwner = null;
    if (pending != null) {
      try {
        await pending.abort();
      } catch (_) {
        // The owner start path owns its bounded cleanup.
      }
    }
  }

  /// Starts the loopback owner without attaching the LAN listener.
  ///
  /// The desktop entry uses this path, so the original shared page works with
  /// LAN sharing off.  The one owner is reused when sharing is turned on.
  Future<void> ensureOwner() async {
    final owner = ownerLauncher;
    if (owner == null || _ownerRun != null) return;
    if (_state == LanWorkshopState.stopping) {
      throw StateError('本机工坊正在关闭。');
    }
    // An explicit desktop request is a fresh intent, so a previous stop does
    // not abort the owner this call (re)starts.
    _stopRequested = false;
    final pending = _ownerStarting;
    if (pending != null) {
      await pending;
      return;
    }
    final starting = _ownerStarting = _beginOwner(owner);
    try {
      await starting;
    } finally {
      if (identical(_ownerStarting, starting)) _ownerStarting = null;
    }
  }

  Future<void> _beginOwner(SingleOwnerLauncher owner) async {
    if (_prerequisiteError != null) {
      throw StateError(_prerequisiteError!);
    }
    final session = await owner.beginOwner(port: port);
    _pendingOwner = session;
    try {
      if (_disposed || _stopRequested) {
        await session.abort();
        throw StateError('本机工坊启动已取消。');
      }
      final run = await session.ready.timeout(startTimeout);
      _pendingOwner = null;
      if (_disposed || _stopRequested) {
        await run.stop();
        throw StateError('本机工坊启动已取消。');
      }
      _ownerRun = run;
      unawaited(_watchOwnerExit(run));
      _notify();
    } catch (_) {
      if (identical(_pendingOwner, session)) {
        await _abortPendingOwner();
      }
      rethrow;
    }
  }

  Future<void> _watchOwnerExit(SingleOwnerRun run) async {
    int code;
    try {
      code = await run.exitCode;
    } catch (_) {
      code = -1;
    }
    if (_disposed || !identical(_ownerRun, run)) return;
    _ownerRun = null;
    _sharingApi = null;
    _sharingToken = null;
    if (_state == LanWorkshopState.running ||
        _state == LanWorkshopState.starting) {
      _state = LanWorkshopState.failed;
      _error = '本机工坊已退出（退出码 $code）。';
      _notify();
    }
  }

  Future<void> _startLegacy(String host) async {
    LanWorkshopStart? session;
    try {
      session = await launcher.begin(
        host: host,
        port: port,
        authoring: _authoring,
      );
      _pendingStart = session;
      if (_disposed || _stopRequested) {
        await session.abort();
        if (!_disposed) {
          _state = LanWorkshopState.off;
          _notify();
        }
        return;
      }
      final run = await session.ready.timeout(startTimeout);
      if (_disposed || _stopRequested) {
        await run.stop();
        if (!_disposed) {
          _state = LanWorkshopState.off;
          _notify();
        }
        return;
      }
      _run = run;
      _state = LanWorkshopState.running;
      _notice = '局域网工坊已开启。手机与电脑连同一个 Wi-Fi 后，用手机工坊扫描二维码。';
      _notify();
      unawaited(_watchExit(run));
    } on TimeoutException {
      await session?.abort();
      if (!_disposed) {
        if (_stopRequested) {
          _state = LanWorkshopState.off;
          _notice = '已取消启动局域网工坊。';
        } else {
          _state = LanWorkshopState.failed;
          _error = '局域网工坊在 ${startTimeout.inSeconds} 秒内没有完成启动。';
        }
        _notify();
      }
    } catch (error) {
      await session?.abort();
      if (!_disposed) {
        if (_stopRequested) {
          _state = LanWorkshopState.off;
          _notice = '已取消启动局域网工坊。';
        } else {
          _state = LanWorkshopState.failed;
          _error = '$error';
        }
        _notify();
      }
    } finally {
      if (identical(_pendingStart, session)) _pendingStart = null;
    }
  }

  Future<void> _watchExit(LanWorkshopRun run) async {
    int code;
    try {
      code = await run.exitCode;
    } catch (_) {
      code = -1;
    }
    if (_disposed ||
        !identical(_run, run) ||
        _state != LanWorkshopState.running) {
      return;
    }
    _run = null;
    _state = LanWorkshopState.failed;
    _error = '局域网工坊已退出（退出码 $code）。';
    _notify();
  }

  Future<void> stop() async {
    if (singleOwner) {
      await _stopOwner();
      return;
    }
    if (_state == LanWorkshopState.off || _state == LanWorkshopState.stopping) {
      return;
    }
    _stopRequested = true;
    if (_state == LanWorkshopState.starting) {
      final session = _pendingStart;
      if (session != null) await session.abort();
      final starting = _starting;
      if (starting != null) {
        try {
          await starting.timeout(stopTimeout);
        } catch (_) {
          // The startup path owns its bounded cleanup.
        }
      }
      if (!_disposed &&
          _state == LanWorkshopState.starting &&
          _starting == null) {
        _state = LanWorkshopState.off;
        _notice = '已取消启动局域网工坊。';
        _notify();
      }
      return;
    }
    final run = _run;
    if (run == null) {
      _state = LanWorkshopState.off;
      _notify();
      return;
    }
    _state = LanWorkshopState.stopping;
    _notify();
    try {
      await run.stop();
    } catch (error) {
      _error = '关闭局域网工坊时出现问题：$error';
    }
    if (identical(_run, run)) _run = null;
    if (!_disposed) {
      _state = LanWorkshopState.off;
      _notice = '局域网工坊已关闭。';
      _notify();
    }
  }

  /// Stops the single owner only after the host confirms it is idle.
  ///
  /// This path never kills a timed-out child and never clears [_ownerRun]
  /// after a failed confirmation, so the caller can retry instead of exiting
  /// Docker Desktop while a write or build may still be running.
  Future<void> stopOwnerForShutdown() async {
    if (!singleOwner) {
      await stop();
      return;
    }
    _stopRequested = true;
    if (_ownerStarting != null ||
        _pendingOwner != null ||
        _state == LanWorkshopState.starting) {
      throw StateError('本机工坊仍在启动，请等启动结束后再关闭。');
    }
    final run = _ownerRun;
    if (run == null) {
      _sharingApi = null;
      _sharingToken = null;
      if (!_disposed && _state != LanWorkshopState.off) {
        _state = LanWorkshopState.off;
        _notify();
      }
      return;
    }
    if (_state == LanWorkshopState.stopping) {
      throw StateError('本机工坊正在关闭。');
    }
    _state = LanWorkshopState.stopping;
    _notify();
    try {
      final error = await run.prepareShutdown();
      if (error != null) throw StateError(error);
      await run.stopForShutdown();
    } catch (error) {
      try {
        await run.cancelShutdown();
      } catch (_) {
        // Best effort: a dead child cannot reopen the gate.
      }
      if (!_disposed && identical(_ownerRun, run)) {
        _state = LanWorkshopState.running;
        _error = '关闭本机工坊失败：$error';
        _notice = '本机工坊仍在运行；没有退出 Docker Desktop。';
        _notify();
      }
      rethrow;
    }
    if (identical(_ownerRun, run)) _ownerRun = null;
    _sharingApi = null;
    _sharingToken = null;
    if (!_disposed) {
      _state = LanWorkshopState.off;
      _notice = '本机工坊已安全关闭。';
      _notify();
    }
  }

  Future<void> _stopOwner() async {
    _stopRequested = true;
    if (_state == LanWorkshopState.starting || _starting != null) {
      await _abortPendingOwner();
      final starting = _starting;
      if (starting != null) {
        try {
          await starting.timeout(stopTimeout);
        } catch (_) {
          // The owner startup path owns its bounded cleanup.
        }
      }
      if (!_disposed && _state == LanWorkshopState.starting) {
        _state = LanWorkshopState.off;
        _notice = '已取消开启局域网共享。';
        _notify();
      }
    }
    final run = _ownerRun;
    if (run == null) {
      if (!_disposed && _state != LanWorkshopState.off) {
        _state = LanWorkshopState.off;
        _notify();
      }
      return;
    }
    if (_sharingApi != null) {
      try {
        await run.detachSharing();
      } catch (error) {
        _error = '关闭局域网共享时出现问题：$error';
      }
    }
    _state = LanWorkshopState.stopping;
    _notify();
    try {
      await run.stop();
    } catch (error) {
      _error = '关闭本机工坊时出现问题：$error';
    }
    if (identical(_ownerRun, run)) _ownerRun = null;
    _sharingApi = null;
    _sharingToken = null;
    if (!_disposed) {
      _state = LanWorkshopState.off;
      _notice = '本机工坊与局域网共享已关闭。';
      _notify();
    }
  }

  /// Detaches only the private LAN listener; the local shared session stays.
  Future<void> detachSharing() async {
    final run = _ownerRun;
    if (run == null || _sharingApi == null) return;
    try {
      await run.detachSharing();
      _error = null;
      _notice = '已关闭局域网共享，电脑上的创作会话仍在运行。';
    } catch (error) {
      _error = '关闭局域网共享时出现问题：$error';
    }
    _sharingApi = null;
    _sharingToken = null;
    if (!_disposed) {
      _state = LanWorkshopState.off;
      _notify();
    }
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    final session = _pendingStart;
    if (session != null) unawaited(session.abort());
    final pendingOwner = _pendingOwner;
    if (pendingOwner != null) unawaited(pendingOwner.abort());
    final run = _run;
    if (run != null) unawaited(run.stop());
    final owner = _ownerRun;
    if (owner != null) {
      unawaited(() async {
        try {
          await owner.detachSharing();
        } catch (_) {
          // The owner stop below is the bounded cleanup path.
        }
        await owner.stop();
      }());
    }
    super.dispose();
  }
}

/// A [LanProcess] adapter over a real child process.
class ProcessLanProcess implements LanProcess {
  ProcessLanProcess(this._process) {
    _lines = StreamIterator(
      _process.stdout
          .transform(const Utf8Decoder(allowMalformed: true))
          .transform(const LineSplitter()),
    );
    unawaited(_process.stderr
        .transform(const Utf8Decoder(allowMalformed: true))
        .transform(const LineSplitter())
        .forEach((line) {
      if (line.isEmpty) return;
      _diagnostics += '$line\n';
      if (_diagnostics.length > 4000) {
        _diagnostics = _diagnostics.substring(_diagnostics.length - 4000);
      }
    }));
  }

  final Process _process;
  late final StreamIterator<String> _lines;
  String _diagnostics = '';

  @override
  String get diagnostics => _diagnostics.trim();

  @override
  Future<String> readLine(Duration timeout) async {
    if (!await _lines.moveNext().timeout(timeout)) {
      throw StateError('局域网工坊后端没有返回启动信息。');
    }
    return _lines.current;
  }

  @override
  Future<void> writeLine(String line) async {
    _process.stdin.writeln(line);
    await _process.stdin.flush();
  }

  @override
  Future<void> closeInput() => _process.stdin.close();

  @override
  Future<int> get exitCode => _process.exitCode;

  @override
  void kill() {
    _process.kill();
  }
}
