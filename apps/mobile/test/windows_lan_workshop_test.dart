import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:qr_flutter/qr_flutter.dart';

import 'package:crabit_watch_app/presentation/pages/home/windows_docker_readiness.dart';
import 'package:crabit_watch_app/presentation/pages/home/windows_lan_workshop.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_join_payload.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';

const _host = '192.168.1.20';
const _token = 'test-token-0123456789abcdef';
const _commit = '0123456789abcdef0123456789abcdef01234567';
final _image = 'sha256:${'a' * 64}';

Map<String, dynamic> _startLine({
  String host = _host,
  int port = 8770,
  String code = '***',
  bool authoring = false,
  List<String>? features,
  Map<String, dynamic>? extra,
}) =>
    {
      'ok': true,
      'app': 'crabit-workshop',
      'api': 'http://$host:$port/',
      'code': code,
      'mode': 'lan',
      'authoring': authoring,
      'features': features ??
          [
            'preview',
            'freeze',
            'local-release',
            if (authoring) 'authoring',
          ],
      'version': 1,
      ...?extra,
    };

class _FakeProcess implements LanProcess {
  _FakeProcess({this.exitOnClose = true});

  Future<void> Function(String line)? onWrite;
  final bool exitOnClose;
  final writes = <String>[];
  final _incoming = StreamController<String>();
  late final StreamIterator<String> _iterator =
      StreamIterator(_incoming.stream);
  final _exit = Completer<int>();
  bool closed = false;
  bool killed = false;
  @override
  String diagnostics = '';

  void emit(String line) {
    if (!_incoming.isClosed) _incoming.add(line);
  }

  @override
  Future<String> readLine(Duration timeout) async {
    if (!await _iterator.moveNext().timeout(timeout)) {
      throw TimeoutException('no line');
    }
    return _iterator.current;
  }

  @override
  Future<void> writeLine(String line) async {
    writes.add(line);
    final callback = onWrite;
    if (callback != null) await callback(line);
  }

  @override
  Future<void> closeInput() async {
    closed = true;
    if (exitOnClose && !_exit.isCompleted) _exit.complete(0);
  }

  @override
  Future<int> get exitCode => _exit.future;

  @override
  void kill() {
    killed = true;
    if (!_exit.isCompleted) _exit.complete(-1);
  }
}

class _FakeStart implements LanWorkshopStart {
  _FakeStart(this.readyFuture, {this.onAbort});

  final Future<LanWorkshopRun> readyFuture;
  final void Function()? onAbort;
  int aborts = 0;

  @override
  Future<LanWorkshopRun> get ready => readyFuture;

  @override
  Future<void> abort() async {
    if (aborts > 0) return;
    aborts++;
    onAbort?.call();
  }
}

class _FakeRun implements LanWorkshopRun, LanWorkshopAuthorWebRun {
  _FakeRun({
    required this.api,
    required this.token,
    this.authorWeb = false,
  });

  @override
  final Uri api;
  @override
  final String token;
  final bool authorWeb;
  final _exit = Completer<int>();
  int stops = 0;
  int authorSetups = 0;

  @override
  bool get authorWebAvailable => authorWeb;

  @override
  Future<void> openAuthorSetup() async {
    authorSetups++;
  }

  @override
  Future<int> get exitCode => _exit.future;

  void exit(int code) {
    if (!_exit.isCompleted) _exit.complete(code);
  }

  @override
  Future<void> stop() async {
    stops++;
    exit(0);
  }
}

class _FakeLauncher implements LanWorkshopLauncher {
  _FakeLauncher({
    required this.onCheck,
    required this.onBegin,
  });

  final Future<LanWorkshopPrerequisites> Function() onCheck;
  final Future<LanWorkshopStart> Function(
      {required String host, required int port, bool authoring}) onBegin;
  int checks = 0;
  final started = <({String host, int port, bool authoring})>[];

  @override
  Future<LanWorkshopPrerequisites> check() {
    checks++;
    return onCheck();
  }

  @override
  Future<LanWorkshopStart> begin({
    required String host,
    required int port,
    bool authoring = false,
  }) {
    started.add((host: host, port: port, authoring: authoring));
    return onBegin(host: host, port: port, authoring: authoring);
  }
}

LanWorkshopPrerequisites _prerequisites({bool exists = true}) =>
    LanWorkshopPrerequisites(
      stagePath: r'C:\Users\me\AppData\Local\Crabit\SdkWorkshop\lan\stage',
      commit: _commit,
      image: _image,
      stageExists: exists,
    );

Future<List<LanWorkshopAddress>> _addresses(
  List<({String address, String name, bool vpn})> values,
) async =>
    [
      for (final value in values)
        LanWorkshopAddress(
          address: value.address,
          interfaceName: value.name,
          likelyVpn: value.vpn,
        ),
    ];

