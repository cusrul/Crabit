import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'dart:ui' show AppExitResponse;

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_a7_deployment.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_a7_deployment_panel.dart';

const _image =
    'sha256:1111111111111111111111111111111111111111111111111111111111111111';
const _serial = '0123456789AB';

class _Fixture {
  _Fixture({
    required this.root,
    required this.repo,
    required this.version,
    required this.versionDir,
    required this.artifactPath,
    required this.elfPath,
    required this.receiptPath,
    required this.enrollmentPath,
    required this.enrollmentPin,
    required this.snapshotDigest,
    required this.elfSha256,
    required this.artifactSha256,
    required this.appId,
    required this.buildId,
  });

  final Directory root;
  final Directory versionDir;
  final Directory repo;
  final WorkshopVersion version;
  final String artifactPath;
  final String elfPath;
  final String receiptPath;
  final String enrollmentPath;
  final String enrollmentPin;
  final String snapshotDigest;
  final String elfSha256;
  final String artifactSha256;
  final String appId;
  final String buildId;
}

String _join(String first, String second) =>
    '$first${Platform.pathSeparator}$second';

Future<String> _fileDigest(String path) async =>
    (await sha256.bind(File(path).openRead()).first).toString();

Future<String> _appDigest(String root) async {
  final sink = _ValueSink();
  final input = sha256.startChunkedConversion(sink);

  void visit(String path, String relative) {
    final type = FileSystemEntity.typeSync(path, followLinks: false);
    if (type == FileSystemEntityType.link) {
      throw StateError('link');
    }
    if (type == FileSystemEntityType.directory) {
      input.add(utf8.encode('${jsonEncode(<String>['dir', relative])}\n'));
      final children = Directory(path).listSync(followLinks: false)
        ..sort((a, b) => _base(a.path).compareTo(_base(b.path)));
      for (final child in children) {
        final name = _base(child.path);
        visit(child.path, relative == '.' ? name : '$relative/$name');
      }
      return;
    }
    if (type == FileSystemEntityType.file && relative != '.') {
      final digest = sha256.convert(File(path).readAsBytesSync()).toString();
      input.add(
        utf8.encode('${jsonEncode(<String>['file', relative, digest])}\n'),
      );
      return;
    }
    throw StateError('unsupported snapshot entry: $path');
  }

  visit(root, '.');
  input.close();
  return sink.value.toString();
}

class _ValueSink implements Sink<Digest> {
  Digest? value;

  @override
  void add(Digest data) => value = data;

  @override
  void close() {}
}

String _base(String path) => path.split(RegExp(r'[\\/]')).last;

Future<_Fixture> _fixture({
  String appId = 'timer',
  String buildId = '0123456789abcdef0123456789abcdef',
  bool registerCleanup = true,
}) async {
  final root = await Directory.systemTemp.createTemp('crabit-a7-panel-');
  if (registerCleanup) {
    addTearDown(() async {
      try {
        await root.delete(recursive: true);
      } on FileSystemException {
        // A failed test can leave a receipt open on Windows; keep it for review.
      }
    });
  }
  final repo = Directory(_join(root.path, 'repo'));
  await Directory(_join(repo.path, 'tools')).create(recursive: true);
  await File(
    _join(repo.path, _join('tools', 'crabit_sdk.py')),
  ).writeAsString('');
  final versionDir = Directory(_join(root.path, 'version-test'));
  final app = Directory(_join(versionDir.path, _join('snapshot', 'app')));
  await app.create(recursive: true);
  await File(
    _join(app.path, 'app.json'),
  ).writeAsString('{"schema_version":1,"id":"$appId"}\n');
  await File(_join(app.path, 'app.h')).writeAsString('// timer\n');
  final snapshotDigest = await _appDigest(app.path);
  final snapshotDir = Directory(_join(versionDir.path, 'snapshot'));
  await File(_join(snapshotDir.path, 'snapshot.json')).writeAsString(
    '${jsonEncode(<String, Object?>{
          'schema_version': 1,
          'sdk_image_id': _image,
          'app_sha256': snapshotDigest
        })}\n',
  );
  final export = Directory(_join(versionDir.path, 'export'));
  await export.create();
  final elfBytes = Uint8List.fromList(List<int>.generate(96, (index) => index));
  final elf = File(_join(export.path, 'crabit_st_a7_update.elf'));
  await elf.writeAsBytes(elfBytes);
  final elfSha256 = sha256.convert(elfBytes).toString();
  final artifact = File(_join(export.path, 'artifact.json'));
  await artifact.writeAsString(
    '${const JsonEncoder.withIndent('  ').convert(<String, Object?>{
          'schema_version': 1,
          'target': 'stm32-watch-a7',
          'app_id': appId,
          'elf': 'crabit_st_a7_update.elf',
          'sha256': elfSha256,
          'build_id': buildId
        })}\n',
  );
  final artifactSha256 = await _fileDigest(artifact.path);
  final version = WorkshopVersion(
    versionDir,
    '/mnt/c/test/version-test',
    snapshotDigest,
  );
  final receipt = File(_join(versionDir.path, 'build-receipt.json'));
  await receipt.writeAsString(
    '${jsonEncode(<String, Object?>{
          'ok': true,
          'target': 'stm32-watch-a7',
          'app_id': appId,
          'build_id': buildId,
          'sha256': elfSha256,
          'layout': 'stm32-a7-three-page-v3',
          'payload_bytes': 96,
          'capacity_bytes': 221184,
          'spare_raw_bytes': 221088,
          'artifact': '/mnt/c/test/version-test/export/artifact.json',
          'elf': '/mnt/c/test/version-test/export/crabit_st_a7_update.elf',
          'written': false,
          'app_verified': false,
          'app_sha256': snapshotDigest,
          'sdk_image_id': _image
        })}\n',
  );
  final enrollment = File(_join(root.path, 'enrollment.json'));
  await enrollment.writeAsString(
    '${jsonEncode(<String, Object?>{
          'schema_version': 1,
          'serial': _serial,
          'location': 'Port_#0001.Hub_#0001',
          'resident_sha256': 'a' * 64,
          'identity_sha256': 'b' * 64,
          'programmer_sha256': 'c' * 64,
          'chip_id': '0x435'
        })}\n',
  );
  final enrollmentPin = await _fileDigest(enrollment.path);
  return _Fixture(
    root: root,
    repo: repo,
    version: version,
    versionDir: versionDir,
    artifactPath: artifact.path,
    elfPath: elf.path,
    receiptPath: _join(versionDir.path, 'build-receipt.json'),
    enrollmentPath: enrollment.path,
    enrollmentPin: enrollmentPin,
    snapshotDigest: snapshotDigest,
    elfSha256: elfSha256,
    artifactSha256: artifactSha256,
    appId: appId,
    buildId: buildId,
  );
}

class _FakeRunner implements WorkshopA7ProcessRunner {
  _FakeRunner(this.fixture);

  final _Fixture fixture;
  final calls = <List<String>>[];
  int writeCalls = 0;
  int verifyCalls = 0;
  int offlineCalls = 0;
  int protocolProbes = 0;
  int advertisedProtocol = 1;
  Completer<void>? writeGate;
  Completer<void>? offlineGate;
  int writeExit = 0;
  bool writeReturnsSuccess = true;
  bool writeMalformedStdout = false;
  String writeError = 'writer refused before a complete write';
  bool suppressWriteReceipt = false;
  bool writeSpawnError = false;
  bool writeGenericError = false;
  bool verifyMalformedStdout = false;
  bool offlineTimesOut = false;
  Object? deploymentStatusOverride;
  List<Map<String, Object?>>? writeReceiptStages;
  Duration? lastOfflineTimeout;
  Duration? lastWriteTimeout;
  Duration? lastVerifyTimeout;
  int verifyExit = 0;
  bool verifyReturnsSuccess = true;

