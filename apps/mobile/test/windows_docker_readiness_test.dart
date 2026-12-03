import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/windows_docker_readiness.dart';
import 'package:crabit_watch_app/presentation/pages/home/windows_lan_workshop.dart';

const _env = {
  'ProgramFiles': r'C:\Program Files',
  'ProgramW6432': r'C:\Program Files',
  'LOCALAPPDATA': r'C:\Users\me\AppData\Local',
  'SystemRoot': r'C:\Windows',
};
const _cli = r'C:\Program Files\Docker\Docker\resources\bin\docker.exe';
const _desktop = r'C:\Program Files\Docker\Docker\Docker Desktop.exe';
const _perUserDesktop =
    r'C:\Users\me\AppData\Local\Programs\DockerDesktop\Docker Desktop.exe';
const _perUserCli =
    r'C:\Users\me\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe';
const _rundll32 = r'C:\Windows\System32\rundll32.exe';
const _pipe = WindowsDockerReadinessProbe.desktopLinuxEnginePipe;
const _inspection = DockerShutdownInspection(endpoint: _pipe);

class _FakeExecutor implements DockerCommandExecutor {
  final runs = <String>[];
  final environments = <Map<String, String>?>[];
  final detaches = <({String executable, List<String> arguments})>[];
  final detachErrors = <Object?>[];
  DockerCommandResult Function(String executable, List<String> arguments)?
      onRun;
  Object? detachError;

  @override
  Future<DockerCommandResult> run(
    String executable,
    List<String> arguments, {
    required Duration timeout,
    Map<String, String>? environment,
  }) async {
    runs.add('$executable ${arguments.join(' ')}'.trim());
    environments.add(environment);
    final handler = onRun;
    if (handler == null) {
      return const DockerCommandResult(exitCode: 1);
    }
    return handler(executable, arguments);
  }

  @override
  Future<void> detach(String executable, List<String> arguments) async {
    final index = detaches.length;
    detaches.add((executable: executable, arguments: arguments));
    if (index < detachErrors.length && detachErrors[index] != null) {
      throw detachErrors[index]!;
    }
    if (detachError case final error?) throw error;
  }
}

WindowsDockerReadinessProbe _probe(
  _FakeExecutor executor, {
  Set<String> files = const {},
  Map<String, String> extraEnv = const {},
  bool isWindows = true,
}) =>
    WindowsDockerReadinessProbe(
      executor: executor,
      environment: {..._env, ...extraEnv},
      isWindows: isWindows,
      fileExists: (path) async => files.contains(path),
    );

DockerCommandResult _info(String osType) =>
    DockerCommandResult(exitCode: 0, stdout: '$osType\n');

class _FakeProbe implements DockerReadinessProbe, DockerDesktopShutdownProbe {
  _FakeProbe(this.reports, {this.launchError});

  final List<DockerReadinessReport> reports;
  String? launchError;
  DockerShutdownInspection inspection = _inspection;
  List<DockerShutdownInspection>? inspectionSequence;
  String? stopError;
  Completer<void>? inspectGate;
  DockerReadinessReport afterStopReport = const DockerReadinessReport(
    stage: DockerReadinessStage.engineUnavailable,
  );
  bool _stopped = false;
  int checks = 0;
  int launches = 0;
  int installs = 0;
  int inspections = 0;
  int stops = 0;

  @override
  Future<DockerReadinessReport> check() async {
    checks++;
    if (_stopped) return afterStopReport;
    final index = checks - 1 < reports.length ? checks - 1 : reports.length - 1;
    return reports[index];
  }

  @override
  Future<String?> launchDockerDesktop() async {
    launches++;
    return launchError;
  }

  @override
  Future<bool> openInstallPage() async {
    installs++;
    return true;
  }

  @override
  Future<DockerShutdownInspection> inspectShutdown() async {
    final call = inspections++;
    if (call == 0) await inspectGate?.future;
    final sequence = inspectionSequence;
    if (sequence != null && call < sequence.length) return sequence[call];
    return inspection;
  }

  @override
  Future<String?> stopDockerDesktop() async {
    stops++;
    if (stopError == null) _stopped = true;
    return stopError;
  }
}

class _ReadinessOnlyProbe implements DockerReadinessProbe {
  @override
  Future<DockerReadinessReport> check() async => const DockerReadinessReport(
        stage: DockerReadinessStage.ready,
      );

  @override
  Future<String?> launchDockerDesktop() async => null;

  @override
  Future<bool> openInstallPage() async => true;
}

class _UnusedLanLauncher extends Fake implements LanWorkshopLauncher {}

class _DelayedOwnerLan extends _RunningOwnerLan {
  _DelayedOwnerLan() : super();

  final startGate = Completer<void>();

  @override
  Future<void> ensureOwner() async {
    ensures++;
    await startGate.future;
    running = true;
    notifyListeners();
  }
}

class _RunningOwnerLan extends LanWorkshopController {
  _RunningOwnerLan({this.running = false})
      : super(launcher: _UnusedLanLauncher());

  bool running;
  int ensures = 0;
  int starts = 0;
  int stops = 0;
  int detaches = 0;

  @override
  LanWorkshopState get state =>
      running ? LanWorkshopState.running : LanWorkshopState.off;

  @override
  bool get singleOwner => true;

  @override
  bool get canStart => !running;

  @override
  bool get authorWebAvailable => running;

  @override
  Future<void> prepare() async {}