void main() {
  _singleOwnerTests();

  test('token is long, header-safe and not reused', () {
    final first = generateLanWorkshopToken();
    final second = generateLanWorkshopToken();
    expect(first.length, greaterThanOrEqualTo(16));
    expect(first.length, lessThanOrEqualTo(64));
    expect(RegExp(r'^[\x21-\x7E]+$').hasMatch(first), isTrue);
    expect(first, isNot(second));
  });

  group('WindowsNativeLanLauncher', () {
    test('writes the token only to stdin and stops through the control line',
        () async {
      final process = _FakeProcess();
      final commandArguments = <String>[];
      process.onWrite = (line) async {
        final data = jsonDecode(line) as Map<String, dynamic>;
        expect(data, {'pair_code': _token});
        process.emit(jsonEncode(_startLine()));
      };
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async {
          expect(host, _host);
          expect(port, 8770);
          commandArguments.addAll(['backend.py', '--lan', '--host', host]);
          return (
            executable: 'python.exe',
            arguments: commandArguments,
          );
        },
        startProcess: (executable, arguments) async {
          expect(executable, 'python.exe');
          expect(arguments, isNot(contains(_token)));
          return process;
        },
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );

      final start = await launcher.begin(host: _host, port: 8770);
      final run = await start.ready;
      expect(run.api, Uri.parse('http://$_host:8770/'));
      expect(run.token, _token);
      expect(process.writes.single, jsonEncode({'pair_code': _token}));
      expect(commandArguments, isNot(contains(_token)));

      await run.stop();
      expect(process.writes.length, 2);
      expect(jsonDecode(process.writes.last), {'command': 'shutdown'});
      expect(process.closed, isTrue);
      expect(process.killed, isFalse);
    });

    test('passes the explicit authoring opt-in only when selected', () async {
      final process = _FakeProcess();
      final seen = <bool>[];
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async {
          seen.add(authoring);
          return (
            executable: 'python.exe',
            arguments: [
              'backend.py',
              '--lan',
              if (authoring) '--authoring',
            ],
          );
        },
        startProcess: (executable, arguments) async {
          expect(arguments, contains('--authoring'));
          return process;
        },
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );

      final start = await launcher.begin(
        host: _host,
        port: 8770,
        authoring: true,
      );
      process.emit(jsonEncode(_startLine(authoring: true)));
      final run = await start.ready;
      expect(run.api, Uri.parse('http://$_host:8770/'));
      expect(seen, [true]);
    });

    test('author-web is accepted only with authoring and setup uses stdin',
        () async {
      final process = _FakeProcess();
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async => (
          executable: 'python.exe',
          arguments: ['backend.py', '--lan', if (authoring) '--authoring'],
        ),
        startProcess: (executable, arguments) async => process,
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );

      final start = await launcher.begin(
        host: _host,
        port: 8770,
        authoring: true,
      );
      process.emit(jsonEncode(_startLine(
        authoring: true,
        features: const [
          'preview',
          'freeze',
          'local-release',
          'authoring',
          'author-web',
        ],
      )));
      final run = await start.ready;
      expect(run, isA<LanWorkshopAuthorWebRun>());
      final web = run as LanWorkshopAuthorWebRun;
      expect(web.authorWebAvailable, isTrue);

      await web.openAuthorSetup();
      expect(jsonDecode(process.writes.last), {'command': 'author-setup'});
    });

    test('rejects author-web when the authoring opt-in was off', () async {
      final process = _FakeProcess();
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async => (
          executable: 'python.exe',
          arguments: const ['backend.py'],
        ),
        startProcess: (executable, arguments) async => process,
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );

      final start = await launcher.begin(host: _host, port: 8770);
      process.emit(jsonEncode(_startLine(
        features: const [
          'preview',
          'freeze',
          'local-release',
          'author-web',
        ],
      )));
      await expectLater(start.ready, throwsA(isA<StateError>()));
      await start.abort();
    });

    test('rejects an authoring start line when the opt-in was off', () async {
      final process = _FakeProcess();
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async => (
          executable: 'python.exe',
          arguments: const ['backend.py'],
        ),
        startProcess: (executable, arguments) async => process,
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );

      final start = await launcher.begin(host: _host, port: 8770);
      process.emit(jsonEncode(_startLine(authoring: true)));
      await expectLater(start.ready, throwsA(isA<StateError>()));
      await start.abort();
    });

    test('rejects a start line that would expose the token or authoring',
        () async {
      final process = _FakeProcess();
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async => (
          executable: 'python.exe',
          arguments: const ['backend.py'],
        ),
        startProcess: (executable, arguments) async => process,
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );

      final start = await launcher.begin(host: _host, port: 8770);
      process.emit(jsonEncode(_startLine(code: _token)));
      await expectLater(start.ready, throwsA(isA<StateError>()));
      await start.abort();
    });

    test('redacts the token from a backend startup error', () async {
      final process = _FakeProcess();
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async => (
          executable: 'python.exe',
          arguments: const ['backend.py'],
        ),
        startProcess: (executable, arguments) async => process,
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );

      final start = await launcher.begin(host: _host, port: 8770);
      process.emit(jsonEncode({'ok': false, 'error': 'failed $_token'}));
      await expectLater(
        start.ready,
        throwsA(
          isA<StateError>().having(
            (error) => error.message,
            'message',
            isNot(contains(_token)),
          ),
        ),
      );
      await start.abort();
    });

    test('a hard kill is only the bounded fallback after shutdown', () async {
      final process = _FakeProcess(exitOnClose: false);
      final launcher = WindowsNativeLanLauncher(
        command: (host, port, {bool authoring = false}) async => (
          executable: 'python.exe',
          arguments: const ['backend.py'],
        ),
        startProcess: (executable, arguments) async => process,
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
        stopTimeout: const Duration(milliseconds: 50),
      );
      final start = await launcher.begin(host: _host, port: 8770);
      process.emit(jsonEncode(_startLine()));
      final run = await start.ready;

      await run.stop().timeout(const Duration(seconds: 10));
      expect(process.writes.last, jsonEncode({'command': 'shutdown'}));
      expect(process.closed, isTrue);
      expect(process.killed, isTrue);
    });
  });

  group('LanWorkshopController', () {
    test('stays off until start and selects one unambiguous address', () async {
      late _FakeStart start;
      final run = _FakeRun(
        api: Uri.parse('http://$_host:8770/'),
        token: _token,
      );
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
            {required host, required port, bool authoring = false}) async {
          start = _FakeStart(Future.value(run));
          return start;
        },
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: _host, name: 'Ethernet', vpn: false),
        ]),
      );
      addTearDown(controller.dispose);

      await controller.prepare();
      expect(controller.state, LanWorkshopState.off);
      expect(controller.selectedHost, _host);
      expect(controller.prerequisites?.stageExists, isTrue);

      await controller.start();
      expect(controller.state, LanWorkshopState.running);
      expect(controller.token, _token);
      expect(launcher.started.single.port, 8770);
      expect(launcher.started.single.authoring, isFalse);
      expect(controller.authoring, isFalse);

      await controller.stop();
      expect(run.stops, 1);
      expect(controller.state, LanWorkshopState.off);
      expect(start.aborts, 0);
    });

    test('authoring is an explicit opt-in passed to the owned process',
        () async {
      late bool seen;
      final run = _FakeRun(
        api: Uri.parse('http://$_host:8770/'),
        token: _token,
      );
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
            {required host, required port, bool authoring = false}) async {
          seen = authoring;
          return _FakeStart(Future.value(run));
        },
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: _host, name: 'Ethernet', vpn: false),
        ]),
      );
      addTearDown(controller.dispose);

      await controller.prepare();
      controller.setAuthoring(true);
      expect(controller.authoring, isTrue);
      expect(controller.canStart, isTrue);

      await controller.start();
      expect(seen, isTrue);
      expect(controller.authoring, isTrue);
      await controller.stop();
    });

    test('author-web setup command is sent over the owned process control',
        () async {
      final run = _FakeRun(
        api: Uri.parse('http://$_host:8770/'),
        token: _token,
        authorWeb: true,
      );
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host, required port, bool authoring = false}) async =>
            _FakeStart(Future.value(run)),
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: _host, name: 'Ethernet', vpn: false),
        ]),
      );
      addTearDown(controller.dispose);

      await controller.prepare();
      controller.setAuthoring(true);
      await controller.start();
      expect(controller.authorWebAvailable, isTrue);

      await controller.openAuthorSetup();
      expect(run.authorSetups, 1);
      expect(controller.notice, contains('模型账号'));
      expect(run.stops, 0);

      await controller.stop();
    });

    test('authoring cannot be changed while the backend is running', () async {
      final run = _FakeRun(
        api: Uri.parse('http://$_host:8770/'),
        token: _token,
      );
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host, required port, bool authoring = false}) async =>
            _FakeStart(Future.value(run)),
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: _host, name: 'Ethernet', vpn: false),
        ]),
      );
      addTearDown(controller.dispose);

      await controller.prepare();
      await controller.start();
      controller.setAuthoring(true);
      expect(controller.authoring, isFalse);
      await controller.stop();
    });

    test('never auto-selects a VPN and asks for an explicit choice', () async {
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host, required port, bool authoring = false}) async =>
            _FakeStart(Future.value(_FakeRun(
          api: Uri.parse('http://$_host:8770/'),
          token: _token,
        ))),
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: '100.64.0.2', name: 'Tailscale', vpn: true),
          (address: '10.0.0.5', name: 'Ethernet 2', vpn: false),
        ]),
      );
      addTearDown(controller.dispose);

      await controller.prepare();
      expect(controller.selectedHost, isNull);
      expect(controller.canStart, isFalse);

      controller.selectHost('100.64.0.2');
      expect(controller.selectedHost, '100.64.0.2');
      expect(controller.canStart, isTrue);
    });

    test('cancelling startup aborts the pending process', () async {
      final ready = Completer<LanWorkshopRun>();
      final start = _FakeStart(
        ready.future,
        onAbort: () {
          if (!ready.isCompleted) {
            ready.completeError(StateError('cancelled'));
          }
        },
      );
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host, required port, bool authoring = false}) async =>
            start,
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: _host, name: 'Ethernet', vpn: false),
        ]),
      );
      addTearDown(controller.dispose);

      await controller.prepare();
      unawaited(controller.start());
      await Future<void>.delayed(Duration.zero);
      expect(controller.state, LanWorkshopState.starting);

      await controller.stop();
      expect(start.aborts, 1);
      expect(controller.state, LanWorkshopState.off);
      if (!ready.isCompleted) ready.completeError(StateError('cancelled'));
    });

    test('a cancelled start cannot reopen until the late process stops',
        () async {
      // The first launch is still preparing its stage past the cancel wait.
      final gate = Completer<void>();
      final lateReady = Completer<LanWorkshopRun>();
      final firstStart = _FakeStart(lateReady.future);
      const secondToken = 'second-token-0123456789abcdef';
      final secondRun = _FakeRun(
        api: Uri.parse('http://$_host:8770/'),
        token: secondToken,
      );
      var begins = 0;
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
            {required host, required port, bool authoring = false}) async {
          begins++;
          if (begins == 1) {
            await gate.future;
            return firstStart;
          }
          return _FakeStart(Future.value(secondRun));
        },
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: _host, name: 'Ethernet', vpn: false),
        ]),
        stopTimeout: const Duration(milliseconds: 20),
      );
      addTearDown(controller.dispose);
      final snapshots = <({LanWorkshopState state, bool canStart})>[];
      controller.addListener(() {
        snapshots.add((state: controller.state, canStart: controller.canStart));
      });

      await controller.prepare();
      final opening = controller.start();
      await Future<void>.delayed(Duration.zero);
      expect(controller.state, LanWorkshopState.starting);

      // The cancel wait expires before the first begin returns.
      await controller.stop();
      expect(controller.state, LanWorkshopState.starting);
      expect(controller.canStart, isFalse);

      // An immediate reopen must not reset the cancel or race the late start.
      await controller.start();
      expect(begins, 1);

      // The late start now arrives and is stopped by its own path.
      gate.complete();
      await opening;
      expect(firstStart.aborts, 1);
      expect(controller.state, LanWorkshopState.off);
      expect(controller.canStart, isTrue);
      final last = snapshots.last;
      expect(last.state, LanWorkshopState.off);
      expect(last.canStart, isTrue);
      final before = snapshots[snapshots.length - 2];
      expect(before.state, LanWorkshopState.off);
      expect(before.canStart, isFalse);

      // Only after the old operation really ended may a new one start.
      await controller.start();
      expect(begins, 2);
      expect(controller.state, LanWorkshopState.running);
      expect(controller.token, secondToken);

      await controller.stop();
      expect(secondRun.stops, 1);
      expect(controller.state, LanWorkshopState.off);
    });

    test('an unexpected backend exit is reported, not hidden', () async {
      final run = _FakeRun(
        api: Uri.parse('http://$_host:8770/'),
        token: _token,
      );
      final launcher = _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host, required port, bool authoring = false}) async =>
            _FakeStart(Future.value(run)),
      );
      final controller = LanWorkshopController(
        launcher: launcher,
        addressProvider: () => _addresses([
          (address: _host, name: 'Ethernet', vpn: false),
        ]),
      );
      addTearDown(controller.dispose);

      await controller.prepare();
      await controller.start();
      run.exit(3);
      await Future<void>.delayed(Duration.zero);
      expect(controller.state, LanWorkshopState.failed);
      expect(controller.error, contains('退出码 3'));
    });
  });

  testWidgets('multiple private networks still require an explicit choice',
      (tester) async {
    final launcher = _FakeLauncher(
      onCheck: () async => _prerequisites(),
      onBegin: ({required host, required port, bool authoring = false}) async =>
          throw StateError('should not start without a choice'),
    );
    final controller = LanWorkshopController(
      launcher: launcher,
      addressProvider: () => _addresses([
        (address: '100.64.0.2', name: 'Tailscale', vpn: true),
        (address: _host, name: 'Ethernet', vpn: false),
      ]),
    );
    addTearDown(controller.dispose);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WindowsDockerReadinessCard(
            probe: _FakeProbe(),
            isWindows: true,
            lanController: controller,
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();

    expect(find.byType(DropdownButtonFormField<String>), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-single-host')), findsNothing);
    final start = tester.widget<FilledButton>(
      find.byKey(const Key('workshop-lan-start')),
    );
    expect(start.onPressed, isNull);
  });

  testWidgets('a failed QR payload points at manual entry', (tester) async {
    final run = _FakeRun(
      api: Uri.parse('http://$_host:8770/'),
      token: 'short',
    );
    final launcher = _FakeLauncher(
      onCheck: () async => _prerequisites(),
      onBegin: ({required host, required port, bool authoring = false}) async =>
          _FakeStart(Future.value(run)),
    );
    final controller = LanWorkshopController(
      launcher: launcher,
      addressProvider: () => _addresses([
        (address: _host, name: 'Ethernet', vpn: false),
      ]),
    );
    addTearDown(controller.dispose);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WindowsDockerReadinessCard(
            probe: _FakeProbe(),
            isWindows: true,
            lanController: controller,
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();
    final start = find.byKey(const Key('workshop-lan-start'));
    await tester.ensureVisible(start);
    await tester.tap(start);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-lan-qr')), findsNothing);
    expect(find.byKey(const Key('workshop-lan-qr-error')), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-address')), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-code')), findsOneWidget);
  });

  testWidgets(
      'the readiness card shows address and credential only after start',
      (tester) async {
    final run = _FakeRun(
      api: Uri.parse('http://$_host:8770/'),
      token: _token,
    );
    final launcher = _FakeLauncher(
      onCheck: () async => _prerequisites(),
      onBegin: ({required host, required port, bool authoring = false}) async =>
          _FakeStart(Future.value(run)),
    );
    final controller = LanWorkshopController(
      launcher: launcher,
      addressProvider: () => _addresses([
        (address: _host, name: 'Ethernet', vpn: false),
      ]),
    );
    addTearDown(controller.dispose);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WindowsDockerReadinessCard(
            probe: _FakeProbe(),
            isWindows: true,
            lanController: controller,
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-lan')), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-code')), findsNothing);
    expect(find.byKey(const Key('workshop-lan-qr')), findsNothing);
    expect(find.byKey(const Key('workshop-lan-stage')), findsNothing);
    expect(find.text('开放到 $_host（自动选择）'), findsOneWidget);
    expect(find.byType(DropdownButtonFormField<String>), findsNothing);
    final authoring = tester.widget<CheckboxListTile>(
        find.byKey(const Key('workshop-lan-authoring')));
    expect(authoring.value, isFalse);
    final start = find.byKey(const Key('workshop-lan-start'));
    await tester.ensureVisible(start);
    await tester.pump();
    await tester.tap(start);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-lan-qr')), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-wifi-hint')), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-stop')), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-authoring')), findsNothing);
    expect(find.byKey(const Key('workshop-lan-address')), findsNothing);
    expect(find.byKey(const Key('workshop-lan-code')), findsNothing);
    expect(find.byKey(const Key('workshop-lan-stage')), findsNothing);
    final qr = tester.widget<WorkshopJoinQr>(
      find.byKey(const Key('workshop-lan-qr')),
    );
    expect(
      qr.data == encodeWorkshopJoinPayload(api: run.api, code: run.token),
      isTrue,
      reason: 'running QR payload does not match the controller',
    );
    final qrImage = tester.widget<QrImageView>(
      find.descendant(
        of: find.byKey(const Key('workshop-lan-qr')),
        matching: find.byType(QrImageView),
      ),
    );
    expect(qrImage.padding.left, greaterThanOrEqualTo(20));
    expect(qrImage.gapless, isTrue);
    expect(qrImage.backgroundColor, Colors.white);

    final manual = find.byKey(const Key('workshop-lan-manual'));
    await tester.ensureVisible(manual);
    await tester.pump();
    await tester.tap(manual);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-lan-address')), findsOneWidget);
    expect(find.text('http://$_host:8770/'), findsOneWidget);
    expect(find.byKey(const Key('workshop-lan-code')), findsOneWidget);
    expect(find.text(_token), findsOneWidget);

    final details = find.byKey(const Key('workshop-lan-details'));
    await tester.ensureVisible(details);
    await tester.pump();
    await tester.tap(details);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-lan-stage')), findsOneWidget);
    final stage = tester.widget<SelectableText>(
      find.byKey(const Key('workshop-lan-stage')),
    );
    expect(stage.data, contains(_commit.substring(0, 12)));

    final stop = find.byKey(const Key('workshop-lan-stop'));
    await tester.ensureVisible(stop);
    await tester.pump();
    await tester.tap(stop);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-lan-start')), findsOneWidget);
  });

  testWidgets(
      'author-web opens the shared page without a separate model button',
      (tester) async {
    final run = _FakeRun(
      api: Uri.parse('http://$_host:8770/'),
      token: _token,
      authorWeb: true,
    );
    final launcher = _FakeLauncher(
      onCheck: () async => _prerequisites(),
      onBegin: ({required host, required port, bool authoring = false}) async =>
          _FakeStart(Future.value(run)),
    );
    final controller = LanWorkshopController(
      launcher: launcher,
      addressProvider: () => _addresses([
        (address: _host, name: 'Ethernet', vpn: false),
      ]),
    );
    addTearDown(controller.dispose);
    await controller.prepare();
    controller.setAuthoring(true);
    await controller.start();

    final runtime = _DialogRuntime();
    Uri? fetched;
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WindowsDockerReadinessCard(
            probe: _FakeProbe(),
            isWindows: true,
            lanController: controller,
            authorWebPageLoader: (api, token) async {
              fetched = api;
              return Uri.parse('${api}author/open/ticket');
            },
            sharedAuthorRuntimeFactory: (api, token) => runtime,
            sharedAuthorModelPreviewBuilder: (_, __) =>
                const SizedBox.expand(key: Key('shared-3d')),
            openCodeDebugWebViewBuilder: (context, url, policy, onBlocked) =>
                const Center(child: Text('debug-web')),
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();

    final web = find.byKey(const Key('workshop-lan-author-web'));
    expect(find.byKey(const Key('workshop-lan-author-setup')), findsNothing);
    expect(web, findsOneWidget);

    await tester.ensureVisible(web);
    await tester.tap(web);
    await tester.pumpAndSettle();
    expect(fetched, run.api);
    expect(find.text('debug-web'), findsOneWidget);
    expect(find.byKey(const Key('shared-3d')), findsOneWidget);
    expect(find.byKey(const Key('workshop-pad-UP')), findsNothing);
    expect(find.byKey(const Key('workshop-pad-OK_LONG')), findsNothing);
    expect(find.byKey(const Key('workshop-shared-model-hint')), findsOneWidget);
    expect(find.text('切换 2D 画面'), findsNothing);

    await tester.tap(find.byTooltip('关闭'));
    await tester.pumpAndSettle();
    expect(runtime.author.closes, 1);
    expect(run.stops, 0);
    expect(controller.state, LanWorkshopState.running);

    await controller.stop();
  });

  testWidgets('single-owner card closes only sharing and keeps the owner alive',
      (tester) async {
    final owner = _FakeOwnerRun(
      localApi: Uri.parse('http://127.0.0.1:8770/'),
      localToken: _token,
    );
    final controller = LanWorkshopController(
      launcher: _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host,
                required int port,
                bool authoring = false}) async =>
            throw StateError('legacy backend must not start'),
      ),
      ownerLauncher: _FakeOwnerLauncher(
        (port) async => _FakeOwnerStart(Future.value(owner)),
      ),
      addressProvider: () => _addresses([
        (address: _host, name: 'Ethernet', vpn: false),
      ]),
      tokenGenerator: () => 'share-token-0123456789abcdef',
    );
    addTearDown(controller.dispose);
    await controller.prepare();
    await controller.start();
    expect(controller.sharing, isTrue);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WindowsDockerReadinessCard(
            probe: _FakeProbe(),
            isWindows: true,
            lanController: controller,
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();

    expect(
        find.byKey(const Key('workshop-lan-single-owner-hint')), findsNothing);
    final share = find.byKey(const Key('workshop-lan-share'));
    await tester.ensureVisible(share);
    await tester.tap(share);
    await tester.pumpAndSettle();
    final stop = find.text('关闭局域网共享（保留本机会话）');
    expect(stop, findsOneWidget);
    await tester.ensureVisible(stop);
    await tester.tap(stop);
    await tester.pumpAndSettle();

    expect(owner.detachCalls, 1);
    expect(owner.stops, 0);
    expect(controller.sharing, isFalse);
    expect(controller.localApi, isNotNull);
    expect(
      find.byKey(const Key('workshop-lan-single-owner-hint')),
      findsOneWidget,
    );
    expect(find.text('开放到手机'), findsOneWidget);
  });
}

