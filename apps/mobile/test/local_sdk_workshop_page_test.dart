import 'dart:async';
import 'dart:io';
import 'dart:ui' show AppExitResponse;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/local_sdk_preview_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/windows_lan_workshop.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_a7_deployment.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_preview_feed.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_watch_surface.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_author_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_opencode_pane.dart';
import 'package:crabit_watch_app/presentation/pages/home/remote_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/windows_docker_readiness.dart';

class _UnusedLanLauncher extends Fake implements LanWorkshopLauncher {}

class _SharedLan extends LanWorkshopController {
  _SharedLan() : super(launcher: _UnusedLanLauncher());

  @override
  bool get authorWebAvailable => true;
}

class _SingleOwnerLan extends LanWorkshopController {
  _SingleOwnerLan() : super(launcher: _UnusedLanLauncher());

  int ensures = 0;
  int stops = 0;
  int shutdownAttempts = 0;
  int plainStopCalls = 0;
  Object? shutdownError;

  @override
  bool get singleOwner => true;

  @override
  bool get authorWebAvailable => true;

  @override
  Uri? get localApi => Uri.parse('http://127.0.0.1:8770/');

  @override
  String? get localToken => 'owner-token-0123456789abcdef';

  @override
  Future<void> ensureOwner() async => ensures++;

  @override
  Future<void> stop() async {
    plainStopCalls++;
    stops++;
    await super.stop();
  }

  @override
  Future<void> stopOwnerForShutdown() async {
    shutdownAttempts++;
    if (shutdownError != null) throw shutdownError!;
    stops++;
    await super.stopOwnerForShutdown();
  }
}

class _DockerProbe implements DockerReadinessProbe, DockerDesktopShutdownProbe {
  bool stopped = false;
  int inspections = 0;
  int stops = 0;
  Completer<void>? stopGate;
  String? stopError;
  List<DockerShutdownInspection>? inspectionSequence;

  @override
  Future<DockerReadinessReport> check() async => DockerReadinessReport(
        stage: stopped
            ? DockerReadinessStage.engineUnavailable
            : DockerReadinessStage.ready,
      );

  @override
  Future<String?> launchDockerDesktop() async => null;

  @override
  Future<bool> openInstallPage() async => true;

  @override
  Future<DockerShutdownInspection> inspectShutdown() async {
    final call = inspections++;
    final sequence = inspectionSequence;
    if (sequence != null && call < sequence.length) return sequence[call];
    return const DockerShutdownInspection(
      endpoint: WindowsDockerReadinessProbe.desktopLinuxEnginePipe,
    );
  }

  @override
  Future<String?> stopDockerDesktop() async {
    stops++;
    await stopGate?.future;
    if (stopError case final error?) return error;
    stopped = true;
    return null;
  }
}

class _Preview extends Fake implements WorkshopPreview {
  final _frames = StreamController<Uint8List>();
  final events = <String>[];
  bool closed = false;
  Completer<void>? closeGate;

  @override
  Stream<Uint8List> get frames => _frames.stream;

  @override
  String get diagnostics => '';

  void render() => _frames.add(Uint8List(1024));

  void end() {
    closed = true;
    unawaited(_frames.close());
  }

  void fail([Object error = const FormatException('no first frame')]) =>
      _frames.addError(error);

  @override
  void send(String event) => events.add(event);

  @override
  Future<void> simulate(String event) async => events.add(event);

  @override
  Future<void> close() async {
    if (closed) return;
    closed = true;
    // A single-subscription controller whose listener was canceled by an
    // error may never complete close(); the real preview closes a socket here.
    unawaited(_frames.close());
    await closeGate?.future;
  }
}

class _Author extends Fake implements WorkshopAuthor {
  bool closed = false;

  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  @override
  final url = Uri.parse('https://example.invalid/');

  @override
  Uri? get pairUrl => null;

  @override
  Future<void> close() async => closed = true;
}

class _WebAuthor extends _Author implements WorkshopAuthorWebSession {
  String? version;
  _Preview? nextPreview;
  bool failNext = false;
  Completer<void>? previewGate;
  final requests = <String>[];

  @override
  Future<Uri> openAuthorWebPage() async =>
      Uri.parse('http://127.0.0.1:9/author/open/ticket');

  @override
  Future<String?> authorPreviewVersion() async => version;

  @override
  Future<WorkshopPreview> previewAuthorCandidate(String versionId) async {
    requests.add(versionId);
    await previewGate?.future;
    if (failNext) {
      failNext = false;
      throw StateError('preview rejected');
    }
    final preview = nextPreview;
    if (preview == null) throw StateError('no preview');
    nextPreview = null;
    return preview;
  }
}

class _Runtime extends Fake implements LocalSdkWorkshopRuntime {
  @override
  final sdkPreparation = ValueNotifier<String?>(null);

  final author = _Author();
  WorkshopAuthor? authorOverride;
  final versions = [
    for (final name in ['a', 'b', 'c'])
      WorkshopVersion(Directory(name), '/$name', name * 64),
  ];
  final previews = List.generate(3, (_) => _Preview());
  final builds = List.generate(3, (_) => Completer<void>());
  var freezes = 0;
  var authorStarts = 0;
  Completer<void>? freezeGate;
  final catalog = <WorkshopSavedBuild>[];
  final opened = <WorkshopSavedBuild>[];
  final released = <WorkshopVersion>[];
  final versionByBuild = <String, WorkshopVersion>{};
  final previewByPath = <String, _Preview>{};
  final firmware = <WorkshopFirmwareRelease>[];
  var firmwareCalls = 0;
  final firmwareLocalPaths = <String?>[];
  var fwProbes = 0;
  var fwStages = 0;
  var fwFlashes = 0;
  var buildCalls = 0;
  final _trialBuildStarted = <String>{};
  var localReleases = 0;
  Map<String, dynamic> releaseResult = const {
    'ok': true,
    'tag': 'local-0.3.0-local.5123abcd',
    'version': '0.3.0-local.5123abcd',
    'windows_path': 'C:/build/releases/0.3.0-local.5123abcd',
    'artifacts': [],
  };

  @override
  Future<Map<String, dynamic>> buildLocalRelease(
      WorkshopVersion version) async {
    localReleases++;
    return Map.of(releaseResult);
  }

  Completer<void>? listBuildsGate;
  Completer<void>? openBuildGate;
  Object? listBuildsError;
  Object? openBuildError;

  WorkshopVersion addSavedBuild({
    required String id,
    required String appId,
    required String digest,
    String buildId = '',
    DateTime? builtAt,
    _Preview? preview,
  }) {
    final build = WorkshopSavedBuild(
      id: id,
      appId: appId,
      digest: digest,
      buildId: buildId,
      builtAt: builtAt ?? DateTime(2026, 11, 23, 10),
    );
    final version = WorkshopVersion(
      Directory('saved-$id'),
      '/saved-$id',
      digest,
    );
    catalog.add(build);
    versionByBuild[id] = version;
    previewByPath[version.directory.path] = preview ?? _Preview();
    return version;
  }

  _Preview previewFor(WorkshopVersion version) =>
      previewByPath[version.directory.path]!;

  @override
  Future<void> initialize() async {
    initializeCalls++;
    if (initializeError case final error?) throw error;
  }

  var initializeCalls = 0;
  Object? initializeError;

  var listBuildsCalls = 0;

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async {
    listBuildsCalls++;
    await listBuildsGate?.future;
    if (listBuildsError case final error?) throw error;
    return List.of(catalog);
  }

  @override
  Future<List<WorkshopFirmwareRelease>> listFirmware({
    required String repo,
    required int limit,
    String? localPath,
  }) async {
    firmwareCalls++;
    firmwareLocalPaths.add(localPath);
    return List.of(firmware);
  }

  @override
  Future<Map<String, dynamic>> probeFirmwareDevice() async {
    fwProbes++;
    return Map.of(probeResult);
  }

  Map<String, dynamic> probeResult = const {
    'status': 'ok',
    'serial': 'ABC123',
    'scheme': 'a7',
    'layout_id': 3,
    'build': 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
  };
  var fullImages = 0;
  var fullFlashes = 0;
  Map<String, dynamic> fullImageResult = {
    'available': true,
    'source': 'first-flash',
    'label': '本机 first-flash 整机镜像（stock/1）',
    'sha256': 'c' * 64,
    'bytes': 1024,
    'last_flashed_at': null,
  };

  @override
  Future<Map<String, dynamic>> fullFlashImage({
    required String repo,
    String? tag,
    String? localPath,
    String? serial,
  }) async {
    fullImages++;
    return Map.of(fullImageResult);
  }

  @override
  Future<Map<String, dynamic>> flashFirmwareFullDfu({
    required String repo,
    required String serial,
    required String sha256,
    String? tag,
    String? localPath,
  }) async {
    fullFlashes++;
    return {'receipt': '/tmp/full.jsonl'};
  }

  var planCalls = 0;
  var fwBw16Flashes = 0;
  final a7Serials = <String?>[];
  final bw16Serials = <String?>[];
  final stageDigests = <String?>[];
  String? rejectStageRole;
  Map<String, dynamic>? planOverride;
  List<Map<String, dynamic>> planSteps = const [];

  @override
  Future<Map<String, dynamic>> planFirmware({
    required String repo,
    required String tag,
    String? localPath,
  }) async {
    planCalls++;
    firmwareLocalPaths.add(localPath);
    return planOverride ??
        {
          'ok': true,
          'tag': tag,
          'version': '0.3.0',
          'layout_id': 3,
          'manifest_sha256': 'b' * 64,
          'device': {
            'status': 'ok',
            'serial': '208F398D4834',
            'scheme': 'a7',
            'layout_id': 3,
            'build': 'a' * 32,
          },
          'steps': planSteps,
          'warnings': const <String>[],
        };
  }

  @override
  Future<Map<String, dynamic>> stageFirmware({
    required String repo,
    required String tag,
    required String role,
    String? localPath,
    String? expectedManifestSha256,
  }) async {
    fwStages++;
    stageDigests.add(expectedManifestSha256);
    if (role == rejectStageRole) throw StateError('版本清单已变化');
    firmwareLocalPaths.add(localPath);
    return {'stage': '/tmp/fw-$tag'};
  }

