import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart' as crypto;
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';

import 'app_update_backend.dart';
import 'app_update_models.dart';

const _channel = MethodChannel('crabit/app_update');
const _maxManifestBytes = 64 * 1024;
const _maxDownloadBytes = 512 * 1024 * 1024;
const _fallbackVersionName =
    String.fromEnvironment('CRABIT_APP_VERSION_NAME', defaultValue: '1.0.0');
const _fallbackVersionCode =
    int.fromEnvironment('CRABIT_APP_VERSION_CODE', defaultValue: 1);

AppUpdateBackend createAppUpdateBackend() => const _IoBackend();

class _IoBackend implements AppUpdateBackend {
  const _IoBackend();

  @override
  String get platform {
    if (Platform.isAndroid) return 'android';
    if (Platform.isWindows) return 'windows';
    return 'other';
  }

  @override
  bool get supported => Platform.isAndroid || Platform.isWindows;

  @override
  Future<AppVersion> version() async {
    if (Platform.isAndroid) {
      try {
        final value =
            await _channel.invokeMapMethod<String, dynamic>('version');
        final code = value?['versionCode'];
        final name = value?['versionName'];
        if (code is int && name is String && name.isNotEmpty) {
          return AppVersion(code: code, name: name);
        }
      } on PlatformException {
        // Fall through to the compile-time values.
      }
    }
    if (Platform.isWindows) {
      final fromDisk = await _readWindowsVersionFile();
      if (fromDisk != null) return fromDisk;
    }
    return const AppVersion(
      code: _fallbackVersionCode,
      name: _fallbackVersionName,
    );
  }

  Future<AppVersion?> _readWindowsVersionFile() async {
    try {
      final exe = File(Platform.resolvedExecutable);
      final file = File(
        '${exe.parent.path}${Platform.pathSeparator}version.json',
      );
      if (!await file.exists()) return null;
      final text = await file.readAsString();
      if (text.length > 4096) return null;
      final value = jsonDecode(text);
      if (value is! Map<String, dynamic>) return null;
      final code = value['versionCode'];
      final name = value['versionName'];
      if (code is int && name is String && name.isNotEmpty) {
        return AppVersion(code: code, name: name);
      }
    } on Object {
      // A missing or malformed version file is not fatal; use the build
      // constants instead.
    }
    return null;
  }

  @override
  Future<Map<String, dynamic>> fetchJson(Uri uri) async {
    final client = HttpClient()
      ..connectionTimeout = const Duration(seconds: 20);
    try {
      final request = await client.getUrl(uri);
      request.followRedirects = true;
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      final response =
          await request.close().timeout(const Duration(seconds: 30));
      if (response.statusCode != HttpStatus.ok) {
        throw AppUpdateException('更新服务器返回 ${response.statusCode}。');
      }
      final bytes = <int>[];
      await for (final chunk in response.timeout(const Duration(seconds: 30))) {
        if (bytes.length + chunk.length > _maxManifestBytes) {
          throw const AppUpdateException('更新清单过大。');
        }
        bytes.addAll(chunk);
      }
      final value = jsonDecode(utf8.decode(bytes));
      if (value is! Map<String, dynamic>) {
        throw const AppUpdateException('更新清单格式不正确。');
      }
      return value;
    } on AppUpdateException {
      rethrow;
    } on TimeoutException {
      throw const AppUpdateException('连接更新服务器超时。');
    } on Object catch (error) {
      throw AppUpdateException('无法连接更新服务器：$error');
    } finally {
      client.close(force: true);
    }
  }

  @override
  Future<String> download(
    Uri uri, {
    required String sha256,
    required String kind,
    int? size,
    void Function(int received, int total)? onProgress,
  }) async {
    final base = await getTemporaryDirectory();
    final directory = Directory(
      '${base.path}${Platform.pathSeparator}crabit-updates',
    );
    await directory.create(recursive: true);
    await _removeOldDownloads(directory);

    final file = File(
      '${directory.path}${Platform.pathSeparator}'
      'update-${DateTime.now().microsecondsSinceEpoch}'
      '${_extensionForKind(kind)}',
    );
    final client = HttpClient()
      ..connectionTimeout = const Duration(seconds: 20)
      ..autoUncompress = false;
    IOSink? sink;
    var completed = false;
    try {
      final request = await client.getUrl(uri);
      request.followRedirects = true;
      final response =
          await request.close().timeout(const Duration(seconds: 30));
      if (response.statusCode != HttpStatus.ok) {
        throw AppUpdateException('下载更新失败：HTTP ${response.statusCode}。');
      }
      final total =
          size ?? (response.contentLength > 0 ? response.contentLength : 0);
      final digestSink = _DigestSink();
      final hashSink = crypto.sha256.startChunkedConversion(digestSink);
      sink = file.openWrite();
      var received = 0;
      await for (final chunk in response.timeout(const Duration(seconds: 60))) {
        received += chunk.length;
        if (received > _maxDownloadBytes) {
          throw const AppUpdateException('更新包过大。');
        }
        hashSink.add(chunk);
        sink.add(chunk);
        onProgress?.call(received, total);
      }
      await sink.flush();
      await sink.close();
      sink = null;
      hashSink.close();
      final actual = digestSink.value;
      if (actual == null || actual.toString() != sha256) {
        throw const AppUpdateException('更新包校验失败：SHA-256 不匹配。');
      }
      if (size != null && received != size) {
        throw AppUpdateException('更新包大小不正确：$received / $size 字节。');
      }
      completed = true;
      return file.path;
    } finally {
      await sink?.close();
      client.close(force: true);
      if (!completed) {
        try {
          if (await file.exists()) await file.delete();
        } on Object {
          // Best-effort cleanup; the next update removes stale files anyway.
        }
      }
    }
  }