class _DialogAuthor extends Fake
    implements WorkshopAuthor, WorkshopAuthorWebSession {
  @override
  bool usable = true;
  int closes = 0;

  @override
  Uri get url => Uri.parse('http://192.168.1.20:8770/');

  @override
  Uri? get pairUrl => null;

  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  @override
  Future<Uri> pair() async => throw UnsupportedError('no pairing');

  @override
  Future<void> close() async {
    closes++;
    usable = false;
  }

  @override
  Future<Uri> openAuthorWebPage() async =>
      Uri.parse('http://192.168.1.20:8770/author/open/ticket');

  @override
  Future<String?> authorPreviewVersion() async => null;

  @override
  Future<WorkshopPreview> previewAuthorCandidate(String versionId) async =>
      throw UnsupportedError('no preview');
}

class _DialogRuntime extends Fake implements WorkshopRuntime {
  final author = _DialogAuthor();

  @override
  Future<void> initialize() async {}

  @override
  Future<WorkshopAuthor> startAuthor() async => author;
}

class _FakeProbe implements DockerReadinessProbe {
  @override
  Future<DockerReadinessReport> check() async => const DockerReadinessReport(
        stage: DockerReadinessStage.ready,
      );

  @override
  Future<String?> launchDockerDesktop() async => null;