  @override
  Future<Map<String, dynamic>> flashFirmwareA7({
    required String stage,
    String? expectedSerial,
  }) async {
    fwFlashes++;
    a7Serials.add(expectedSerial);
    return {'receipt': '/tmp/receipt.jsonl'};
  }

  @override
  Future<Map<String, dynamic>> flashFirmwareBw16(
      {required String stage, String? expectedSerial}) async {
    fwBw16Flashes++;
    bw16Serials.add(expectedSerial);
    return {'receipt': '/tmp/bw16.jsonl'};
  }

  @override
  Future<WorkshopVersion> openBuild(WorkshopSavedBuild build) async {
    opened.add(build);
    await openBuildGate?.future;
    if (openBuildError case final error?) throw error;
    return versionByBuild[build.id]!;
  }

  @override
  Future<void> releaseVersion(WorkshopVersion version) async {
    released.add(version);
  }

  @override
  Future<WorkshopAuthor> startAuthor() async {
    authorStarts++;
    return authorOverride ?? author;
  }

  @override
  Future<WorkshopVersion> freeze(WorkshopAuthor? author) async {
    final version = versions[freezes++];
    await freezeGate?.future;
    return version;
  }

  @override
  Future<WorkshopVersion> freezeForTool(WorkshopAuthor author) async =>
      versions[freezes++];

  @override
  Future<WorkshopPreview> preview(WorkshopVersion version) async =>
      previewByPath[version.directory.path] ??
      previews[versions.indexOf(version)];

  @override
  Future<Map<String, dynamic>> trialBuild(WorkshopVersion version) async {
    final index = versions.indexOf(version);
    if (index < 0) return const {'ok': true};
    if (_trialBuildStarted.add(version.directory.path)) buildCalls++;
    await builds[index].future;
    return const {'ok': true};
  }

  @override
  Future<void> publishTrial(WorkshopVersion version) async {}

  @override
  Future<void> build(WorkshopVersion version) {
    buildCalls++;
    final index = versions.indexOf(version);
    if (index < 0) return Future<void>.value();
    return builds[index].future;
  }
}

class _A7Controller extends WorkshopA7DeploymentController {
  _A7Controller(WorkshopVersion version,
      {this.hasProvisionedEnrollment = false})
      : super(
          version: version,
          repositoryRoot: '/repo',
          isWindows: () => true,
        );

  bool _busy = false;
  bool _verifyBusy = false;
  int preflightAborts = 0;
  int closeRequests = 0;
  WorkshopA7Inspection? fakeInspection;

  @override
  final bool hasProvisionedEnrollment;

  @override
  WorkshopA7Inspection? get inspection => fakeInspection;

  @override
  Future<WorkshopA7Inspection> inspect() async => fakeInspection!;

  @override
  bool get writeInProgress => _busy;

  @override
  bool get inspecting => false;

  @override
  bool get verifyInProgress => _verifyBusy;

  @override
  void requestPreflightAbort() => preflightAborts++;

  @override
  void requestClose() => closeRequests++;

  void setBusy(bool value) {
    _busy = value;
    notifyListeners();
  }

  void setVerifyBusy(bool value) {
    _verifyBusy = value;
    notifyListeners();
  }
}

Widget _fakeA7Panel(
  BuildContext context,
  WorkshopA7DeploymentController controller,
  bool enabled,
) =>
    Card(
      key: const Key('fake-a7-panel'),
      child: Text(
        'fake-a7-panel:${controller.version.label}:'
        '${enabled ? 'enabled' : 'disabled'}',
      ),
    );
WorkshopA7Inspection _a7Inspection(WorkshopVersion version) =>
    WorkshopA7Inspection(
      plan: WorkshopA7Plan(
        versionPath: version.directory.path,
        snapshotPath: '${version.directory.path}/snapshot',
        exportPath: '${version.directory.path}/export',
        buildReceiptPath: '${version.directory.path}/build-receipt.json',
        artifactPath: '${version.directory.path}/export/artifact.json',
        elfPath: '${version.directory.path}/export/crabit_st_a7_update.elf',
        snapshotDigest: version.digest,
        sdkImageId: 'crabit-sdk:test',
        artifactSha256: 'b' * 64,
        buildReceiptSha256: 'c' * 64,
        elfSha256: 'd' * 64,
        appId: 'timer',
        buildId: '0' * 32,
        payloadBytes: 96,
        capacityBytes: 221184,
        spareRawBytes: 221088,
      ),
      layout: 'stm32-a7-three-page-v3',
      offlineSummary: 'page inspection',
      source: WorkshopA7InspectionSource.offlineCliPass,
    );

WorkshopFirmwareRelease _appRelease() => const WorkshopFirmwareRelease(
      tag: 'v0.3.0',
      version: '0.3.0',
      channel: 'preview',
      flashScheme: 'a7',
      layout: 'stm32-a7-three-page-v3',
      layoutId: 3,
      prerelease: true,
      publishedAt: null,
      artifacts: [
        WorkshopFirmwareArtifact(
          role: 'app',
          target: 'stm32-watch-a7',
          file: 'stm32-app.elf',
          buildId: '00000000000000000000000000000000',
        ),
      ],
    );

Widget _app(
  _Runtime runtime, {
  bool a7DeploymentSupported = true,
  WorkshopA7ControllerFactory? a7ControllerFactory,
  WorkshopA7PanelBuilder? a7PanelBuilder,
  WorkshopOpenCodeDebugWebViewBuilder? openCodeDebugWebViewBuilder,
  void Function(WorkshopPreviewFeed feed)? onFeed,
}) =>
    MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        modelBuilder: (_, feed) {
          onFeed?.call(feed);
          return const SizedBox.expand(key: Key('workshop-model'));
        },
        a7DeploymentSupported: a7DeploymentSupported,
        a7ControllerFactory: a7ControllerFactory,
        a7PanelBuilder: a7PanelBuilder,
        openCodeDebugWebViewBuilder: openCodeDebugWebViewBuilder,
      ),
    );

Future<void> _accept(
  WidgetTester tester,
  _Runtime runtime,
  int index, {
  bool buildSucceeds = true,
  bool saveCandidate = false,
}) async {
  final button = find.text('① 预览当前 App');
  await tester.ensureVisible(button);
  await tester.tap(button);
  await tester.pump();
  runtime.previews[index].render();
  if (buildSucceeds) {
    runtime.builds[index].complete();
  } else {
    runtime.builds[index].completeError(StateError('target-only error'));
  }
  await tester.pumpAndSettle();
  if (buildSucceeds && saveCandidate) await _saveCandidate(tester);
}

