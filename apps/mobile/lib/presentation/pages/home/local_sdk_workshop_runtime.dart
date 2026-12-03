import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';

import 'windows_lan_workshop.dart';
import 'workshop_runtime.dart';

// Existing workshop imports keep seeing the shared types.
export 'workshop_runtime.dart';

const _rootDefine = String.fromEnvironment('CRABIT_WORKSHOP_ROOT');
const _dart = String.fromEnvironment('CRABIT_WORKSHOP_DART');
const _image = String.fromEnvironment('CRABIT_WORKSHOP_SDK_IMAGE');
const _offlineSdkSha256 =
    String.fromEnvironment('CRABIT_WORKSHOP_OFFLINE_SDK_SHA256');
const _offlineSdkImage =
    String.fromEnvironment('CRABIT_WORKSHOP_OFFLINE_SDK_IMAGE');
const _offlineAuthorBaseSha256 =
    String.fromEnvironment('CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_SHA256');
const _offlineAuthorBaseImage =
    String.fromEnvironment('CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_IMAGE');
const _offlineAuthorSha256 =
    String.fromEnvironment('CRABIT_WORKSHOP_OFFLINE_AUTHOR_SHA256');
const _offlineAuthorImage =
    String.fromEnvironment('CRABIT_WORKSHOP_OFFLINE_AUTHOR_IMAGE');
const _offlinePins = [
  _offlineSdkSha256,
  _offlineSdkImage,
  _offlineAuthorBaseSha256,
  _offlineAuthorBaseImage,
  _offlineAuthorSha256,
  _offlineAuthorImage,
];
const _sdkProgressPrefix = 'CRABIT_SDK_PROGRESS ';
const _lanStageDefine = String.fromEnvironment('CRABIT_WORKSHOP_LAN_STAGE');
const _lanRevisionDefine =
    String.fromEnvironment('CRABIT_WORKSHOP_LAN_REVISION');
const _lanAuthorWeb = bool.fromEnvironment('CRABIT_WORKSHOP_AUTHOR_WEB');
const workshopSingleOwnerEnabled =
    bool.fromEnvironment('CRABIT_WORKSHOP_SINGLE_OWNER');
const _wsl = 'Ubuntu-22.04';
final _imageId = RegExp(r'^sha256:[0-9a-f]{64}$');
final _commitId = RegExp(r'^[0-9a-f]{40}(?:[0-9a-f]{24})?$');
final _buildHex = RegExp(r'^[0-9a-f]{32}$');
final _buildSha = RegExp(r'^[0-9a-f]{64}$');

String get workshopRuntimeRoot {
  if (_rootDefine.isNotEmpty) return _rootDefine;
  if (!Platform.isWindows) return '';
  final runtime = Directory.fromUri(
    File(Platform.resolvedExecutable).parent.uri.resolve('workshop-runtime/'),
  );
  return runtime.existsSync() ? runtime.path : '';
}

String get _root => workshopRuntimeRoot;

// Ninja can keep printing warnings from parallel jobs after the actual error.
// Keep the first compiler diagnostic separately from the end of the log.
class _Diagnostics {
  static const _limit = 4000;
  static final _compilerError = RegExp(r': (?:fatal )?error:');
  String _tail = '';
  String? _firstError;

  void add(String line) {
    if (_firstError == null && _compilerError.hasMatch(line)) {
      _firstError = line.length > _limit ? line.substring(0, _limit) : line;
    }
    _tail += '$line\n';
    if (_tail.length > _limit) {
      _tail = _tail.substring(_tail.length - _limit);
    }
  }

  String get text {
    final error = _firstError;
    return (error != null && !_tail.contains(error)
            ? '$error\n…\n$_tail'
            : _tail)
        .trim();
  }
}

class WorkshopVersion implements WorkshopVersionHandle {
  WorkshopVersion(
    this.directory,
    this.wslDirectory,
    this.digest, {
    WorkshopSavedBuild? archivedBuild,
    Future<WorkshopFlashBundle> Function()? fetchFlashBundle,
  })  : _archivedBuild = archivedBuild,
        _fetchFlashBundle = fetchFlashBundle;

  /// The Windows staging directory. The A7 deployment API requires it.
  final Directory directory;
  final String wslDirectory;
  @override
  final String digest;
  WorkshopSavedBuild? _archivedBuild;
  Future<WorkshopFlashBundle> Function()? _fetchFlashBundle;
  @override
  WorkshopSavedBuild? get archivedBuild => _archivedBuild;
  @override
  Future<WorkshopFlashBundle> fetchFlashBundle() =>
      _fetchFlashBundle?.call() ?? Future.error(StateError('无可用的 Docker 固件。'));
  String get snapshot => '$wslDirectory/snapshot';
  @override
  String get label => digest.substring(0, 12);
  @override
  String get runtimeKey => directory.path;
}

class _Child {
  _Child(this.process, {bool retainDiagnostics = true}) {
    lines = StreamIterator(
      process.stdout.transform(utf8.decoder).transform(const LineSplitter()),
    );
    _stderrDone = process.stderr
        .transform(const Utf8Decoder(allowMalformed: true))
        .transform(const LineSplitter())
        .forEach((line) {
      if (retainDiagnostics) _diagnostics.add(line);
    });
  }

  final Process process;
  late final StreamIterator<String> lines;
  final _diagnostics = _Diagnostics();
  late final Future<void> _stderrDone;

  Future<String> line(Duration timeout) async {
    if (!await lines.moveNext().timeout(timeout)) {
      throw StateError(
        _diagnostics.text.isEmpty ? '本机进程未返回结果。' : _diagnostics.text,
      );
    }
    return lines.current;
  }