  @override
  Future<bool> openInstallPage() async => true;
}

Map<String, dynamic> _ownerStartLine({int port = 8770}) => {
      'ok': true,
      'app': 'crabit-workshop',
      'api': 'http://127.0.0.1:$port/',
      'code': '***',
      'mode': 'local',
      'authoring': true,
      'features': [
        'preview',
        'freeze',
        'local-release',
        'authoring',
        'author-web',
      ],
      'version': 1,
    };

class _FakeOwnerStart implements SingleOwnerStart {
  _FakeOwnerStart(this.readyFuture);

  final Future<SingleOwnerRun> readyFuture;
  int aborts = 0;

  @override
  Future<SingleOwnerRun> get ready => readyFuture;

  @override
  Future<void> abort() async {
    aborts++;
  }
}

class _FakeOwnerRun implements SingleOwnerRun {
  _FakeOwnerRun({
    required this.localApi,
    required this.localToken,
  });

  @override
  final Uri localApi;
  @override
  final String localToken;
  @override
  bool get authorWebAvailable => true;
  final _exit = Completer<int>();
  bool attached = false;
  int attachCalls = 0;
  int detachCalls = 0;
  int setupCalls = 0;
  int stops = 0;
  int prepares = 0;
  int cancels = 0;
  int strictStops = 0;
  String? prepareError;
  Object? strictError;
  Completer<void>? prepareGate;
  Completer<void>? strictGate;