Future<void> _saveCandidate(WidgetTester tester) async {
  final save = find.widgetWithText(OutlinedButton, '保存当前主控候选');
  await tester.ensureVisible(save);
  expect(tester.widget<OutlinedButton>(save).onPressed, isNotNull);
  await tester.tap(save);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('shared desktop entry never falls back to local authoring',
      (tester) async {
    final runtime = _Runtime();
    final lan = _SharedLan();
    addTearDown(lan.dispose);
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();
    final entry = find.text('打开手机同步创作');
    await tester.tap(entry);
    await tester.pumpAndSettle();
    expect(find.textContaining('打开共享创作页失败'), findsOneWidget);
    expect(runtime.authorStarts, 0);
  });

  testWidgets(
      'single-owner page moves preview and package to the shared Windows stage',
      (tester) async {
    final runtime = _Runtime();
    final lan = _SingleOwnerLan();
    addTearDown(lan.dispose);
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedAuthorPageLoader: (api, token) async =>
            throw StateError('stop before the shared page'),
      ),
    ));
    await tester.pumpAndSettle();

    expect(
      find.byKey(const Key('workshop-single-owner-workspace')),
      findsOneWidget,
    );
    expect(find.text('① 预览当前 App'), findsNothing);
    expect(find.text('保存当前主控候选'), findsNothing);
    expect(find.text('② 打包两块芯片的固件'), findsNothing);
    expect(find.byKey(const Key('workshop-history-toggle')), findsNothing);
    expect(runtime.listBuildsCalls, 0,
        reason: 'WSL history must not appear beside the Windows shared stage');
    expect(runtime.freezes, 0);
    expect(runtime.localReleases, 0);

    final open = find.byKey(const Key('workshop-single-owner-open'));
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(lan.ensures, 1);
    expect(runtime.authorStarts, 0,
        reason: 'the page must not start a second local OpenCode runtime');
    expect(find.textContaining('打不开创作页'), findsOneWidget);
  });

  testWidgets('Docker release stops this owner before exiting Docker Desktop',
      (tester) async {
    final lan = _SingleOwnerLan();
    addTearDown(lan.dispose);
    final probe = _DockerProbe();
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: _Runtime(),
        lanWorkshopController: lan,
        showDockerReadiness: true,
        dockerReadinessProbe: probe,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();

    final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
    await tester.ensureVisible(shutdown);
    await tester.tap(shutdown);
    await tester.pumpAndSettle();

    expect(lan.stops, 1);
    expect(probe.inspections, 2);
    expect(probe.stops, 1);
    expect(find.textContaining('已关闭工坊并退出 Docker Desktop'), findsOneWidget);
  });

  testWidgets('the shutdown gate blocks builds until a failed Docker stop ends',
      (tester) async {
    final runtime = _Runtime();
    final probe = _DockerProbe()
      ..stopGate = Completer<void>()
      ..stopError = 'Docker Desktop 退出失败。';
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        showDockerReadiness: true,
        dockerReadinessProbe: probe,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();

    final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
    await tester.ensureVisible(shutdown);
    await tester.tap(shutdown);
    await tester.pump();

    final before = runtime.freezes;
    tester
        .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
        .onPressed!();
    await tester.pump();
    expect(runtime.freezes, before);
    expect(probe.stops, 1);

    probe.stopGate!.complete();
    await tester.pumpAndSettle();
    expect(find.textContaining('Docker Desktop 退出失败'), findsOneWidget);

    tester
        .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
        .onPressed!();
    await tester.pump();
    expect(runtime.freezes, before + 1);
    runtime.previews[before].render();
    runtime.builds[before].complete();
    await tester.pumpAndSettle();
  });

  testWidgets(
      'the gate stays closed while a new-container confirmation is open',
      (tester) async {
    final runtime = _Runtime();
    final probe = _DockerProbe()
      ..inspectionSequence = const [
        DockerShutdownInspection(
          endpoint: WindowsDockerReadinessProbe.desktopLinuxEnginePipe,
        ),
        DockerShutdownInspection(
          containers: ['late-container'],
          endpoint: WindowsDockerReadinessProbe.desktopLinuxEnginePipe,
        ),
      ];
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        showDockerReadiness: true,
        dockerReadinessProbe: probe,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();

    final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
    await tester.ensureVisible(shutdown);
    await tester.tap(shutdown);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-docker-new-containers')),
        findsOneWidget);

    final before = runtime.freezes;
    tester
        .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
        .onPressed!();
    await tester.pump();
    expect(runtime.freezes, before);
    expect(probe.stops, 0);

    await tester.tap(find.byKey(const Key('workshop-docker-other-cancel')));
    await tester.pumpAndSettle();
    expect(probe.stops, 0);

    tester
        .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
        .onPressed!();
    await tester.pump();
    expect(runtime.freezes, before + 1);
    runtime.previews[before].render();
    runtime.builds[before].complete();
    await tester.pumpAndSettle();
  });

  testWidgets('a preview that arrives after shutdown is closed, not mounted',
      (tester) async {
    final runtime = _Runtime();
    final author = _WebAuthor()..version = 'a' * 32;
    final late = _Preview();
    author
      ..nextPreview = late
      ..previewGate = Completer<void>();
    runtime.authorOverride = author;
    final probe = _DockerProbe();
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        showDockerReadiness: true,
        dockerReadinessProbe: probe,
        modelBuilder: (_, __) => const SizedBox.expand(),
        openCodeDebugWebViewBuilder: (_, __, ___, ____) =>
            const Text('debug-web'),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pump();
    await tester.pump(const Duration(seconds: 2));
    expect(author.requests, ['a' * 32]);

    final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
    await tester.ensureVisible(shutdown);
    await tester.tap(shutdown);
    await tester.pumpAndSettle();

    author.previewGate!.complete();
    await tester.pumpAndSettle();
    expect(late.closed, isTrue);
  });

  testWidgets('the shutdown gate disables A7 deployment until it ends',
      (tester) async {
    final runtime = _Runtime();
    final probe = _DockerProbe()
      ..inspectionSequence = const [
        DockerShutdownInspection(
          projects: ['other-project'],
          endpoint: WindowsDockerReadinessProbe.desktopLinuxEnginePipe,
        ),
      ];
    _A7Controller? controller;
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        showDockerReadiness: true,
        dockerReadinessProbe: probe,
        a7DeploymentSupported: true,
        a7ControllerFactory: (version) => controller = _A7Controller(version),
        a7PanelBuilder: _fakeA7Panel,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await _accept(tester, runtime, 0, saveCandidate: true);
    expect(controller, isNotNull);
    expect(find.textContaining(':enabled'), findsOneWidget);

    final shutdown = find.byKey(const Key('workshop-docker-shutdown'));
    await tester.ensureVisible(shutdown);
    await tester.tap(shutdown);
    await tester.pumpAndSettle();
    expect(
      find.byKey(const Key('workshop-docker-other-containers')),
      findsOneWidget,
    );
    expect(find.textContaining(':disabled'), findsOneWidget);
    expect(find.textContaining(':enabled'), findsNothing);

    await tester.tap(find.byKey(const Key('workshop-docker-other-cancel')));
    await tester.pumpAndSettle();
    expect(probe.stops, 0);
    expect(find.textContaining(':enabled'), findsOneWidget);
  });

  testWidgets('the single-owner desktop entry stays inside the workshop window',
      (tester) async {
    await tester.binding.setSurfaceSize(const Size(1280, 800));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    final runtime = _Runtime();
    final lan = _SingleOwnerLan();
    addTearDown(lan.dispose);
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) =>
            const SizedBox.expand(key: Key('test-3d-model')),
        sharedAuthorPageLoader: (api, token) async =>
            Uri.parse('http://127.0.0.1:9/author/open/ticket'),
        sharedAuthorRuntimeFactory: (api, token) => RemoteWorkshopRuntime(
          Uri.parse('http://127.0.0.1:9/'),
          token,
        ),
        openCodeDebugWebViewBuilder: (_, __, ___, ____) =>
            const Text('OpenCode WebView'),
      ),
    ));
    await tester.pumpAndSettle();

    final open = find.byKey(const Key('workshop-single-owner-open'));
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();

    expect(lan.ensures, 1);
    expect(find.byType(WorkshopSharedAuthorPage), findsOneWidget);
    expect(find.byType(Dialog), findsNothing,
        reason: 'the shared page must not open as a modal dialog');
    expect(
      find.byKey(const Key('workshop-single-owner-workspace')),
      findsNothing,
      reason: 'the embedded page does not repeat the sharing explanation',
    );
    expect(find.byKey(const Key('workshop-firmware-toggle')), findsOneWidget);
    expect(find.text('手表预览'), findsOneWidget);
    expect(find.byKey(const Key('test-3d-model')), findsOneWidget,
        reason: 'the desktop preview defaults to the 3D watch');
    expect(find.byType(WorkshopOpenCodePane), findsOneWidget);
    expect(find.byKey(const Key('workshop-shared-open-web')), findsNothing,
        reason: 'the single action opened OpenCode in the same window');
  });

  testWidgets(
      'the single-owner entry keeps the one-time author link for the open action',
      (tester) async {
    await tester.binding.setSurfaceSize(const Size(1280, 800));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    final lan = _SingleOwnerLan();
    addTearDown(lan.dispose);
    var loads = 0;
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedAuthorPageLoader: (api, token) async {
          loads++;
          return Uri.parse('http://127.0.0.1:9/author/open/ticket');
        },
        sharedAuthorRuntimeFactory: (api, token) => RemoteWorkshopRuntime(
          Uri.parse('http://127.0.0.1:9/'),
          token,
        ),
      ),
    ));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));

    expect(lan.ensures, 1);
    expect(loads, 0,
        reason: 'the link expires in a minute, so entry must not spend it');
    expect(find.byType(WorkshopSharedAuthorPage), findsOneWidget);
    expect(
      find.byKey(const Key('workshop-shared-open-web')),
      findsOneWidget,
    );
  });

  testWidgets('single-owner page keeps the local published-firmware writer',
      (tester) async {
    final runtime = _Runtime();
    final lan = _SingleOwnerLan();
    addTearDown(lan.dispose);
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();

    final firmware = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(firmware);
    await tester.tap(firmware);
    await tester.pumpAndSettle();

    expect(runtime.firmwareCalls, 1);
    expect(runtime.firmwareLocalPaths, [null]);
    expect(find.byKey(const Key('workshop-firmware-probe')), findsOneWidget);
  });

  // The workshop's two-pane layout is the desktop layout these tests exercise;
  // narrow phone layouts show one pane at a time and are covered separately.
  setUp(() {
    final view = TestWidgetsFlutterBinding.ensureInitialized()
        .platformDispatcher
        .views
        .first;
    view.physicalSize = const Size(1280, 800);
    view.devicePixelRatio = 1;
  });

  testWidgets('phone mounts the idle model and uses its three physical keys',
      (tester) async {
    tester.view.physicalSize = const Size(360, 640);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final runtime = _Runtime();
    WorkshopPreviewFeed? modelFeed;
    await tester.pumpWidget(_app(runtime, onFeed: (feed) => modelFeed = feed));
    await tester.pumpAndSettle();
    expect(modelFeed, isNotNull);
    expect(modelFeed!.copyFrame(), everyElement(0));
    expect(modelFeed!.preview, isNull);
    modelFeed!.button(0, 1);
    expect(find.byKey(const Key('workshop-pad-UP')), findsNothing);

    await _accept(tester, runtime, 0);
    final preview = runtime.previews.first;
    for (final key in [0, 1, 2]) {
      modelFeed!.button(key, 1);
      modelFeed!.button(key, 0);
    }
    modelFeed!.button(2, 1);
    await tester.pump(const Duration(milliseconds: 801));
    modelFeed!.button(2, 0);
    expect(preview.events, ['UP', 'DOWN', 'OK', 'BACK']);
    expect(find.byKey(const Key('workshop-pad-LEFT')), findsNothing);
    expect(find.byKey(const Key('workshop-pad-RIGHT')), findsNothing);
  });

  testWidgets('a wide but short phone keeps one pane', (tester) async {
    tester.view.physicalSize = const Size(851, 393);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(_app(_Runtime()));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-pane-switch')), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('narrow layouts show one pane at a time', (tester) async {
    tester.view.physicalSize = const Size(360, 640);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final runtime = _Runtime();
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-pane-switch')), findsOneWidget);
    // The preview keeps the whole width instead of a 120dp column, and the
    // frame area is visible before the first frame.
    expect(find.byType(WorkshopWatchSurface), findsOneWidget);
    expect(find.text('等待画面'), findsNothing);
    expect(
        tester.getSize(find.byType(AspectRatio).first).width, greaterThan(250));
    expect(find.text('① 预览当前 App'), findsOneWidget);
    // The OpenCode pane is a sibling pane, not a squeezed column.
    expect(find.text('启动 OpenCode 创作'), findsNothing);

    await tester.tap(find.text('创作'));
    await tester.pumpAndSettle();
    expect(find.text('启动 OpenCode 创作'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('stopping OpenCode leaves local play and build available',
      (tester) async {
    final runtime = _Runtime();
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('停止 OpenCode'));
    await tester.pumpAndSettle();
    expect(runtime.author.closed, isTrue);
    expect(find.text('OpenCode 已停止，当前 App 草稿保留。'), findsOneWidget);
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
          .onPressed,
      isNotNull,
    );
  });

  testWidgets('OS exit waits for workshop preview shutdown', (tester) async {
    final runtime = _Runtime();
    final preview = runtime.previews.first;
    preview.closeGate = Completer<void>();
    await tester.pumpWidget(
      _app(runtime),
    );
    final button = find.text('① 预览当前 App');
    await tester.ensureVisible(button);
    await tester.tap(button);
    await tester.pump();
    preview.render();
    runtime.builds.first.complete();
    await tester.pumpAndSettle();

    AppExitResponse? response;
    final request = tester.binding.handleRequestAppExit().then((result) {
      response = result;
    });
    await tester.pump();
    expect(preview.closed, isTrue);
    expect(response, isNull);
    preview.closeGate!.complete();
    await request;
    expect(response, AppExitResponse.exit);
  });

  testWidgets('rapid repeat actions run once and exit waits for the A7 build',
      (tester) async {
    final runtime = _Runtime();
    await tester.pumpWidget(
      _app(runtime),
    );
    final start = tester
        .widget<OutlinedButton>(
            find.widgetWithText(OutlinedButton, '启动 OpenCode 创作'))
        .onPressed!;
    start();
    start();
    await tester.pumpAndSettle();
    expect(runtime.authorStarts, 1);

    final play = tester
        .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
        .onPressed!;
    play();
    play();
    await tester.pump();
    expect(runtime.freezes, 1);
    runtime.previews.first.render();
    await tester.pumpAndSettle();

    AppExitResponse? response;
    final request = tester.binding.handleRequestAppExit().then((result) {
      response = result;
    });
    await tester.pump();
    expect(runtime.previews.first.closed, isTrue);
    expect(response, isNull);
    runtime.builds.first.complete();
    await request;
    expect(runtime.author.closed, isTrue);
    expect(response, AppExitResponse.exit);
  });

  testWidgets('OS exit keeps the author alive until freeze settles',
      (tester) async {
    final runtime = _Runtime()..freezeGate = Completer<void>();
    await tester.pumpWidget(
      _app(runtime),
    );
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    expect(runtime.freezes, 1);

    final request = tester.binding.handleRequestAppExit();
    await tester.pump();
    expect(runtime.author.closed, isFalse);
    runtime.freezeGate!.complete();
    expect(await request, AppExitResponse.exit);
    expect(runtime.author.closed, isTrue);
    expect(runtime.previews.first.closed, isFalse);
  });

  testWidgets('OS exit timeout returns cancel and never claims a clean stop',
      (tester) async {
    final lan = _SingleOwnerLan()
      ..shutdownError = TimeoutException('owner did not confirm exit');
    addTearDown(lan.dispose);
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: _Runtime(),
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();

    expect(
      await tester.binding.handleRequestAppExit(),
      AppExitResponse.cancel,
    );
    expect(lan.shutdownAttempts, 1);
    expect(lan.stops, 0);
    expect(lan.plainStopCalls, 0);
    expect(find.byType(LocalSdkWorkshopPage), findsOneWidget);
  });

  testWidgets('OS exit shutdown error returns cancel and keeps the page',
      (tester) async {
    final lan = _SingleOwnerLan()
      ..shutdownError = StateError('host still has active work');
    addTearDown(lan.dispose);
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: _Runtime(),
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();

    expect(
      await tester.binding.handleRequestAppExit(),
      AppExitResponse.cancel,
    );
    expect(lan.shutdownAttempts, 1);
    expect(lan.stops, 0);
    expect(lan.plainStopCalls, 0);
    expect(find.byType(LocalSdkWorkshopPage), findsOneWidget);
  });

  testWidgets('NanoUI keyboard controls are scoped to the left pane',
      (tester) async {
    final runtime = _Runtime();
    final preview = runtime.previews.first;
    await tester.pumpWidget(
      _app(runtime),
    );
    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    preview.render();
    runtime.builds.first.complete();
    await tester.pumpAndSettle();

    Future<void> focus(String label) async {
      final node = Focus.of(tester.element(find.text(label)));
      node.requestFocus();
      await tester.pump();
      expect(node.hasPrimaryFocus, isTrue);
    }

    await focus('启动 OpenCode 创作');
    await tester.sendKeyEvent(LogicalKeyboardKey.arrowUp);
    expect(preview.events, isEmpty);

    Focus.of(tester.element(find.byType(WorkshopWatchSurface))).requestFocus();
    await tester.pump();
    await tester.sendKeyEvent(LogicalKeyboardKey.arrowUp);
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    expect(preview.events, ['UP', 'BACK']);

    for (final label in ['上', '下', '确认', '返回', '长按确认']) {
      expect(find.widgetWithText(OutlinedButton, label), findsNothing);
    }
    await tester.sendKeyEvent(LogicalKeyboardKey.arrowDown);
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(preview.events, ['UP', 'BACK', 'DOWN', 'OK']);
  });

  testWidgets('3D preview has no 2D mode or OLED fallback', (tester) async {
    final runtime = _Runtime();
    await tester.pumpWidget(_app(runtime));
    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    runtime.previews.first.render();
    runtime.builds.first.complete();
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-model')), findsOneWidget);
    expect(find.text('切换 2D 画面'), findsNothing);
    expect(find.text('切换 3D 手表'), findsNothing);
    expect(
      find.byWidgetPredicate(
        (widget) =>
            widget is CustomPaint && widget.painter is LocalSdkOledPainter,
      ),
      findsNothing,
      reason: 'frames stay inside the 3D texture path, not a 2D surface',
    );
  });

  testWidgets('a dropped OpenCode preview reconnects the same candidate',
      (tester) async {
    final runtime = _Runtime();
    final author = _WebAuthor()..version = 'a' * 32;
    final first = _Preview();
    author.nextPreview = first;
    runtime.authorOverride = author;
    await tester.pumpWidget(_app(
      runtime,
      openCodeDebugWebViewBuilder: (_, __, ___, ____) =>
          const Text('debug-web'),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pump();
    await tester.pump(const Duration(seconds: 2));
    await tester.pump();
    expect(author.requests, ['a' * 32]);
    first.render();
    await tester.pump();
    await tester.pump();
    expect(find.byKey(const Key('workshop-preview-reconnect')), findsNothing);

    first.end();
    await tester.pump();
    await tester.pump();
    expect(find.byKey(const Key('workshop-preview-reconnect')), findsOneWidget);
    expect(author.requests, ['a' * 32]);
    await tester.pump(const Duration(seconds: 2));
    await tester.pump();
    expect(author.requests, ['a' * 32],
        reason: 'a dropped preview waits for the explicit reconnect action');

    final second = _Preview();
    author
      ..nextPreview = second
      ..failNext = true;
    await tester.tap(find.byKey(const Key('workshop-preview-reconnect')));
    await tester.pump();
    await tester.pump();
    expect(author.requests, ['a' * 32, 'a' * 32]);
    expect(find.byKey(const Key('workshop-preview-reconnect')), findsOneWidget);
    expect(
      tester
          .widget<OutlinedButton>(
              find.byKey(const Key('workshop-preview-reconnect')))
          .onPressed,
      isNotNull,
    );
    await tester.pump(const Duration(seconds: 2));
    await tester.pump();
    expect(author.requests, ['a' * 32, 'a' * 32],
        reason: 'a failed manual reconnect must not retry every poll');

    await tester.tap(find.byKey(const Key('workshop-preview-reconnect')));
    await tester.pump();
    await tester.pump();
    expect(author.requests, ['a' * 32, 'a' * 32, 'a' * 32]);

    second.render();
    await tester.pump();
    await tester.pump();
    expect(find.byKey(const Key('workshop-preview-reconnect')), findsNothing);
    final feed = tester
        .widget<WorkshopWatchSurface>(find.byType(WorkshopWatchSurface))
        .feed;
    feed.button(0, 1);
    feed.button(0, 0);
    await tester.pump();
    expect(second.events, ['UP']);
  });

  testWidgets('one action builds the A7 + BW16 local release', (tester) async {
    final runtime = _Runtime();
    await tester.pumpWidget(_app(runtime));
    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    runtime.previews.first.render();
    runtime.builds.first.complete();
    await tester.pumpAndSettle();

    final build = find.byKey(const Key('workshop-build-release'));
    await tester.ensureVisible(build);
    await tester.tap(build);
    await tester.pumpAndSettle();

    expect(runtime.localReleases, 1);
    expect(
      find.textContaining('local-0.3.0-local.5123abcd'),
      findsOneWidget,
    );
    expect(
      runtime.firmwareLocalPaths.last,
      'C:/build/releases/0.3.0-local.5123abcd',
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('a previewable draft with a failed A7 build leaves old play live',
      (
    tester,
  ) async {
    final runtime = _Runtime();
    await tester.pumpWidget(
      _app(runtime, a7DeploymentSupported: false),
    );

    Future<void> preview(int index) async {
      final button = find.text('① 预览当前 App');
      await tester.ensureVisible(button);
      await tester.tap(button);
      await tester.pump();
      runtime.previews[index].render();
      await tester.pumpAndSettle();
    }

    Finder playing(int index) =>
        find.text('正在试玩：${runtime.versions[index].label}');

    await preview(0);
    runtime.builds[0].complete();
    await tester.pumpAndSettle();
    expect(playing(0), findsOneWidget);
    await _saveCandidate(tester);

    await preview(1);
    expect(playing(0), findsOneWidget);
    expect(playing(1), findsNothing);
    expect(find.textContaining('${runtime.versions[1].label}：预览可运行'),
        findsOneWidget);
    runtime.builds[1].completeError(StateError('target-only error'));
    await tester.pumpAndSettle();
    expect(playing(0), findsOneWidget);
    expect(playing(1), findsNothing);
    expect(find.text('最近一次成功的版本：${runtime.versions[0].label}'), findsOneWidget);
    expect(runtime.previews[1].closed, isTrue);
    final feed = tester
        .widget<WorkshopWatchSurface>(find.byType(WorkshopWatchSurface))
        .feed;
    feed.button(2, 1);
    feed.button(2, 0);
    expect(runtime.previews[0].events, ['OK']);

    await preview(2);
    runtime.builds[2].complete();
    await tester.pumpAndSettle();
    expect(playing(2), findsOneWidget);
    expect(runtime.previews[0].closed, isTrue);
  });

  testWidgets('A7 panel follows only the accepted build and preview pair',
      (tester) async {
    final runtime = _Runtime();
    final controllers = <_A7Controller>[];
    await tester.pumpWidget(
      _app(
        runtime,
        a7ControllerFactory: (version) {
          final controller = _A7Controller(version);
          controllers.add(controller);
          return controller;
        },
        a7PanelBuilder: _fakeA7Panel,
      ),
    );
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);

    await _accept(tester, runtime, 0, saveCandidate: true);
    expect(controllers, hasLength(1));
    expect(
      find.text('fake-a7-panel:${runtime.versions[0].label}:enabled'),
      findsOneWidget,
    );

    // A new candidate must not replace the accepted panel while it is being
    // checked. The old playable version stays visible but locked.
    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    expect(
      find.text('fake-a7-panel:${runtime.versions[0].label}:disabled'),
      findsOneWidget,
    );
    runtime.previews[1].render();
    runtime.builds[1].completeError(StateError('target-only error'));
    await tester.pumpAndSettle();

    expect(controllers, hasLength(1));
    // The old preview stays live, but its A7 entry must not remain an implicit
    // target for the failed draft. A history choice is now required.
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);
    expect(
      find.textContaining('fake-a7-panel:${runtime.versions[0].label}'),
      findsNothing,
    );
    expect(
      find.textContaining('fake-a7-panel:${runtime.versions[1].label}'),
      findsNothing,
    );

    await _accept(tester, runtime, 2, saveCandidate: true);
    expect(controllers, hasLength(2));
    expect(
      find.text('fake-a7-panel:${runtime.versions[2].label}:enabled'),
      findsOneWidget,
    );
    expect(
      find.textContaining('fake-a7-panel:${runtime.versions[0].label}'),
      findsNothing,
    );
  });

  testWidgets('each accepted build exposes one-click flashing without setup', (
    tester,
  ) async {
    final runtime = _Runtime();
    final controllers = <_A7Controller>[];
    await tester.pumpWidget(
      _app(
        runtime,
        a7ControllerFactory: (version) {
          final controller =
              _A7Controller(version, hasProvisionedEnrollment: true)
                ..fakeInspection = _a7Inspection(version);
          controllers.add(controller);
          return controller;
        },
      ),
    );

    for (final index in [0, 1]) {
      await _accept(tester, runtime, index, saveCandidate: true);
      expect(controllers, hasLength(index + 1));
      final button = tester.widget<FilledButton>(
        find.byKey(const Key('workshop-a7-primary')),
      );
      expect(button.onPressed, isNotNull);
      expect(find.text('烧录到手表'), findsOneWidget);
      expect(find.byType(AlertDialog), findsNothing);
      expect(controllers.last.attempt, isNull);
    }
  });

  testWidgets('A7 panel is absent when the build fails', (tester) async {
    final runtime = _Runtime();
    var controllers = 0;
    await tester.pumpWidget(
      _app(
        runtime,
        a7ControllerFactory: (version) {
          controllers++;
          return _A7Controller(version);
        },
        a7PanelBuilder: _fakeA7Panel,
      ),
    );

    await _accept(tester, runtime, 0, buildSucceeds: false);
    expect(controllers, 0);
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);
    expect(find.textContaining('构建失败'), findsOneWidget);
  });

  testWidgets('A7 panel is absent when the preview has no first frame',
      (tester) async {
    final runtime = _Runtime();
    var controllers = 0;
    await tester.pumpWidget(
      _app(
        runtime,
        a7ControllerFactory: (version) {
          controllers++;
          return _A7Controller(version);
        },
        a7PanelBuilder: _fakeA7Panel,
      ),
    );

    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    runtime.previews[0].fail();
    runtime.builds[0].complete();
    await tester.pumpAndSettle();

    expect(controllers, 0);
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);
    expect(find.textContaining('预览失败'), findsOneWidget);

    await _accept(tester, runtime, 1, saveCandidate: true);
    expect(find.byKey(const Key('fake-a7-panel')), findsOneWidget);
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    runtime.previews[2].fail();
    runtime.builds[2].complete();
    await tester.pumpAndSettle();

    expect(controllers, 1);
    expect(runtime.previews[1].closed, isFalse);
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);
  });

  testWidgets('A7 panel stays off outside the production Windows gate',
      (tester) async {
    final runtime = _Runtime();
    var controllers = 0;
    await tester.pumpWidget(
      _app(
        runtime,
        a7DeploymentSupported: false,
        a7ControllerFactory: (version) {
          controllers++;
          return _A7Controller(version);
        },
        a7PanelBuilder: _fakeA7Panel,
      ),
    );

    await _accept(tester, runtime, 0);
    expect(controllers, 0);
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);
  });

  testWidgets('an active A7 write blocks actions and window exit',
      (tester) async {
    final runtime = _Runtime();
    _A7Controller? controller;
    await tester.pumpWidget(
      _app(
        runtime,
        a7ControllerFactory: (version) => controller = _A7Controller(version),
        a7PanelBuilder: _fakeA7Panel,
      ),
    );
    await _accept(tester, runtime, 0, saveCandidate: true);
    expect(controller, isNotNull);

    final play = tester
        .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
        .onPressed!;
    final startAuthor = tester
        .widget<OutlinedButton>(
            find.widgetWithText(OutlinedButton, '启动 OpenCode 创作'))
        .onPressed!;

    controller!.setBusy(true);
    await tester.pump();

    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
          .onPressed,
      isNull,
    );
    expect(
      tester
          .widget<OutlinedButton>(
              find.widgetWithText(OutlinedButton, '启动 OpenCode 创作'))
          .onPressed,
      isNull,
    );

    final freezes = runtime.freezes;
    play();
    startAuthor();
    await tester.pump();
    expect(runtime.freezes, freezes);
    expect(runtime.authorStarts, 0);

    expect(await tester.binding.handleRequestAppExit(), AppExitResponse.cancel);
    expect(runtime.previews[0].closed, isFalse);
    expect(controller!.preflightAborts, 1);
    expect(controller!.closeRequests, 0);

    controller!.setBusy(false);
    await tester.pump();
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
          .onPressed,
      isNotNull,
    );
    expect(
      tester
          .widget<OutlinedButton>(
              find.widgetWithText(OutlinedButton, '启动 OpenCode 创作'))
          .onPressed,
      isNotNull,
    );

    expect(await tester.binding.handleRequestAppExit(), AppExitResponse.exit);
    expect(runtime.previews[0].closed, isTrue);
  });

  testWidgets('an A7 verify preflight blocks actions and window exit',
      (tester) async {
    final runtime = _Runtime();
    _A7Controller? controller;
    await tester.pumpWidget(
      _app(
        runtime,
        a7ControllerFactory: (version) => controller = _A7Controller(version),
        a7PanelBuilder: _fakeA7Panel,
      ),
    );
    await _accept(tester, runtime, 0, saveCandidate: true);
    expect(controller, isNotNull);

    controller!.setVerifyBusy(true);
    await tester.pump();
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '① 预览当前 App'))
          .onPressed,
      isNull,
    );
    expect(await tester.binding.handleRequestAppExit(), AppExitResponse.cancel);
    expect(runtime.previews[0].closed, isFalse);
    expect(controller!.preflightAborts, 1);
    expect(controller!.closeRequests, 0);

    controller!.setVerifyBusy(false);
    await tester.pump();
    expect(await tester.binding.handleRequestAppExit(), AppExitResponse.exit);
    expect(runtime.previews[0].closed, isTrue);
  });

  testWidgets('an active A7 write blocks back navigation until it returns',
      (tester) async {
    final runtime = _Runtime();
    _A7Controller? controller;
    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) => Scaffold(
            body: Center(
              child: TextButton(
                onPressed: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(
                    builder: (_) => LocalSdkWorkshopPage(
                      runtime: runtime,
                      modelBuilder: (_, __) => const SizedBox.expand(
                        key: Key('workshop-model'),
                      ),
                      a7DeploymentSupported: true,
                      a7ControllerFactory: (version) =>
                          controller = _A7Controller(version),
                      a7PanelBuilder: _fakeA7Panel,
                    ),
                  ),
                ),
                child: const Text('open workshop'),
              ),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('open workshop'));
    await tester.pumpAndSettle();
    await _accept(tester, runtime, 0, saveCandidate: true);
    expect(controller, isNotNull);

    controller!.setBusy(true);
    await tester.pump();
    await tester.pageBack();
    await tester.pump();
    expect(find.text('Crabit App 工坊'), findsOneWidget);
    expect(runtime.previews[0].closed, isFalse);

    controller!.setBusy(false);
    await tester.pump();
    await tester.pageBack();
    await tester.pumpAndSettle();
    expect(find.text('Crabit App 工坊'), findsNothing);
    expect(runtime.previews[0].closed, isTrue);
  });

  testWidgets(
      'reopening previews the newest saved build; history switches without rebuilding',
      (tester) async {
    final runtime = _Runtime();
    final newest = runtime.addSavedBuild(
      id: 'newest',
      appId: 'timer',
      digest: 'd' * 64,
      buildId: 'a' * 32,
      builtAt: DateTime(2026, 11, 23, 10, 5),
      preview: _Preview(),
    );
    final older = runtime.addSavedBuild(
      id: 'older',
      appId: 'reflex',
      digest: 'e' * 64,
      builtAt: DateTime(2026, 11, 22, 9, 30),
      preview: _Preview(),
    );
    final feeds = <WorkshopPreviewFeed>[];
    final controllers = <_A7Controller>[];
    await tester.pumpWidget(
      _app(
        runtime,
        onFeed: feeds.add,
        a7ControllerFactory: (version) {
          final controller = _A7Controller(version);
          controllers.add(controller);
          return controller;
        },
        a7PanelBuilder: _fakeA7Panel,
      ),
    );
    await tester.pumpAndSettle();

    expect(runtime.opened.map((build) => build.id), ['newest']);
    expect(runtime.previewFor(newest).closed, isFalse);
    runtime.previewFor(newest).render();
    await tester.pumpAndSettle();

    expect(find.text('正在试玩：${newest.label}'), findsOneWidget);
    expect(runtime.buildCalls, 0);
    expect(
      find.text('fake-a7-panel:${newest.label}:enabled'),
      findsOneWidget,
    );
    expect(controllers.single.version.directory.path, newest.directory.path);
    expect(feeds, isNotEmpty);
    final feed = feeds.last;

    // Collapsed by default; only the toggle is visible.
    final historyToggle = find.text('预览记录（2）');
    expect(historyToggle, findsOneWidget);
    expect(
      find.byKey(Key('workshop-history-${runtime.catalog[1].id}')),
      findsNothing,
    );
    await tester.ensureVisible(historyToggle);
    await tester.tap(historyToggle);
    await tester.pumpAndSettle();
    expect(find.text('timer'), findsOneWidget);
    expect(find.text('reflex'), findsOneWidget);
    expect(
      find.text('构建 aaaaaaaaaaaa · 2026-11-23 10:05 · 成功'),
      findsOneWidget,
    );
    expect(find.text('正在试玩'), findsOneWidget);

    final olderRow = find.byKey(
      Key('workshop-history-${runtime.catalog[1].id}'),
    );
    await tester.ensureVisible(olderRow);
    await tester.tap(olderRow);
    await tester.pump();
    expect(runtime.opened.map((build) => build.id), ['newest', 'older']);
    runtime.previewFor(older).render();
    await tester.pumpAndSettle();

    expect(find.text('正在试玩：${older.label}'), findsOneWidget);
    expect(runtime.buildCalls, 0);
    expect(runtime.previewFor(newest).closed, isTrue);
    expect(
      runtime.released.map((version) => version.directory.path),
      [newest.directory.path],
    );
    expect(feeds.last, same(feed));
    expect(
      find.text('fake-a7-panel:${older.label}:enabled'),
      findsOneWidget,
    );
    expect(controllers.last.version.directory.path, older.directory.path);
  });

  testWidgets('a delayed history load cannot override a manual draft build',
      (tester) async {
    final runtime = _Runtime()..listBuildsGate = Completer<void>();
    final saved = runtime.addSavedBuild(
      id: 'saved',
      appId: 'timer',
      digest: 'd' * 64,
      preview: _Preview(),
    );
    await tester.pumpWidget(_app(runtime));
    await tester.pump();

    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    runtime.previews.first.render();
    runtime.builds.first.complete();
    await tester.pumpAndSettle();
    expect(find.text('正在试玩：${runtime.versions.first.label}'), findsOneWidget);

    runtime.listBuildsGate!.complete();
    await tester.pumpAndSettle();
    expect(runtime.opened, isEmpty);
    expect(find.text('正在试玩：${runtime.versions.first.label}'), findsOneWidget);
    expect(find.text('正在试玩：${saved.label}'), findsNothing);

    // The catalog itself still arrives for an explicit choice later.
    expect(find.text('预览记录（1）'), findsOneWidget);
  });

  testWidgets('a failed build needs an explicit history choice before flashing',
      (tester) async {
    final runtime = _Runtime();
    final controllers = <_A7Controller>[];
    await tester.pumpWidget(
      _app(
        runtime,
        a7ControllerFactory: (version) {
          final controller = _A7Controller(version);
          controllers.add(controller);
          return controller;
        },
        a7PanelBuilder: _fakeA7Panel,
      ),
    );
    await tester.pumpAndSettle();
    // The page starts without a catalog; this saved release appears in the
    // refresh after the first successful manual build.
    final saved = runtime.addSavedBuild(
      id: 'saved-a',
      appId: 'timer',
      digest: 'a' * 64,
      preview: _Preview(),
    );
    await _accept(tester, runtime, 0, saveCandidate: true);
    expect(
      find.text('fake-a7-panel:${runtime.versions[0].label}:enabled'),
      findsOneWidget,
    );

    final play = find.text('① 预览当前 App');
    await tester.ensureVisible(play);
    await tester.tap(play);
    await tester.pump();
    runtime.previews[1].render();
    runtime.builds[1].completeError(StateError('target-only error'));
    await tester.pumpAndSettle();

    expect(find.text('正在试玩：${runtime.versions[0].label}'), findsOneWidget);
    expect(find.textContaining('target-only error'), findsOneWidget);
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);
    expect(runtime.buildCalls, 2);

    final historyToggle = find.text('预览记录（1）');
    await tester.ensureVisible(historyToggle);
    await tester.tap(historyToggle);
    await tester.pumpAndSettle();
    final savedRow = find.byKey(
      Key('workshop-history-${runtime.catalog.single.id}'),
    );
    expect(savedRow, findsOneWidget);
    await tester.ensureVisible(savedRow);
    await tester.tap(savedRow);
    await tester.pump();
    runtime.previewFor(saved).render();
    await tester.pumpAndSettle();

    expect(runtime.buildCalls, 2);
    expect(
      find.text('fake-a7-panel:${saved.label}:enabled'),
      findsOneWidget,
    );
    expect(controllers.last.version.directory.path, saved.directory.path);
  });

  testWidgets('a failed history restore never falls back to an older build',
      (tester) async {
    final runtime = _Runtime();
    final newest = runtime.addSavedBuild(
      id: 'newest',
      appId: 'timer',
      digest: 'd' * 64,
      preview: _Preview(),
    );
    final older = runtime.addSavedBuild(
      id: 'older',
      appId: 'reflex',
      digest: 'e' * 64,
      preview: _Preview(),
    );
    await tester.pumpWidget(
      _app(runtime, a7PanelBuilder: _fakeA7Panel),
    );
    await tester.pumpAndSettle();
    runtime.previewFor(newest).render();
    await tester.pumpAndSettle();
    expect(
      find.text('fake-a7-panel:${newest.label}:enabled'),
      findsOneWidget,
    );

    runtime.openBuildError = StateError('restore failed');
    final historyToggle = find.text('预览记录（2）');
    await tester.ensureVisible(historyToggle);
    await tester.tap(historyToggle);
    await tester.pumpAndSettle();
    final olderRow = find.byKey(
      Key('workshop-history-${runtime.catalog[1].id}'),
    );
    await tester.ensureVisible(olderRow);
    await tester.tap(olderRow);
    await tester.pumpAndSettle();

    expect(runtime.opened.map((build) => build.id), ['newest', 'older']);
    expect(find.text('正在试玩：${newest.label}'), findsOneWidget);
    expect(find.textContaining('restore failed'), findsOneWidget);
    expect(find.byKey(const Key('fake-a7-panel')), findsNothing);
    expect(runtime.released, isEmpty);

    runtime.openBuildError = null;
    await tester.ensureVisible(olderRow);
    await tester.tap(olderRow);
    await tester.pump();
    runtime.previewFor(older).render();
    await tester.pumpAndSettle();
    expect(find.text('正在试玩：${older.label}'), findsOneWidget);
    expect(
      find.text('fake-a7-panel:${older.label}:enabled'),
      findsOneWidget,
    );
    expect(
      runtime.released.map((version) => version.directory.path),
      [newest.directory.path],
    );
  });

  testWidgets('a catalog refresh failure keeps the verified build result',
      (tester) async {
    final runtime = _Runtime()
      ..listBuildsError = StateError('catalog unavailable');
    await tester.pumpWidget(
      _app(runtime, a7PanelBuilder: _fakeA7Panel),
    );
    await tester.pumpAndSettle();
    final historyToggle = find.text('预览记录（0）');
    await tester.ensureVisible(historyToggle);
    await tester.tap(historyToggle);
    await tester.pumpAndSettle();
    expect(find.textContaining('预览记录加载失败'), findsOneWidget);

    await _accept(tester, runtime, 0, saveCandidate: true);
    expect(find.text('正在试玩：${runtime.versions[0].label}'), findsOneWidget);
    expect(
      find.text('fake-a7-panel:${runtime.versions[0].label}:enabled'),
      findsOneWidget,
    );
    expect(find.textContaining('预览记录加载失败'), findsOneWidget);
  });

  testWidgets('OS exit waits for an in-flight saved-build selection',
      (tester) async {
    final runtime = _Runtime();
    final saved = runtime.addSavedBuild(
      id: 'saved',
      appId: 'timer',
      digest: 'd' * 64,
      preview: _Preview(),
    );
    runtime.openBuildGate = Completer<void>();
    await tester.pumpWidget(_app(runtime));
    await tester.pump();
    await tester.pump();
    expect(runtime.opened.map((build) => build.id), ['saved']);

    AppExitResponse? response;
    final request = tester.binding.handleRequestAppExit().then((result) {
      response = result;
    });
    await tester.pump();
    expect(response, isNull);
    expect(runtime.previewFor(saved).closed, isFalse);
    expect(runtime.released, isEmpty);

    runtime.openBuildGate!.complete();
    await request;
    expect(response, AppExitResponse.exit);
    expect(runtime.previewFor(saved).closed, isFalse);
    expect(
      runtime.released.map((version) => version.directory.path),
      [saved.directory.path],
    );
  });

  testWidgets('an OpenCode preview call drives the pane and returns an image',
      (tester) async {
    final runtime = _Runtime();
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    final handler = runtime.author.toolHandler;
    expect(handler, isNotNull);

    runtime.previews[0].render();
    final result = await tester.runAsync(() => handler!('preview', {}));
    expect(result, isNotNull);
    expect(result!.first['type'], 'text');
    expect(result.first['text'], contains('模拟预览'));
    expect(result.last['type'], 'image');
    expect(result.last['mimeType'], 'image/png');
    expect(result.last['data'], isNotEmpty);
    await tester.pump();
    expect(find.textContaining('模拟预览'), findsWidgets);
    expect(runtime.previews[0].closed, isFalse);
  });

  testWidgets('the OpenCode flash tool writes the planned cores',
      (tester) async {
    final runtime = _Runtime();
    runtime.planSteps = [
      {'role': 'app', 'action': 'write', 'app_id': 'timer'},
    ];
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    final handler = runtime.author.toolHandler!;

    final result = await tester.runAsync(
      () => handler('flash', {'tag': 'v0.3.0'}),
    );
    expect(result, isNotNull);
    expect(result!.first['text'], contains('已写入 v0.3.0'));
    expect(result.last['text'], contains('回读'));
    expect(runtime.planCalls, 1);
    expect(runtime.fwStages, 1);
    expect(runtime.fwFlashes, 1);
    expect(runtime.a7Serials, ['208F398D4834']);
    await tester.pumpAndSettle();
    expect(find.textContaining('OpenCode 烧录完成'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('the OpenCode flash tool writes nothing when the watch matches',
      (tester) async {
    final runtime = _Runtime();
    runtime.planOverride = {
      'ok': true,
      'tag': 'v0.3.0',
      'version': '0.3.0',
      'layout_id': 3,
      'device': {
        'status': 'ok',
        'serial': 'ABC123',
        'scheme': 'a7',
        'layout_id': 3,
        'build': '0' * 32,
      },
      'steps': [
        {'role': 'app', 'action': 'skip', 'reason': '手表当前运行的就是这个版本。'},
      ],
      'warnings': const <String>[],
      'up_to_date': true,
    };
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    final handler = runtime.author.toolHandler!;

    final result = await tester.runAsync(
      () => handler('flash', {'tag': 'v0.3.0'}),
    );
    expect(result!.first['text'], contains('不需要写入'));
    expect(runtime.fwStages, 0);
    expect(runtime.fwFlashes, 0);
    expect(runtime.fwBw16Flashes, 0);
  });

  testWidgets('the OpenCode flash tool pins both writers to the planned watch',
      (tester) async {
    final runtime = _Runtime()
      ..planSteps = [
        {'role': 'app', 'action': 'write'},
        {'role': 'bw16', 'action': 'write'},
      ];
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    await tester.runAsync(
      () => runtime.author.toolHandler!('flash', {'tag': 'v0.3.0'}),
    );
    expect(runtime.a7Serials, ['208F398D4834']);
    expect(runtime.bw16Serials, ['208F398D4834']);
    expect(runtime.stageDigests, ['b' * 64, 'b' * 64]);
  });

  for (final serial in [null, '', '208f398d4834', '208F398D4834\n', 123]) {
    testWidgets('the OpenCode flash tool rejects invalid plan serial $serial',
        (tester) async {
      final runtime = _Runtime()
        ..planOverride = {
          'ok': true,
          'device': {'serial': serial},
          'steps': [
            {'role': 'app', 'action': 'write'},
            {'role': 'bw16', 'action': 'write'},
          ],
        };
      await tester.pumpWidget(_app(runtime));
      await tester.tap(find.text('启动 OpenCode 创作'));
      await tester.pumpAndSettle();
      await expectLater(
        runtime.author.toolHandler!('flash', {'tag': 'v0.3.0'}),
        throwsA(isA<StateError>()),
      );
      expect(runtime.fwStages, 0);
      expect(runtime.fwFlashes, 0);
      expect(runtime.fwBw16Flashes, 0);
    });
  }

  testWidgets('a local tag without its folder is refused before planning',
      (tester) async {
    final runtime = _Runtime();
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    final handler = runtime.author.toolHandler!;

    await expectLater(
      handler('flash', {'tag': 'local-0.3.0-local.5'}),
      throwsA(isA<StateError>()),
    );
    expect(runtime.planCalls, 0);
  });

  for (final needsRecovery in [false, true]) {
    testWidgets(
        'the OpenCode flash tool stops before staging when '
        '${needsRecovery ? 'whole-chip recovery is required' : 'the plan is blocked'}',
        (tester) async {
      final runtime = _Runtime();
      runtime.planOverride = {
        'ok': false,
        'needs_full_flash': needsRecovery,
        'blocked': 'release rejected',
        'steps': [
          {'role': 'app', 'action': 'write'},
          {'role': 'bw16', 'action': 'write'},
        ],
      };
      await tester.pumpWidget(_app(runtime));
      await tester.tap(find.text('启动 OpenCode 创作'));
      await tester.pumpAndSettle();
      final handler = runtime.author.toolHandler!;

      final result = await tester.runAsync(
        () => handler('flash', {'tag': 'v0.3.0'}),
      );
      expect(result!.first['text'], contains('没有写入'));
      expect(result.first['text'],
          contains(needsRecovery ? '不是 A7' : 'release rejected'));
      expect(runtime.planCalls, 1);
      expect(runtime.fwStages, 0);
      expect(runtime.fwFlashes, 0);
      expect(runtime.fwBw16Flashes, 0);
    });
  }

  testWidgets('an unsupported OpenCode tool call is rejected', (tester) async {
    final runtime = _Runtime();
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    final handler = runtime.author.toolHandler!;

    await expectLater(
      handler('publish', {
        'actions': ['OK']
      }),
      throwsA(isA<StateError>()),
    );
    expect(runtime.freezes, 0);
  });

  testWidgets('the workshop names the three user steps in plain language',
      (tester) async {
    await tester.pumpWidget(_app(_Runtime()));
    await tester.pumpAndSettle();
    expect(
      find.text('第 1 步 · 看界面　　第 2 步 · 打包　　第 3 步 · 烧到手表'),
      findsOneWidget,
    );
    expect(find.text('① 预览当前 App'), findsOneWidget);
    expect(find.text('② 打包两块芯片的固件'), findsOneWidget);
    expect(find.text('其他固件版本'), findsOneWidget);
    expect(
      find.textContaining('不会改动手表'),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('the firmware library lists published versions', (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(
      const WorkshopFirmwareRelease(
        tag: 'v0.3.0',
        version: '0.3.0',
        channel: 'preview',
        flashScheme: 'a7',
        layout: 'stm32-a7-three-page-v3',
        layoutId: 3,
        prerelease: true,
        publishedAt: null,
        artifacts: [
          WorkshopFirmwareArtifact(
            role: 'app',
            target: 'stm32-watch-a7',
            file: 'stm32-app.elf',
          ),
        ],
      ),
    );
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();

    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    // Nothing is fetched until the section is opened, so no count is claimed.
    expect(find.text('其他固件版本'), findsOneWidget);
    await tester.tap(toggle);
    await tester.pumpAndSettle();

    expect(runtime.firmwareCalls, 1);
    expect(find.byKey(const Key('workshop-firmware-v0.3.0')), findsOneWidget);
    expect(find.text('0.3.0'), findsOneWidget);
    expect(find.textContaining('v0.3.0 · preview · 固件布局 3'), findsOneWidget);
    expect(find.text('主控 App'), findsOneWidget);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    expect(find.text('其他固件版本（1）'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'the firmware library reads the host catalogue without build init',
      (tester) async {
    final runtime = _Runtime()
      ..initializeError =
          StateError('工坊需要 Windows、WSL、仓库路径、Dart 路径和固定的 SDK 镜像 ID。');
    runtime.firmware.add(_appRelease());
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final initialCalls = runtime.initializeCalls;

    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();

    expect(runtime.initializeCalls, initialCalls,
        reason: 'the read-only catalogue must not need the WSL/Docker runtime');
    expect(runtime.firmwareCalls, 1);
    expect(find.byKey(const Key('workshop-firmware-v0.3.0')), findsOneWidget);
    expect(find.textContaining('版本列表读取失败'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('a non-A7 watch prompts for a manual DFU full flash',
      (tester) async {
    final runtime = _Runtime();
    runtime.probeResult = const {
      'status': 'ok',
      'serial': 'ABC123',
      'scheme': 'stock',
      'layout_id': 1,
      'build': 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
    };
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();

    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();

    expect(runtime.fullImages, 1);
    expect(find.text('这块表需要手动进入 DFU 后整板重刷'), findsOneWidget);
    expect(find.textContaining('会清空手表里的设置'), findsOneWidget);
    expect(find.textContaining('按住手表的 DFU/BOOT 键'), findsOneWidget);

    await tester.tap(find.text('我已进入 DFU，开始整板烧录'));
    await tester.pumpAndSettle();

    expect(runtime.fullFlashes, 1);
    expect(find.textContaining('整板烧录完成'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('an already full-flashed stock watch is not prompted again',
      (tester) async {
    final runtime = _Runtime();
    runtime.probeResult = const {
      'status': 'ok',
      'serial': 'ABC123',
      'scheme': 'stock',
      'layout_id': 1,
      'build': 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
    };
    runtime.fullImageResult = {
      'available': true,
      'source': 'first-flash',
      'label': '本机 first-flash 整机镜像',
      'sha256': 'c' * 64,
      'bytes': 1024,
      'last_flashed_at': '20261125T000000Z',
    };
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();

    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();

    expect(find.text('这块表需要手动进入 DFU 后整板重刷'), findsNothing);
    expect(find.textContaining('整板烧录过同一镜像'), findsOneWidget);
    expect(runtime.fullFlashes, 0);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'a release flashes through the guarded A7 path after confirmation',
      (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(
      const WorkshopFirmwareRelease(
        tag: 'v0.3.0',
        version: '0.3.0',
        channel: 'preview',
        flashScheme: 'a7',
        layout: 'stm32-a7-three-page-v3',
        layoutId: 3,
        prerelease: true,
        publishedAt: null,
        artifacts: [
          WorkshopFirmwareArtifact(
            role: 'app',
            target: 'stm32-watch-a7',
            file: 'stm32-app.elf',
            buildId: '00000000000000000000000000000000',
          ),
        ],
      ),
    );
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();

    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();

    runtime.planSteps = [
      {
        'role': 'app',
        'action': 'write',
        'scheme': 'a7',
        'app_id': 'timer',
        'build_id': '0' * 32,
      },
    ];
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();
    expect(find.text('烧录到手表 · 0.3.0'), findsOneWidget);
    expect(find.textContaining('208F398D4834'), findsOneWidget);
    expect(find.textContaining('主控 App（timer）'), findsOneWidget);
    expect(find.text('版本清单 SHA-256（规范化）：'), findsOneWidget);
    final digest = tester.widget<SelectableText>(
      find.byKey(const Key('workshop-firmware-manifest-sha256')),
    );
    expect(digest.data, 'b' * 64);

    await tester.tap(find.widgetWithText(FilledButton, '开始烧录'));
    await tester.pumpAndSettle();
    expect(runtime.planCalls, 1);
    expect(runtime.fwStages, 1);
    expect(runtime.fwFlashes, 1);
    expect(find.textContaining('烧录完成：0.3.0'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('a local bundle path replaces the GitHub catalogue',
      (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(
      const WorkshopFirmwareRelease(
        tag: 'local-0.3.0-local.1',
        version: '0.3.0-local.1',
        channel: 'dev',
        flashScheme: 'a7',
        layout: 'stm32-a7-three-page-v3',
        layoutId: 3,
        prerelease: true,
        publishedAt: null,
        artifacts: [
          WorkshopFirmwareArtifact(
            role: 'app',
            target: 'stm32-watch-a7',
            file: 'stm32-app.elf',
          ),
        ],
      ),
    );
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();

    final field = find.byKey(const Key('workshop-firmware-local'));
    await tester.ensureVisible(field);
    await tester.enterText(field, '/mnt/c/build/releases/0.3.0-local.1');
    await tester.tap(find.byKey(const Key('workshop-firmware-local-load')));
    await tester.pumpAndSettle();

    expect(
        runtime.firmwareLocalPaths.last, '/mnt/c/build/releases/0.3.0-local.1');
    expect(
      find.byKey(const Key('workshop-firmware-local-0.3.0-local.1')),
      findsOneWidget,
    );
    expect(find.textContaining('本地'), findsWidgets);
    expect(tester.takeException(), isNull);
  });

  testWidgets('a blocked plan writes nothing and names the reason',
      (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(_appRelease());
    runtime.planOverride = {
      'ok': false,
      'device': {'status': 'unknown'},
      'steps': [
        {'role': 'app', 'action': 'blocked', 'reason': '无法读取设备身份。'},
      ],
      'blocked': '无法读取设备身份。',
    };
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();

    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();

    expect(runtime.fwStages, 0);
    expect(runtime.fwFlashes, 0);
    expect(find.textContaining('不写入'), findsOneWidget);
    expect(find.textContaining('无法读取设备身份'), findsOneWidget);
  });

  testWidgets('a release with missing plan identity does not stage or write',
      (tester) async {
    final runtime = _Runtime()
      ..firmware.add(_appRelease())
      ..planOverride = {
        'ok': true,
        'device': <String, dynamic>{},
        'manifest_sha256': 'b' * 64,
        'steps': [
          {'role': 'app', 'action': 'write'},
          {'role': 'bw16', 'action': 'write'},
        ],
      };
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(FilledButton, '开始烧录'));
    await tester.pumpAndSettle();
    expect(find.textContaining('手表身份无效'), findsOneWidget);
    expect(runtime.fwStages, 0);
    expect(runtime.fwFlashes, 0);
    expect(runtime.fwBw16Flashes, 0);
  });

  for (final digest in [null, '', 'B' * 64, 'b' * 63, 42]) {
    testWidgets('the OpenCode flash tool rejects invalid manifest digest $digest',
        (tester) async {
      final runtime = _Runtime()
        ..planOverride = {
          'ok': true,
          'device': {'serial': '208F398D4834'},
          'manifest_sha256': digest,
          'steps': [
            {'role': 'app', 'action': 'write'},
            {'role': 'bw16', 'action': 'write'},
          ],
        };
      await tester.pumpWidget(_app(runtime));
      await tester.tap(find.text('启动 OpenCode 创作'));
      await tester.pumpAndSettle();
      await expectLater(
        runtime.author.toolHandler!('flash', {'tag': 'v0.3.0'}),
        throwsA(isA<StateError>()),
      );
      expect(runtime.fwStages, 0);
      expect(runtime.fwFlashes, 0);
      expect(runtime.fwBw16Flashes, 0);
    });
  }

  testWidgets('the OpenCode flash tool aborts all writes on a stage mismatch',
      (tester) async {
    final runtime = _Runtime()
      ..rejectStageRole = 'bw16'
      ..planSteps = [
        {'role': 'app', 'action': 'write'},
        {'role': 'bw16', 'action': 'write'},
      ];
    await tester.pumpWidget(_app(runtime));
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();
    await expectLater(
      runtime.author.toolHandler!('flash', {'tag': 'v0.3.0'}),
      throwsA(isA<StateError>()),
    );
    expect(runtime.stageDigests, ['b' * 64, 'b' * 64]);
    expect(runtime.fwFlashes, 0);
    expect(runtime.fwBw16Flashes, 0);
  });

  testWidgets('a release with missing manifest digest does not stage or write',
      (tester) async {
    final runtime = _Runtime()
      ..firmware.add(_appRelease())
      ..planOverride = {
        'ok': true,
        'device': {'serial': '208F398D4834'},
        'steps': [
          {'role': 'app', 'action': 'write'},
        ],
      };
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();
    expect(find.textContaining('版本清单摘要无效'), findsOneWidget);
    expect(find.widgetWithText(FilledButton, '开始烧录'), findsNothing);
    expect(runtime.fwStages, 0);
    expect(runtime.fwFlashes, 0);
    expect(runtime.fwBw16Flashes, 0);
  });

  testWidgets('a forced BW16 manifest mismatch prevents every write',
      (tester) async {
    final runtime = _Runtime()
      ..firmware.add(_appRelease())
      ..rejectStageRole = 'bw16'
      ..planSteps = [
        {'role': 'app', 'action': 'write'},
        {'role': 'bw16', 'action': 'skip', 'reason': '已写入'},
      ];
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('workshop-force-bw16')));
    await tester.pumpAndSettle();
    expect(
      tester
          .widget<SelectableText>(
            find.byKey(const Key('workshop-firmware-manifest-sha256')),
          )
          .data,
      'b' * 64,
    );
    await tester.tap(find.widgetWithText(FilledButton, '开始烧录'));
    await tester.pumpAndSettle();
    expect(find.textContaining('版本清单已变化'), findsOneWidget);
    expect(runtime.stageDigests, ['b' * 64, 'b' * 64]);
    expect(runtime.fwFlashes, 0);
    expect(runtime.fwBw16Flashes, 0);
  });

  testWidgets('one plan can write the App and the BW16 pair in order',
      (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(_appRelease());
    runtime.planSteps = [
      {'role': 'app', 'action': 'write', 'app_id': 'timer'},
      {'role': 'bw16', 'action': 'write', 'pair': 'bw16-1'},
    ];
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();
    expect(find.textContaining('蓝牙芯片（BW16）'), findsOneWidget);

    await tester.tap(find.widgetWithText(FilledButton, '开始烧录'));
    await tester.pumpAndSettle();
    expect(runtime.fwStages, 2);
    expect(runtime.fwFlashes, 1);
    expect(runtime.fwBw16Flashes, 1);
    expect(runtime.a7Serials, ['208F398D4834']);
    expect(runtime.bw16Serials, ['208F398D4834']);
    expect(find.textContaining('BW16 /tmp/bw16.jsonl'), findsOneWidget);
  });

  testWidgets('a plan that only needs the App skips the BW16 pair',
      (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(_appRelease());
    runtime.planSteps = [
      {'role': 'app', 'action': 'write', 'app_id': 'timer'},
      {
        'role': 'bw16',
        'action': 'skip',
        'pair': 'bw16-1',
        'reason': '本机写入记录显示蓝牙芯片已是这套（20261125T035749Z）。',
      },
    ];
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();

    expect(find.textContaining('本机写入记录'), findsOneWidget);
    expect(find.byKey(const Key('workshop-force-bw16')), findsOneWidget);
    await tester.tap(find.widgetWithText(FilledButton, '开始烧录'));
    await tester.pumpAndSettle();

    expect(runtime.fwStages, 1);
    expect(runtime.fwFlashes, 1);
    expect(runtime.fwBw16Flashes, 0);
    expect(find.textContaining('蓝牙芯片没有重写'), findsOneWidget);
  });

  testWidgets('the skipped BW16 pair can be forced back on', (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(_appRelease());
    runtime.planSteps = [
      {'role': 'app', 'action': 'write', 'app_id': 'timer'},
      {
        'role': 'bw16',
        'action': 'skip',
        'pair': 'bw16-1',
        'reason': '本机写入记录显示蓝牙芯片已是这套。',
      },
    ];
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('workshop-force-bw16')));
    await tester.pumpAndSettle();
    expect(find.textContaining('本机写入记录'), findsNothing);
    await tester.tap(find.widgetWithText(FilledButton, '开始烧录'));
    await tester.pumpAndSettle();

    expect(runtime.fwStages, 2);
    expect(runtime.fwFlashes, 1);
    expect(runtime.fwBw16Flashes, 1);
    expect(runtime.bw16Serials, ['208F398D4834']);
    expect(find.textContaining('蓝牙芯片没有重写'), findsNothing);
  });

  testWidgets('an up-to-date release writes nothing and says so',
      (tester) async {
    final runtime = _Runtime();
    runtime.firmware.add(_appRelease());
    runtime.planOverride = {
      'ok': true,
      'tag': 'v0.3.0',
      'version': '0.3.0',
      'layout_id': 3,
      'device': {
        'status': 'ok',
        'serial': 'ABC123',
        'scheme': 'a7',
        'layout_id': 3,
        'build': '0' * 32,
      },
      'steps': [
        {'role': 'app', 'action': 'skip', 'reason': '手表当前运行的就是这个版本。'},
      ],
      'warnings': const <String>[],
      'up_to_date': true,
    };
    await tester.pumpWidget(_app(runtime));
    await tester.pumpAndSettle();
    final toggle = find.byKey(const Key('workshop-firmware-toggle'));
    await tester.ensureVisible(toggle);
    await tester.tap(toggle);
    await tester.pumpAndSettle();
    final flash = find.byKey(const Key('workshop-firmware-flash-v0.3.0'));
    await tester.ensureVisible(flash);
    await tester.tap(flash);
    await tester.pumpAndSettle();

    expect(find.textContaining('不需要重写'), findsOneWidget);
    expect(find.text('将按顺序写入：'), findsNothing);
    expect(runtime.fwStages, 0);
    expect(runtime.fwFlashes, 0);
  });
}