  @override
  Uri? get localApi => running ? Uri.parse('http://127.0.0.1:8770/') : null;

  @override
  String? get localToken => running ? 'owner-token-0123456789abcdef' : null;

  @override
  Future<void> start() async {
    starts++;
    running = true;
    notifyListeners();
  }

  @override
  Future<void> ensureOwner() async {
    ensures++;
    running = true;
    notifyListeners();
  }

  @override
  Future<void> stop() async {
    stops++;
    running = false;
    notifyListeners();
  }

  @override
  Future<void> detachSharing() async {
    detaches++;
  }
}

Widget _cardWithLan(
  DockerReadinessProbe probe,
  LanWorkshopController lan, {
  Future<void> Function()? onStartCreating,
  Future<void> Function()? stopWorkshop,
  Future<void> Function()? beginShutdown,
  Future<void> Function({required bool closed})? endShutdown,
}) =>
    MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WindowsDockerReadinessCard(
            probe: probe,
            isWindows: true,
            lanController: lan,
            onStartCreating: onStartCreating,
            stopWorkshop: stopWorkshop,
            beginShutdown: beginShutdown,
            endShutdown: endShutdown,
          ),
        ),
      ),
    );

Widget _card(
  DockerReadinessProbe probe, {
  int maxPolls = 2,
  bool busy = false,
  ValueNotifier<String?>? sdkPreparation,
  Future<void> Function()? onStartCreating,
  Future<void> Function()? stopWorkshop,
  Future<void> Function()? beginShutdown,
  Future<void> Function({required bool closed})? endShutdown,
}) =>
    MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WindowsDockerReadinessCard(
            probe: probe,
            isWindows: true,
            pollInterval: const Duration(milliseconds: 1),
            maxPolls: maxPolls,
            delay: (_) async {},
            busy: busy,
            sdkPreparation: sdkPreparation,
            onStartCreating: onStartCreating,
            stopWorkshop: stopWorkshop,
            beginShutdown: beginShutdown,
            endShutdown: endShutdown,
          ),
        ),
      ),
    );

class _PageRuntime extends Fake implements WorkshopRuntime {
  @override
  Future<void> initialize() async {}

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async => const [];
}