  Future<void> _removeOldDownloads(Directory directory) async {
    try {
      await for (final entry in directory.list()) {
        if (entry is File &&
            entry.path
                .split(Platform.pathSeparator)
                .last
                .startsWith('update-')) {
          await entry.delete();
        }
      }
    } on Object {
      // Old files are optional; a failed cleanup must not block an update.
    }
  }

  @override
  Future<void> install(String path, {required String kind}) async {
    if (Platform.isAndroid) {
      if (kind != 'apk') {
        throw const AppUpdateException('Android 更新必须是 APK。');
      }
      try {
        await _channel.invokeMethod<void>('install', {'path': path});
      } on PlatformException catch (error) {
        if (error.code == 'permission_required') {
          await openInstallSettings();
          throw const AppUpdatePermissionException(
            '请先允许 Crabit 安装未知应用，然后返回再点一次安装。',
          );
        }
        throw AppUpdateException(error.message ?? '无法打开系统安装界面。');
      }
      return;
    }
    if (Platform.isWindows) {
      if (kind == 'installer' || kind == 'exe') {
        await Process.start(
          path,
          const ['/SILENT', '/CLOSEAPPLICATIONS', '/RESTARTAPPLICATIONS'],
          mode: ProcessStartMode.detached,
        );
        exit(0);
      }
      await _installWindowsZip(File(path));
      exit(0);
    }
    throw const AppUpdateException('当前平台不支持应用内更新。');
  }

  @override
  Future<void> openInstallSettings() async {
    if (!Platform.isAndroid) return;
    try {
      await _channel.invokeMethod<void>('openInstallSettings');
    } on PlatformException catch (error) {
      throw AppUpdateException(error.message ?? '无法打开安装权限设置。');
    }
  }

  Future<void> _installWindowsZip(File zip) async {
    await _log('zip install start: ${zip.path}');
    if (!await zip.exists()) {
      throw const AppUpdateException('更新包不存在。');
    }
    final exe = File(Platform.resolvedExecutable);
    final destination = exe.parent.path;
    final probe = File(
      '$destination${Platform.pathSeparator}.crabit-update-write-test',
    );
    try {
      await probe.writeAsString('ok', flush: true);
      await probe.delete();
    } on Object {
      throw const AppUpdateException('当前安装目录不可写，请用安装包更新。');
    }
    await _log('destination writable: $destination');

    final temp = await getTemporaryDirectory();
    final script = File(
      '${temp.path}${Platform.pathSeparator}'
      'crabit-update-${DateTime.now().microsecondsSinceEpoch}.ps1',
    );
    await script.writeAsString(_windowsUpdateScript, flush: true);
    await _log('script written: ${script.path}');
    final exeName =
        Platform.resolvedExecutable.split(Platform.pathSeparator).last;
    final ready = File(
      '${temp.path}${Platform.pathSeparator}'
      'crabit-update-ready-${DateTime.now().microsecondsSinceEpoch}.flag',
    );
    try {
      await _log('starting helper pid=$pid destination=$destination');
      await Process.start(
        'powershell.exe',
        [
          '-NoProfile',
          '-ExecutionPolicy',
          'Bypass',
          '-File',
          script.path,
          '-ProcessId',
          pid.toString(),
          '-Zip',
          zip.path,
          '-Destination',
          destination,
          '-ExeName',
          exeName,
          '-ReadyFile',
          ready.path,
        ],
        workingDirectory: temp.path,
        mode: ProcessStartMode.normal,
      );
      final deadline = DateTime.now().add(const Duration(seconds: 10));
      while (!await ready.exists()) {
        if (DateTime.now().isAfter(deadline)) {
          throw const AppUpdateException('更新程序没有启动，请重试。');
        }
        await Future<void>.delayed(const Duration(milliseconds: 100));
      }
      try {
        await ready.delete();
      } on Object {
        // The helper removes its own marker too.
      }
      await _log('helper ready');
    } on AppUpdateException {
      rethrow;
    } on Object catch (error) {
      await _log('helper failed: $error');
      throw AppUpdateException('无法启动更新程序：$error');
    }
  }
}