  @override
  Future<WorkshopA7ProcessResult> run(
    List<String> arguments, {
    required String workingDirectory,
    Duration? timeout,
  }) async {
    calls.add(List<String>.of(arguments));
    if (arguments.length > 1 && arguments[1] == 'flash') {
      if (arguments.contains('--a7-protocol-probe')) {
        protocolProbes++;
        return WorkshopA7ProcessResult(
          exitCode: 0,
          stdout: jsonEncode({
            'ok': true,
            'written': false,
            'sha256': fixture.elfSha256,
            'device': {'protocol': advertisedProtocol, 'serial': _serial},
          }),
          stderr: '',
        );
      }
      if (arguments.contains('--execute')) {
        lastWriteTimeout = timeout;
        if (timeout != null) {
          throw StateError('the real writer must never receive a timeout');
        }
        writeCalls++;
        if (writeSpawnError) {
          throw const WorkshopA7Exception('无法启动 Python：模拟 spawn 失败。');
        }
        final output = _argAfter(arguments, '--output');
        final success = writeExit == 0 && writeReturnsSuccess;
        final stages = suppressWriteReceipt
            ? null
            : writeReceiptStages ?? (success ? _successReceiptStages() : null);
        if (stages != null && output != null) {
          await File(output).writeAsString(
            '${stages.map(jsonEncode).join('\n')}\n',
          );
        }
        await writeGate?.future;
        if (writeGenericError) {
          throw StateError('simulated post-spawn controller failure');
        }
        if (writeMalformedStdout) {
          return WorkshopA7ProcessResult(
            exitCode: writeExit,
            stdout: 'not a json result\n',
            stderr: '',
          );
        }
        return WorkshopA7ProcessResult(
          exitCode: writeExit,
          stdout: jsonEncode(<String, Object?>{
            'ok': success,
            'target': 'stm32-watch-a7',
            'app_id': fixture.appId,
            'build_id': fixture.buildId,
            'sha256': fixture.elfSha256,
            'written': success,
            'app_verified': false,
            if (success)
              'deployment': <String, Object?>{
                'status':
                    deploymentStatusOverride ?? 'application_cdc_returned',
                'serial': _serial,
                if (arguments.contains('--a7-protocol')) 'protocol': 1,
                'receipt': output,
                'writes_attempted': 2,
              },
            if (!success) 'error': writeError,
          }),
          stderr: '',
        );
      }
      lastOfflineTimeout = timeout;
      offlineCalls++;
      await offlineGate?.future;
      if (offlineTimesOut) {
        throw const WorkshopA7Exception('离线检查超时（模拟）。');
      }
      return WorkshopA7ProcessResult(
        exitCode: 0,
        stdout: jsonEncode(<String, Object?>{
          'ok': true,
          'target': 'stm32-watch-a7',
          'app_id': fixture.appId,
          'build_id': fixture.buildId,
          'sha256': fixture.elfSha256,
          'written': false,
          'app_verified': false,
          'layout': <String, Object?>{
            'layout': 'stm32-a7-three-page-v3',
            'a7_sdk_update': true,
          },
        }),
        stderr: '',
      );
    }
    if (arguments.length > 1 && arguments[1] == 'verify-app') {
      lastVerifyTimeout = timeout;
      if (timeout != null) {
        throw StateError('verify-app must never receive a timeout');
      }
      verifyCalls++;
      if (verifyMalformedStdout) {
        return WorkshopA7ProcessResult(
          exitCode: verifyExit,
          stdout: '{broken\n',
          stderr: 'malformed verify output',
        );
      }
      final verified = verifyExit == 0 && verifyReturnsSuccess;
      return WorkshopA7ProcessResult(
        exitCode: verifyExit,
        stdout: jsonEncode(<String, Object?>{
          'ok': verified,
          'target': 'stm32-watch-a7',
          'app_id': fixture.appId,
          'build_id': fixture.buildId,
          'sha256': fixture.elfSha256,
          'app_verified': verified,
          'serial': _serial,
        }),
        stderr: '',
      );
    }
    throw StateError('unexpected command: $arguments');
  }

  static String? _argAfter(List<String> arguments, String name) {
    final index = arguments.indexOf(name);
    if (index < 0 || index + 1 >= arguments.length) return null;
    return arguments[index + 1];
  }

  static List<Map<String, Object?>> _successReceiptStages() =>
      <Map<String, Object?>>[
        <String, Object?>{'stage': 'a7_deploy_started', 'writes_attempted': 0},
        <String, Object?>{
          'stage': 'command_pending',
          'writes_attempted': 1,
          'args': <String>['-e', '0x08000000'],
        },
        <String, Object?>{
          'stage': 'command_returned',
          'writes_attempted': 1,
          'args': <String>['-e', '0x08000000'],
          'output': 'ok',
        },
        <String, Object?>{
          'stage': 'cube_recovery_readback_matched',
          'writes_attempted': 2,
        },
        <String, Object?>{'stage': 'go_pending', 'writes_attempted': 2},
        <String, Object?>{'stage': 'go_confirmed', 'writes_attempted': 2},
        <String, Object?>{
          'stage': 'application_cdc_returned',
          'writes_attempted': 2,
          'serial': _serial,
          'port': 'COM7',
        },
      ];
}

WorkshopA7DeploymentController _controller(
  _Fixture fixture, {
  required _FakeRunner runner,
  bool Function()? isWindows,
  String? operationLockPath,
  String provisionedEnrollmentPath = '',
  String provisionedEnrollmentSha256 = '',
  bool usesUpdateProtocol = false,
  WorkshopVersion? version,
}) =>
    WorkshopA7DeploymentController(
      version: version ?? fixture.version,
      repositoryRoot: fixture.repo.path,
      sdkImageId: _image,
      processRunner: runner,
      isWindows: isWindows ?? () => true,
      operationLockPath:
          operationLockPath ?? _join(fixture.root.path, 'a7-operation.lock'),
      provisionedEnrollmentPath: provisionedEnrollmentPath,
      provisionedEnrollmentSha256: provisionedEnrollmentSha256,
      usesUpdateProtocol: usesUpdateProtocol,
    );

WorkshopA7Plan _dummyPlan({
  String versionPath = '/version',
  String snapshotDigest = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
      'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
}) =>
    WorkshopA7Plan(
      versionPath: versionPath,
      snapshotPath: '$versionPath/snapshot',
      exportPath: '$versionPath/export',
      buildReceiptPath: '$versionPath/build-receipt.json',
      artifactPath: '$versionPath/export/artifact.json',
      elfPath: '$versionPath/export/crabit_st_a7_update.elf',
      snapshotDigest: snapshotDigest,
      sdkImageId: _image,
      artifactSha256: 'b' * 64,
      buildReceiptSha256: 'c' * 64,
      elfSha256: 'd' * 64,
      appId: 'timer',
      buildId: '0' * 32,
      payloadBytes: 96,
      capacityBytes: 221184,
      spareRawBytes: 221088,
    );

class _FakePanelController extends WorkshopA7DeploymentController {
  _FakePanelController(
    this._inspection, {
    WorkshopA7Attempt? attempt,
    WorkshopA7WriteOutcome? outcome,
    this.hasProvisionedEnrollment = true,
    super.usesUpdateProtocol = false,
  })  : _attempt = attempt,
        _outcome = outcome,
        super(
          version: WorkshopVersion(
            Directory(_inspection.plan.versionPath),
            '/mnt/c${_inspection.plan.versionPath}',
            _inspection.plan.snapshotDigest,
          ),
          repositoryRoot: '/repo',
          sdkImageId: _image,
          isWindows: () => true,
          operationLockPath: '/tmp/crabit-a7-test-operation.lock',
        );

  final WorkshopA7Inspection _inspection;
  @override
  final bool hasProvisionedEnrollment;
  WorkshopA7Attempt? _attempt;
  WorkshopA7WriteOutcome? _outcome;
  int writes = 0;
  int verifies = 0;
  String? verifyPort;
  WorkshopA7Plan? lastPlan;
  String? lastSerial;
  String? lastEnrollmentPath;
  String? lastEnrollmentSha256;
  bool? lastNoRollbackAck;
  bool? lastCurrentVersionAck;

  @override
  WorkshopA7Inspection? get inspection => _inspection;