  Future<void>? _closing;

  Future<void> close() => _closing ??= _close();

  Future<void> _close() async {
    unawaited(lines.cancel());
    try {
      await process.stdin.close().timeout(const Duration(seconds: 2));
      await process.exitCode.timeout(const Duration(seconds: 12));
      await _stderrDone.timeout(const Duration(seconds: 2));
    } catch (_) {
      process.kill();
    }
  }
}

Map<String, dynamic> _json(String line) =>
    (jsonDecode(line) as Map).cast<String, dynamic>();

class _LocalWorkshopAuthor implements WorkshopAuthor {
  _LocalWorkshopAuthor._(this._child, this.url, this.pairUrl) {
    unawaited(_read());
  }

  final _Child _child;
  @override
  final Uri url;
  @override
  final Uri? pairUrl;
  @override
  bool usable = true;
  Completer<Map<String, dynamic>>? _pending;
  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  Future<void> _read() async {
    try {
      while (await _child.lines.moveNext()) {
        final result = _json(_child.lines.current);
        if (result['event'] == 'workshop_tool') {
          unawaited(_handleTool(result));
        } else if (_pending case final pending? when !pending.isCompleted) {
          pending.complete(result);
        }
      }
    } catch (_) {
      // A broken protocol stream cannot serve further commands.
    } finally {
      usable = false;
      if (_pending case final pending? when !pending.isCompleted) {
        pending.completeError(StateError('OpenCode 创作会话已断开；请重新启动。'));
      }
    }
  }

  Future<void> _handleTool(Map<String, dynamic> request) async {
    final id = request['call_id'];
    if (id is! String || !_buildHex.hasMatch(id)) return;
    final reply = <String, Object>{'command': 'tool_reply', 'call_id': id};
    try {
      final handler = toolHandler;
      if (handler == null) throw StateError('工坊窗口暂不可用。');
      reply['content'] = await handler(
        request['name'] as String,
        (request['arguments'] as Map).cast<String, dynamic>(),
      );
    } catch (error) {
      final message = '$error';
      reply['error'] =
          message.length <= 8000 ? message : message.substring(0, 8000);
    }
    try {
      if (usable) _child.process.stdin.writeln(jsonEncode(reply));
    } catch (_) {
      // A closed author session cannot use the reply.
    }
  }

  Future<Map<String, dynamic>> _command(Map<String, String> command) async {
    if (!usable || _pending != null) throw StateError('OpenCode 会话忙或已断开。');
    final pending = _pending = Completer<Map<String, dynamic>>();
    try {
      _child.process.stdin.writeln(jsonEncode(command));
      final result = await pending.future.timeout(const Duration(seconds: 90));
      if (result['ok'] != true) {
        throw StateError('${result['error'] ?? '无法冻结当前草稿。'}');
      }
      return result;
    } on TimeoutException {
      usable = false;
      await close();
      rethrow;
    } finally {
      _pending = null;
    }
  }

  Future<Map<String, dynamic>> freeze(String snapshot, {bool tool = false}) =>
      _command({
        'command': 'freeze',
        'snapshot': snapshot,
        'sdk_image_id': _image,
        if (tool) 'from_tool': 'true',
      });

  @override
  Future<Uri> pair() async =>
      Uri.parse((await _command({'command': 'pair'}))['pair_url'] as String);

  @override
  Future<void> close() => _child.close();
}

class _LocalWorkshopPreview implements WorkshopPreview {
  _LocalWorkshopPreview._(this._bridge, this._socket);

  final _Child _bridge;
  final WebSocket _socket;
  Future<void>? _closing;
  int _keySequence = 0;
  Completer<void>? _keyAck;

  @override
  String get diagnostics => _bridge._diagnostics.text;
  @override
  Stream<Uint8List> get frames async* {
    await for (final message in _socket) {
      if (message == 'ack:$_keySequence') {
        if (_keyAck case final ack? when !ack.isCompleted) ack.complete();
      } else if (message is List<int> && message.length == 1024) {
        yield Uint8List.fromList(message);
      } else {
        throw const FormatException('NanoUI 预览帧格式错误。');
      }
    }
  }

  @override
  Future<void> simulate(String event) async {
    if (_socket.readyState != WebSocket.open || _keyAck != null) {
      throw StateError('模拟器忙或已断开。');
    }
    final ack = _keyAck = Completer<void>();
    try {
      _socket.add('key:${++_keySequence}:$event');
      await ack.future.timeout(const Duration(seconds: 3));
    } finally {
      _keyAck = null;
    }
  }

  @override
  void send(String event) {
    if (_socket.readyState == WebSocket.open) _socket.add(event);
  }

  @override
  Future<void> close() => _closing ??= _close();

  Future<void> _close() async {
    try {
      await _socket.close().timeout(const Duration(seconds: 2));
    } catch (_) {
      // Always stop the bridge even when the preview has already disconnected.
    } finally {
      try {
        await _bridge.process.exitCode.timeout(const Duration(seconds: 4));
      } on TimeoutException {
        _bridge.process.kill();
      }
      await _bridge.close();
    }
  }
}

class LocalSdkWorkshopRuntime implements WorkshopRuntime {
  final _sdkPreparation = ValueNotifier<String?>(null);

  ValueListenable<String?> get sdkPreparation => _sdkPreparation;
  String? _wslState;
  String? _repo;
  Future<void>? _initializing;
  final _stageByVersion = <WorkshopVersion, String>{};
  final _trialReceipts = <WorkshopVersion, Map<String, dynamic>>{};

  String get _session => _wslState!;