  @override
  Future<String?> prepareShutdown() async {
    prepares++;
    await prepareGate?.future;
    return prepareError;
  }

  @override
  Future<void> cancelShutdown() async {
    cancels++;
  }

  @override
  Future<void> stopForShutdown() async {
    strictStops++;
    await strictGate?.future;
    if (strictError != null) throw strictError!;
    if (!_exit.isCompleted) _exit.complete(0);
  }

  @override
  Future<Uri> attachSharing({
    required String host,
    required int port,
    required String token,
  }) async {
    attachCalls++;
    attached = true;
    return Uri.parse('http://$host:$port/');
  }

  @override
  Future<void> detachSharing() async {
    detachCalls++;
    attached = false;
  }

  @override
  Future<void> openAuthorSetup() async {
    setupCalls++;
  }

  @override
  Future<int> get exitCode => _exit.future;

  void exit(int code) {
    if (!_exit.isCompleted) _exit.complete(code);
  }

  @override
  Future<void> stop() async {
    stops++;
    if (!_exit.isCompleted) _exit.complete(0);
  }
}

class _FakeOwnerLauncher implements SingleOwnerLauncher {
  _FakeOwnerLauncher(this.onBegin);

  final Future<SingleOwnerStart> Function(int port) onBegin;
  int begins = 0;

