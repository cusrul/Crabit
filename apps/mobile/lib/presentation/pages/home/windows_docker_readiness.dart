import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:qr_flutter/qr_flutter.dart';

import 'remote_workshop_runtime.dart';
import 'windows_lan_workshop.dart';
import 'workshop_join_payload.dart';
import 'workshop_opencode_pane.dart';
import 'workshop_shared_author_page.dart';

const dockerDesktopStoreUri =
    'ms-windows-store://pdp/?ProductId=XP8CBJ40XLBWKX';
const dockerDesktopStoreWebUrl =
    'https://apps.microsoft.com/detail/xp8cbj40xlbwkx';
const dockerDesktopInstallUrl =
    'https://docs.docker.com/desktop/setup/install/windows-install/';

/// One explicit consent before Docker, the workshop service, a download or a
/// fixed image is prepared.  The dialog itself never starts or installs
/// anything; callers must act only after it returns true.
Future<bool> showWorkshopPreparationConsent(
  BuildContext context,
  String action,
) async {
  final accepted = await showDialog<bool>(
    context: context,
    builder: (dialogContext) => AlertDialog(
      key: const Key('workshop-docker-consent'),
      title: const Text('开始准备 Windows 工坊？'),
      content: Text(
        '将$action\n\n'
        '不会自动安装软件、不会替你接受许可协议、不会修改 WSL 或防火墙，'
        '也不会写入手表。',
      ),
      actions: [
        TextButton(
          key: const Key('workshop-docker-consent-cancel'),
          onPressed: () => Navigator.of(dialogContext).pop(false),
          child: const Text('暂不'),
        ),
        FilledButton(
          key: const Key('workshop-docker-consent-accept'),
          onPressed: () => Navigator.of(dialogContext).pop(true),
          child: const Text('同意并继续'),
        ),
      ],
    ),
  );
  return accepted == true;
}

typedef LanAuthorWebPageLoader = Future<Uri> Function(Uri api, String token);

Future<Uri> _requestLanAuthorWebPage(Uri api, String token) async {
  final runtime = RemoteWorkshopRuntime(api, token);
  try {
    return await runtime.requestAuthorWebEntry();
  } finally {
    runtime.dispose();
  }
}

Future<Uri> requestLanWorkshopAuthorPage(
  LanWorkshopController lan, {
  LanAuthorWebPageLoader? pageLoader,
}) async {
  final api = lan.localApi ?? lan.api;
  final token = lan.localToken ?? lan.token;
  if (api == null || token == null || !lan.authorWebAvailable) {
    throw StateError('局域网共享创作未开启。');
  }
  return (pageLoader ?? _requestLanAuthorWebPage)(api, token);
}

Future<void> openLanWorkshopAuthorWeb(
  BuildContext context,
  LanWorkshopController lan, {
  LanAuthorWebPageLoader? pageLoader,
  WorkshopSharedAuthorRuntimeFactory? runtimeFactory,
  WorkshopSharedModelPreviewBuilder? modelPreviewBuilder,
  WorkshopOpenCodeDebugWebViewBuilder? debugWebViewBuilder,
  bool singleOwner = false,
}) async {
  final api = lan.localApi ?? lan.api;
  final token = lan.localToken ?? lan.token;
  if (api == null || token == null || !lan.authorWebAvailable) {
    throw StateError('局域网共享创作未开启。');
  }
  final url = await (pageLoader ?? _requestLanAuthorWebPage)(api, token);
  if (!context.mounted) return;
  await showDialog<void>(
    context: context,
    builder: (_) => Dialog(
      child: SizedBox(
        width: 1100,
        height: 720,
        child: WorkshopSharedAuthorPage(
          api: api,
          token: token,
          page: url,
          singleOwner: singleOwner,
          runtimeFactory: runtimeFactory,
          // ignore: invalid_use_of_visible_for_testing_member
          modelPreviewBuilder: modelPreviewBuilder,
          // ignore: invalid_use_of_visible_for_testing_member
          debugWebViewBuilder: debugWebViewBuilder,
        ),
      ),
    ),
  );
}

enum DockerReadinessStage {
  checking,
  ready,
  cliMissing,
  desktopStopped,
  engineStarting,
  engineUnavailable,
  windowsContainers,
  unsupported,
}

class DockerReadinessReport {
  const DockerReadinessReport({
    required this.stage,
    this.detail = '',
    this.cliPath,
    this.desktopPath,
  });

  final DockerReadinessStage stage;
  final String detail;
  final String? cliPath;
  final String? desktopPath;

  bool get isReady => stage == DockerReadinessStage.ready;

  bool get canLaunchDesktop =>
      desktopPath != null &&
      (stage == DockerReadinessStage.desktopStopped ||
          stage == DockerReadinessStage.engineUnavailable);
}

class DockerShutdownInspection {
  const DockerShutdownInspection({
    this.projects = const [],
    this.containers = const [],
    this.ids = const [],
    this.endpoint,
    this.error,
  });

  final List<String> projects;
  final List<String> containers;

  /// Running container IDs (when the CLI supports the ID column) and the
  /// exact local engine endpoint used for the inspection.
  final List<String> ids;
  final String? endpoint;
  final String? error;

  bool get inspected => error == null;

  bool get hasOtherContainers => projects.isNotEmpty || containers.isNotEmpty;

  bool sameTarget(DockerShutdownInspection other) =>
      endpoint != null && endpoint == other.endpoint;

  /// Containers that appeared between two inspections.  IDs are authoritative
  /// when both sides have them; names cover older CLIs without the column.
  DockerShutdownInspection addedSince(DockerShutdownInspection earlier) {
    final earlierIds = earlier.ids.toSet();
    final earlierNames = earlier.containers.toSet();
    final newIds = [
      for (final id in ids)
        if (!earlierIds.contains(id)) id,
    ];
    final newNames = [
      for (final name in containers)
        if (!earlierNames.contains(name)) name,
    ];
    if (ids.isNotEmpty && earlier.ids.isNotEmpty) {
      return DockerShutdownInspection(
        containers: newNames,
        ids: newIds,
        endpoint: endpoint,
      );
    }
    return DockerShutdownInspection(
      containers: newNames,
      endpoint: endpoint,
    );
  }
}

abstract interface class DockerDesktopShutdownProbe {
  Future<DockerShutdownInspection> inspectShutdown();

  /// Returns null only after Docker Desktop reported a clean stop.
  Future<String?> stopDockerDesktop();
}

class DockerCommandResult {
  const DockerCommandResult({
    required this.exitCode,
    this.stdout = '',
    this.stderr = '',
    this.timedOut = false,
  });

  final int exitCode;
  final String stdout;
  final String stderr;
  final bool timedOut;
}

abstract interface class DockerCommandExecutor {
  Future<DockerCommandResult> run(
    String executable,
    List<String> arguments, {
    required Duration timeout,
    Map<String, String>? environment,
  });

  Future<void> detach(String executable, List<String> arguments);
}

class ProcessDockerCommandExecutor implements DockerCommandExecutor {
  @override
  Future<DockerCommandResult> run(
    String executable,
    List<String> arguments, {
    required Duration timeout,
    Map<String, String>? environment,
  }) async {
    final Process process;
    try {
      process = await Process.start(
        executable,
        arguments,
        environment: environment,
      );
    } on ProcessException catch (error) {
      return DockerCommandResult(exitCode: -1, stderr: error.message);
    }
    final out = StringBuffer();
    final err = StringBuffer();
    final outSub = process.stdout
        .transform(const Utf8Decoder(allowMalformed: true))
        .listen(out.write);
    final errSub = process.stderr
        .transform(const Utf8Decoder(allowMalformed: true))
        .listen(err.write);
    Future<DockerCommandResult> finish() async {
      await Future.wait([
        outSub.asFuture<void>(),
        errSub.asFuture<void>(),
      ]);
      return DockerCommandResult(
        exitCode: await process.exitCode,
        stdout: out.toString(),
        stderr: err.toString(),
      );
    }

    try {
      return await finish().timeout(timeout);
    } on TimeoutException {
      process.kill();
      await outSub.cancel();
      await errSub.cancel();
      return DockerCommandResult(
        exitCode: -1,
        stdout: out.toString(),
        stderr: err.toString(),
        timedOut: true,
      );
    }
  }