  // For the standalone SDK smoke tools, not a Windows filesystem path.
  String get draftWslDirectory => '${_wslState!}/project';

  List<String> _wslArgs(List<String> args) => ['-d', _wsl, '--', ...args];
  List<String> _python(String script, List<String> args) =>
      _wslArgs(['python3', '-B', '$_repo/sdk/$script', ...args]);

  Future<String> _run(
    List<String> args, {
    Duration timeout = const Duration(seconds: 60),
    String? input,
    int stdoutLimit = 4 * 1024 * 1024,
  }) =>
      _runProcess('wsl.exe', args,
          timeout: timeout, input: input, stdoutLimit: stdoutLimit);

  Future<String> _runProcess(
    String executable,
    List<String> args, {
    String? workingDirectory,
    Map<String, String>? environment,
    Duration timeout = const Duration(seconds: 60),
    String? input,
    int stdoutLimit = 4 * 1024 * 1024,
    void Function(String)? onDiagnostic,
  }) async {
    final process = await Process.start(
      executable,
      args,
      workingDirectory: workingDirectory,
      environment: environment,
    );
    final diagnostics = _Diagnostics();
    final outputBuffer = BytesBuilder(copy: false);
    var oversized = false;
    final (status, _, _, _) = await (
      process.exitCode,
      process.stdout.forEach((bytes) {
        if (oversized) return;
        if (outputBuffer.length + bytes.length > stdoutLimit) {
          oversized = true;
          process.kill();
        } else {
          outputBuffer.add(bytes);
        }
      }),
      process.stderr
          .transform(const Utf8Decoder(allowMalformed: true))
          .transform(const LineSplitter())
          .forEach((line) {
        if (onDiagnostic != null && line.startsWith(_sdkProgressPrefix)) {
          try {
            final progress = jsonDecode(line.substring(_sdkProgressPrefix.length));
            final message = progress is Map ? progress['message'] : null;
            if (message is String && message.isNotEmpty && message.length <= 300) {
              onDiagnostic(message);
            }
          } on FormatException {
            return;
          }
        } else {
          diagnostics.add(line);
        }
      }),
      Future<void>(() async {
        if (input != null) process.stdin.write(input);
        await process.stdin.close();
      }),
    ).wait.timeout(
      timeout,
      onTimeout: () {
        process.kill();
        throw StateError('本机进程超时（${timeout.inSeconds} 秒），请检查 WSL Docker 后重试。');
      },
    );
    if (oversized) throw StateError('Docker 返回的内容超出工坊限制。');
    if (status != 0) {
      final details = diagnostics.text;
      throw StateError(details.isEmpty ? '本机进程退出（$status）。' : details);
    }
    return utf8.decode(outputBuffer.takeBytes()).trim();
  }

  Future<String> _path(String path) =>
      _run(_wslArgs(['wslpath', '-a', '-u', path.replaceAll('\\', '/')]));

  @override
  Future<void> initialize() async {
    if (_wslState != null) return;
    final pending = _initializing ??= _initialize();
    try {
      await pending;
    } finally {
      if (identical(_initializing, pending)) _initializing = null;
    }
  }

  Future<void> _initialize() async {
    if (!Platform.isWindows ||
        _root.isEmpty ||
        _dart.isEmpty ||
        !RegExp(r'^sha256:[0-9a-f]{64}$').hasMatch(_image)) {
      throw StateError('工坊需要 Windows、WSL、仓库路径、Dart 路径和固定的 SDK 镜像 ID。');
    }
    _repo = await _path(_root);
    final result = _json(await _run(_store(['session', '--project'])));
    final session = result['session'];
    if (session is! String ||
        !session.startsWith('/') ||
        session.startsWith('/mnt/') ||
        session.split('/').any((part) => part == '..') ||
        !RegExp(r'/session-[A-Za-z0-9_-]+$').hasMatch(session)) {
      throw StateError('WSL 工坊会话路径无效。');
    }
    _wslState = session;
  }

  List<String> _store(List<String> arguments) =>
      _python('workshop/version_store.py', arguments);

  Future<String> _newVersionStage() =>
      _run(_wslArgs(['mktemp', '-d', '$_wslState/version-XXXXXXXXXXXX']));

  Future<void> _removeStage(String path) async {
    if (!path.startsWith('$_wslState/') ||
        !RegExp(r'^version-[A-Za-z0-9]{12}$').hasMatch(path.split('/').last) ||
        path.substring(_wslState!.length + 1).contains('/')) {
      throw StateError('拒绝移除非工坊临时版本目录。');
    }
    await _run(_wslArgs(['rm', '-r', '--', path]));
  }

  @override
  Future<void> releaseVersion(WorkshopVersion version) async {
    final stage = _stageByVersion[version];
    if (stage != null) {
      await _removeStage(stage);
      _stageByVersion.remove(version);
      _trialReceipts.remove(version);
    }
  }

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async {
    // Offline/fake runtimes have no process bridge.
    if (_repo == null) return const [];
    final data = _json(await _run(_store(['list', _image])));
    final records = data['versions'] as List<dynamic>;
    final builds = <WorkshopSavedBuild>[];
    final ids = <String>{};
    for (final record in records) {
      final build = WorkshopSavedBuild.fromArchive(
        (record as Map).cast<String, dynamic>(),
      );
      if (build.sdkImageId != _image || !ids.add(build.id)) {
        throw StateError('Docker 构建列表含有不一致的版本。');
      }
      builds.add(build);
    }
    builds.sort((a, b) {
      final byTime = b.builtAt.compareTo(a.builtAt);
      return byTime == 0 ? b.id.compareTo(a.id) : byTime;
    });
    return builds;
  }