  @override
  WorkshopA7Attempt? get attempt => _attempt;

  @override
  WorkshopA7WriteOutcome? get writeOutcome => _outcome;

  @override
  bool get inspecting => false;

  @override
  bool get writeInProgress => false;

  @override
  bool get verifyInProgress => false;

  @override
  bool get writePreparing => false;

  @override
  bool get verifyPreparing => false;

  @override
  String? get error => null;

  @override
  bool get canVerify => _outcome?.succeeded == true;

  @override
  Future<WorkshopA7Inspection> inspect() async => _inspection;

  @override
  Future<WorkshopA7WriteOutcome> write({
    required WorkshopA7Plan confirmedPlan,
    String? serial,
    String? enrollmentPath,
    String? enrollmentSha256,
    required bool acknowledgeNoRollback,
    required bool acknowledgeCurrentVersion,
  }) async {
    writes++;
    lastPlan = confirmedPlan;
    lastSerial = serial;
    lastEnrollmentPath = enrollmentPath;
    lastEnrollmentSha256 = enrollmentSha256;
    lastNoRollbackAck = acknowledgeNoRollback;
    lastCurrentVersionAck = acknowledgeCurrentVersion;
    _attempt = WorkshopA7Attempt(
      recordPath: '/version/a7-write/attempt.json',
      writeDirectory: '/version/a7-write',
      receiptPath: '/version/a7-write/receipt.jsonl',
      status: 'writer_returned',
      planDigest: confirmedPlan.digest,
      versionPath: confirmedPlan.versionPath,
      snapshotDigest: confirmedPlan.snapshotDigest,
      sdkImageId: confirmedPlan.sdkImageId,
      artifactSha256: confirmedPlan.artifactSha256,
      elfSha256: confirmedPlan.elfSha256,
      appId: confirmedPlan.appId,
      buildId: confirmedPlan.buildId,
      serial: serial,
      enrollmentSha256: enrollmentSha256,
      writeSucceeded: true,
    );
    _outcome = WorkshopA7WriteOutcome(
      status: WorkshopA7WriteStatus.succeeded,
      message: 'CLI 返回 written:true；写入/回读回执已保留。',
      receiptPath: '/version/a7-write/receipt.jsonl',
      attemptPath: '/version/a7-write/attempt.json',
      exitCode: 0,
    );
    notifyListeners();
    return _outcome!;
  }

  @override
  Future<WorkshopA7VerifyOutcome> verifyApp({required String port}) async {
    verifies++;
    verifyPort = port;
    _attempt = WorkshopA7Attempt(
      recordPath: _attempt!.recordPath,
      writeDirectory: _attempt!.writeDirectory,
      receiptPath: _attempt!.receiptPath,
      status: 'verify_returned',
      planDigest: _attempt!.planDigest,
      versionPath: _attempt!.versionPath,
      snapshotDigest: _attempt!.snapshotDigest,
      sdkImageId: _attempt!.sdkImageId,
      artifactSha256: _attempt!.artifactSha256,
      elfSha256: _attempt!.elfSha256,
      appId: _attempt!.appId,
      buildId: _attempt!.buildId,
      serial: _attempt!.serial,
      enrollmentSha256: _attempt!.enrollmentSha256,
      writeSucceeded: true,
      verifyAttempted: true,
      verifySucceeded: true,
    );
    notifyListeners();
    return const WorkshopA7VerifyOutcome(
      verified: true,
      message: 'verify-app 返回 app_verified:true。',
      resultPath: '/version/a7-write/verify-result.json',
      exitCode: 0,
    );
  }
}

Future<void> _pumpA7Panel(
  WidgetTester tester,
  WorkshopA7DeploymentController controller, {
  bool enabled = true,
}) async {
  await tester.pumpWidget(
    MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WorkshopA7DeploymentPanel(
            version: controller.version,
            controller: controller,
            enabled: enabled,
          ),
        ),
      ),
    ),
  );
  await tester.pump();
}

class _PagePreview extends Fake implements WorkshopPreview {
  final _frames = StreamController<Uint8List>();

  @override
  Stream<Uint8List> get frames => _frames.stream;

  void render() => _frames.add(Uint8List(1024));

  @override
  void send(String event) {}

  @override
  Future<void> close() async {
    if (!_frames.isClosed) await _frames.close();
  }
}

class _PageRuntime extends Fake implements LocalSdkWorkshopRuntime {
  _PageRuntime(this.version);

  final WorkshopVersion version;
  final onlyPreview = _PagePreview();

  @override
  Future<void> initialize() async {}

  @override
  Future<WorkshopVersion> freeze(WorkshopAuthor? author) async => version;

  @override
  Future<WorkshopPreview> preview(WorkshopVersion version) async => onlyPreview;

  @override
  Future<Map<String, dynamic>> trialBuild(WorkshopVersion version) async =>
      const {'ok': true};

  @override
  Future<void> publishTrial(WorkshopVersion version) async {}

  @override
  Future<void> build(WorkshopVersion version) async {}

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async => const [];

  @override
  Future<void> releaseVersion(WorkshopVersion version) async {}
}