  @override
  Future<void> detach(String executable, List<String> arguments) async {
    await Process.start(
      executable,
      arguments,
      mode: ProcessStartMode.detached,
    );
  }
}

abstract interface class DockerReadinessProbe {
  Future<DockerReadinessReport> check();

  /// Returns null once the installed Docker Desktop was started.
  Future<String?> launchDockerDesktop();

  Future<bool> openInstallPage();
}

typedef FileExistsCheck = Future<bool> Function(String path);

class WindowsDockerReadinessProbe
    implements DockerReadinessProbe, DockerDesktopShutdownProbe {
  WindowsDockerReadinessProbe({
    DockerCommandExecutor? executor,
    Map<String, String>? environment,
    bool? isWindows,
    FileExistsCheck? fileExists,
  })  : _executor = executor ?? ProcessDockerCommandExecutor(),
        _environment = environment ?? Platform.environment,
        _isWindows = isWindows ?? Platform.isWindows,
        _fileExists = fileExists ?? _defaultFileExists;

  final DockerCommandExecutor _executor;
  final Map<String, String> _environment;
  final bool _isWindows;
  final FileExistsCheck _fileExists;

  static Future<bool> _defaultFileExists(String path) => File(path).exists();

  static const desktopLinuxEnginePipe =
      'npipe:////./pipe/dockerDesktopLinuxEngine';
  static const legacyDesktopEnginePipe = 'npipe:////./pipe/docker_engine';
  static const _enginePipes = [desktopLinuxEnginePipe, legacyDesktopEnginePipe];
  String? _engineEndpoint;

  /// The process environment must not point Docker at another machine.  A
  /// normal `desktop-linux` context is fine; a remote custom context is not.
  Map<String, String> get _controlledEnvironment {
    final environment = Map<String, String>.from(_environment);
    for (final key in environment.keys.toList()) {
      final upper = key.toUpperCase();
      if (upper == 'DOCKER_HOST' || upper == 'DOCKER_CONTEXT') {
        environment.remove(key);
      }
    }
    return environment;
  }

  String? _hostOverrideError() {
    final host = _envValue('DOCKER_HOST')?.trim();
    if (host != null && host.isNotEmpty) {
      return '检测到 DOCKER_HOST=$host，无法确认操作的是本机 Docker Desktop；'
          '为避免操作远端环境，已停止检查。请清除该环境变量后重试。';
    }
    return null;
  }

  Future<DockerCommandResult> _runDocker(
    String cli,
    List<String> arguments, {
    required Duration timeout,
  }) =>
      _executor.run(
        cli,
        arguments,
        timeout: timeout,
        environment: _controlledEnvironment,
      );

  Future<String?> _remoteContextError(String cli) async {
    final selected = _envValue('DOCKER_CONTEXT')?.trim();
    final result = await _runDocker(
      cli,
      [
        'context',
        'inspect',
        if (selected != null && selected.isNotEmpty) selected,
        '--format',
        '{{.Endpoints.docker.Host}}',
      ],
      timeout: const Duration(seconds: 8),
    );
    if (result.timedOut) return '读取 Docker context 超时，无法确认它指向本机。';
    if (result.exitCode != 0) {
      final detail = _firstLine(
        result.stderr.isNotEmpty ? result.stderr : result.stdout,
      );
      return detail.isEmpty
          ? '无法读取 Docker context，不能确认它指向本机。'
          : '无法读取 Docker context：$detail';
    }
    final endpoint = result.stdout.trim().toLowerCase();
    if (!endpoint.startsWith('npipe://')) {
      return '当前 Docker context 指向不是本机 npipe（${endpoint.isEmpty ? '空' : endpoint}），'
          '不会执行全局 Docker Desktop 停止。';
    }
    return null;
  }

  String? _envValue(String name) {
    for (final entry in _environment.entries) {
      if (entry.key.toUpperCase() == name.toUpperCase()) return entry.value;
    }
    return null;
  }

  static String _joinPath(String directory, String name) =>
      directory.endsWith(r'\') || directory.endsWith('/')
          ? '$directory$name'
          : '$directory\\$name';

  Iterable<String> _under(String name, List<String> parts) sync* {
    final base = _envValue(name);
    if (base == null || !_localAbsolute.hasMatch(base)) return;
    var path = base;
    for (final part in parts) {
      path = _joinPath(path, part);
    }
    yield path;
  }

  Iterable<String> get _cliCandidates sync* {
    yield* _under(
        'ProgramFiles', ['Docker', 'Docker', 'resources', 'bin', 'docker.exe']);
    yield* _under(
        'ProgramW6432', ['Docker', 'Docker', 'resources', 'bin', 'docker.exe']);
    yield* _under('LOCALAPPDATA',
        ['Programs', 'DockerDesktop', 'resources', 'bin', 'docker.exe']);
    yield* _under(
        'LOCALAPPDATA', ['Docker', 'Docker', 'resources', 'bin', 'docker.exe']);
  }

  Iterable<String> get _desktopCandidates sync* {
    yield* _under('ProgramFiles', ['Docker', 'Docker', 'Docker Desktop.exe']);
    yield* _under('ProgramW6432', ['Docker', 'Docker', 'Docker Desktop.exe']);
    yield* _under(
        'LOCALAPPDATA', ['Programs', 'DockerDesktop', 'Docker Desktop.exe']);
    yield* _under('LOCALAPPDATA', ['Docker', 'Docker Desktop.exe']);
    yield* _under('LOCALAPPDATA', ['Docker', 'Docker', 'Docker Desktop.exe']);
  }

  static final _localAbsolute = RegExp(r'^[A-Za-z]:[\\/]');

  /// A PATH entry is usable only as an explicit local drive path. Empty,
  /// relative, UNC and device paths are skipped so no current-directory or
  /// network search is ever implied.
  static String? _localPathEntry(String raw) {
    var value = raw.trim();
    if (value.length >= 2 && value.startsWith('"') && value.endsWith('"')) {
      value = value.substring(1, value.length - 1).trim();
    }
    if (!_localAbsolute.hasMatch(value)) return null;
    if (value.split(RegExp(r'[\\/]')).any((part) => part == '..')) {
      return null;
    }
    return value;
  }

  Iterable<String> get _pathCliCandidates sync* {
    final path = _envValue('PATH');
    if (path == null || path.isEmpty) return;
    for (final raw in path.split(';')) {
      final entry = _localPathEntry(raw);
      if (entry != null) yield _joinPath(entry, 'docker.exe');
    }
  }

  Future<String?> _findCli() async {
    for (final path in _cliCandidates) {
      if (await _fileExists(path)) return path;
    }
    for (final path in _pathCliCandidates) {
      if (await _fileExists(path)) return path;
    }
    return null;
  }

  Future<String?> _system32(String name) async {
    for (final key in const ['SystemRoot', 'windir']) {
      final root = _envValue(key);
      if (root == null || !_localAbsolute.hasMatch(root)) continue;
      final system32 = _joinPath(root, 'System32');
      final candidate = _joinPath(system32, name);
      if (await _fileExists(candidate)) return candidate;
    }
    return null;
  }

  Future<String?> _findDesktop() async {
    for (final path in _desktopCandidates) {
      if (await _fileExists(path)) return path;
    }
    return null;
  }

  @override
  Future<DockerReadinessReport> check() async {
    if (!_isWindows) {
      return const DockerReadinessReport(
        stage: DockerReadinessStage.unsupported,
      );
    }
    final cliPath = await _findCli();
    final desktopPath = await _findDesktop();
    if (cliPath == null) {
      return DockerReadinessReport(
        stage: desktopPath == null
            ? DockerReadinessStage.cliMissing
            : DockerReadinessStage.desktopStopped,
        detail: desktopPath == null ? '' : '未找到 docker 命令。',
        desktopPath: desktopPath,
      );
    }
    final override = _hostOverrideError();
    if (override != null) {
      return DockerReadinessReport(
        stage: DockerReadinessStage.engineUnavailable,
        detail: override,
        cliPath: cliPath,
        desktopPath: desktopPath,
      );
    }
    _engineEndpoint = null;
    DockerCommandResult? last;
    var starting = false;
    var stopped = false;
    for (var index = 0; index < _enginePipes.length; index++) {
      final pipe = _enginePipes[index];
      final info = await _runDocker(
        cliPath,
        ['--host', pipe, 'info', '--format', '{{.OSType}}'],
        timeout: const Duration(seconds: 8),
      );
      last = info;
      if (info.timedOut) {
        starting = true;
        break;
      }
      if (info.exitCode == 0) {
        final osType = info.stdout.trim().toLowerCase();
        if (osType == 'linux') {
          _engineEndpoint = pipe;
          return DockerReadinessReport(
            stage: DockerReadinessStage.ready,
            cliPath: cliPath,
            desktopPath: desktopPath,
          );
        }
        if (osType == 'windows') {
          _engineEndpoint = pipe;
          return DockerReadinessReport(
            stage: DockerReadinessStage.windowsContainers,
            cliPath: cliPath,
            desktopPath: desktopPath,
          );
        }
        _engineEndpoint = pipe;
        return DockerReadinessReport(
          stage: DockerReadinessStage.engineUnavailable,
          detail: '无法识别 Docker 容器类型：${osType.isEmpty ? '空' : osType}',
          cliPath: cliPath,
          desktopPath: desktopPath,
        );
      }
      final output = '${info.stderr}\n${info.stdout}'.toLowerCase();
      if (_startingSignals.any(output.contains)) {
        starting = true;
        break;
      }
      stopped = _stoppedSignals.any(output.contains);
      final missingPipe = _pipeMissingSignals.any(output.contains);
      if (index == 0 && missingPipe) continue;
      break;
    }
    if (starting) {
      return DockerReadinessReport(
        stage: DockerReadinessStage.engineStarting,
        detail: '读取 Docker 引擎超时。',
        cliPath: cliPath,
        desktopPath: desktopPath,
      );
    }
    final output = last == null ? '' : '${last.stderr}\n${last.stdout}';
    return DockerReadinessReport(
      stage: stopped && desktopPath != null
          ? DockerReadinessStage.desktopStopped
          : DockerReadinessStage.engineUnavailable,
      detail: _firstLine(output),
      cliPath: cliPath,
      desktopPath: desktopPath,
    );
  }

  static const _pipeMissingSignals = [
    'dockerdesktoplinuxengine',
    'open //./pipe/',
    'the system cannot find the file specified',
  ];

  static const _startingSignals = [
    'is starting',
    'starting the docker',
    'engine starting',
    'starting engine',
  ];

  static const _stoppedSignals = [
    'cannot connect',
    'error during connect',
    'is the docker daemon running',
    'docker daemon is not running',
    'open //./pipe/docker_engine',
    'dockerdesktoplinuxengine',
    'the system cannot find the file specified',
    'no such file or directory',
  ];

  static String _firstLine(String text) {
    for (final line in text.split(RegExp(r'\r?\n'))) {
      final trimmed = line.trim();
      if (trimmed.isNotEmpty) {
        return trimmed.length > 300 ? trimmed.substring(0, 300) : trimmed;
      }
    }
    return '';
  }

  @override
  Future<String?> launchDockerDesktop() async {
    final desktop = await _findDesktop();
    if (desktop == null) {
      return '没有在常见安装位置找到 Docker Desktop。请打开官方安装说明，或用开始菜单启动它。';
    }
    try {
      await _executor.detach(desktop, const []);
      return null;
    } catch (error) {
      return '启动 Docker Desktop 失败：$error';
    }
  }

  @override
  Future<bool> openInstallPage() async {
    final rundll32 = await _system32('rundll32.exe');
    if (rundll32 == null) return false;
    for (final url in const [
      dockerDesktopStoreUri,
      dockerDesktopStoreWebUrl,
      dockerDesktopInstallUrl,
    ]) {
      try {
        await _executor.detach(
          rundll32,
          ['url.dll,FileProtocolHandler', url],
        );
        return true;
      } catch (_) {
        continue;
      }
    }
    return false;
  }

  static const _runningContainersFormat =
      '{{.Names}}\t{{.Label "com.docker.compose.project"}}'
      '\t{{.Label "crabit.sdk-workshop.opencode"}}\t{{.ID}}';

  @override
  Future<DockerShutdownInspection> inspectShutdown() async {
    final cli = await _findCli();
    if (cli == null) {
      return const DockerShutdownInspection(
        error: '没有找到 docker 命令，无法确认其他容器。',
      );
    }
    final override = _hostOverrideError();
    if (override != null) {
      return DockerShutdownInspection(error: override);
    }
    final endpoint = _engineEndpoint ?? desktopLinuxEnginePipe;
    final result = await _runDocker(
      cli,
      ['--host', endpoint, 'ps', '--format', _runningContainersFormat],
      timeout: const Duration(seconds: 12),
    );
    if (result.timedOut) {
      return const DockerShutdownInspection(
        error: '检查其他 Docker 容器的操作超时。',
      );
    }
    if (result.exitCode != 0) {
      final detail = _firstLine(
        result.stderr.isNotEmpty ? result.stderr : result.stdout,
      );
      return DockerShutdownInspection(
        error: detail.isEmpty
            ? '无法读取其他 Docker 容器（退出码 ${result.exitCode}）。'
            : '无法读取其他 Docker 容器：$detail',
      );
    }
    final projects = <String>{};
    final containers = <String>[];
    final ids = <String>[];
    for (final line in const LineSplitter().convert(result.stdout)) {
      if (line.trim().isEmpty) continue;
      final parts = line.split('\t');
      if (parts.length < 3 || parts.length > 4) {
        return const DockerShutdownInspection(
          error: 'Docker 返回的容器列表无法解析，不能安全判断其他容器。',
        );
      }
      final name = parts[0].trim();
      if (name.isEmpty) continue;
      if (parts[2].trim().isNotEmpty) continue;
      final project = parts[1].trim();
      final id = parts.length == 4 ? parts[3].trim() : '';
      if (project.isEmpty) {
        containers.add(name);
        if (id.isNotEmpty) ids.add(id);
      } else {
        projects.add(project);
      }
    }
    final projectList = projects.toList()..sort();
    containers.sort();
    ids.sort();
    return DockerShutdownInspection(
      projects: projectList,
      containers: containers,
      ids: ids,
      endpoint: endpoint,
    );
  }

  @override
  Future<String?> stopDockerDesktop() async {
    final cli = await _findCli();
    if (cli == null) {
      return '没有找到 docker 命令，不能安全退出 Docker Desktop。'
          '请从系统托盘手动退出；不会强制结束进程。';
    }
    final override = _hostOverrideError();
    if (override != null) return override;
    final contextError = await _remoteContextError(cli);
    if (contextError != null) return contextError;
    final result = await _runDocker(
      cli,
      const [
        '--host',
        desktopLinuxEnginePipe,
        'desktop',
        'stop',
        '--timeout',
        '60',
      ],
      timeout: const Duration(seconds: 75),
    );
    if (result.timedOut) {
      return 'Docker Desktop 在限定时间内没有退出。'
          '请稍后重试，或从系统托盘手动退出；不会强制结束进程。';
    }
    if (result.exitCode == 0) return null;
    final output = '${result.stderr}\n${result.stdout}'.toLowerCase();
    if (output.contains('unknown command') ||
        output.contains('not a docker command') ||
        output.contains('no such command')) {
      return '当前 Docker CLI 不支持 docker desktop stop。'
          '请从系统托盘退出 Docker Desktop；不会强制结束进程。';
    }
    final detail = _firstLine(
      result.stderr.isNotEmpty ? result.stderr : result.stdout,
    );
    return detail.isEmpty
        ? 'Docker Desktop 退出失败（退出码 ${result.exitCode}）。'
            '请从系统托盘手动退出；不会强制结束进程。'
        : 'Docker Desktop 退出失败：$detail';
  }
}

class WindowsDockerReadinessCard extends StatefulWidget {
  const WindowsDockerReadinessCard({
    super.key,
    this.probe,
    this.isWindows,
    this.pollInterval = const Duration(seconds: 2),
    this.maxPolls = 30,
    this.delay,
    this.lanController,
    this.sdkPreparation,
    this.authorWebPageLoader,
    this.openCodeDebugWebViewBuilder,
    this.sharedAuthorRuntimeFactory,
    this.sharedAuthorModelPreviewBuilder,
    this.busy = false,
    this.onStartCreating,
    this.stopWorkshop,
    this.beginShutdown,
    this.endShutdown,
  });

  final DockerReadinessProbe? probe;
  final bool? isWindows;
  final Duration pollInterval;
  final int maxPolls;
  final Future<void> Function(Duration duration)? delay;

  /// True while a build, writer, or confirmation waits on the user.
  final bool busy;

  /// Opens the existing shared author page. The card never starts a second one.
  final Future<void> Function()? onStartCreating;

  /// Stops this workshop's own service before Docker Desktop is exited.
  final Future<void> Function()? stopWorkshop;

  /// Opens the page-wide shutdown transaction before any Docker inspection.
  final Future<void> Function()? beginShutdown;

  /// Closes that transaction after Docker stopped, failed or was cancelled.
  final Future<void> Function({required bool closed})? endShutdown;

  /// Optional Windows-only one-click LAN section.  It is shown only after the
  /// Docker engine is ready and never starts anything by itself.
  final LanWorkshopController? lanController;
  final ValueListenable<String?>? sdkPreparation;

  /// Replaces the short-lived POST /api/chat/web request in tests only.
  @visibleForTesting
  final LanAuthorWebPageLoader? authorWebPageLoader;

  /// Replaces the native OpenCode WebView in tests only.
  @visibleForTesting
  final WorkshopOpenCodeDebugWebViewBuilder? openCodeDebugWebViewBuilder;

  /// Replaces the shared author runtime in tests only.
  @visibleForTesting
  final WorkshopSharedAuthorRuntimeFactory? sharedAuthorRuntimeFactory;

  /// Replaces the shared 3D watch surface in tests only.
  @visibleForTesting
  final WorkshopSharedModelPreviewBuilder? sharedAuthorModelPreviewBuilder;

  @override
  State<WindowsDockerReadinessCard> createState() =>
      _WindowsDockerReadinessCardState();
}

class _WindowsDockerReadinessCardState extends State<WindowsDockerReadinessCard>
    with WidgetsBindingObserver {
  late final DockerReadinessProbe _probe =
      widget.probe ?? WindowsDockerReadinessProbe();
  late final bool _isWindows = widget.isWindows ?? Platform.isWindows;
  late final LanWorkshopController? _lan = widget.lanController;
  DockerReadinessReport? _report;
  bool _checking = true;
  bool _waiting = false;
  bool _startingWorkshop = false;
  bool _shutdownInProgress = false;
  bool _consented = false;
  bool _awaitingInstallReturn = false;
  bool _lanPrepared = false;
  bool _openingAuthorWeb = false;
  String? _notice;
  int _epoch = 0;
  final GlobalKey _lanShareKey = GlobalKey();
  bool _wasSharing = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _lan?.addListener(_lanChanged);
    if (_isWindows) unawaited(_check());
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _lan?.removeListener(_lanChanged);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed || !_isWindows || !mounted) return;
    final report = _report;
    final shouldRecheck = _awaitingInstallReturn ||
        (report != null &&
            !report.isReady &&
            !_checking &&
            !_waiting &&
            !_startingWorkshop &&
            !_shutdownInProgress);
    if (!shouldRecheck) return;
    _awaitingInstallReturn = false;
    unawaited(_check());
  }

  void _lanChanged() {
    if (!mounted) return;
    final sharing = _lan?.sharing ?? false;
    if (sharing && !_wasSharing) {
      _wasSharing = true;
      // The QR appears only after the listener is up; bring the whole code
      // into view so a phone can scan it without hunting in the scroll.
      _revealShare();
    } else if (!sharing) {
      _wasSharing = false;
    }
    setState(() {});
  }

  void _revealShare() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final target = _lanShareKey.currentContext;
      if (target == null) return;
      unawaited(Scrollable.ensureVisible(
        target,
        alignment: 0,
        duration: const Duration(milliseconds: 250),
        curve: Curves.easeOut,
      ));
    });
  }

  void _prepareLan() {
    if (_lanPrepared) return;
    final lan = _lan;
    if (lan == null) return;
    _lanPrepared = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted && !_hostActionsBlocked) unawaited(lan.prepare());
    });
  }

  bool _active(int epoch) => mounted && epoch == _epoch;

  bool get _hostActionsBlocked =>
      widget.busy ||
      _shutdownInProgress ||
      _startingWorkshop ||
      _waiting ||
      _checking ||
      _openingAuthorWeb ||
      (_lan?.busy ?? false);

  void _runHostAction(FutureOr<void> Function() action) {
    if (_hostActionsBlocked) return;
    unawaited(Future<void>.sync(action));
  }

  bool get _hostStopBlocked => widget.busy || _shutdownInProgress;

  void _runHostStop(FutureOr<void> Function() action) {
    if (_hostStopBlocked) return;
    unawaited(Future<void>.sync(action));
  }

  Future<void> _check() async {
    final epoch = ++_epoch;
    setState(() {
      _checking = true;
      _waiting = false;
      _notice = null;
    });
    try {
      final report = await _probe.check();
      if (!_active(epoch)) return;
      setState(() {
        _report = report;
        _checking = false;
      });
    } catch (error) {
      if (!_active(epoch)) return;
      setState(() {
        _report = DockerReadinessReport(
          stage: DockerReadinessStage.engineUnavailable,
          detail: '$error',
        );
        _checking = false;
      });
    }
  }

  Future<void> _launchAndWait() async {
    if (_hostActionsBlocked) return;
    if (!await _confirmPreparation(
      '启动 Docker Desktop。Docker 可能下载或更新运行环境，首次启动还需要你本人阅读并接受 Docker 的许可协议。',
    )) {
      return;
    }
    final epoch = ++_epoch;
    setState(() {
      _checking = false;
      _waiting = true;
      _notice = null;
    });
    final error = await _probe.launchDockerDesktop();
    if (!_active(epoch)) return;
    if (error != null) {
      setState(() {
        _waiting = false;
        _notice = error;
      });
      return;
    }
    for (var attempt = 0; attempt < widget.maxPolls; attempt++) {
      await (widget.delay ?? Future<void>.delayed)(widget.pollInterval);
      if (!_active(epoch)) return;
      final report = await _probe.check();
      if (!_active(epoch)) return;
      setState(() => _report = report);
      if (report.stage == DockerReadinessStage.ready ||
          report.stage == DockerReadinessStage.windowsContainers) {
        setState(() => _waiting = false);
        return;
      }
      if (report.stage != DockerReadinessStage.desktopStopped &&
          report.stage != DockerReadinessStage.engineStarting) {
        setState(() => _waiting = false);
        return;
      }
    }
    if (!_active(epoch)) return;
    setState(() {
      _waiting = false;
      _notice = '等待超时：Docker Desktop 还没有就绪。请打开它查看提示，然后重新检查。';
    });
  }

  Future<bool> _confirmPreparation(String action) async {
    if (_consented) return true;
    final accepted = await showWorkshopPreparationConsent(context, action);
    if (accepted && mounted) _consented = true;
    return accepted;
  }

  Future<void> _openInstallPage() async {
    final opened = await _probe.openInstallPage();
    if (!mounted) return;
    if (!opened) {
      setState(() => _notice =
          '没能打开 Microsoft Store。请手动搜索 Docker Desktop，或访问 $dockerDesktopStoreWebUrl');
      return;
    }
    setState(() => _awaitingInstallReturn = true);
  }

  Future<void> _startWorkshop() async {
    final lan = _lan;
    if (lan == null || _startingWorkshop || _shutdownInProgress) return;
    if (_hostActionsBlocked) {
      setState(() => _notice = '工坊正在检查、关闭、构建、写入或等待确认，暂时不能启动新的准备任务。');
      return;
    }
    if (!await _confirmPreparation(
      lan.singleOwner
          ? '启动本机工坊。首次使用会准备编译工具，这里会显示进度。'
          : '启动局域网工坊服务；镜像或依赖缺失时可能需要下载。',
    )) {
      return;
    }
    if (!mounted) return;
    setState(() {
      _startingWorkshop = true;
      _notice = null;
    });
    try {
      if (lan.singleOwner) {
        await lan.ensureOwner();
      } else {
        await lan.start();
      }
      if (!mounted) return;
      if (lan.error case final error?) {
        setState(() => _notice = error);
      } else if (lan.localApi == null &&
          lan.state != LanWorkshopState.running) {
        setState(() => _notice = '工坊还没有启动完成，请检查 Docker Desktop 和网络，再试一次。');
      }
    } catch (error) {
      if (mounted) setState(() => _notice = '启动工坊失败：$error');
    } finally {
      if (mounted) setState(() => _startingWorkshop = false);
    }
  }

  Future<void> _startCreating() async {
    final start = widget.onStartCreating;
    if (start == null || _hostActionsBlocked) return;
    try {
      await start();
    } catch (error) {
      if (mounted) setState(() => _notice = '打开创作页失败：$error');
    }
  }

  bool get _workshopRunning {
    final lan = _lan;
    if (lan == null) return false;
    return lan.localApi != null || lan.state == LanWorkshopState.running;
  }

  bool get _canStartWorkshop {
    final lan = _lan;
    if (lan == null || _workshopRunning) return false;
    if (lan.singleOwner) {
      return !lan.loadingPrerequisites &&
          lan.prerequisiteError == null &&
          lan.state != LanWorkshopState.starting &&
          lan.state != LanWorkshopState.stopping;
    }
    return lan.canStart;
  }

  Future<void> _shutdownWorkshop() async {
    if (_shutdownInProgress) return;
    final probe = _probe;
    final shutdown = probe is DockerDesktopShutdownProbe
        ? probe as DockerDesktopShutdownProbe
        : null;
    if (shutdown == null) {
      setState(() => _notice = '当前环境不支持安全退出 Docker Desktop。');
      return;
    }
    if (widget.busy || _startingWorkshop || _waiting || _checking) {
      setState(() => _notice = '工坊正在启动、构建、写入或等待确认，暂时不能关闭。');
      return;
    }
    setState(() {
      _shutdownInProgress = true;
      _notice = null;
    });
    var transactionOpen = false;
    var dockerStopped = false;
    try {
      final begin = widget.beginShutdown;
      if (begin != null) {
        await begin();
        transactionOpen = true;
      }
      if (!mounted) return;
      final first = await shutdown.inspectShutdown();
      if (!mounted) return;
      if (!first.inspected) {
        setState(() => _notice = '${first.error ?? '无法检查其他 Docker 容器。'}'
            '为避免影响其他项目，没有关闭 Docker Desktop。');
        return;
      }
      if (first.hasOtherContainers) {
        final confirmed = await _confirmStopWithOthers(first);
        if (confirmed != true || !mounted) return;
      }
      final stop = widget.stopWorkshop ?? _lan?.stop;
      if (stop != null) {
        try {
          await stop();
        } catch (error) {
          if (mounted) {
            setState(() => _notice = '停止本机工坊失败：$error；没有退出 Docker Desktop。');
          }
          return;
        }
      }
      if (!mounted) return;
      final second = await shutdown.inspectShutdown();
      if (!mounted) return;
      if (!second.inspected) {
        setState(() => _notice = '停止工坊后无法复查 Docker 容器：'
            '${second.error ?? '未知原因'}；没有退出 Docker Desktop。');
        return;
      }
      if (!second.sameTarget(first)) {
        setState(() => _notice = '停止工坊期间 Docker context 或本机引擎发生了变化；'
            '没有退出 Docker Desktop。请重新检查后再试。');
        return;
      }
      final added = second.addedSince(first);
      if (added.hasOtherContainers) {
        final confirmed = await _confirmStopWithOthers(
          added,
          addedDuringShutdown: true,
        );
        if (confirmed != true || !mounted) return;
      }
      final error = await shutdown.stopDockerDesktop();
      if (!mounted) return;
      if (error != null) {
        setState(() => _notice = error);
        return;
      }
      await _check();
      if (!mounted) return;
      if (_report?.isReady == true) {
        setState(
            () => _notice = 'Docker Desktop 仍报告 Linux 引擎可用，资源可能还没有释放。请稍后重试。');
        return;
      }
      dockerStopped = true;
      setState(() => _notice = '已关闭工坊并退出 Docker Desktop。');
    } catch (error) {
      if (mounted) setState(() => _notice = '关闭工坊失败：$error');
    } finally {
      if (mounted) setState(() => _shutdownInProgress = false);
      if (transactionOpen) {
        try {
          await widget.endShutdown?.call(closed: dockerStopped);
        } catch (_) {
          // The Docker result above is already the user-facing outcome.
        }
      }
    }
  }

  Future<bool?> _confirmStopWithOthers(
    DockerShutdownInspection inspection, {
    bool addedDuringShutdown = false,
  }) {
    final lines = <String>[
      addedDuringShutdown
          ? '停止工坊期间又出现了新的 Docker 容器，退出 Desktop 会一并停止它们。'
          : '退出 Docker Desktop 会一并停止这台电脑上的其他容器。',
      if (inspection.projects.isNotEmpty)
        '其他容器项目：${inspection.projects.join('、')}',
      if (inspection.containers.isNotEmpty)
        '未归属项目的容器：${inspection.containers.join('、')}',
      '不会单独强制结束进程或删掉容器。',
      '检查之后外部进程仍可能启动新容器，这一步无法原子阻止。',
    ];
    return showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        key: Key(addedDuringShutdown
            ? 'workshop-docker-new-containers'
            : 'workshop-docker-other-containers'),
        title: Text(
            addedDuringShutdown ? '停止工坊后又出现新的 Docker 容器' : '还有其他 Docker 容器在运行'),
        content: Text(lines.join('\n\n')),
        actions: [
          TextButton(
            key: const Key('workshop-docker-other-cancel'),
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('取消'),
          ),
          FilledButton(
            key: const Key('workshop-docker-other-confirm'),
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('仍然关闭'),
          ),
        ],
      ),
    );
  }

  Future<void> _openAuthorWeb(LanWorkshopController lan) async {
    if (_openingAuthorWeb || _hostActionsBlocked) return;
    setState(() {
      _openingAuthorWeb = true;
      _notice = null;
    });
    try {
      await openLanWorkshopAuthorWeb(
        context,
        lan,
        singleOwner: lan.singleOwner,
        pageLoader: widget.authorWebPageLoader,
        runtimeFactory: widget.sharedAuthorRuntimeFactory,
        modelPreviewBuilder: widget.sharedAuthorModelPreviewBuilder,
        debugWebViewBuilder: widget.openCodeDebugWebViewBuilder,
      );
    } catch (error) {
      if (mounted) setState(() => _notice = '打开共享创作页失败：$error');
    } finally {
      if (mounted) setState(() => _openingAuthorWeb = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!_isWindows) return const SizedBox.shrink();
    final theme = Theme.of(context);
    final lan = _lan;
    final report = _report;
    final stage = _checking && report == null
        ? DockerReadinessStage.checking
        : report?.stage ?? DockerReadinessStage.checking;
    final running = _workshopRunning;
    final copy = _copy(stage, running: running);
    if (stage == DockerReadinessStage.ready) _prepareLan();
    final waitSeconds =
        (widget.pollInterval.inMilliseconds * widget.maxPolls / 1000).ceil();
    final busy = widget.busy ||
        _shutdownInProgress ||
        _startingWorkshop ||
        _waiting ||
        _checking ||
        _openingAuthorWeb;
    return Card(
      key: const Key('workshop-docker-readiness'),
      margin: EdgeInsets.zero,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Icon(
                  running
                      ? Icons.check_circle_outline
                      : stage == DockerReadinessStage.ready
                          ? Icons.play_circle_outline
                          : Icons.dns_outlined,
                  size: 20,
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    'Windows 工坊',
                    style: theme.textTheme.labelLarge,
                  ),
                ),
              ],
            ),
            if (_checking || _waiting || _startingWorkshop) ...[
              const SizedBox(height: 8),
              const LinearProgressIndicator(),
            ],
            const SizedBox(height: 8),
            Text(
              copy.title,
              key: const Key('workshop-docker-title'),
              style: theme.textTheme.titleSmall,
            ),
            const SizedBox(height: 4),
            if (_waiting)
              Text(
                '已启动 Docker Desktop，正在等待引擎就绪（最多 $waitSeconds 秒）。',
                style: theme.textTheme.bodySmall,
              )
            else if (widget.sdkPreparation case final progress?)
              ValueListenableBuilder<String?>(
                valueListenable: progress,
                builder: (_, message, __) => Text(
                  message ?? (_startingWorkshop ? '正在启动工坊…' : copy.body),
                  style: theme.textTheme.bodySmall,
                ),
              )
            else
              Text(
                _startingWorkshop ? '正在启动工坊…' : copy.body,
                style: theme.textTheme.bodySmall,
              ),
            if (!_waiting &&
                report?.detail.isNotEmpty == true &&
                stage == DockerReadinessStage.engineUnavailable) ...[
              const SizedBox(height: 4),
              Text(
                report!.detail,
                maxLines: 4,
                overflow: TextOverflow.ellipsis,
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.error,
                ),
              ),
            ],
            if (_notice case final notice?) ...[
              const SizedBox(height: 6),
              Text(
                notice,
                key: const Key('workshop-docker-notice'),
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.error,
                ),
              ),
            ],
            if (!_waiting && !_checking && !_startingWorkshop) ...[
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  if (stage == DockerReadinessStage.cliMissing)
                    FilledButton(
                      key: const Key('workshop-docker-install'),
                      onPressed: _openInstallPage,
                      child: const Text('前往 Microsoft Store 安装 Docker Desktop'),
                    ),
                  if (report?.canLaunchDesktop == true)
                    FilledButton(
                      key: const Key('workshop-docker-launch'),
                      onPressed: busy ? null : _launchAndWait,
                      child: const Text('启动 Docker Desktop'),
                    ),
                  if (stage == DockerReadinessStage.ready && _canStartWorkshop)
                    FilledButton(
                      key: const Key('workshop-docker-start'),
                      onPressed: busy ? null : _startWorkshop,
                      child: const Text('启动工坊'),
                    ),
                  if (stage == DockerReadinessStage.ready && running)
                    FilledButton.icon(
                      key: const Key('workshop-docker-create'),
                      onPressed: busy || widget.onStartCreating == null
                          ? null
                          : _startCreating,
                      icon: const Icon(Icons.open_in_new),
                      label: const Text('开始创作'),
                    ),
                  OutlinedButton(
                    key: const Key('workshop-docker-recheck'),
                    onPressed: _check,
                    child: const Text('重新检查'),
                  ),
                ],
              ),
              if (stage == DockerReadinessStage.ready && !running) ...[
                const SizedBox(height: 4),
                Text(
                  '先启动工坊；已运行时会复用现有实例，不会重复下载或新建第二个。',
                  key: const Key('workshop-docker-reuse-hint'),
                  style: theme.textTheme.bodySmall,
                ),
              ],
            ],
            const SizedBox(height: 4),
            _dockerDetails(context, report, stage),
            if (stage == DockerReadinessStage.ready && lan != null) ...[
              const Divider(height: 24),
              _lanSection(context, lan, busy),
            ],
            if (stage == DockerReadinessStage.ready &&
                _probe is DockerDesktopShutdownProbe) ...[
              const Divider(height: 24),
              _shutdownSection(context, busy),
            ],
          ],
        ),
      ),
    );
  }

  Widget _dockerDetails(
    BuildContext context,
    DockerReadinessReport? report,
    DockerReadinessStage stage,
  ) {
    final theme = Theme.of(context);
    return ExpansionTile(
      key: const Key('workshop-docker-details'),
      tilePadding: EdgeInsets.zero,
      childrenPadding: const EdgeInsets.only(bottom: 8),
      title: const Text('Docker 技术详情'),
      children: [
        SelectableText(
          '状态：${stage.name}',
          style: theme.textTheme.bodySmall,
        ),
        if (report?.cliPath case final path?)
          SelectableText('docker 命令：$path', style: theme.textTheme.bodySmall),
        if (report?.desktopPath case final path?)
          SelectableText('Docker Desktop：$path',
              style: theme.textTheme.bodySmall),
        Text(
          '固定检查：docker info --format {{.OSType}}；'
          '其他容器：docker ps --format；退出：docker desktop stop --timeout 60。'
          '不执行远程脚本，也不强制结束进程。',
          style: theme.textTheme.bodySmall,
        ),
      ],
    );
  }

  Widget _shutdownSection(BuildContext context, bool busy) {
    final theme = Theme.of(context);
    return Column(
      key: const Key('workshop-docker-shutdown-section'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Align(
          alignment: Alignment.centerLeft,
          child: OutlinedButton.icon(
            key: const Key('workshop-docker-shutdown'),
            onPressed: busy ? null : _shutdownWorkshop,
            icon: const Icon(Icons.power_settings_new),
            label: Text(_shutdownInProgress ? '正在关闭…' : '关闭工坊并释放资源'),
          ),
        ),
        const SizedBox(height: 4),
        Text(
          '先停止本机工坊服务，再退出 Docker Desktop。'
          '只关闭手机进入请在“手机进入（可选）”里操作；这里会结束电脑上的工坊。',
          style: theme.textTheme.bodySmall,
        ),
        if (busy && !_shutdownInProgress) ...[
          const SizedBox(height: 4),
          Text(
            '工坊正在启动、构建、写入或等待确认，完成前不能关闭。',
            key: const Key('workshop-docker-shutdown-blocked'),
            style: theme.textTheme.bodySmall?.copyWith(
              color: theme.colorScheme.error,
            ),
          ),
        ],
      ],
    );
  }

  /// The LAN controls stay secondary: the single-owner window already opens
  /// the same session itself, so sharing only decides whether a phone may
  /// enter and stays collapsed until it is needed.
  Widget _lanSection(
    BuildContext context,
    LanWorkshopController lan,
    bool busy,
  ) {
    final theme = Theme.of(context);
    final state = lan.state;
    final children = _lanShareChildren(context, lan, busy);
    if (!lan.singleOwner) {
      return Column(
        key: const Key('workshop-lan'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              const Icon(Icons.lan_outlined, size: 20),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '局域网工坊（Windows 本地工程）',
                  style: theme.textTheme.labelLarge,
                ),
              ),
            ],
          ),
          ...children,
        ],
      );
    }
    final shared = state == LanWorkshopState.running;
    return Column(
      key: const Key('workshop-lan'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        KeyedSubtree(
          key: _lanShareKey,
          child: ExpansionTile(
            key: const Key('workshop-lan-share'),
            tilePadding: EdgeInsets.zero,
            childrenPadding: const EdgeInsets.only(bottom: 8),
            onExpansionChanged: (open) {
              if (!open) return;
              _revealShare();
              Future<void>.delayed(
                const Duration(milliseconds: 300),
                _revealShare,
              );
            },
            leading: const Icon(Icons.phone_android, size: 20),
            title: const Text('手机进入（可选）'),
            subtitle: Text(
              shared ? '已开放给手机；关闭只断开手机，电脑会话保留。' : '不让手机进来时不用打开；电脑始终可以用。',
              style: theme.textTheme.bodySmall,
            ),
            children: children,
          ),
        ),
      ],
    );
  }

  List<Widget> _lanShareChildren(
    BuildContext context,
    LanWorkshopController lan,
    bool busy,
  ) {
    final theme = Theme.of(context);
    final blocked = busy || _hostActionsBlocked;
    final stopBlocked = _hostStopBlocked;
    final prerequisites = lan.prerequisites;
    final state = lan.state;
    final address = lan.api?.toString();
    final token = lan.token;
    final joinPayload = lan.api == null || token == null
        ? null
        : _encodeJoinPayload(lan.api!, token);
    final singleHost = lan.addresses.length == 1 &&
        lan.selectedHost != null &&
        !lan.addresses.single.likelyVpn;
    return [
      if (lan.loadingPrerequisites) ...[
        const SizedBox(height: 8),
        const LinearProgressIndicator(),
      ],
      if (lan.prerequisiteError case final error?) ...[
        const SizedBox(height: 6),
        Text(
          '缺少启动条件：$error',
          key: const Key('workshop-lan-prerequisite-error'),
          style: theme.textTheme.bodySmall
              ?.copyWith(color: theme.colorScheme.error),
        ),
        if (state != LanWorkshopState.starting &&
            state != LanWorkshopState.running &&
            state != LanWorkshopState.stopping)
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('workshop-lan-prepare'),
              onPressed: lan.loadingPrerequisites
                  ? null
                  : () => _runHostAction(lan.prepare),
              child: const Text('重新检查启动条件'),
            ),
          ),
      ],
      if (state == LanWorkshopState.off ||
          state == LanWorkshopState.failed) ...[
        if (lan.loadingAddresses) ...[
          const SizedBox(height: 8),
          const LinearProgressIndicator(),
        ],
        if (lan.addressError case final error?) ...[
          const SizedBox(height: 6),
          Text(
            error,
            key: const Key('workshop-lan-address-error'),
            style: theme.textTheme.bodySmall
                ?.copyWith(color: theme.colorScheme.error),
          ),
        ],
        if (!lan.loadingAddresses && lan.addresses.isEmpty) ...[
          const SizedBox(height: 6),
          Text(
            '没有检测到可用的私网 IPv4 地址；不会自动选择 VPN 或虚拟网卡。',
            key: const Key('workshop-lan-no-address'),
            style: theme.textTheme.bodySmall,
          ),
        ],
        if (lan.addresses.isNotEmpty) ...[
          const SizedBox(height: 8),
          if (singleHost)
            Text(
              '开放到 ${lan.selectedHost}（自动选择）',
              key: const Key('workshop-lan-single-host'),
              style: theme.textTheme.bodySmall,
            )
          else
            DropdownButtonFormField<String>(
              key: ValueKey('workshop-lan-host-${lan.selectedHost ?? 'none'}'),
              initialValue: lan.selectedHost,
              isExpanded: true,
              decoration: const InputDecoration(
                isDense: true,
                border: OutlineInputBorder(),
                labelText: '开放到哪个网络',
                helperText: 'VPN/虚拟网卡需手动选择；默认端口 8770',
              ),
              items: [
                for (final entry in lan.addresses)
                  DropdownMenuItem(
                    value: entry.address,
                    child: Text(entry.label, overflow: TextOverflow.ellipsis),
                  ),
              ],
              onChanged: blocked
                  ? null
                  : (host) => _runHostAction(() => lan.selectHost(host)),
            ),
        ],
        const SizedBox(height: 8),
        if (!lan.singleOwner)
          CheckboxListTile(
            key: const Key('workshop-lan-authoring'),
            value: lan.authoring,
            onChanged: blocked
                ? null
                : (value) =>
                    _runHostAction(() => lan.setAuthoring(value ?? false)),
            contentPadding: EdgeInsets.zero,
            controlAffinity: ListTileControlAffinity.leading,
            title: const Text('同时开放 OpenCode 创作'),
            subtitle: const Text(
              '默认关闭。开启后，手机可使用这次工坊的 OpenCode；'
              '不开放终端、配置或模型账号凭据，也不增加监听地址。',
            ),
          )
        else
          Text(
            '单实例工坊：手机与电脑共用这一个 OpenCode 会话；'
            '开启共享只是让手机也能进入同一个页面。',
            key: const Key('workshop-lan-single-owner-hint'),
            style: theme.textTheme.bodySmall,
          ),
        const SizedBox(height: 8),
        FilledButton(
          key: const Key('workshop-lan-start'),
          onPressed:
              blocked || !lan.canStart ? null : () => _runHostAction(lan.start),
          child: Text(
            state == LanWorkshopState.failed
                ? '重新开启局域网工坊'
                : lan.singleOwner
                    ? '开放到手机'
                    : '开启局域网工坊',
          ),
        ),
      ],
      if (state == LanWorkshopState.starting) ...[
        const SizedBox(height: 8),
        const LinearProgressIndicator(),
        const SizedBox(height: 6),
        Row(
          children: [
            const Expanded(child: Text('正在启动局域网工坊…')),
            TextButton(
              key: const Key('workshop-lan-cancel'),
              onPressed: stopBlocked ? null : () => _runHostStop(lan.stop),
              child: const Text('取消'),
            ),
          ],
        ),
      ],
      if (state == LanWorkshopState.running) ...[
        if (joinPayload != null) ...[
          const SizedBox(height: 8),
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 220),
              child: FittedBox(
                fit: BoxFit.scaleDown,
                child: WorkshopJoinQr(
                  key: const Key('workshop-lan-qr'),
                  data: joinPayload,
                ),
              ),
            ),
          ),
          const SizedBox(height: 6),
          Text(
            '手机与电脑连同一个 Wi-Fi，然后用手机上的工坊扫描。',
            key: const Key('workshop-lan-wifi-hint'),
            textAlign: TextAlign.center,
            style: theme.textTheme.bodySmall,
          ),
        ] else ...[
          const SizedBox(height: 8),
          Text(
            '二维码暂时无法生成，请用下面的地址和配对凭据手动连接。',
            key: const Key('workshop-lan-qr-error'),
            style: theme.textTheme.bodySmall
                ?.copyWith(color: theme.colorScheme.error),
          ),
        ],
        const SizedBox(height: 8),
        OutlinedButton(
          key: const Key('workshop-lan-stop'),
          onPressed: stopBlocked
              ? null
              : () => _runHostStop(
                    lan.singleOwner ? lan.detachSharing : lan.stop,
                  ),
          child: Text(
            lan.singleOwner ? '关闭局域网共享（保留本机会话）' : '关闭局域网工坊',
          ),
        ),
        if (lan.authorWebAvailable && !lan.singleOwner) ...[
          const SizedBox(height: 8),
          OutlinedButton.icon(
            key: const Key('workshop-lan-author-web'),
            onPressed: blocked || _openingAuthorWeb
                ? null
                : () => unawaited(_openAuthorWeb(lan)),
            icon: const Icon(Icons.open_in_new),
            label: Text(_openingAuthorWeb ? '正在打开…' : '打开共享创作页'),
          ),
        ],
        _lanManualSection(context, address, token,
            forceVisible: joinPayload == null),
      ],
      if (state == LanWorkshopState.stopping) ...[
        const SizedBox(height: 8),
        const LinearProgressIndicator(),
        const SizedBox(height: 6),
        const Text('正在关闭局域网工坊…'),
      ],
      if (lan.error case final error?) ...[
        const SizedBox(height: 6),
        Text(
          error,
          key: const Key('workshop-lan-error'),
          style: theme.textTheme.bodySmall
              ?.copyWith(color: theme.colorScheme.error),
        ),
      ],
      if (lan.notice case final notice?) ...[
        const SizedBox(height: 6),
        Text(
          notice,
          key: const Key('workshop-lan-notice'),
          style: theme.textTheme.bodySmall,
        ),
      ],
      _lanDetailsSection(context, lan, prerequisites, state),
    ];
  }

  Widget _lanManualSection(
    BuildContext context,
    String? address,
    String? token, {
    bool forceVisible = false,
  }) {
    if (address == null || token == null) return const SizedBox.shrink();
    final fields = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text('电脑地址', style: Theme.of(context).textTheme.labelMedium),
        SelectableText(
          address,
          key: const Key('workshop-lan-address'),
          style: Theme.of(context).textTheme.bodyMedium,
        ),
        const SizedBox(height: 6),
        Text('配对凭据', style: Theme.of(context).textTheme.labelMedium),
        SelectableText(
          token,
          key: const Key('workshop-lan-code'),
          style: Theme.of(context).textTheme.bodyMedium,
        ),
      ],
    );
    if (forceVisible) {
      return Column(
        key: const Key('workshop-lan-manual'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const SizedBox(height: 8),
          Text(
            '手动连接',
            style: Theme.of(context).textTheme.labelMedium,
          ),
          const SizedBox(height: 4),
          fields,
        ],
      );
    }
    return ExpansionTile(
      key: const Key('workshop-lan-manual'),
      tilePadding: EdgeInsets.zero,
      childrenPadding: const EdgeInsets.only(bottom: 8),
      title: const Text('无法扫码？手动连接'),
      children: [fields],
    );
  }

  Widget _lanDetailsSection(
    BuildContext context,
    LanWorkshopController lan,
    LanWorkshopPrerequisites? prerequisites,
    LanWorkshopState state,
  ) {
    final theme = Theme.of(context);
    final canPrepare = state != LanWorkshopState.starting &&
        state != LanWorkshopState.running &&
        state != LanWorkshopState.stopping;
    if (prerequisites == null && !canPrepare) {
      return const SizedBox.shrink();
    }
    return ExpansionTile(
      key: const Key('workshop-lan-details'),
      tilePadding: EdgeInsets.zero,
      childrenPadding: const EdgeInsets.only(bottom: 8),
      title: const Text('工程与镜像详情'),
      children: [
        Text(
          '默认只开放预览、冻结和打包；“同时开放 OpenCode 创作”需手动勾选，'
          '只开放这次工坊的受限会话。不会自动修改防火墙、WSL、SDK 或全局工具。',
          style: theme.textTheme.bodySmall,
        ),
        if (prerequisites != null) ...[
          const SizedBox(height: 6),
          SelectableText(
            '工程：${prerequisites.shortCommit} · '
            '${prerequisites.stageExists ? '现有 Windows 本地快照' : '首次开启时从该提交创建'}',
            key: const Key('workshop-lan-stage'),
            style: theme.textTheme.bodySmall,
          ),
          SelectableText(
            prerequisites.stagePath,
            style: theme.textTheme.bodySmall?.copyWith(
              color: theme.colorScheme.onSurfaceVariant,
            ),
          ),
          SelectableText(
            '固定镜像：${prerequisites.image}',
            style: theme.textTheme.bodySmall?.copyWith(
              color: theme.colorScheme.onSurfaceVariant,
            ),
          ),
        ],
        if (canPrepare) ...[
          const SizedBox(height: 4),
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton(
              key: const Key('workshop-lan-prepare'),
              onPressed: lan.loadingPrerequisites || _hostActionsBlocked
                  ? null
                  : () => _runHostAction(lan.prepare),
              child: const Text('重新检查工程和镜像'),
            ),
          ),
        ],
      ],
    );
  }

  String? _encodeJoinPayload(Uri api, String code) {
    try {
      return encodeWorkshopJoinPayload(api: api, code: code);
    } on FormatException {
      return null;
    }
  }

  ({String title, String body}) _copy(
    DockerReadinessStage stage, {
    bool running = false,
  }) =>
      switch (stage) {
        DockerReadinessStage.checking => (
            title: '正在检查 Windows 工坊',
            body: '只读取本机的 Docker 命令和引擎状态，不访问网络。',
          ),
        DockerReadinessStage.ready => (
            title: running ? '工坊已就绪' : 'Docker 引擎已就绪',
            body: running
                ? '工坊服务正在运行。首次进入创作时才按固定版本准备镜像；'
                    '不会新建第二个实例。'
                : 'Docker 的 Linux 引擎可用。启动工坊只启动本机服务；'
                    '固定镜像会在首次进入创作时按既有流程准备，'
                    '不会提前宣称已经下载。',
          ),
        DockerReadinessStage.cliMissing => (
            title: '首次使用工坊',
            body: '这台电脑还没有 Docker Desktop。工坊需要它提供的 Linux 容器。'
                '点击前往 Microsoft Store 安装；商店打不开时会回退到官方页面，'
                '不会自动安装，也不会弹出 UAC。安装完成后回到这里会自动重新检查。',
          ),
        DockerReadinessStage.desktopStopped => (
            title: '开始准备',
            body: '已经找到 Docker Desktop，但引擎没有运行。'
                '启动后由你本人阅读并接受 Docker 的许可协议；'
                '这里不会安装新软件，也不会改 WSL、防火墙或 Docker 设置。',
          ),
        DockerReadinessStage.engineStarting => (
            title: '正在启动 Docker',
            body: '请稍等一会儿再重新检查；'
                '如果一直没有变化，请打开 Docker Desktop 查看提示。',
          ),
        DockerReadinessStage.engineUnavailable => (
            title: '开始准备',
            body: 'Docker 命令存在，但引擎没有响应。'
                '可以启动 Docker Desktop，或打开它检查设置。',
          ),
        DockerReadinessStage.windowsContainers => (
            title: '需要 Linux 容器',
            body: '工坊需要 Linux 容器。请右键系统托盘中的 Docker 图标，'
                '选择“Switch to Linux containers”，然后重新检查。'
                '这里不会替你切换。',
          ),
        DockerReadinessStage.unsupported => (
            title: '',
            body: '',
          ),
      };
}

class WorkshopJoinQr extends StatelessWidget {
  const WorkshopJoinQr({super.key, required this.data, this.size = 200});

  final String data;
  final double size;

  @override
  Widget build(BuildContext context) => ColoredBox(
        color: Colors.white,
        child: QrImageView(
          data: data,
          size: size,
          padding: const EdgeInsets.all(20),
          backgroundColor: Colors.white,
          gapless: true,
          semanticsLabel: '工坊连接二维码',
        ),
      );
}