  @override
  Future<List<WorkshopFirmwareRelease>> listFirmware({
    required String repo,
    required int limit,
    String? localPath,
  }) async {
    if (_root.isEmpty) {
      throw StateError('工坊运行时路径未配置，无法读取固件库。');
    }
    final local = (localPath ?? '').trim();
    final python = await _windowsPython();
    final raw = await _runProcess(
      python,
      [
        '-B',
        '-X',
        'utf8',
        '$_root/sdk/workshop/firmware_catalog.py',
        'list',
        '--repo',
        repo,
        '--limit',
        '$limit',
        if (local.isNotEmpty) ...['--local', local],
      ],
      workingDirectory: _root,
      environment: const {'PYTHONIOENCODING': 'utf-8'},
      timeout: const Duration(seconds: 90),
    );
    return WorkshopFirmwareRelease.listFromCatalog(_json(raw.trim()));
  }

  @override
  Future<Map<String, dynamic>> probeFirmwareDevice() =>
      _firmwareUpdate('probe', const [], timeout: const Duration(seconds: 30));

  @override
  Future<Map<String, dynamic>> planFirmware({
    required String repo,
    required String tag,
    String? localPath,
  }) =>
      _firmwareUpdate(
        'plan',
        [
          '--repo',
          repo,
          if ((localPath ?? '').trim().isNotEmpty) ...[
            '--local',
            localPath!.trim(),
          ] else ...[
            '--tag',
            tag,
          ],
        ],
        timeout: const Duration(minutes: 2),
      );

  @override
  Future<Map<String, dynamic>> stageFirmware({
    required String repo,
    required String tag,
    required String role,
    String? localPath,
    String? expectedManifestSha256,
  }) =>
      _firmwareUpdate(
        'stage',
        [
          '--repo',
          repo,
          if ((localPath ?? '').trim().isNotEmpty) ...[
            '--local',
            localPath!.trim(),
          ] else ...[
            '--tag',
            tag,
          ],
          '--role',
          role,
          if (expectedManifestSha256 != null) ...[
            '--expect-manifest-sha256',
            expectedManifestSha256,
          ],
        ],
        timeout: const Duration(minutes: 5),
      );

  @override
  Future<Map<String, dynamic>> flashFirmwareA7({
    required String stage,
    String? expectedSerial,
  }) =>
      _firmwareUpdate(
        'flash-a7',
        [
          '--stage',
          stage,
          if ((expectedSerial ?? '').trim().isNotEmpty) ...[
            '--expect-serial',
            expectedSerial!.trim(),
          ],
        ],
        timeout: const Duration(minutes: 6),
      );

  @override
  Future<Map<String, dynamic>> flashFirmwareBw16({
    required String stage,
    String? expectedSerial,
  }) =>
      _firmwareUpdate(
        'flash-bw16',
        [
          '--stage',
          stage,
          if ((expectedSerial ?? '').trim().isNotEmpty) ...[
            '--expect-serial',
            expectedSerial!.trim(),
          ],
        ],
        timeout: const Duration(minutes: 21),
      );

  @override
  Future<Map<String, dynamic>> fullFlashImage({
    required String repo,
    String? tag,
    String? localPath,
    String? serial,
  }) =>
      _firmwareUpdate(
        'full-image',
        [
          '--repo',
          repo,
          if ((localPath ?? '').trim().isNotEmpty) ...[
            '--local',
            localPath!.trim(),
          ] else if ((tag ?? '').trim().isNotEmpty) ...[
            '--tag',
            tag!.trim(),
          ],
          if ((serial ?? '').trim().isNotEmpty) ...[
            '--serial',
            serial!.trim(),
          ],
        ],
        timeout: const Duration(seconds: 60),
      );

  @override
  Future<Map<String, dynamic>> flashFirmwareFullDfu({
    required String repo,
    required String serial,
    required String sha256,
    String? tag,
    String? localPath,
  }) =>
      _firmwareUpdate(
        'flash-dfu-full',
        [
          '--repo',
          repo,
          if ((localPath ?? '').trim().isNotEmpty) ...[
            '--local',
            localPath!.trim(),
          ] else if ((tag ?? '').trim().isNotEmpty) ...[
            '--tag',
            tag!.trim(),
          ],
          '--serial',
          serial,
          '--sha256',
          sha256,
          '--wait-seconds',
          '180',
        ],
        timeout: const Duration(minutes: 30),
      );

  String? _windowsPythonPath;
  String? _installedFlashloader;

  Future<String> _windowsPython() async {
    final cached = _windowsPythonPath;
    if (cached != null) return cached;
    final root = _root;
    if (root.isNotEmpty) {
      final bundled = File.fromUri(
        Directory(root).uri.resolve('python/python.exe'),
      );
      if (await bundled.exists()) {
        _windowsPythonPath = bundled.path;
        return bundled.path;
      }
    }
    final configured =
        (Platform.environment['CRABIT_WORKSHOP_PYTHON'] ?? '').trim();
    final candidates = <String>[if (configured.isNotEmpty) configured];
    if (candidates.isEmpty) {
      final where = await Process.run('where.exe', ['python.exe']);
      if (where.exitCode == 0) {
        for (final line in '${where.stdout}'.split(RegExp(r'\r?\n'))) {
          final path = line.trim();
          if (path.isNotEmpty && File(path).existsSync()) candidates.add(path);
        }
      }
    }
    for (final candidate in candidates) {
      if (File(candidate).existsSync()) {
        _windowsPythonPath = candidate;
        return candidate;
      }
    }
    throw StateError('未找到 Windows Python；请设置 CRABIT_WORKSHOP_PYTHON。');
  }