  @override
  Future<LanWorkshopPrerequisites> check() async => _prerequisites();

  @override
  Future<SingleOwnerStart> beginOwner({required int port}) {
    begins++;
    return onBegin(port);
  }
}

void _singleOwnerTests() {
  test('single-owner start line must be one loopback shared page', () async {
    final process = _FakeProcess();
    process.onWrite = (line) async {
      final data = jsonDecode(line) as Map<String, dynamic>;
      if (data.containsKey('pair_code')) {
        process.emit(jsonEncode(_ownerStartLine()));
      }
    };
    final launcher = WindowsNativeSingleOwnerLauncher(
      ownerCommand: (port) async => (
        executable: 'python.exe',
        arguments: ['backend.py', '--single-owner', '--port', '$port'],
      ),
      startProcess: (executable, arguments) async {
        expect(arguments, isNot(contains(_token)));
        return process;
      },
      checkPrerequisites: () async => _prerequisites(),
      tokenGenerator: () => _token,
    );
    final run = await (await launcher.beginOwner(port: 8770)).ready;
    expect(run.localApi, Uri.parse('http://127.0.0.1:8770/'));
    expect(run.localToken, _token);
    expect(run.authorWebAvailable, isTrue);
  });

  test('single-owner rejects a LAN or non-loopback start line', () async {
    for (final line in [
      _ownerStartLine()..['mode'] = 'lan',
      _ownerStartLine()..['api'] = 'http://192.168.1.20:8770/',
      _ownerStartLine()..['code'] = _token,
      _ownerStartLine()..['features'] = ['preview'],
    ]) {
      final process = _FakeProcess();
      process.onWrite = (value) async {
        if ((jsonDecode(value) as Map).containsKey('pair_code')) {
          process.emit(jsonEncode(line));
        }
      };
      final launcher = WindowsNativeSingleOwnerLauncher(
        ownerCommand: (port) async => (
          executable: 'python.exe',
          arguments: const ['backend.py'],
        ),
        startProcess: (executable, arguments) async => process,
        checkPrerequisites: () async => _prerequisites(),
        tokenGenerator: () => _token,
      );
      final start = await launcher.beginOwner(port: 8770);
      await expectLater(start.ready, throwsA(isA<StateError>()));
      await start.abort();
    }
  });

  test('single-owner attach and detach use the private stdin control',
      () async {
    final process = _FakeProcess();
    final seen = <Map<String, dynamic>>[];
    process.onWrite = (line) async {
      final data = jsonDecode(line) as Map<String, dynamic>;
      seen.add(data);
      if (data.containsKey('pair_code')) {
        process.emit(jsonEncode(_ownerStartLine()));
      }
    };
    final launcher = WindowsNativeSingleOwnerLauncher(
      ownerCommand: (port) async => (
        executable: 'python.exe',
        arguments: const ['backend.py'],
      ),
      startProcess: (executable, arguments) async => process,
      checkPrerequisites: () async => _prerequisites(),
      tokenGenerator: () => _token,
      statusReader: (api, token) async => {
        'ok': true,
        'available': true,
        'attached': seen.isNotEmpty && seen.last['command'] == 'lan-open',
        'api': 'http://$_host:8770/',
        'error': null,
      },
      pollInterval: Duration.zero,
    );
    final run = await (await launcher.beginOwner(port: 8770)).ready;
    const shareToken = 'share-token-0123456789abcdef';
    final shared = await run.attachSharing(
      host: _host,
      port: 8770,
      token: shareToken,
    );
    expect(shared, Uri.parse('http://$_host:8770/'));
    expect(seen.last, {
      'command': 'lan-open',
      'host': _host,
      'port': 8770,
      'pair_code': shareToken,
    });
    await run.detachSharing();
    expect(seen.last, {'command': 'lan-close'});
    await run.stop();
    expect(seen.last, {'command': 'shutdown'});
  });

  test('controller keeps the owner alive when sharing is detached', () async {
    final owner = _FakeOwnerRun(
      localApi: Uri.parse('http://127.0.0.1:8770/'),
      localToken: _token,
    );
    final ownerLauncher = _FakeOwnerLauncher(
      (port) async => _FakeOwnerStart(Future.value(owner)),
    );
    final legacyLauncher = _FakeLauncher(
      onCheck: () async => _prerequisites(),
      onBegin: ({required host, required port, bool authoring = false}) async =>
          throw StateError('legacy backend must not start'),
    );
    const shareToken = 'share-token-0123456789abcdef';
    final controller = LanWorkshopController(
      launcher: legacyLauncher,
      ownerLauncher: ownerLauncher,
      addressProvider: () => _addresses([
        (address: _host, name: 'Ethernet', vpn: false),
      ]),
      tokenGenerator: () => shareToken,
    );
    addTearDown(controller.dispose);
    await controller.prepare();

    await controller.ensureOwner();
    expect(ownerLauncher.begins, 1);
    expect(controller.localApi, Uri.parse('http://127.0.0.1:8770/'));
    expect(controller.state, LanWorkshopState.off);
    expect(legacyLauncher.started, isEmpty);

    await controller.start();
    expect(controller.state, LanWorkshopState.running);
    expect(controller.sharing, isTrue);
    expect(controller.api, Uri.parse('http://$_host:8770/'));
    expect(controller.token, shareToken);
    expect(owner.attachCalls, 1);

    await controller.detachSharing();
    expect(controller.state, LanWorkshopState.off);
    expect(controller.sharing, isFalse);
    expect(owner.detachCalls, 1);
    expect(owner.stops, 0);
    expect(controller.localApi, isNotNull);
    expect(legacyLauncher.started, isEmpty);

    await controller.stop();
    expect(owner.stops, 1);
    expect(controller.localApi, isNull);
  });

  test('a desktop entry after stop starts a fresh loopback owner', () async {
    final runs = <_FakeOwnerRun>[];
    final ownerLauncher = _FakeOwnerLauncher((port) async {
      final run = _FakeOwnerRun(
        localApi: Uri.parse('http://127.0.0.1:8770/'),
        localToken: _token,
      );
      runs.add(run);
      return _FakeOwnerStart(Future.value(run));
    });
    final legacyLauncher = _FakeLauncher(
      onCheck: () async => _prerequisites(),
      onBegin: (
              {required host,
              required int port,
              bool authoring = false}) async =>
          throw StateError('legacy backend must not start'),
    );
    final controller = LanWorkshopController(
      launcher: legacyLauncher,
      ownerLauncher: ownerLauncher,
      addressProvider: () => _addresses(const []),
    );
    addTearDown(controller.dispose);
    await controller.prepare();

    await controller.ensureOwner();
    expect(ownerLauncher.begins, 1);
    expect(controller.sharing, isFalse);
    await controller.stop();
    expect(runs.single.stops, 1);

    await controller.ensureOwner();
    expect(ownerLauncher.begins, 2);
    expect(controller.localApi, Uri.parse('http://127.0.0.1:8770/'));
    expect(controller.state, LanWorkshopState.off);
    expect(runs, hasLength(2));
    expect(runs.last.stops, 0);
  });

  test('a failed desktop owner start aborts its pending process', () async {
    late _FakeOwnerStart start;
    final ownerLauncher = _FakeOwnerLauncher((port) async {
      start = _FakeOwnerStart(
        Future<SingleOwnerRun>.delayed(
          Duration.zero,
          () => throw StateError('本机工坊启动行无效。'),
        ),
      );
      return start;
    });
    final controller = LanWorkshopController(
      launcher: _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host,
                required int port,
                bool authoring = false}) async =>
            throw StateError('legacy backend must not start'),
      ),
      ownerLauncher: ownerLauncher,
      addressProvider: () => _addresses(const []),
    );
    addTearDown(controller.dispose);
    await controller.prepare();

    await expectLater(controller.ensureOwner(), throwsA(isA<StateError>()));
    expect(start.aborts, 1);
    expect(controller.localApi, isNull);
    expect(controller.state, LanWorkshopState.off);
  });

  test('shutdown refusal keeps the live owner and reopens the host gate',
      () async {
    final run = _FakeOwnerRun(
      localApi: Uri.parse('http://127.0.0.1:8770/'),
      localToken: _token,
    );
    final controller = LanWorkshopController(
      launcher: _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host,
                required int port,
                bool authoring = false}) async =>
            throw StateError('legacy backend must not start'),
      ),
      ownerLauncher: _FakeOwnerLauncher(
        (port) async => _FakeOwnerStart(Future.value(run)),
      ),
      addressProvider: () => _addresses(const []),
    );
    addTearDown(controller.dispose);
    await controller.prepare();
    await controller.ensureOwner();
    run.prepareError = '工坊还有任务正在进行。';

    await expectLater(
      controller.stopOwnerForShutdown(),
      throwsA(isA<StateError>()),
    );
    expect(run.prepares, 1);
    expect(run.cancels, 1);
    expect(run.strictStops, 0);
    expect(run.stops, 0);
    expect(controller.localApi, isNotNull);
    expect(controller.state, LanWorkshopState.running);
  });

  test('a timed-out strict stop never clears the live owner', () async {
    final run = _FakeOwnerRun(
      localApi: Uri.parse('http://127.0.0.1:8770/'),
      localToken: _token,
    )..strictError = TimeoutException('slow exit');
    final controller = LanWorkshopController(
      launcher: _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host,
                required int port,
                bool authoring = false}) async =>
            throw StateError('legacy backend must not start'),
      ),
      ownerLauncher: _FakeOwnerLauncher(
        (port) async => _FakeOwnerStart(Future.value(run)),
      ),
      addressProvider: () => _addresses(const []),
    );
    addTearDown(controller.dispose);
    await controller.prepare();
    await controller.ensureOwner();

    await expectLater(
      controller.stopOwnerForShutdown(),
      throwsA(isA<TimeoutException>()),
    );
    expect(run.prepares, 1);
    expect(run.cancels, 1);
    expect(run.strictStops, 1);
    expect(run.stops, 0);
    expect(controller.localApi, isNotNull);
    expect(controller.state, LanWorkshopState.running);
  });

  test('a pending strict exit keeps the owner and never kills it', () async {
    final run = _FakeOwnerRun(
      localApi: Uri.parse('http://127.0.0.1:8770/'),
      localToken: _token,
    )..strictGate = Completer<void>();
    final controller = LanWorkshopController(
      launcher: _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host,
                required int port,
                bool authoring = false}) async =>
            throw StateError('legacy backend must not start'),
      ),
      ownerLauncher: _FakeOwnerLauncher(
        (port) async => _FakeOwnerStart(Future.value(run)),
      ),
      addressProvider: () => _addresses(const []),
    );
    addTearDown(controller.dispose);
    await controller.prepare();
    await controller.ensureOwner();

    final stopping = controller.stopOwnerForShutdown();
    await Future<void>.delayed(Duration.zero);
    expect(run.prepares, 1);
    expect(run.strictStops, 1);
    expect(run.cancels, 0);
    expect(controller.state, LanWorkshopState.stopping);
    expect(controller.localApi, isNotNull);

    run.strictGate!.completeError(TimeoutException('exit not confirmed'));
    await expectLater(stopping, throwsA(isA<TimeoutException>()));
    expect(run.stops, 0);
    expect(run.cancels, 1);
    expect(controller.localApi, isNotNull);
    expect(controller.state, LanWorkshopState.running);
  });

  test('prepared shutdown stops the owner only after confirmation', () async {
    final run = _FakeOwnerRun(
      localApi: Uri.parse('http://127.0.0.1:8770/'),
      localToken: _token,
    );
    final controller = LanWorkshopController(
      launcher: _FakeLauncher(
        onCheck: () async => _prerequisites(),
        onBegin: (
                {required host,
                required int port,
                bool authoring = false}) async =>
            throw StateError('legacy backend must not start'),
      ),
      ownerLauncher: _FakeOwnerLauncher(
        (port) async => _FakeOwnerStart(Future.value(run)),
      ),
      addressProvider: () => _addresses(const []),
    );
    addTearDown(controller.dispose);
    await controller.prepare();
    await controller.ensureOwner();

    await controller.stopOwnerForShutdown();
    expect(run.prepares, 1);
    expect(run.cancels, 0);
    expect(run.strictStops, 1);
    expect(run.stops, 0);
    expect(controller.localApi, isNull);
    expect(controller.state, LanWorkshopState.off);
    expect(controller.busy, isFalse);
  });
}