void main() {
  test('A7 Python discovery uses the bundled interpreter without PATH', () {
    final root = Directory.systemTemp.createTempSync('crabit-a7-python-');
    addTearDown(() => root.deleteSync(recursive: true));
    final bundled = File.fromUri(root.uri.resolve('python/python.exe'))
      ..createSync(recursive: true);
    final runner = WorkshopA7WindowsProcessRunner(runtimeRoot: root.path);
    expect(runner.locatePython(), bundled.path);
  });

  test('A7 Python discovery preserves the explicit interpreter override', () {
    final root = Directory.systemTemp.createTempSync('crabit-a7-python-');
    addTearDown(() => root.deleteSync(recursive: true));
    File.fromUri(root.uri.resolve('python/python.exe'))
        .createSync(recursive: true);
    final override = File.fromUri(root.uri.resolve('custom.exe'))..createSync();
    final runner = WorkshopA7WindowsProcessRunner(
      runtimeRoot: root.path,
      pythonExecutable: override.path,
    );
    expect(runner.locatePython(), override.path);
  });

  test('archived firmware is fetched on click and journal survives restore',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final record = WorkshopSavedBuild(
      id: 'a' * 32,
      appId: fixture.appId,
      digest: fixture.snapshotDigest,
      builtAt: DateTime.utc(2026),
      sdkImageId: _image,
      buildId: fixture.buildId,
      artifactSha256: fixture.artifactSha256,
      receiptSha256: 'd' * 64,
      elfSha256: fixture.elfSha256,
      payloadBytes: 100,
      capacityBytes: 221184,
      spareRawBytes: 221084,
    );
    var fetches = 0;
    var corrupt = true;
    WorkshopA7DeploymentController open(String stage) => _controller(
          fixture,
          runner: runner,
          provisionedEnrollmentPath: fixture.enrollmentPath,
          provisionedEnrollmentSha256: fixture.enrollmentPin,
          version: WorkshopVersion(
            Directory('/home/wsl/$stage'),
            '/home/wsl/$stage',
            fixture.snapshotDigest,
            archivedBuild: record,
            fetchFlashBundle: () async {
              fetches++;
              return (
                artifact: await File(fixture.artifactPath).readAsBytes(),
                elf: corrupt
                    ? Uint8List(4)
                    : await File(fixture.elfPath).readAsBytes(),
              );
            },
          ),
        );

    final first = open('initial');
    final inspection = await first.inspect();
    expect(first.readyToWrite, isTrue);
    expect(fetches, 0);
    expect(runner.calls, isEmpty);
    Future<WorkshopA7WriteOutcome> click() => first.write(
          confirmedPlan: inspection.plan,
          acknowledgeNoRollback: true,
          acknowledgeCurrentVersion: true,
        );
    await expectLater(click(), throwsA(isA<WorkshopA7Exception>()));
    expect(runner.calls, isEmpty);
    corrupt = false;
    expect((await click()).succeeded, isTrue);
    expect(fetches, 2);
    expect(runner.offlineCalls, 1);
    expect(runner.writeCalls, 1);
    final tempArtifact = runner.calls.last[2];
    expect(tempArtifact, runner.calls.first[2]);
    expect(await File(tempArtifact).parent.exists(), isFalse);
    expect(await File(first.attemptPath).exists(), isTrue);

    final restored = open('reopened');
    await expectLater(restored.inspect(), throwsA(isA<WorkshopA7Exception>()));
    expect(restored.inspection?.plan.digest, inspection.plan.digest);
    expect(restored.attempt?.writeSucceeded, isTrue);
    expect(restored.canVerify, isTrue);
    expect(fetches, 2);
    expect((await restored.verifyApp(port: 'COM7')).verified, isTrue);
    expect(fetches, 3);
    expect(await File(runner.calls.last[2]).parent.exists(), isFalse);
  });

  test('provisioned write uses the serial from independently pinned bytes',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(
      fixture,
      runner: runner,
      provisionedEnrollmentPath: fixture.enrollmentPath,
      provisionedEnrollmentSha256: fixture.enrollmentPin,
    );
    final inspection = await controller.inspect();
    expect(controller.hasProvisionedEnrollment, isTrue);
    expect(runner.writeCalls, 0);
    final outcome = await controller.write(
      confirmedPlan: inspection.plan,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    expect(outcome.succeeded, isTrue);
    expect(runner.writeCalls, 1);
    expect(controller.attempt?.serial, _serial);
    expect(controller.attempt?.enrollmentSha256, fixture.enrollmentPin);
  });

  test('missing or mismatched provisioned enrollment cannot start a writer',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    for (final pin in ['', 'f' * 64]) {
      final controller = _controller(
        fixture,
        runner: runner,
        provisionedEnrollmentPath: fixture.enrollmentPath,
        provisionedEnrollmentSha256: pin,
      );
      final inspection = await controller.inspect();
      await expectLater(
        controller.write(
          confirmedPlan: inspection.plan,
          acknowledgeNoRollback: true,
          acknowledgeCurrentVersion: true,
        ),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(runner.writeCalls, 0);
      expect(await Directory(controller.writeDirectory).exists(), isFalse);
      expect(await File(controller.operationLockPath).exists(), isFalse);
    }
  });
  test(
    'offline inspection uses only the non-executing CLI and fixed paths',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();

      expect(inspection.plan.snapshotDigest, fixture.snapshotDigest);
      expect(inspection.plan.elfSha256, fixture.elfSha256);
      expect(inspection.plan.artifactSha256, fixture.artifactSha256);
      expect(inspection.plan.appId, fixture.appId);
      expect(inspection.plan.buildId, fixture.buildId);
      expect(runner.calls, hasLength(1));
      expect(runner.calls.single, <String>[
        _join(fixture.repo.path, _join('tools', 'crabit_sdk.py')),
        'flash',
        fixture.artifactPath,
        '--sha256',
        fixture.elfSha256,
      ]);
      expect(runner.calls.single, isNot(contains('--execute')));
      expect(runner.calls.single, isNot(contains('--from-rom-dfu')));
      expect(runner.writeCalls, 0);
    },
  );

  test('write uses the exact existing A7 CLI argv and records once', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();

    final outcome = await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );

    expect(outcome.succeeded, isTrue);
    expect(runner.writeCalls, 1);
    final write = runner.calls.firstWhere((call) => call.contains('--execute'));
    final enrollment = File(fixture.enrollmentPath).resolveSymbolicLinksSync();
    expect(write, <String>[
      _join(fixture.repo.path, _join('tools', 'crabit_sdk.py')),
      'flash',
      fixture.artifactPath,
      '--execute',
      '--from-rom-dfu',
      '--serial',
      _serial,
      '--sha256',
      fixture.elfSha256,
      '--a7-enrollment',
      enrollment,
      '--a7-enrollment-sha256',
      fixture.enrollmentPin,
      '--output',
      controller.receiptPath,
    ]);
    expect(write, isNot(contains('--probe')));
    expect(write, isNot(contains('--programmer')));
    expect(File(controller.attemptPath).existsSync(), isTrue);
    expect(controller.attempt?.writeSucceeded, isTrue);
    expect(controller.attempt?.status, 'writer_returned');
  });

  test(
    'cancelled confirmation and invalid fields never spawn a writer',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();

      await expectLater(
        controller.write(
          confirmedPlan: inspection.plan,
          serial: '0123456789ab',
          enrollmentPath: fixture.enrollmentPath,
          enrollmentSha256: fixture.enrollmentPin,
          acknowledgeNoRollback: true,
          acknowledgeCurrentVersion: true,
        ),
        throwsA(isA<WorkshopA7Exception>()),
      );
      await expectLater(
        controller.write(
          confirmedPlan: inspection.plan,
          serial: _serial,
          enrollmentPath: fixture.enrollmentPath,
          enrollmentSha256: '0' * 64,
          acknowledgeNoRollback: true,
          acknowledgeCurrentVersion: true,
        ),
        throwsA(isA<WorkshopA7Exception>()),
      );
      await expectLater(
        controller.write(
          confirmedPlan: inspection.plan,
          serial: _serial,
          enrollmentPath: fixture.enrollmentPath,
          enrollmentSha256: fixture.enrollmentPin,
          acknowledgeNoRollback: false,
          acknowledgeCurrentVersion: true,
        ),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(runner.writeCalls, 0);
    },
  );

  test('tampered ELF or snapshot refuses a stale confirmation', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();

    await File(fixture.elfPath).writeAsBytes(<int>[1, 2, 3]);
    await expectLater(
      controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.writeCalls, 0);

    final fixture2 = await _fixture();
    final runner2 = _FakeRunner(fixture2);
    final controller2 = _controller(fixture2, runner: runner2);
    final inspection2 = await controller2.inspect();
    await File(
      _join(fixture2.versionDir.path, _join('snapshot', _join('app', 'app.h'))),
    ).writeAsString('// changed\n');
    await expectLater(
      controller2.write(
        confirmedPlan: inspection2.plan,
        serial: _serial,
        enrollmentPath: fixture2.enrollmentPath,
        enrollmentSha256: fixture2.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner2.writeCalls, 0);
  });

  test('fixed export rejects an extra artifact selection', () async {
    final fixture = await _fixture();
    await File(
      _join(_join(fixture.versionDir.path, 'export'), 'other.elf'),
    ).writeAsBytes(<int>[1]);
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    await expectLater(
      controller.inspect(),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.calls, isEmpty);
  });

  test('existing attempt record blocks repeat after a restart', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final first = _controller(fixture, runner: runner);
    final inspection = await first.inspect();
    await first.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    final callsAfterFirst = runner.calls.length;

    final restarted = _controller(fixture, runner: runner);
    await expectLater(restarted.inspect(), throwsA(isA<WorkshopA7Exception>()));
    expect(restarted.attempt, isNotNull);
    expect(restarted.attempt?.status, 'writer_returned');
    expect(runner.calls.length, callsAfterFirst);
    await expectLater(
      restarted.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.calls.length, callsAfterFirst);
  });

  test('restart keeps the record and permits one explicit verify', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final first = _controller(fixture, runner: runner);
    final inspection = await first.inspect();
    await first.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );

    final restarted = _controller(fixture, runner: runner);
    await expectLater(restarted.inspect(), throwsA(isA<WorkshopA7Exception>()));
    expect(restarted.inspection?.plan.digest, inspection.plan.digest);
    expect(restarted.attempt?.writeSucceeded, isTrue);
    final proof = await restarted.verifyApp(port: 'COM7');
    expect(proof.verified, isTrue);
    expect(runner.verifyCalls, 1);
  });

  test('two controllers cannot overlap a version', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final first = _controller(fixture, runner: runner);
    final second = _controller(fixture, runner: runner);
    final inspection = await first.inspect();
    await second.inspect();
    runner.writeGate = Completer<void>();

    final pending = first.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    while (runner.writeCalls == 0) {
      await Future<void>.delayed(Duration.zero);
    }
    await expectLater(
      second.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.writeCalls, 1);
    runner.writeGate!.complete();
    expect((await pending).succeeded, isTrue);
  });

  test(
    'close/dispose during writer keeps busy and does not cancel it',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      runner.writeGate = Completer<void>();
      bool? busyCallback;

      final pending = controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      while (runner.writeCalls == 0) {
        await Future<void>.delayed(Duration.zero);
      }
      busyCallback = controller.writeInProgress;
      expect(busyCallback, isTrue);
      controller.dispose();
      expect(controller.writeInProgress, isTrue);
      runner.writeGate!.complete();
      final outcome = await pending;
      expect(outcome.succeeded, isTrue);
    },
  );

  test(
    'verify-app is explicit, once, and only after a successful write',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      await expectLater(
        controller.verifyApp(port: 'COM7'),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(runner.verifyCalls, 0);

      await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      final outcome = await controller.verifyApp(port: 'COM7');
      expect(outcome.verified, isTrue);
      expect(runner.verifyCalls, 1);
      final verify = runner.calls.last;
      expect(verify, <String>[
        _join(fixture.repo.path, _join('tools', 'crabit_sdk.py')),
        'verify-app',
        fixture.artifactPath,
        '--port',
        'COM7',
        '--serial',
        _serial,
      ]);
      await expectLater(
        controller.verifyApp(port: 'COM7'),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(runner.verifyCalls, 1);
    },
  );

  test('changed enrollment file refuses before the terminal record', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    await File(fixture.enrollmentPath).writeAsString('{}');
    await expectLater(
      controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.writeCalls, 0);
    expect(
      Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
      isFalse,
    );
  });

  test('build receipt tamper is rejected by offline inspection', () async {
    final fixture = await _fixture();
    await File(fixture.receiptPath).writeAsString('{"ok":true,"written":true}');
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    await expectLater(
      controller.inspect(),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.calls, isEmpty);
  });

  test(
    'nonzero CLI with a reliable zero-write stop is a safe failure',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture)
        ..writeExit = 1
        ..writeReceiptStages = <Map<String, Object?>>[
          <String, Object?>{
            'stage': 'a7_deploy_started',
            'writes_attempted': 0,
          },
          <String, Object?>{
            'stage': 'a7_deploy_stopped',
            'writes_attempted': 0,
            'error': 'no matching ROM DFU device',
          },
        ];
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      final failed = await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      expect(failed.status, WorkshopA7WriteStatus.failed);
      expect(controller.attempt?.status, 'writer_returned');
      expect(controller.attempt?.writeSucceeded, isFalse);
      expect(controller.canVerify, isFalse);
      expect(File(controller.operationLockPath).existsSync(), isFalse);
      await expectLater(
        controller.verifyApp(port: 'COM7'),
        throwsA(isA<WorkshopA7Exception>()),
      );
      await expectLater(
        controller.write(
          confirmedPlan: inspection.plan,
          serial: _serial,
          enrollmentPath: fixture.enrollmentPath,
          enrollmentSha256: fixture.enrollmentPin,
          acknowledgeNoRollback: true,
          acknowledgeCurrentVersion: true,
        ),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(runner.writeCalls, 1);
      expect(runner.verifyCalls, 0);
    },
  );

  test(
    'nonzero CLI after erase/download or GO is unknown and keeps a blocker',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture)
        ..writeExit = 1
        ..writeReceiptStages = <Map<String, Object?>>[
          <String, Object?>{
            'stage': 'a7_deploy_started',
            'writes_attempted': 0,
          },
          <String, Object?>{
            'stage': 'command_pending',
            'writes_attempted': 1,
            'args': <String>['-e', '0x08000000'],
          },
          <String, Object?>{
            'stage': 'a7_deploy_stopped',
            'writes_attempted': 1,
            'error': 'erase returned after a partial command',
          },
        ];
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      final outcome = await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
      expect(controller.attempt?.status, 'writer_returned_unknown');
      expect(controller.attempt?.writeSucceeded, isFalse);
      expect(controller.canVerify, isFalse);
      expect(File(controller.operationLockPath).existsSync(), isTrue);

      // A different version in the same machine-user scope cannot start a
      // hardware operation while the ambiguous blocker persists.
      final secondFixture = await _fixture();
      final secondRunner = _FakeRunner(secondFixture);
      final second = _controller(
        secondFixture,
        runner: secondRunner,
        operationLockPath: controller.operationLockPath,
      );
      final secondInspection = await second.inspect();
      await expectLater(
        second.write(
          confirmedPlan: secondInspection.plan,
          serial: _serial,
          enrollmentPath: secondFixture.enrollmentPath,
          enrollmentSha256: secondFixture.enrollmentPin,
          acknowledgeNoRollback: true,
          acknowledgeCurrentVersion: true,
        ),
        throwsA(
          predicate<WorkshopA7Exception>(
            (error) => error.message.contains('全局 A7 硬件操作锁'),
          ),
        ),
      );
      expect(secondRunner.writeCalls, 0);
    },
  );

  test('nonzero CLI after GO is unknown even when writes were recorded',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)
      ..writeExit = 1
      ..writeReceiptStages = <Map<String, Object?>>[
        <String, Object?>{'stage': 'a7_deploy_started', 'writes_attempted': 0},
        <String, Object?>{
          'stage': 'command_pending',
          'writes_attempted': 2,
          'args': <String>['-d', 'file'],
        },
        <String, Object?>{
          'stage': 'cube_recovery_readback_matched',
          'writes_attempted': 2,
        },
        <String, Object?>{'stage': 'go_pending', 'writes_attempted': 2},
        <String, Object?>{
          'stage': 'a7_deploy_stopped',
          'writes_attempted': 2,
          'error': 'application CDC did not return',
        },
      ];
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final outcome = await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
    expect(controller.attempt?.status, 'writer_returned_unknown');
    expect(File(controller.operationLockPath).existsSync(), isTrue);
  });

  test('a typed spawn refusal is a safe failure and releases the lock',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..writeSpawnError = true;
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final outcome = await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    expect(outcome.status, WorkshopA7WriteStatus.failed);
    expect(controller.attempt?.status, 'spawn_failed');
    expect(controller.attempt?.writeSucceeded, isFalse);
    expect(File(controller.operationLockPath).existsSync(), isFalse);
    await expectLater(
      controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.writeCalls, 1);
  });

  test(
    'nonzero CLI without a readable receipt is unknown, not a safe failure',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture)..writeExit = 1;
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      final outcome = await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
      expect(controller.attempt?.status, 'writer_returned_unknown');
      expect(File(controller.operationLockPath).existsSync(), isTrue);
    },
  );

  test(
    'exit zero with malformed stdout is unknown and keeps a blocker',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture)..writeMalformedStdout = true;
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      final outcome = await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
      expect(controller.attempt?.status, 'writer_returned_unknown');
      expect(File(controller.operationLockPath).existsSync(), isTrue);
    },
  );

  test('exit zero with written:true but no JSONL receipt is unknown', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..suppressWriteReceipt = true;
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final outcome = await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
    expect(controller.attempt?.status, 'writer_returned_unknown');
    expect(File(controller.operationLockPath).existsSync(), isTrue);
  });

  test(
    'offline checks are bounded but the writer and verify are not',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      expect(runner.lastOfflineTimeout, a7OfflineTimeout);
      await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      expect(runner.lastWriteTimeout, isNull);
      await controller.verifyApp(port: 'COM7');
      expect(runner.lastVerifyTimeout, isNull);
    },
  );

  test('an offline timeout surfaces and never creates an attempt', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..offlineTimesOut = true;
    final controller = _controller(fixture, runner: runner);
    await expectLater(
      controller.inspect(),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(controller.error, contains('超时'));
    expect(
      Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
      isFalse,
    );
    expect(File(controller.operationLockPath).existsSync(), isFalse);
  });

  test('requestClose prevents a preflighting write from spawning', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    runner.offlineGate = Completer<void>();
    final offlineBefore = runner.offlineCalls;
    final pending = controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    while (runner.offlineCalls == offlineBefore) {
      await Future<void>.delayed(Duration.zero);
    }
    controller.requestClose();
    runner.offlineGate!.complete();
    await expectLater(
      pending,
      throwsA(
        predicate<WorkshopA7Exception>(
          (error) => error.message.contains('窗口正在关闭'),
        ),
      ),
    );
    expect(runner.writeCalls, 0);
    expect(
      Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
      isFalse,
    );
    expect(File(controller.operationLockPath).existsSync(), isFalse);
  });

  test(
    'a transient window-exit abort during write preflight neither spawns nor poisons',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      runner.offlineGate = Completer<void>();
      final offlineBefore = runner.offlineCalls;
      final pending = controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      while (runner.offlineCalls == offlineBefore) {
        await Future<void>.delayed(Duration.zero);
      }
      controller.requestPreflightAbort();
      runner.offlineGate!.complete();
      await expectLater(
        pending,
        throwsA(
          predicate<WorkshopA7Exception>(
            (error) => error.message.contains('取消'),
          ),
        ),
      );
      expect(runner.writeCalls, 0);
      expect(
        Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
        isFalse,
      );
      expect(File(controller.operationLockPath).existsSync(), isFalse);
      expect(controller.operationActive, isFalse);
      // The transient abort must not poison a later normal operation.
      runner.offlineGate = null;
      final again = await controller.inspect();
      expect(again.source, WorkshopA7InspectionSource.offlineCliPass);
    },
  );

  test('a window-exit abort does not affect a running writer', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..writeGate = Completer<void>();
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final pending = controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    while (runner.writeCalls == 0) {
      await Future<void>.delayed(Duration.zero);
    }
    controller.requestPreflightAbort();
    runner.writeGate!.complete();
    final outcome = await pending;
    expect(outcome.status, WorkshopA7WriteStatus.succeeded);
    expect(runner.writeCalls, 1);
    expect(File(controller.operationLockPath).existsSync(), isFalse);
  });

  test('a numeric deployment.status is unknown and keeps the lock', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..deploymentStatusOverride = 12345;
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final outcome = await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
    expect(outcome.deploymentStatus, isNull);
    expect(controller.attempt?.status, 'writer_returned_unknown');
    expect(File(controller.operationLockPath).existsSync(), isTrue);
  });

  test('a terminal record save failure after spawn keeps the lock', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..writeGate = Completer<void>();
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final pending = controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    while (runner.writeCalls == 0) {
      await Future<void>.delayed(Duration.zero);
    }
    // The writer may have run. Sabotage the terminal record path so the
    // post-spawn durable save fails.
    final record = File(controller.attemptPath);
    expect(record.existsSync(), isTrue);
    await record.delete();
    await Directory(controller.attemptPath).create();
    runner.writeGate!.complete();
    final outcome = await pending;
    expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
    expect(controller.attempt?.status, 'writer_returned_unknown');
    expect(File(controller.operationLockPath).existsSync(), isTrue);
  });

  test('a generic failure after spawn keeps the lock and persists unknown',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..writeGenericError = true;
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    await expectLater(
      controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<StateError>()),
    );
    expect(controller.attempt?.status, 'writer_returned_unknown');
    expect(File(controller.operationLockPath).existsSync(), isTrue);
  });

  test('an enrollment schema_version of 1.0 is rejected before any lock',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    await File(fixture.enrollmentPath).writeAsString(
      '${jsonEncode(<String, Object?>{
            'schema_version': 1.0,
            'serial': _serial,
            'location': 'Port_#0001.Hub_#0001',
            'resident_sha256': 'a' * 64,
            'identity_sha256': 'b' * 64,
            'programmer_sha256': 'c' * 64,
            'chip_id': '0x435',
          })}\n',
    );
    final pin = await _fileDigest(fixture.enrollmentPath);
    await expectLater(
      controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: pin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(
        predicate<WorkshopA7Exception>(
          (error) => error.message.contains('Enrollment'),
        ),
      ),
    );
    expect(runner.writeCalls, 0);
    expect(
      Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
      isFalse,
    );
    expect(File(controller.operationLockPath).existsSync(), isFalse);
  });

  test('duplicate enrollment keys are rejected before any lock', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final digest = 'a' * 64;
    await File(fixture.enrollmentPath).writeAsString(
      '{"schema_version":1,"serial":"$_serial",'
      '"location":"Port_#0001.Hub_#0001",'
      '"resident_sha256":"$digest","identity_sha256":"$digest",'
      '"programmer_sha256":"$digest","chip_id":"0x435",'
      '"serial":"$_serial"}\n',
    );
    final pin = await _fileDigest(fixture.enrollmentPath);
    await expectLater(
      controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: pin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(
        predicate<WorkshopA7Exception>(
          (error) => error.message.contains('重复键'),
        ),
      ),
    );
    expect(runner.writeCalls, 0);
    expect(
      Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
      isFalse,
    );
    expect(File(controller.operationLockPath).existsSync(), isFalse);
  });

  test(
    'a malformed attempt record is typed, unknown and blocks verify',
    () async {
      final fixture = await _fixture();
      final writeDir = Directory(_join(fixture.versionDir.path, 'a7-write'));
      await writeDir.create();
      await File(
        _join(writeDir.path, 'attempt.json'),
      ).writeAsString('{broken\n');
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      await expectLater(
        controller.inspect(),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(controller.attempt?.malformed, isTrue);
      expect(controller.attempt?.status, 'malformed');
      expect(controller.attempt?.canEnableVerify, isFalse);
      expect(controller.canVerify, isFalse);
      await expectLater(
        controller.verifyApp(port: 'COM7'),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(runner.verifyCalls, 0);
      expect(runner.writeCalls, 0);
    },
  );

  test(
    'a restored attempt is labelled as a record, not an offline pass',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final first = _controller(fixture, runner: runner);
      final inspection = await first.inspect();
      await first.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );

      final restarted = _controller(fixture, runner: runner);
      await expectLater(
        restarted.inspect(),
        throwsA(isA<WorkshopA7Exception>()),
      );
      expect(
        restarted.inspection?.source,
        WorkshopA7InspectionSource.restoredAttempt,
      );
      expect(restarted.inspection?.isOfflineCliPass, isFalse);
      expect(restarted.inspection?.restoredFilesMatch, isTrue);
      expect(restarted.writeOutcome, isNull);
    },
  );

  test('an older inspection cannot wipe a terminal write outcome', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    final outcome = controller.writeOutcome;
    expect(outcome, isNotNull);
    await expectLater(
      controller.inspect(),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(controller.writeOutcome, same(outcome));
    expect(controller.attempt?.writeSucceeded, isTrue);
  });

  test('exit zero without written:true is reported as unknown', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..writeReturnsSuccess = false;
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    final outcome = await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    expect(outcome.status, WorkshopA7WriteStatus.outcomeUnknown);
    expect(controller.attempt?.writeSucceeded, isFalse);
    expect(controller.attempt?.status, 'writer_returned_unknown');
    expect(File(controller.operationLockPath).existsSync(), isTrue);
    expect(runner.writeCalls, 1);
  });

  test('verify failure is honest and cannot be retried', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..verifyReturnsSuccess = false;
    final controller = _controller(fixture, runner: runner);
    final inspection = await controller.inspect();
    await controller.write(
      confirmedPlan: inspection.plan,
      serial: _serial,
      enrollmentPath: fixture.enrollmentPath,
      enrollmentSha256: fixture.enrollmentPin,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    final outcome = await controller.verifyApp(port: 'COM7');
    expect(outcome.verified, isFalse);
    expect(controller.attempt?.verifyAttempted, isTrue);
    expect(controller.attempt?.verifySucceeded, isFalse);
    await expectLater(
      controller.verifyApp(port: 'COM7'),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.verifyCalls, 1);
  });

  test('non-Windows refuses before any process or file change', () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller = _controller(
      fixture,
      runner: runner,
      isWindows: () => false,
    );
    await expectLater(
      controller.inspect(),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.calls, isEmpty);
    expect(
      Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
      isFalse,
    );
  });

  test('protocol write records the discovered device without enrollment',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture);
    final controller =
        _controller(fixture, runner: runner, usesUpdateProtocol: true);
    final inspection = await controller.inspect();
    expect(runner.protocolProbes, 0);
    final result = await controller.write(
      confirmedPlan: inspection.plan,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    expect(result.status, WorkshopA7WriteStatus.succeeded);
    expect(runner.protocolProbes, 1);
    expect(runner.writeCalls, 1);
    expect(runner.calls.last, contains('--a7-protocol'));
    expect(runner.calls.last, isNot(contains('--a7-enrollment')));
    expect(runner.calls.last, isNot(contains('--from-rom-dfu')));
    final reopened =
        _controller(fixture, runner: runner, usesUpdateProtocol: true);
    await expectLater(reopened.inspect(), throwsA(isA<WorkshopA7Exception>()));
    expect(reopened.attempt?.updateProtocol, 1);
    expect(reopened.canVerify, isTrue);
  });

  test('unsupported protocol stops before writing or creating an attempt',
      () async {
    final fixture = await _fixture();
    final runner = _FakeRunner(fixture)..advertisedProtocol = 2;
    final controller =
        _controller(fixture, runner: runner, usesUpdateProtocol: true);
    final inspection = await controller.inspect();
    await expectLater(
      controller.write(
        confirmedPlan: inspection.plan,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      ),
      throwsA(isA<WorkshopA7Exception>()),
    );
    expect(runner.protocolProbes, 1);
    expect(runner.writeCalls, 0);
    expect(controller.attempt, isNull);
    expect(File(controller.operationLockPath).existsSync(), isFalse);
  });

  testWidgets('protocol panel writes on the first click without a form', (
    tester,
  ) async {
    final controller = _FakePanelController(
      WorkshopA7Inspection(
        plan: _dummyPlan(),
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'existing crabit_sdk.py flash 离线检查通过。',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
      hasProvisionedEnrollment: false,
      usesUpdateProtocol: true,
    );
    await _pumpA7Panel(tester, controller);
    expect(find.text('烧录到手表'), findsOneWidget);
    expect(find.byKey(const Key('workshop-a7-enrollment')), findsNothing);
    expect(find.text('请用 USB 连接一块正常开机的手表'), findsOneWidget);
    expect(find.textContaining('没有可用的 A7 手表登记'), findsNothing);

    expect(controller.writes, 0);

    // Only the main click authorizes the write.
    await tester.tap(find.byKey(const Key('workshop-a7-primary')));
    await tester.pumpAndSettle();
    expect(controller.writes, 1);
    expect(controller.lastSerial, isNull);
    expect(controller.lastEnrollmentPath, isNull);
    expect(controller.lastEnrollmentSha256, isNull);
    expect(find.byType(AlertDialog), findsNothing);
    expect(controller.lastNoRollbackAck, isTrue);
    expect(controller.lastCurrentVersionAck, isTrue);
    expect(controller.lastPlan, same(controller.inspection!.plan));
    expect(find.textContaining('写入完成'), findsOneWidget);
    expect(find.byKey(const Key('workshop-a7-verify')), findsNothing);

    await tester.tap(find.byKey(const Key('workshop-a7-details')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-a7-verify')), findsOneWidget);
    expect(find.textContaining('不是物理按键'), findsWidgets);
  });

  testWidgets('the compact default hides technical fields and details', (
    tester,
  ) async {
    final controller = _FakePanelController(
      WorkshopA7Inspection(
        plan: _dummyPlan(),
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'inspection',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
    );
    await _pumpA7Panel(tester, controller);
    expect(find.text('烧录到手表'), findsOneWidget);
    expect(find.text('请先将手表置于 ROM DFU'), findsOneWidget);
    expect(find.textContaining('不会自动回滚'), findsOneWidget);
    expect(find.byKey(const Key('workshop-a7-enrollment')), findsNothing);
    expect(find.byKey(const Key('workshop-a7-serial')), findsNothing);
    expect(find.textContaining('ELF SHA-256'), findsNothing);
    expect(find.textContaining('人工观察手表'), findsNothing);
    expect(controller.writes, 0);

    await tester.tap(find.byKey(const Key('workshop-a7-details')));
    await tester.pumpAndSettle();
    expect(find.textContaining('ELF SHA-256'), findsOneWidget);
    expect(find.textContaining('全局锁'), findsOneWidget);
  });

  testWidgets('unknown or malformed results stay visible and block a rewrite', (
    tester,
  ) async {
    final malformed = _FakePanelController(
      WorkshopA7Inspection(
        plan: _dummyPlan(),
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'inspection',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
      attempt: const WorkshopA7Attempt(
        recordPath: '/version/a7-write/attempt.json',
        writeDirectory: '/version/a7-write',
        receiptPath: '/version/a7-write/receipt.jsonl',
        status: 'writer_returned_unknown',
        malformed: true,
      ),
    );
    await _pumpA7Panel(tester, malformed);
    expect(find.textContaining('未知/阻断'), findsWidgets);
    expect(find.byKey(const Key('workshop-a7-primary')), findsNothing);
    expect(malformed.writes, 0);

    final unknown = _FakePanelController(
      WorkshopA7Inspection(
        plan: _dummyPlan(),
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'inspection',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
      outcome: const WorkshopA7WriteOutcome(
        status: WorkshopA7WriteStatus.outcomeUnknown,
        message: 'writer exit 1 after GO',
        receiptPath: '/version/a7-write/receipt.jsonl',
        attemptPath: '/version/a7-write/attempt.json',
        exitCode: 1,
      ),
    );
    await _pumpA7Panel(tester, unknown);
    expect(find.textContaining('写入结果未知，禁止重试'), findsOneWidget);
    expect(find.textContaining('手表可能已经被写入'), findsOneWidget);
    expect(find.byKey(const Key('workshop-a7-primary')), findsNothing);
    expect(unknown.writes, 0);
  });

  testWidgets('unprovisioned card blocks flashing without a setup form', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(360, 600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final controller = _FakePanelController(
      WorkshopA7Inspection(
        plan: _dummyPlan(),
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'inspection',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
      hasProvisionedEnrollment: false,
    );
    await _pumpA7Panel(tester, controller);
    expect(tester.takeException(), isNull);
    final primary = find.byKey(const Key('workshop-a7-primary'));
    expect(tester.widget<FilledButton>(primary).onPressed, isNull);
    expect(find.textContaining('没有可用的 A7 手表登记'), findsOneWidget);

    await tester.tap(find.byKey(const Key('workshop-a7-details')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);

    expect(controller.writes, 0);
    expect(find.byType(TextField), findsNothing);
    expect(find.byType(AlertDialog), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('terminal USB guidance is visible without opening details', (tester) async {
    const path = r'C:\安装 文件\workshop-dfu-driver';
    final controller = (await tester.runAsync(() async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture)
        ..writeExit = 1
        ..writeError = 'no interface Windows：选择 $path'
        ..writeReceiptStages = [
          {'stage': 'a7_deploy_stopped', 'writes_attempted': 0},
        ];
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      final result = await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      expect(result.status, WorkshopA7WriteStatus.failed);
      return controller;
    }))!;
    await _pumpA7Panel(tester, controller);
    expect(find.textContaining(path, findRichText: false), findsOneWidget);
    expect(find.byKey(const Key('workshop-a7-details')), findsOneWidget);
  });

  testWidgets('a disabled panel disables the write button with guidance', (
    tester,
  ) async {
    final controller = _FakePanelController(
      WorkshopA7Inspection(
        plan: _dummyPlan(),
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'inspection',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
    );
    await _pumpA7Panel(tester, controller, enabled: false);

    expect(find.textContaining('写入暂时锁定'), findsOneWidget);
    expect(
      tester
          .widget<FilledButton>(find.byKey(const Key('workshop-a7-primary')))
          .onPressed,
      isNull,
    );
    expect(find.byKey(const Key('workshop-a7-enrollment')), findsNothing);
    expect(controller.writes, 0);
  });

  test(
    'verify is busy across its whole preflight and releases the lock',
    () async {
      final fixture = await _fixture();
      final runner = _FakeRunner(fixture);
      final controller = _controller(fixture, runner: runner);
      final inspection = await controller.inspect();
      await controller.write(
        confirmedPlan: inspection.plan,
        serial: _serial,
        enrollmentPath: fixture.enrollmentPath,
        enrollmentSha256: fixture.enrollmentPin,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
      expect(File(controller.operationLockPath).existsSync(), isFalse);

      runner.offlineGate = Completer<void>();
      final offlineBefore = runner.offlineCalls;
      final pending = controller.verifyApp(port: 'COM7');
      while (runner.offlineCalls == offlineBefore) {
        await Future<void>.delayed(Duration.zero);
      }
      expect(controller.verifyInProgress, isTrue);
      expect(controller.verifyPreparing, isTrue);
      expect(controller.verifying, isFalse);
      await expectLater(
        controller.inspect(),
        throwsA(isA<WorkshopA7Exception>()),
      );

      runner.offlineGate!.complete();
      final outcome = await pending;
      expect(outcome.verified, isTrue);
      expect(controller.verifyInProgress, isFalse);
      expect(controller.verifyPreparing, isFalse);
      expect(File(controller.operationLockPath).existsSync(), isFalse);
    },
  );

  testWidgets('verify confirmation shows target, digest, serial and record', (
    tester,
  ) async {
    final plan = _dummyPlan();
    final controller = _FakePanelController(
      WorkshopA7Inspection(
        plan: plan,
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'inspection',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: WorkshopA7DeploymentPanel(
              version: controller.version,
              controller: controller,
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    await controller.write(
      confirmedPlan: plan,
      serial: _serial,
      enrollmentPath: '/enrollment.json',
      enrollmentSha256: 'a' * 64,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    await tester.pump();
    await tester.tap(find.byKey(const Key('workshop-a7-details')));
    await tester.pumpAndSettle();

    await tester.enterText(
      find.byKey(const Key('workshop-a7-verify-port')),
      'COM7',
    );
    await tester.pump();
    await tester.ensureVisible(find.byKey(const Key('workshop-a7-verify')));
    await tester.tap(find.byKey(const Key('workshop-a7-verify')));
    await tester.pumpAndSettle();
    final dialog = find.byType(AlertDialog);
    expect(
      find.descendant(
        of: dialog,
        matching: find.textContaining('目标 stm32-watch-a7'),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: dialog,
        matching: find.textContaining('计划摘要 ${plan.digest}'),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: dialog,
        matching: find.textContaining('序列号 $_serial'),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(of: dialog, matching: find.textContaining('COM COM7')),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: dialog,
        matching: find.textContaining('/version/a7-write/attempt.json'),
      ),
      findsOneWidget,
    );
    await tester.tap(find.byKey(const Key('workshop-a7-verify-confirm')));
    await tester.pumpAndSettle();
    expect(controller.verifies, 1);
    expect(controller.verifyPort, 'COM7');
  });

  testWidgets('a verify confirmation is rejected when the controller changes', (
    tester,
  ) async {
    final plan = _dummyPlan();
    final first = _FakePanelController(
      WorkshopA7Inspection(
        plan: plan,
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'first',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
    );
    final second = _FakePanelController(
      WorkshopA7Inspection(
        plan: _dummyPlan(versionPath: '/version2', snapshotDigest: 'e' * 64),
        layout: 'stm32-a7-three-page-v3',
        offlineSummary: 'second',
        source: WorkshopA7InspectionSource.offlineCliPass,
      ),
    );
    final active = ValueNotifier<_FakePanelController>(first);
    addTearDown(active.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: ValueListenableBuilder<_FakePanelController>(
              valueListenable: active,
              builder: (_, controller, __) => WorkshopA7DeploymentPanel(
                version: controller.version,
                controller: controller,
              ),
            ),
          ),
        ),
      ),
    );
    await tester.pump();
    await first.write(
      confirmedPlan: plan,
      serial: _serial,
      enrollmentPath: '/enrollment.json',
      enrollmentSha256: 'a' * 64,
      acknowledgeNoRollback: true,
      acknowledgeCurrentVersion: true,
    );
    await tester.pump();
    await tester.tap(find.byKey(const Key('workshop-a7-details')));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('workshop-a7-verify-port')),
      'COM7',
    );
    await tester.pump();
    await tester.ensureVisible(find.byKey(const Key('workshop-a7-verify')));
    await tester.tap(find.byKey(const Key('workshop-a7-verify')));
    await tester.pumpAndSettle();

    active.value = second;
    await tester.pump();
    await tester.tap(find.byKey(const Key('workshop-a7-verify-confirm')));
    await tester.pumpAndSettle();
    expect(first.verifies, 0);
    expect(second.verifies, 0);
    expect(find.textContaining('本次 verify 确认已失效'), findsOneWidget);
  });

  testWidgets(
    'a real window exit during write preflight aborts it and later exits normally',
    (tester) async {
      // Real file IO must run outside the widget-test fake-async zone.
      final fixture = (await tester.runAsync(
        () => _fixture(registerCleanup: false),
      ))!;
      addTearDown(() {
        try {
          fixture.root.deleteSync(recursive: true);
        } on FileSystemException {
          // Keep the temp tree for inspection if a handle is still open.
        }
      });
      final runtime = _PageRuntime(fixture.version);
      final runner = _FakeRunner(fixture);
      late WorkshopA7DeploymentController controller;
      await tester.pumpWidget(
        MaterialApp(
          home: LocalSdkWorkshopPage(
            runtime: runtime,
            modelBuilder: (_, __) => const SizedBox.expand(),
            a7DeploymentSupported: true,
            a7ControllerFactory: (version) =>
                controller = _controller(fixture, runner: runner),
            a7PanelBuilder: (_, __, ___) => const SizedBox.shrink(),
          ),
        ),
      );
      final button = find.text('① 预览当前 App');
      await tester.ensureVisible(button);
      await tester.tap(button);
      await tester.pump();
      runtime.onlyPreview.render();
      await tester.pumpAndSettle();

      final save = find.widgetWithText(OutlinedButton, '保存当前主控候选');
      await tester.ensureVisible(save);
      expect(tester.widget<OutlinedButton>(save).onPressed, isNotNull);
      await tester.tap(save);
      await tester.pumpAndSettle();

      final inspection = (await tester.runAsync(controller.inspect))!;
      runner.offlineGate = Completer<void>();
      final offlineBefore = runner.offlineCalls;
      late Future<WorkshopA7WriteOutcome> pending;
      await tester.runAsync(() async {
        pending = controller.write(
          confirmedPlan: inspection.plan,
          serial: _serial,
          enrollmentPath: fixture.enrollmentPath,
          enrollmentSha256: fixture.enrollmentPin,
          acknowledgeNoRollback: true,
          acknowledgeCurrentVersion: true,
        );
        // The gate is reached only after the real preflight file reads.
        while (runner.offlineCalls == offlineBefore) {
          await Future<void>.delayed(const Duration(milliseconds: 1));
        }
      });
      // The real page hook must signal an abort before returning cancel.
      expect(
        await tester.binding.handleRequestAppExit(),
        AppExitResponse.cancel,
      );
      await tester.runAsync(() async {
        runner.offlineGate!.complete();
        await expectLater(
          pending,
          throwsA(
            predicate<WorkshopA7Exception>(
              (error) => error.message.contains('取消'),
            ),
          ),
        );
      });
      await tester.pump();
      expect(runner.writeCalls, 0);
      expect(
        Directory(_join(fixture.versionDir.path, 'a7-write')).existsSync(),
        isFalse,
      );
      expect(File(controller.operationLockPath).existsSync(), isFalse);
      expect(controller.operationActive, isFalse);
      // A later normal close is not poisoned by the cancelled exit.
      expect(
        await tester.binding.handleRequestAppExit(),
        AppExitResponse.exit,
      );
    },
    timeout: const Timeout(Duration(seconds: 60)),
  );
}