  Future<Map<String, dynamic>> _firmwareUpdate(
    String command,
    List<String> args, {
    required Duration timeout,
  }) async {
    if (_root.isEmpty) {
      throw StateError('工坊仓库路径未配置，不能执行固件操作。');
    }
    final python = await _windowsPython();
    final raw = await _runProcess(
      python,
      ['-X', 'utf8', '$_root/sdk/workshop/firmware_update.py', command, ...args],
      workingDirectory: _root,
      environment: {
        'PYTHONIOENCODING': 'utf-8',
        if (_installedFlashloader case final String loader)
          'CRABIT_FLASHLOADER': loader,
      },
      timeout: timeout,
    );
    return _json(raw);
  }

  @override
  Future<WorkshopVersionHandle> openBuild(WorkshopSavedBuild build) async {
    if (build.sdkImageId != _image || !_buildHex.hasMatch(build.id)) {
      throw StateError('此版本不属于当前 SDK。');
    }
    final stage = await _newVersionStage();
    final restored = '$stage/restored';
    try {
      final actual = WorkshopSavedBuild.fromArchive(
        _json(await _run(_store(['restore', _image, build.id, restored]))),
      );
      if (!build.matches(actual)) throw StateError('所选 Docker 版本已变化。');
      final version =
          WorkshopVersion(Directory(restored), restored, build.digest);
      _attachArchive(version, actual);
      _stageByVersion[version] = stage;
      return version;
    } catch (_) {
      await _removeStage(stage);
      rethrow;
    }
  }

  void _attachArchive(WorkshopVersion version, WorkshopSavedBuild build) {
    version._archivedBuild = build;
    version._fetchFlashBundle = () async {
      final bundle = _json(await _run(
        _store(['bundle', _image, build.id]),
        // Base64 expands the archive's 16 MiB ELF limit by about a third.
        stdoutLimit: 23 * 1024 * 1024,
      ));
      final actual = WorkshopSavedBuild.fromArchive(
        (bundle['version'] as Map).cast<String, dynamic>(),
      );
      if (!actual.matches(build)) throw StateError('待烧录的 Docker 版本已变化。');
      final artifact = base64Decode(bundle['artifact_b64'] as String);
      final elf = base64Decode(bundle['elf_b64'] as String);
      if (sha256.convert(artifact).toString() != build.artifactSha256 ||
          sha256.convert(elf).toString() != build.elfSha256) {
        throw StateError('Docker 返回的固件与所选版本不一致。');
      }
      return (artifact: artifact, elf: elf);
    };
  }

  @override
  Future<WorkshopAuthor> startAuthor() async {
    final child = _Child(
      await Process.start(
        'wsl.exe',
        _python('workshop/opencode_local.py', ['serve', _session]),
      ),
      retainDiagnostics: false,
    );
    try {
      final ready = _json(await child.line(const Duration(seconds: 60)));
      if (ready['ok'] == false && ready['error'] is String) {
        throw _AuthorStartupError(ready['error'] as String);
      }
      final url = Uri.parse(ready['url'] as String);
      final pair = ready['pair_url'] as String?;
      return _LocalWorkshopAuthor._(
        child,
        url,
        pair == null ? null : Uri.parse(pair),
      );
    } on _AuthorStartupError catch (error) {
      await child.close();
      throw StateError('无法启动受鉴权的 OpenCode：${error.message}');
    } catch (_) {
      await child.close();
      throw StateError('无法启动受鉴权的 OpenCode。请检查 WSL Docker 和创作镜像。');
    }
  }

  @override
  Future<WorkshopVersion> freeze(WorkshopAuthor? author) =>
      _freeze(author, tool: false);

  @override
  Future<WorkshopVersion> freezeForTool(WorkshopAuthor author) =>
      _freeze(author, tool: true);

  Future<WorkshopVersion> _freeze(
    WorkshopAuthor? author, {
    required bool tool,
  }) async {
    final path = await _newVersionStage();
    final snapshot = '$path/snapshot';
    try {
      final localAuthor = author;
      if (localAuthor != null && localAuthor is! _LocalWorkshopAuthor) {
        throw StateError('只能使用本机 OpenCode 会话冻结草稿。');
      }
      final info = localAuthor == null
          ? _json(
              await _run(
                _python('workshop/workspace.py', [
                  'project-freeze',
                  _wslState!,
                  snapshot,
                  _image,
                ]),
              ),
            )
          : await (localAuthor as _LocalWorkshopAuthor)
              .freeze(snapshot, tool: tool);
      final digest = info['app_sha256'];
      if (info['sdk_image_id'] != _image ||
          digest is! String ||
          !_buildSha.hasMatch(digest)) {
        throw StateError('草稿快照记录无效。');
      }
      final version = WorkshopVersion(Directory(path), path, digest);
      _stageByVersion[version] = path;
      return version;
    } catch (_) {
      await _removeStage(path);
      rethrow;
    }
  }

  @override
  Future<WorkshopPreview> preview(WorkshopVersion version) async {
    final child = _Child(
      await Process.start(_dart, [
        '$_root/sdk/preview/local_bridge.dart',
        '--ephemeral-port',
        'wsl.exe',
        ..._python('container/local_app.py', ['preview', version.snapshot]),
      ]),
    );
    try {
      final line = await child.line(const Duration(seconds: 20));
      final port = int.parse(
        RegExp(
          r'^Local Crabit preview: ws://127\.0\.0\.1:(\d+)/preview$',
        ).firstMatch(line)!.group(1)!,
      );
      final socket = await WebSocket.connect(
        'ws://127.0.0.1:$port/preview',
      ).timeout(const Duration(seconds: 5));
      return _LocalWorkshopPreview._(child, socket);
    } catch (_) {
      child.process.kill();
      await child.close();
      rethrow;
    }
  }