void main() {
  testWidgets('shows successive SDK import messages without changing engine status',
      (tester) async {
    final progress = ValueNotifier<String?>(null);
    final probe = _FakeProbe([
      const DockerReadinessReport(stage: DockerReadinessStage.ready),
    ]);
    await tester.pumpWidget(_card(probe, sdkPreparation: progress));
    await tester.pumpAndSettle();
    progress.value = '正在校验随包镜像…';
    await tester.pump();
    expect(find.text('正在校验随包镜像…'), findsOneWidget);
    progress.value = '正在导入编译镜像…';
    await tester.pump();
    expect(find.text('正在校验随包镜像…'), findsNothing);
    expect(find.text('正在导入编译镜像…'), findsOneWidget);
    expect(find.byKey(const Key('workshop-docker-title')), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
    progress.dispose();
  });
  test('command executor reads both streams when the process exits', () async {
    final executable = Platform.isWindows
        ? Platform.environment['ComSpec'] ?? 'cmd.exe'
        : 'sh';
    final arguments = Platform.isWindows
        ? ['/d', '/c', 'echo linux& echo diagnostic 1>&2']
        : ['-c', 'echo linux; echo diagnostic >&2'];
    final result = await ProcessDockerCommandExecutor().run(
      executable,
      arguments,
      timeout: const Duration(seconds: 5),
    );

    expect(result.timedOut, isFalse);
    expect(result.exitCode, 0);
    expect(result.stdout.trim(), 'linux');
    expect(result.stderr.trim(), 'diagnostic');
  });

  const installReport = DockerReadinessReport(
    stage: DockerReadinessStage.cliMissing,
  );
  const stoppedReport = DockerReadinessReport(
    stage: DockerReadinessStage.desktopStopped,
    desktopPath: _desktop,
  );
  const readyReport = DockerReadinessReport(
    stage: DockerReadinessStage.ready,
    cliPath: _cli,
    desktopPath: _desktop,
  );

  group('WindowsDockerReadinessProbe', () {
    test('reports an install link when neither CLI nor Desktop exists',
        () async {
      final executor = _FakeExecutor();
      final report = await _probe(executor).check();

      expect(report.stage, DockerReadinessStage.cliMissing);
      expect(report.canLaunchDesktop, isFalse);
      expect(report.desktopPath, isNull);
      expect(executor.runs, isEmpty);
    });

    test('finds Docker Desktop without the CLI and offers to start it',
        () async {
      final executor = _FakeExecutor();
      final probe = _probe(executor, files: {_desktop});
      final report = await probe.check();

      expect(report.stage, DockerReadinessStage.desktopStopped);
      expect(report.canLaunchDesktop, isTrue);
      expect(report.desktopPath, _desktop);
      expect(executor.runs, isEmpty);

      expect(await probe.launchDockerDesktop(), isNull);
      expect(executor.detaches.single.executable, _desktop);
      expect(executor.detaches.single.arguments, isEmpty);
    });

    test('finds the recommended per-user Docker Desktop installation',
        () async {
      final executor = _FakeExecutor();
      final probe = _probe(executor, files: {_perUserDesktop});
      final report = await probe.check();

      expect(report.stage, DockerReadinessStage.desktopStopped);
      expect(report.desktopPath, _perUserDesktop);
      expect(report.canLaunchDesktop, isTrue);
    });

    test('uses the per-user CLI and still accepts the all-users path',
        () async {
      final executor = _FakeExecutor()..onRun = (_, __) => _info('linux');
      final perUser = await _probe(executor, files: {_perUserCli}).check();
      expect(perUser.stage, DockerReadinessStage.ready);
      expect(perUser.cliPath, _perUserCli);

      final allUsers = await _probe(executor, files: {_cli}).check();
      expect(allUsers.stage, DockerReadinessStage.ready);
      expect(allUsers.cliPath, _cli);
    });

    test('prefers a known install path over a custom PATH entry', () async {
      const custom = r'C:\custom\bin\docker.exe';
      final executor = _FakeExecutor()..onRun = (_, __) => _info('linux');
      final report = await _probe(
        executor,
        files: {_cli, custom},
        extraEnv: const {'Path': r'C:\custom\bin'},
      ).check();

      expect(report.stage, DockerReadinessStage.ready);
      expect(report.cliPath, _cli);
      expect(executor.runs, [
        '$_cli --host $_pipe info --format {{.OSType}}',
      ]);
    });

    test('accepts an absolute local PATH entry and skips relative ones',
        () async {
      const custom = r'C:\custom\bin\docker.exe';
      final executor = _FakeExecutor()..onRun = (_, __) => _info('linux');
      final report = await _probe(
        executor,
        files: {custom},
        extraEnv: const {'Path': r';.;docker;C:tools;C:\custom\bin'},
      ).check();

      expect(report.stage, DockerReadinessStage.ready);
      expect(report.cliPath, custom);
      expect(executor.runs.single, startsWith(custom));
    });

    test('accepts a quoted absolute PATH entry', () async {
      const custom = r'C:\custom\bin\docker.exe';
      final executor = _FakeExecutor()..onRun = (_, __) => _info('linux');
      final report = await _probe(
        executor,
        files: {custom},
        extraEnv: const {'Path': '"C:\\custom\\bin"'},
      ).check();

      expect(report.stage, DockerReadinessStage.ready);
      expect(report.cliPath, custom);
    });

    test('does not execute or search when PATH is only relative', () async {
      final executor = _FakeExecutor();
      final report = await _probe(
        executor,
        extraEnv: const {'Path': r'.;docker;C:tools;'},
      ).check();

      expect(report.stage, DockerReadinessStage.cliMissing);
      expect(report.cliPath, isNull);
      expect(executor.runs, isEmpty);
    });

    test('rejects UNC PATH entries instead of searching the network', () async {
      final probe = WindowsDockerReadinessProbe(
        executor: _FakeExecutor(),
        environment: const {'Path': r'\\server\share'},
        isWindows: true,
        fileExists: (_) async => true,
      );

      final report = await probe.check();
      expect(report.stage, DockerReadinessStage.cliMissing);
      expect(report.cliPath, isNull);
    });

    test('refuses DOCKER_HOST instead of inspecting another machine', () async {
      final executor = _FakeExecutor()..onRun = (_, __) => _info('linux');
      final report = await _probe(
        executor,
        files: {_cli},
        extraEnv: const {'DOCKER_HOST': 'tcp://192.0.2.10:2375'},
      ).check();

      expect(report.stage, DockerReadinessStage.engineUnavailable);
      expect(report.detail, contains('DOCKER_HOST'));
      expect(executor.runs, isEmpty);
    });

    test('uses the explicit local npipe with a controlled environment',
        () async {
      final executor = _FakeExecutor()..onRun = (_, __) => _info('linux');
      final report = await _probe(
        executor,
        files: {_cli},
        extraEnv: const {
          'DOCKER_CONTEXT': 'desktop-linux',
          'KEEP_ME': 'yes',
        },
      ).check();

      expect(report.stage, DockerReadinessStage.ready);
      expect(executor.runs.single,
          '$_cli --host $_pipe info --format {{.OSType}}');
      final environment = executor.environments.single!;
      expect(environment['KEEP_ME'], 'yes');
      expect(environment.containsKey('DOCKER_CONTEXT'), isFalse);
      expect(environment.containsKey('DOCKER_HOST'), isFalse);
    });

    test('falls back to the legacy local pipe only when it is missing',
        () async {
      final executor = _FakeExecutor()
        ..onRun = (_, arguments) => arguments.contains(_pipe)
            ? const DockerCommandResult(
                exitCode: 1,
                stderr: 'open //./pipe/dockerDesktopLinuxEngine: '
                    'The system cannot find the file specified.',
              )
            : _info('linux');
      final report = await _probe(executor, files: {_cli}).check();

      expect(report.stage, DockerReadinessStage.ready);
      expect(executor.runs, hasLength(2));
      expect(
          executor.runs.last,
          '$_cli --host ${WindowsDockerReadinessProbe.legacyDesktopEnginePipe} '
          'info --format {{.OSType}}');
    });

    test('is ready only for a running Linux engine', () async {
      final executor = _FakeExecutor()..onRun = (_, __) => _info('linux');
      final report = await _probe(executor, files: {_cli}).check();

      expect(report.stage, DockerReadinessStage.ready);
      expect(report.isReady, isTrue);
    });

    test('does not treat an installed Desktop as a ready engine', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, __) => const DockerCommandResult(
              exitCode: 1,
              stderr: 'error during connect: daemon is not running',
            );
      final report =
          await _probe(executor, files: {_cli, _perUserDesktop}).check();

      expect(report.stage, DockerReadinessStage.desktopStopped);
      expect(report.isReady, isFalse);
    });

    test('flags Windows containers without switching them', () async {
      final executor = _FakeExecutor()..onRun = (_, __) => _info('windows');
      final report = await _probe(executor, files: {_cli}).check();

      expect(report.stage, DockerReadinessStage.windowsContainers);
      expect(report.canLaunchDesktop, isFalse);
      expect(executor.detaches, isEmpty);
    });

    test('maps a stopped engine to Docker Desktop when it is installed',
        () async {
      final executor = _FakeExecutor()
        ..onRun = (_, __) => const DockerCommandResult(
              exitCode: 1,
              stderr: 'error during connect: Is the docker daemon running?',
            );
      final report = await _probe(executor, files: {_cli, _desktop}).check();

      expect(report.stage, DockerReadinessStage.desktopStopped);
      expect(report.canLaunchDesktop, isTrue);
      expect(report.detail, contains('daemon'));
    });

    test('maps an unresponsive engine to starting, not to missing', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, __) => const DockerCommandResult(
              exitCode: -1,
              timedOut: true,
            );
      final report = await _probe(executor, files: {_cli}).check();

      expect(report.stage, DockerReadinessStage.engineStarting);
      expect(report.stage, isNot(DockerReadinessStage.cliMissing));
    });

    test('recognises a starting engine message', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, __) => const DockerCommandResult(
              exitCode: 1,
              stderr: 'Docker Desktop is starting',
            );
      final report = await _probe(executor, files: {_cli, _desktop}).check();

      expect(report.stage, DockerReadinessStage.engineStarting);
    });

    test('keeps an unrelated engine error unavailable even with Desktop',
        () async {
      final executor = _FakeExecutor()
        ..onRun = (_, __) => const DockerCommandResult(
              exitCode: 1,
              stderr: 'permission denied while trying to connect',
            );
      final report = await _probe(executor, files: {_cli, _desktop}).check();

      expect(report.stage, DockerReadinessStage.engineUnavailable);
      expect(report.detail, 'permission denied while trying to connect');
    });

    test('opens the Microsoft Store product page first', () async {
      final executor = _FakeExecutor();
      final probe = _probe(executor, files: {_rundll32});

      expect(await probe.openInstallPage(), isTrue);
      expect(executor.detaches.single.executable, _rundll32);
      expect(executor.detaches.single.arguments, [
        'url.dll,FileProtocolHandler',
        dockerDesktopStoreUri,
      ]);
    });

    test('falls back from the Store app to its web page and official docs',
        () async {
      final executor = _FakeExecutor()
        ..detachErrors.addAll([
          const ProcessException(_rundll32, ['store']),
          const ProcessException(_rundll32, ['web']),
        ]);
      final probe = _probe(executor, files: {_rundll32});

      expect(await probe.openInstallPage(), isTrue);
      expect(
        executor.detaches.map((call) => call.arguments.last),
        [
          dockerDesktopStoreUri,
          dockerDesktopStoreWebUrl,
          dockerDesktopInstallUrl,
        ],
      );
    });

    test('does not guess rundll32 when the system path is unknown', () async {
      final executor = _FakeExecutor();
      final probe = WindowsDockerReadinessProbe(
        executor: executor,
        environment: const {},
        isWindows: true,
        fileExists: (_) async => false,
      );

      expect(await probe.openInstallPage(), isFalse);
      expect(executor.detaches, isEmpty);
    });

    test('reports a failed install-page launch', () async {
      final executor = _FakeExecutor()
        ..detachErrors.addAll([
          const ProcessException(_rundll32, ['store']),
          const ProcessException(_rundll32, ['web']),
          const ProcessException(_rundll32, ['docs']),
        ]);
      final probe = _probe(executor, files: {_rundll32});

      expect(await probe.openInstallPage(), isFalse);
    });

    test('inspects other containers but skips this workshop', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, arguments) => const DockerCommandResult(
              exitCode: 0,
              stdout: 'web\tother-project\t\tsha256:web\n'
                  'solo\t\t\tsha256:solo\n'
                  'crabit-sdk-workshop-1234\t\t2.3.2\tsha256:crabit\n',
            );
      final inspection =
          await _probe(executor, files: {_cli}).inspectShutdown();

      expect(inspection.inspected, isTrue);
      expect(inspection.projects, ['other-project']);
      expect(inspection.containers, ['solo']);
      expect(inspection.ids, ['sha256:solo']);
      expect(inspection.endpoint, _pipe);
      expect(executor.runs.single, startsWith(_cli));
      expect(executor.runs.single, contains('--host $_pipe ps --format'));
    });

    test('fails closed when the container list cannot be read', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, __) => const DockerCommandResult(
              exitCode: 1,
              stderr: 'permission denied',
            );
      final inspection =
          await _probe(executor, files: {_cli}).inspectShutdown();

      expect(inspection.inspected, isFalse);
      expect(inspection.error, contains('permission denied'));
      expect(inspection.hasOtherContainers, isFalse);
    });

    test('fails closed when Docker returns a malformed list', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, __) => const DockerCommandResult(
              exitCode: 0,
              stdout: 'not-tab-separated\n',
            );
      final inspection =
          await _probe(executor, files: {_cli}).inspectShutdown();

      expect(inspection.inspected, isFalse);
      expect(inspection.error, contains('无法解析'));
    });

    test('stops Docker Desktop with the fixed local non-forced command',
        () async {
      final executor = _FakeExecutor()
        ..onRun = (_, arguments) {
          if (arguments.contains('context')) {
            return const DockerCommandResult(
              exitCode: 0,
              stdout: '$_pipe\n',
            );
          }
          return const DockerCommandResult(exitCode: 0);
        };
      final error = await _probe(
        executor,
        files: {_cli},
        extraEnv: const {'DOCKER_CONTEXT': 'desktop-linux'},
      ).stopDockerDesktop();

      expect(error, isNull);
      expect(
          executor.runs.last, '$_cli --host $_pipe desktop stop --timeout 60');
      expect(executor.runs.first, contains('context inspect desktop-linux'));
      expect(executor.environments, everyElement(isNotNull));
      expect(
        executor.environments.expand((value) => value!.keys),
        isNot(contains(anyOf('DOCKER_HOST', 'DOCKER_CONTEXT'))),
      );
    });

    test('refuses a remote DOCKER_HOST before touching Docker', () async {
      final executor = _FakeExecutor();
      final error = await _probe(
        executor,
        files: {_cli},
        extraEnv: const {'DOCKER_HOST': 'tcp://192.0.2.10:2375'},
      ).stopDockerDesktop();

      expect(error, contains('DOCKER_HOST'));
      expect(executor.runs, isEmpty);
    });

    test('refuses a context that is not a local npipe', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, arguments) => const DockerCommandResult(
              exitCode: 0,
              stdout: 'tcp://192.0.2.10:2375\n',
            );
      final error = await _probe(
        executor,
        files: {_cli},
        extraEnv: const {'DOCKER_CONTEXT': 'remote'},
      ).stopDockerDesktop();

      expect(error, contains('不是本机 npipe'));
      expect(executor.runs.single, isNot(contains('desktop stop')));
    });

    test('a remote context never redirects readiness or local stop', () async {
      final executor = _FakeExecutor()
        ..onRun = (_, arguments) {
          if (arguments.contains('context')) {
            return const DockerCommandResult(
              exitCode: 0,
              stdout: 'tcp://192.0.2.10:2375\n',
            );
          }
          if (arguments.contains('desktop')) {
            return const DockerCommandResult(exitCode: 0);
          }
          return _info('linux');
        };
      final probe = _probe(
        executor,
        files: {_cli},
        extraEnv: const {'DOCKER_CONTEXT': 'remote'},
      );

      final report = await probe.check();
      expect(report.stage, DockerReadinessStage.ready);
      expect(executor.runs.single,
          '$_cli --host $_pipe info --format {{.OSType}}');

      final error = await probe.stopDockerDesktop();
      expect(error, contains('不是本机 npipe'));
      expect(executor.runs.last, contains('context inspect remote'));
      expect(executor.runs, hasLength(2));
      expect(executor.runs, isNot(contains(contains('desktop stop'))));
    });

    test('reports an unsupported desktop stop instead of killing processes',
        () async {
      final executor = _FakeExecutor()
        ..onRun = (_, arguments) => arguments.contains('context')
            ? const DockerCommandResult(exitCode: 0, stdout: '$_pipe\n')
            : const DockerCommandResult(
                exitCode: 1,
                stderr: "docker: 'desktop' is not a docker command.",
              );
      final error = await _probe(executor, files: {_cli}).stopDockerDesktop();

      expect(error, contains('不支持'));
      expect(error, contains('不会强制结束进程'));
      final attempted = executor.runs.last;
      expect(attempted, contains('desktop stop'));
      expect(attempted, isNot(contains('--force')));
    });

    test('does not stop without the docker CLI', () async {
      final executor = _FakeExecutor();
      final error = await _probe(executor).stopDockerDesktop();

      expect(error, contains('没有找到 docker'));
      expect(executor.runs, isEmpty);
    });

    test('does nothing outside Windows', () async {
      final executor = _FakeExecutor();
      final report = await _probe(executor, isWindows: false).check();

      expect(report.stage, DockerReadinessStage.unsupported);
      expect(executor.runs, isEmpty);
    });
  });

  group('WindowsDockerReadinessCard', () {
    testWidgets('shows ready without offering to start or install',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      expect(find.text('Docker 引擎已就绪'), findsOneWidget);
      expect(find.byKey(const Key('workshop-docker-launch')), findsNothing);
      expect(find.byKey(const Key('workshop-docker-install')), findsNothing);
      expect(find.byKey(const Key('workshop-docker-details')), findsOneWidget);
    });

    testWidgets('asks for consent before launching Docker Desktop',
        (tester) async {
      final probe = _FakeProbe([stoppedReport]);
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-docker-launch')));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('workshop-docker-consent')), findsOneWidget);
      expect(probe.launches, 0);

      await tester.tap(find.byKey(const Key('workshop-docker-consent-cancel')));
      await tester.pumpAndSettle();
      expect(probe.launches, 0);
      expect(find.text('开始准备'), findsOneWidget);
    });

    testWidgets('opens the Microsoft Store when Docker is missing',
        (tester) async {
      final probe = _FakeProbe([installReport]);
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      expect(find.text('首次使用工坊'), findsOneWidget);
      expect(find.byKey(const Key('workshop-docker-launch')), findsNothing);

      await tester.tap(find.byKey(const Key('workshop-docker-install')));
      await tester.pumpAndSettle();
      expect(probe.installs, 1);
    });

    testWidgets('rechecks after returning from the install page',
        (tester) async {
      final probe = _FakeProbe([installReport, readyReport]);
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-docker-install')));
      await tester.pumpAndSettle();
      expect(probe.checks, 1);

      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();

      expect(probe.checks, 2);
      expect(find.text('Docker 引擎已就绪'), findsOneWidget);
    });

    testWidgets('rechecks after returning from Docker settings',
        (tester) async {
      const windowsReport = DockerReadinessReport(
        stage: DockerReadinessStage.windowsContainers,
        cliPath: _cli,
        desktopPath: _desktop,
      );
      final probe = _FakeProbe([windowsReport, readyReport]);
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();
      expect(find.text('需要 Linux 容器'), findsOneWidget);

      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();

      expect(probe.checks, 2);
      expect(find.text('Docker 引擎已就绪'), findsOneWidget);
    });

    testWidgets('starts Docker Desktop once after consent and waits',
        (tester) async {
      final probe = _FakeProbe([stoppedReport, stoppedReport, readyReport]);
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      expect(find.text('开始准备'), findsOneWidget);
      await tester.tap(find.byKey(const Key('workshop-docker-launch')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('workshop-docker-consent-accept')));
      await tester.pumpAndSettle();

      expect(probe.launches, 1);
      expect(find.text('Docker 引擎已就绪'), findsOneWidget);
      expect(probe.checks, 3);
    });

    testWidgets('does not ask for consent again on a retry', (tester) async {
      final probe = _FakeProbe(
        [stoppedReport],
        launchError: '启动 Docker Desktop 失败',
      );
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-docker-launch')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('workshop-docker-consent-accept')));
      await tester.pumpAndSettle();
      expect(probe.launches, 1);
      expect(find.textContaining('启动 Docker Desktop 失败'), findsOneWidget);

      probe.launchError = null;
      await tester.tap(find.byKey(const Key('workshop-docker-launch')));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('workshop-docker-consent')), findsNothing);
      expect(probe.launches, 2);
    });

    testWidgets('stops waiting after a bounded number of checks',
        (tester) async {
      final probe = _FakeProbe([stoppedReport]);
      await tester.pumpWidget(_card(probe, maxPolls: 2));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-docker-launch')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('workshop-docker-consent-accept')));
      await tester.pumpAndSettle();

      expect(probe.checks, 3);
      expect(find.byKey(const Key('workshop-docker-notice')), findsOneWidget);
      expect(find.textContaining('等待超时'), findsOneWidget);
      expect(find.text('开始准备'), findsOneWidget);
    });

    testWidgets('reports a failed launch instead of pretending it started',
        (tester) async {
      final probe = _FakeProbe(
        [stoppedReport],
        launchError: '启动 Docker Desktop 失败',
      );
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-docker-launch')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('workshop-docker-consent-accept')));
      await tester.pumpAndSettle();

      expect(find.textContaining('启动 Docker Desktop 失败'), findsOneWidget);
      expect(find.text('工坊已就绪'), findsNothing);
    });

    testWidgets('rechecks on demand', (tester) async {
      final probe = _FakeProbe([readyReport, installReport]);
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-docker-recheck')));
      await tester.pumpAndSettle();

      expect(find.text('首次使用工坊'), findsOneWidget);
      expect(probe.checks, 2);
    });

    testWidgets('stays hidden on non-Windows platforms', (tester) async {
      final probe = _FakeProbe([readyReport]);
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: WindowsDockerReadinessCard(
            probe: probe,
            isWindows: false,
          ),
        ),
      ));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('workshop-docker-readiness')), findsNothing);
      expect(probe.checks, 0);
    });

    testWidgets('the local workshop page mounts the readiness card',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      await tester.pumpWidget(MaterialApp(
        home: LocalSdkWorkshopPage(
          runtime: _PageRuntime(),
          showDockerReadiness: true,
          dockerReadinessProbe: probe,
          modelBuilder: (_, __) => const SizedBox.expand(),
        ),
      ));
      await tester.pumpAndSettle();

      expect(
          find.byKey(const Key('workshop-docker-readiness')), findsOneWidget);
      expect(probe.checks, 1);
    }, skip: !Platform.isWindows);

    testWidgets('reuses an already running owner without starting another',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      final lan = _RunningOwnerLan(running: true);
      addTearDown(lan.dispose);
      var created = 0;
      await tester.pumpWidget(_cardWithLan(
        probe,
        lan,
        onStartCreating: () async => created++,
      ));
      await tester.pumpAndSettle();

      expect(lan.ensures, 0);
      expect(find.byKey(const Key('workshop-docker-start')), findsNothing);
      final create = find.byKey(const Key('workshop-docker-create'));
      await tester.ensureVisible(create);
      await tester.tap(create);
      await tester.pumpAndSettle();

      expect(created, 1);
      expect(lan.ensures, 0);
    });

    testWidgets('starts one owner only after consent and does not download',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      final lan = _RunningOwnerLan();
      addTearDown(lan.dispose);
      await tester.pumpWidget(_cardWithLan(probe, lan));
      await tester.pumpAndSettle();

      expect(lan.ensures, 0);
      final start = find.byKey(const Key('workshop-docker-start'));
      await tester.ensureVisible(start);
      await tester.tap(start);
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('workshop-docker-consent')), findsOneWidget);
      expect(lan.ensures, 0);

      await tester.tap(find.byKey(const Key('workshop-docker-consent-accept')));
      await tester.pumpAndSettle();

      expect(lan.ensures, 1);
      expect(find.byKey(const Key('workshop-docker-start')), findsNothing);
      expect(find.byKey(const Key('workshop-docker-create')), findsOneWidget);
    });

    testWidgets('disables shutdown while the workshop owner is starting',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      final lan = _DelayedOwnerLan();
      addTearDown(lan.dispose);
      await tester.pumpWidget(_cardWithLan(probe, lan));
      await tester.pumpAndSettle();

      final start = find.byKey(const Key('workshop-docker-start'));
      await tester.ensureVisible(start);
      await tester.tap(start);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('workshop-docker-consent-accept')));
      await tester.pump();

      final shutdown = tester.widget<OutlinedButton>(
        find.byKey(const Key('workshop-docker-shutdown')),
      );
      expect(shutdown.onPressed, isNull);
      expect(probe.stops, 0);

      lan.startGate.complete();
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('workshop-docker-create')), findsOneWidget);
    });

    testWidgets('stop sharing stays inert while the shutdown gate is open',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspectGate = Completer<void>()
        ..inspection = const DockerShutdownInspection(
          projects: ['other-project'],
          endpoint: _pipe,
        );
      final lan = _RunningOwnerLan(running: true);
      addTearDown(lan.dispose);
      await tester.pumpWidget(_cardWithLan(probe, lan));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-lan-share')));
      await tester.pumpAndSettle();
      final staleStop = tester
          .widget<OutlinedButton>(find.byKey(const Key('workshop-lan-stop')))
          .onPressed!;

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pump();

      expect(probe.inspections, 1);
      expect(
        tester
            .widget<OutlinedButton>(find.byKey(const Key('workshop-lan-stop')))
            .onPressed,
        isNull,
      );
      staleStop();
      await tester.pump();
      expect(lan.detaches, 0);
      expect(lan.stops, 0);

      probe.inspectGate!.complete();
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('workshop-docker-other-containers')),
        findsOneWidget,
      );

      staleStop();
      await tester.pump();
      expect(lan.detaches, 0);
      expect(lan.stops, 0);

      await tester.tap(find.byKey(const Key('workshop-docker-other-cancel')));
      await tester.pumpAndSettle();
      expect(probe.stops, 0);

      final restored = tester
          .widget<OutlinedButton>(find.byKey(const Key('workshop-lan-stop')))
          .onPressed!;
      restored();
      await tester.pump();
      expect(lan.detaches, 1);
      expect(lan.stops, 0);
    });

    testWidgets('starting a share stays inert while the shutdown gate is open',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspectGate = Completer<void>()
        ..inspection = const DockerShutdownInspection(
          projects: ['other-project'],
          endpoint: _pipe,
        );
      final lan = _RunningOwnerLan();
      addTearDown(lan.dispose);
      await tester.pumpWidget(_cardWithLan(probe, lan));
      await tester.pumpAndSettle();

      await tester.tap(find.byKey(const Key('workshop-lan-share')));
      await tester.pumpAndSettle();
      final staleStart = tester
          .widget<FilledButton>(find.byKey(const Key('workshop-lan-start')))
          .onPressed!;

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pump();

      expect(probe.inspections, 1);
      expect(
        tester
            .widget<FilledButton>(find.byKey(const Key('workshop-lan-start')))
            .onPressed,
        isNull,
      );
      staleStart();
      await tester.pump();
      expect(lan.starts, 0);
      expect(lan.ensures, 0);

      probe.inspectGate!.complete();
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('workshop-docker-other-containers')),
        findsOneWidget,
      );

      staleStart();
      await tester.pump();
      expect(lan.starts, 0);
      expect(lan.ensures, 0);

      await tester.tap(find.byKey(const Key('workshop-docker-other-cancel')));
      await tester.pumpAndSettle();

      final restored = tester
          .widget<FilledButton>(find.byKey(const Key('workshop-lan-start')))
          .onPressed!;
      restored();
      await tester.pump();
      expect(lan.starts, 1);
      expect(lan.ensures, 0);
    });

    testWidgets('closes the workshop service before Docker Desktop',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      var stopped = 0;
      await tester.pumpWidget(_card(
        probe,
        stopWorkshop: () async => stopped++,
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();

      expect(stopped, 1);
      expect(probe.inspections, 2);
      expect(probe.stops, 1);
      expect(find.textContaining('已关闭工坊并退出 Docker Desktop'), findsOneWidget);
    });

    testWidgets('asks before stopping Docker with other containers',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspection = const DockerShutdownInspection(
          projects: ['other-project'],
          containers: ['standalone'],
          endpoint: _pipe,
        );
      var stopped = 0;
      await tester.pumpWidget(_card(
        probe,
        stopWorkshop: () async => stopped++,
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();

      expect(
        find.byKey(const Key('workshop-docker-other-containers')),
        findsOneWidget,
      );
      expect(find.textContaining('other-project'), findsOneWidget);
      expect(find.textContaining('standalone'), findsOneWidget);
      expect(stopped, 0);
      expect(probe.stops, 0);

      await tester.tap(find.byKey(const Key('workshop-docker-other-cancel')));
      await tester.pumpAndSettle();
      expect(stopped, 0);
      expect(probe.stops, 0);

      await tester.tap(shutdown);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('workshop-docker-other-confirm')));
      await tester.pumpAndSettle();
      expect(stopped, 1);
      expect(probe.stops, 1);
    });

    testWidgets('never stops Docker when stopping the workshop fails',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      await tester.pumpWidget(_card(
        probe,
        stopWorkshop: () async => throw StateError('writer still active'),
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();

      expect(probe.inspections, 1);
      expect(probe.stops, 0);
      expect(find.textContaining('停止本机工坊失败'), findsOneWidget);
    });

    testWidgets('fails closed when other containers cannot be inspected',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspection = const DockerShutdownInspection(
          error: '无法读取其他 Docker 容器。',
        );
      var stopped = 0;
      await tester.pumpWidget(_card(
        probe,
        stopWorkshop: () async => stopped++,
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();

      expect(stopped, 0);
      expect(probe.stops, 0);
      expect(find.textContaining('没有关闭 Docker Desktop'), findsOneWidget);
    });

    testWidgets('keeps retry available after a failed Docker stop',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..stopError = 'Docker Desktop 退出失败，请重试。';
      await tester.pumpWidget(_card(probe));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();
      expect(probe.stops, 1);
      expect(find.textContaining('Docker Desktop 退出失败'), findsOneWidget);
      expect(shutdown, findsOneWidget);

      probe.stopError = null;
      await tester.tap(shutdown);
      await tester.pumpAndSettle();
      expect(probe.stops, 2);
      expect(find.textContaining('已关闭工坊并退出 Docker Desktop'), findsOneWidget);
    });

    testWidgets('blocks closing while a build or writer is active',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      await tester.pumpWidget(_card(probe, busy: true));
      await tester.pumpAndSettle();

      final shutdown = tester.widget<OutlinedButton>(
        find.byKey(const Key('workshop-docker-shutdown')),
      );
      expect(shutdown.onPressed, isNull);
      expect(
        find.byKey(const Key('workshop-docker-shutdown-blocked')),
        findsOneWidget,
      );
      expect(probe.inspections, 0);
      expect(probe.stops, 0);
    });

    testWidgets('hides shutdown when the probe has no safe stop capability',
        (tester) async {
      await tester.pumpWidget(_card(_ReadinessOnlyProbe()));
      await tester.pumpAndSettle();

      expect(
        find.byKey(const Key('workshop-docker-shutdown-section')),
        findsNothing,
      );
    });

    testWidgets('keeps the shutdown transaction open through Docker stop',
        (tester) async {
      final probe = _FakeProbe([readyReport]);
      var begins = 0;
      var ends = 0;
      bool? endedClosed;
      await tester.pumpWidget(_card(
        probe,
        beginShutdown: () async => begins++,
        endShutdown: ({required bool closed}) async {
          ends++;
          endedClosed = closed;
        },
        stopWorkshop: () async {},
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();

      expect(begins, 1);
      expect(ends, 1);
      expect(endedClosed, isTrue);
      expect(probe.inspections, 2);
      expect(probe.stops, 1);
    });

    testWidgets('ends the transaction without stopping when the user cancels',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspection = const DockerShutdownInspection(
          projects: ['other-project'],
          endpoint: _pipe,
        );
      bool? endedClosed;
      var stopped = 0;
      await tester.pumpWidget(_card(
        probe,
        beginShutdown: () async {},
        endShutdown: ({required bool closed}) async => endedClosed = closed,
        stopWorkshop: () async => stopped++,
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('workshop-docker-other-cancel')));
      await tester.pumpAndSettle();

      expect(stopped, 0);
      expect(probe.stops, 0);
      expect(endedClosed, isFalse);
    });

    testWidgets('reconfirms a container that appeared after the workshop stop',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspectionSequence = const [
          _inspection,
          DockerShutdownInspection(
            containers: ['new-container'],
            endpoint: _pipe,
          ),
        ];
      var stopped = 0;
      await tester.pumpWidget(_card(
        probe,
        stopWorkshop: () async => stopped++,
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();

      expect(stopped, 1);
      expect(
        find.byKey(const Key('workshop-docker-new-containers')),
        findsOneWidget,
      );
      expect(find.textContaining('new-container'), findsOneWidget);
      expect(probe.stops, 0);

      await tester.tap(find.byKey(const Key('workshop-docker-other-confirm')));
      await tester.pumpAndSettle();
      expect(probe.stops, 1);
    });

    testWidgets('cancelling the new-container confirmation never stops Docker',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspectionSequence = const [
          _inspection,
          DockerShutdownInspection(
            containers: ['new-container'],
            endpoint: _pipe,
          ),
        ];
      var stopped = 0;
      await tester.pumpWidget(_card(
        probe,
        stopWorkshop: () async => stopped++,
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('workshop-docker-new-containers')),
        findsOneWidget,
      );

      await tester.tap(find.byKey(const Key('workshop-docker-other-cancel')));
      await tester.pumpAndSettle();

      expect(stopped, 1);
      expect(probe.stops, 0);
    });

    testWidgets('aborts when the Docker target changes after the stop',
        (tester) async {
      final probe = _FakeProbe([readyReport])
        ..inspectionSequence = const [
          _inspection,
          DockerShutdownInspection(
            endpoint: 'npipe:////./pipe/other',
          ),
        ];
      var stopped = 0;
      await tester.pumpWidget(_card(
        probe,
        stopWorkshop: () async => stopped++,
      ));
      await tester.pumpAndSettle();

      final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
      await tester.ensureVisible(shutdown);
      await tester.tap(shutdown);
      await tester.pumpAndSettle();

      expect(stopped, 1);
      expect(probe.stops, 0);
      expect(find.textContaining('context 或本机引擎发生了变化'), findsOneWidget);
    });
  });
}