Future<void> _log(String message) async {
  try {
    await File(
      '${Directory.systemTemp.path}${Platform.pathSeparator}crabit-backend.log',
    ).writeAsString(
      '${DateTime.now().toIso8601String()} $message\n',
      mode: FileMode.append,
      flush: true,
    );
  } on Object {
    // Diagnostics must never block an update.
  }
}

String _extensionForKind(String kind) {
  switch (kind) {
    case 'apk':
      return '.apk';
    case 'zip':
      return '.zip';
    case 'installer':
      return '.exe';
    default:
      return '.bin';
  }
}

class _DigestSink implements Sink<crypto.Digest> {
  crypto.Digest? value;

  @override
  void add(crypto.Digest data) {
    value = data;
  }

  @override
  void close() {}
}

/// The Windows helper waits for the old process, swaps the whole application
/// folder, and restarts the new executable. It runs from TEMP, not from the
/// folder being replaced.
const _windowsUpdateScript = r'''
param(
  [Parameter(Mandatory=$true)][int]$ProcessId,
  [Parameter(Mandatory=$true)][string]$Zip,
  [Parameter(Mandatory=$true)][string]$Destination,
  [Parameter(Mandatory=$true)][string]$ExeName,
  [Parameter(Mandatory=$true)][string]$ReadyFile
)
$ErrorActionPreference = 'Stop'
$log = Join-Path $env:TEMP 'crabit-update.log'
function Write-Log([string]$message) {
  Add-Content -LiteralPath $log -Value ((Get-Date).ToString('s') + ' ' + $message)
}
$stage = $null
$backup = $null
try {
  Set-Content -LiteralPath $ReadyFile -Value 'started' -Encoding ASCII
  $deadline = (Get-Date).AddMinutes(2)
  while ((Get-Process -Id $ProcessId -ErrorAction SilentlyContinue) -and
         (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 400
  }
  Start-Sleep -Milliseconds 800
  $stage = Join-Path $env:TEMP ('crabit-update-' + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $stage | Out-Null
  Expand-Archive -LiteralPath $Zip -DestinationPath $stage -Force
  $newExe = Get-ChildItem -LiteralPath $stage -Recurse -Filter $ExeName -File |
    Select-Object -First 1
  if (-not $newExe) { throw "更新包中没有 $ExeName" }
  $source = $newExe.Directory.FullName
  $parent = Split-Path -Parent $Destination
  $leaf = Split-Path -Leaf $Destination
  $backup = Join-Path $parent ($leaf + '.old-' + [guid]::NewGuid().ToString('N'))
  Rename-Item -LiteralPath $Destination -NewName (Split-Path -Leaf $backup)
  try {
    Move-Item -LiteralPath $source -Destination $Destination
    $newProcess = Start-Process -FilePath (Join-Path $Destination $ExeName) -PassThru
    Start-Sleep -Seconds 3
    if ($newProcess.HasExited -and $newProcess.ExitCode -ne 0) {
      throw "新版本启动失败（退出码 $($newProcess.ExitCode)）"
    }
    Remove-Item -LiteralPath $backup -Recurse -Force -ErrorAction SilentlyContinue
    $backup = $null
  } catch {
    if (Test-Path -LiteralPath $Destination) {
      Remove-Item -LiteralPath $Destination -Recurse -Force -ErrorAction SilentlyContinue
    }
    Rename-Item -LiteralPath $backup -NewName $leaf
    $backup = $null
    Start-Process -FilePath (Join-Path $Destination $ExeName)
    throw
  }
} catch {
  Write-Log $_.Exception.Message
} finally {
  if ($stage) {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
  }
  if ($backup -and (Test-Path -LiteralPath $backup) -and
      -not (Test-Path -LiteralPath $Destination)) {
    Rename-Item -LiteralPath $backup -NewName (Split-Path -Leaf $Destination) -ErrorAction SilentlyContinue
  }
  Remove-Item -LiteralPath $Zip -Force -ErrorAction SilentlyContinue
  Remove-Item -LiteralPath $ReadyFile -Force -ErrorAction SilentlyContinue
}
''';