  @override
  Future<void> build(WorkshopVersion version) async {
    await trialBuild(version);
    await publishTrial(version);
  }

  @override
  Future<Map<String, dynamic>> trialBuild(WorkshopVersion version) async {
    if (_stageByVersion[version] != version.wslDirectory ||
        version.archivedBuild != null) {
      throw StateError('只能构建当前窗口的新快照。');
    }
    if (_trialReceipts[version] case final receipt?) return receipt;
    final stage = version.wslDirectory;
    await _run(_wslArgs(['mkdir', '$stage/export']));
    try {
      final receipt = await _buildTrial(version);
      _trialReceipts[version] = receipt;
      return receipt;
    } catch (_) {
      await _clearExport(stage);
      rethrow;
    }
  }

  Future<void> _clearExport(String stage) async {
    try {
      await _run(_wslArgs([
        'rm',
        '-rf',
        '--',
        '$stage/export',
        '$stage/build-receipt.json',
        '$stage/build-receipt.tmp',
      ]));
    } catch (_) {
      // The session-owned stage is also cleaned when the preview is closed.
    }
  }

  Future<Map<String, dynamic>> _buildTrial(WorkshopVersion version) async {
    final receipt = _json(
      await _run(
        _python('container/local_app.py', [
          'build-a7',
          version.snapshot,
          '${version.wslDirectory}/export',
        ]),
        timeout: const Duration(minutes: 5),
      ),
    );
    final digest = receipt['sha256'];
    if (receipt['ok'] != true ||
        receipt['written'] != false ||
        receipt['app_sha256'] != version.digest ||
        receipt['sdk_image_id'] != _image ||
        receipt['target'] != 'stm32-watch-a7' ||
        receipt['layout'] != 'stm32-a7-three-page-v3' ||
        digest is! String ||
        !_buildSha.hasMatch(digest)) {
      throw StateError('A7 产物记录与当前快照不匹配。');
    }
    await _run(
      _python('workshop/stage_receipt.py', [version.wslDirectory]),
      input: '${jsonEncode(receipt)}\n',
    );
    return receipt;
  }

  @override
  Future<void> publishTrial(WorkshopVersion version) async {
    final receipt = _trialReceipts[version];
    if (receipt == null || version.archivedBuild != null) {
      throw StateError('没有可交付的当前试构建。');
    }
    final digest = receipt['sha256'];
    final published = WorkshopSavedBuild.fromArchive(
      _json(await _run(_store(['publish', _image, version.wslDirectory]))),
    );
    if (published.sdkImageId != _image ||
        published.digest != version.digest ||
        published.elfSha256 != digest) {
      throw StateError('Docker 保存的 A7 固件与当前构建不匹配。');
    }
    _attachArchive(version, published);
    _trialReceipts.remove(version);
    await _clearExport(version.wslDirectory);
  }

  @override
  Future<Map<String, dynamic>> buildLocalRelease(
      WorkshopVersion version) async {
    final stage = _stageByVersion[version];
    if (stage == null) {
      throw StateError('只能为当前窗口冻结的快照生成本地包；请先预览当前草稿。');
    }
    if (_repo == null) {
      throw UnsupportedError('本机工坊尚未初始化，无法构建固件。');
    }
    final work = '$stage/release';
    await _run(_wslArgs(['rm', '-rf', '--', work]));
    await _run(_wslArgs(['mkdir', '-p', '$work/app', '$work/bw16']));
    try {
      final app = _json(
        await _run(
          _python('container/local_app.py', [
            'build-a7',
            version.snapshot,
            '$work/app',
          ]),
          timeout: const Duration(minutes: 8),
        ),
      );
      if (app['ok'] != true ||
          app['written'] != false ||
          app['target'] != 'stm32-watch-a7' ||
          app['app_sha256'] != version.digest ||
          app['sdk_image_id'] != _image) {
        throw StateError('A7 容器产物与当前快照不匹配。');
      }
      final buildId = app['build_id'];
      if (buildId is! String || !RegExp(r'^[0-9a-f]{32}$').hasMatch(buildId)) {
        throw StateError('A7 构建记录缺少 build_id。');
      }
      final bw16 = _json(
        await _run(
          _python('container/local_app.py', [
            'build-bw16',
            version.snapshot,
            '$work/bw16',
          ]),
          timeout: const Duration(minutes: 20),
        ),
      );
      if (bw16['ok'] != true ||
          bw16['written'] != false ||
          bw16['target'] != 'bw16-experience' ||
          bw16['app_sha256'] != version.digest ||
          bw16['sdk_image_id'] != _image) {
        throw StateError('BW16 容器产物与当前快照不匹配。');
      }
      // Local rehearsal series; publishing replaces this with the real version.
      final releaseVersion = '0.3.0-local.${buildId.substring(0, 8)}';
      final out = '$_repo/build/releases/$releaseVersion';
      final bundle = _json(
        await _run(
          _python('workshop/firmware_bundle.py', [
            '--app',
            '$work/app',
            '--bw16',
            '$work/bw16',
            '--version',
            releaseVersion,
            '--channel',
            'dev',
            '--out',
            out,
          ]),
          timeout: const Duration(minutes: 3),
        ),
      );
      if (bundle['ok'] != true || bundle['tag'] != 'local-$releaseVersion') {
        throw StateError('本地包生成失败。');
      }
      final windowsPath = (await _run(_wslArgs(['wslpath', '-w', out]))).trim();
      return {
        ...bundle,
        'windows_path': windowsPath,
        'app_build_id': buildId,
      };
    } finally {
      await _run(_wslArgs(['rm', '-rf', '--', work]));
    }
  }

  /// The Windows-native LAN launcher.
  ///
  /// It intentionally uses Windows Python, a Windows-local project stage and
  /// the fixed image already configured for this runtime.  It never starts
  /// WSL and never copies a WSL session into the Windows view.
  LanWorkshopLauncher get lanWorkshopLauncher => WindowsNativeLanLauncher(
        command: _lanBackendCommand,
        startProcess: (executable, arguments) async => ProcessLanProcess(
          await Process.start(
            executable,
            arguments,
            workingDirectory: _root.isEmpty ? null : _root,
          ),
        ),
        checkPrerequisites: _lanPrerequisites,
      );

  SingleOwnerLauncher get singleOwnerLauncher =>
      WindowsNativeSingleOwnerLauncher(
        ownerCommand: _ownerBackendCommand,
        startProcess: (executable, arguments) async => ProcessLanProcess(
          await Process.start(
            executable,
            arguments,
            workingDirectory: _root.isEmpty ? null : _root,
            environment: {
              if (_installedFlashloader case final String loader)
                'CRABIT_FLASHLOADER': loader,
              if (_usesPackagedSdk)
                 'CRABIT_WORKSHOP_OPENCODE_VOLUME':
                     'crabit-workshop-windows-preview-v1',
               if (_usesPackagedSdk && _offlineAuthorBaseImage.isNotEmpty)
                 'CRABIT_WORKSHOP_OFFLINE_AUTHOR_BASE_IMAGE':
                     _offlineAuthorBaseImage,
               if (_usesPackagedSdk && _offlineAuthorImage.isNotEmpty)
                 'CRABIT_WORKSHOP_OFFLINE_AUTHOR_IMAGE': _offlineAuthorImage,
            },
          ),
        ),
        checkPrerequisites: _lanPrerequisites,
      );

  String get _lanStagePath {
    final configured = _lanStageDefine.trim().isNotEmpty
        ? _lanStageDefine.trim()
        : (Platform.environment['CRABIT_WORKSHOP_LAN_STAGE'] ?? '').trim();
    if (configured.isNotEmpty) return _trimTrailingSeparator(configured);
    final local = (Platform.environment['LOCALAPPDATA'] ?? '').trim();
    final base = local.isNotEmpty ? local : Directory.systemTemp.path;
    final product = _usesPackagedSdk ? 'Crabit Workshop Preview' : 'Crabit';
    return '$base\\$product\\SdkWorkshop\\lan\\stage';
  }

  bool get _hasExplicitLanStage =>
      _lanStageDefine.trim().isNotEmpty ||
      (Platform.environment['CRABIT_WORKSHOP_LAN_STAGE'] ?? '')
          .trim()
          .isNotEmpty;

  static String _trimTrailingSeparator(String value) =>
      value.endsWith('\\') || value.endsWith('/')
          ? value.substring(0, value.length - 1)
          : value;

  static String _stageFile(String stage, String child) =>
      '$stage${Platform.pathSeparator}$child';

  Future<LanWorkshopPrerequisites> _lanPrerequisites() async {
    if (!Platform.isWindows) {
      throw StateError('局域网工坊只支持 Windows 本机 App。');
    }
    if (_root.isEmpty) {
      throw StateError('工坊仓库路径未配置，不能启动局域网工坊。');
    }
    if (!_imageId.hasMatch(_image) && !_usesPackagedSdk) {
      throw StateError('未配置固定的 SDK 镜像 ID（CRABIT_WORKSHOP_SDK_IMAGE）。');
    }
    // Resolve the interpreter now so a missing Python is reported before the
    // user sees a running-looking state.
    await _windowsPython();
    final stage = _lanStagePath;
    final directory = Directory(stage);
    if (await directory.exists()) {
      final commit = await _lanStageCommit(stage);
      return LanWorkshopPrerequisites(
        stagePath: stage,
        commit: commit,
        image: _image,
        stageExists: true,
      );
    }
    if (_hasExplicitLanStage) {
      throw StateError('已配置的 Windows 本地 stage 不存在：$stage');
    }
    final starter = _starterPath;
    final commit = await (Directory(starter).existsSync()
        ? _lanStageCommit(starter)
        : _lanRevision());
    return LanWorkshopPrerequisites(
      stagePath: stage,
      commit: commit,
      image: _image,
      stageExists: false,
    );
  }

  Future<String> _lanRevision() async {
    final configured = _lanRevisionDefine.trim().isNotEmpty
        ? _lanRevisionDefine.trim()
        : (Platform.environment['CRABIT_WORKSHOP_LAN_REVISION'] ?? '').trim();
    if (configured.isNotEmpty) {
      if (!_commitId.hasMatch(configured)) {
        throw StateError('CRABIT_WORKSHOP_LAN_REVISION 必须是完整的 Git 提交。');
      }
      return configured;
    }
    final raw = await _runProcess(
      'git',
      ['-C', _root, 'rev-parse', 'HEAD'],
      workingDirectory: _root,
      timeout: const Duration(seconds: 20),
    );
    final commit = raw.trim();
    if (!_commitId.hasMatch(commit)) {
      throw StateError('无法确定工坊仓库的提交，不能创建 Windows 本地工程快照。');
    }
    return commit;
  }

  Future<String> _lanStageCommit(String stage) async {
    final manifest = File(_stageFile(stage, 'stage.json'));
    final app = File(_stageFile(
      stage,
      'project\\firmware\\stm32\\Core\\NanoUI\\app_real\\app_clock.h',
    ));
    if (!manifest.existsSync() || !app.existsSync()) {
      throw StateError('该目录不是有效的 Windows 本地工坊工程快照：$stage');
    }
    try {
      final data = _json(await manifest.readAsString());
      final commit = data['commit'];
      if (commit is String && _commitId.hasMatch(commit)) return commit;
    } on FormatException {
      // Fall through to the one user-facing error.
    }
    throw StateError('Windows 本地工坊工程快照的 stage.json 无效：$stage');
  }

  String get _starterPath => _stageFile(_root, 'workshop-starter');

  String get _sdkBuildContext => _stageFile(_root, 'sdk-build-context');

  bool get _usesPackagedSdk =>
      workshopSingleOwnerEnabled &&
      _image.isEmpty &&
      Directory(_sdkBuildContext).existsSync();

  Future<void> _ensureLanStage(LanWorkshopPrerequisites prerequisites) async {
    final stage = prerequisites.stagePath;
    if (await Directory(stage).exists()) {
      await _lanStageCommit(stage);
      return;
    }
    final parent = Directory(stage).parent;
    await parent.create(recursive: true);
    final python = await _windowsPython();
    final starter = _starterPath;
    await _runProcess(
      python,
      [
        '-B',
        '$_root/sdk/workshop/project_draft.py',
        if (Directory(starter).existsSync()) ...[
          'init-starter',
          starter,
          stage,
        ] else ...[
          'stage',
          _root,
          stage,
          '--revision',
          prerequisites.commit,
        ],
      ],
      workingDirectory: _root,
      timeout: const Duration(minutes: 3),
      stdoutLimit: 1024 * 1024,
    );
    final created = await _lanStageCommit(stage);
    if (created != prerequisites.commit) {
      throw StateError('新建的 Windows 本地工程快照不是所选提交：$stage');
    }
  }

  Future<({String executable, List<String> arguments})> _lanBackendCommand(
    String host,
    int port, {
    bool authoring = false,
  }) async {
    final prerequisites = await _lanPrerequisites();
    await _ensureLanStage(prerequisites);
    final python = await _windowsPython();
    return (
      executable: python,
      arguments: [
        '-B',
        '$_root/sdk/workshop/backend.py',
        'serve',
        '--lan',
        if (authoring) '--authoring',
        if (authoring && _lanAuthorWeb) '--author-web',
        '--host',
        host,
        '--port',
        '$port',
        '--draft',
        prerequisites.stagePath,
        '--image',
        _image,
        '--pair-code-stdin',
      ],
    );
  }

  Future<({String executable, List<String> arguments})> _ownerBackendCommand(
    int port,
  ) async {
    final prerequisites = await _lanPrerequisites();
    final python = await _windowsPython();
    final image = _usesPackagedSdk
        ? await _preparePackagedSdk(python, prerequisites.stagePath)
        : prerequisites.image;
    await _ensureLanStage(prerequisites);
    return (
      executable: python,
      arguments: [
        '-B',
        '$_root/sdk/workshop/backend.py',
        'serve',
        '--single-owner',
        '--host',
        '127.0.0.1',
        '--port',
        '$port',
        '--draft',
        prerequisites.stagePath,
        '--image',
        image,
        '--author-web',
        '--pair-code-stdin',
      ],
    );
  }

  Future<String> _preparePackagedSdk(String python, String stage) async {
    _sdkPreparation.value = '正在检查本机编译工具…';
    try {
      return await _provisionPackagedSdk(python, stage);
    } finally {
      _sdkPreparation.value = null;
    }
  }

  Future<String> _provisionPackagedSdk(String python, String stage) async {
    final offline = _offlinePins.any((value) => value.isNotEmpty);
    if (offline && _offlinePins.any((value) => value.isEmpty)) {
      throw StateError('安装包缺少离线镜像校验信息，请使用完整安装包。');
    }
    final images = _stageFile(Directory(_root).parent.path, 'workshop-images');
    final directory = Directory(stage).parent;
    await directory.create(recursive: true);
    final raw = await _runProcess(
      python,
      [
        '-B',
        '-X',
        'utf8',
        '$_root/sdk/workshop/provision_sdk.py',
        _sdkBuildContext,
        _stageFile(directory.path, 'sdk-tools'),
        if (offline) ...[
          '--offline-image',
          _stageFile(images, 'workshop-sdk.tar.gz'),
          '--offline-image-sha256',
          _offlineSdkSha256,
          '--offline-image-id',
          _offlineSdkImage,
          '--offline-aux-image',
          _stageFile(images, 'workshop-author-base.tar.gz'),
          _offlineAuthorBaseSha256,
          _offlineAuthorBaseImage,
          '--offline-aux-image',
          _stageFile(images, 'workshop-author.tar.gz'),
          _offlineAuthorSha256,
          _offlineAuthorImage,
        ],
      ],
      workingDirectory: _root,
      timeout: const Duration(minutes: 31),
      stdoutLimit: 8192,
      onDiagnostic: (message) => _sdkPreparation.value = message,
    );
    final result = _json(raw);
    final image = result['image'];
    final loader = result['flashloader'];
    if (image is! String ||
        !_imageId.hasMatch(image) ||
        loader is! String ||
        !await File(loader).exists()) {
      throw StateError('工坊无法确认本机编译工具已准备好。');
    }
    _installedFlashloader = loader;
    return image;
  }
}

class _AuthorStartupError implements Exception {
  const _AuthorStartupError(this.message);

  final String message;
}
