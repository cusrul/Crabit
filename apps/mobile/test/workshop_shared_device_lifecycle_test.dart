import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/scripts/usb_script.dart';
import 'package:crabit_watch_app/core/scripts/usb_script_repository.dart';
import 'package:crabit_watch_app/core/scripts/workshop_client_identity.dart';
import 'package:crabit_watch_app/core/scripts/workshop_script_link.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/remote_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/windows_lan_workshop.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_device_client.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_device_panel.dart';

class _UnusedLauncher extends Fake implements LanWorkshopLauncher {}

class _SwitchOwnerLan extends LanWorkshopController {
  _SwitchOwnerLan() : super(launcher: _UnusedLauncher());

  int ensures = 0;
  String ownerToken = 'owner-token-0123456789abcdef';

  @override
  bool get singleOwner => true;

  @override
  bool get authorWebAvailable => true;

  @override
  Uri? get localApi => Uri.parse('http://127.0.0.1:8770/');

  @override
  String? get localToken => ownerToken;

  @override
  Future<void> ensureOwner() async => ensures++;
}

class _FakeExecutor implements WorkshopSharedDeviceExecutor {
  _BlockingPreparation? lastPreparation;
  String summary = '测试写入';
  Completer<void>? prepareGate;
  int prepares = 0;
  int writes = 0;
  int discards = 0;
  Object? discardError;

  @override
  String get clientName => '测试电脑';

  @override
  String get platform => 'windows';

  @override
  Future<WorkshopDeviceSnapshot> inspect() async => WorkshopDeviceSnapshot(
        state: 'absent',
        checkedAt: DateTime.now(),
        detail: '测试环境没有连接手表。',
      );

  @override
  Future<WorkshopFlashPreparation> prepare(
    WorkshopFlashTask task,
    Uint8List bundle,
  ) async {
    prepares++;
    await prepareGate?.future;
    final preparation = _BlockingPreparation(this, summary: summary);
    lastPreparation = preparation;
    return preparation;
  }
}

class _BlockingPreparation implements WorkshopFlashPreparation {
  _BlockingPreparation(this.executor, {this.summary = '测试写入'});

  final _FakeExecutor executor;
  final _done = Completer<void>();
  @override
  final String summary;

  @override
  String get deviceSerial => 'ABC123';

  void finish() {
    if (!_done.isCompleted) _done.complete();
  }

  @override
  Future<WorkshopFlashOutcome> write() async {
    executor.writes++;
    await _done.future;
    return const WorkshopFlashOutcome(succeeded: true, detail: '测试写入完成');
  }

  @override
  Future<void> discard() async {
    executor.discards++;
    final error = executor.discardError;
    if (error != null) throw error;
  }
}

class _MinimalRuntime extends Fake implements WorkshopRuntime {}

class _SharedRuntime extends _OwnedRuntime
    implements WorkshopAuthorWebCapability {
  @override
  bool get authorWebAvailable => true;
}

class _FailingStopLan extends LanWorkshopController {
  _FailingStopLan() : super(launcher: _UnusedLauncher());

  @override
  Future<void> stopOwnerForShutdown() async =>
      throw StateError('owner stop failed');
}

class _PanelApi implements WorkshopSharedDevicePanelApi {
  bool disposed = false;

  @override
  void dispose() => disposed = true;

  @override
  Future<Map<String, dynamic>> clients() async =>
      {'ok': true, 'clients': <Object>[]};

  @override
  Future<Map<String, dynamic>> releases() async =>
      {'ok': true, 'releases': <Object>[]};

  @override
  Future<Map<String, dynamic>> tasks() async =>
      {'ok': true, 'tasks': <Object>[]};

  @override
  Future<Map<String, dynamic>> requestCheck() async => {'ok': true};

  @override
  Future<Map<String, dynamic>> requestFlash({
    required String tag,
    String? clientId,
    String? deviceSerial,
  }) async =>
      {'ok': true};
}

class _OwnedRuntime extends Fake
    implements WorkshopRuntime, WorkshopRuntimeResource {
  bool disposed = false;
  bool failInitialize = false;
  Completer<void>? initializeGate;

  @override
  Future<void> initialize() async {
    await initializeGate?.future;
    if (failInitialize) throw StateError('initialize failed');
  }

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async => const [];

  @override
  void dispose() => disposed = true;
}

class _EmptyScriptRepository implements UsbScriptRepository {
  @override
  Future<List<UsbScript>> load() async => const [];

  @override
  Future<void> save(UsbScript script) async {}

  @override
  Future<void> delete(String id) async {}

  @override
  Future<UsbScriptRemoteResult> applyRemote(UsbScriptRemoteEdit edit) async =>
      const UsbScriptRemoteResult(
        status: UsbScriptRemoteStatus.applied,
        revision: 1,
        bodySha256: '',
      );
}

class _PageApi implements WorkshopSharedDeviceApi {
  final Map<String, String> clients = {};
  int registers = 0;
  String? lastCurrentSecret;
  String? lastClientId;
  bool closed = false;
  int closeCalls = 0;
  int bundles = 0;
  int accepts = 0;
  Completer<void>? bundleGate;
  List<Map<String, dynamic>> queuedTasks = [];
  final List<String> reports = [];

  String _nextSecret() => 'client-secret-${'x' * 24}-$registers';

  @override
  void close() {
    closeCalls++;
    closed = true;
  }

  @override
  Future<Map<String, dynamic>> register({
    required String clientId,
    required String name,
    required String platform,
    required String appVersion,
    String? currentSecret,
  }) async {
    registers++;
    lastCurrentSecret = currentSecret;
    final existing = clients[clientId];
    if (existing != null && currentSecret != existing) {
      throw const WorkshopApiException(409, 'client_id is already registered');
    }
    final secret = _nextSecret();
    clients[clientId] = secret;
    lastClientId = clientId;
    return {'ok': true, 'client_id': clientId, 'client_secret': secret};
  }

  void _check(String clientId, String secret) {
    if (clients[clientId] != secret) {
      throw const WorkshopApiException(403, 'client credentials are invalid');
    }
  }

  @override
  Future<void> heartbeat({
    required String clientId,
    required String secret,
    required WorkshopDeviceSnapshot device,
  }) async {
    _check(clientId, secret);
  }

  @override
  Future<List<Map<String, dynamic>>> tasks({
    required String clientId,
    required String secret,
  }) async {
    _check(clientId, secret);
    return List<Map<String, dynamic>>.of(queuedTasks);
  }

  @override
  Future<Uint8List> taskBundle({
    required String clientId,
    required String secret,
    required String taskId,
    required int maxBytes,
  }) async {
    bundles++;
    await bundleGate?.future;
    return Uint8List.fromList([1, 2, 3]);
  }

  @override
  Future<void> accept({
    required String clientId,
    required String secret,
    required String taskId,
    required String deviceSerial,
    required String manifestSha256,
  }) async {
    accepts++;
  }

  @override
  Future<void> reject({
    required String clientId,
    required String secret,
    required String taskId,
    required String detail,
  }) async {}

  @override
  Future<void> report({
    required String clientId,
    required String secret,
    required String taskId,
    required String status,
    required String detail,
    String? readback,
  }) async {
    reports.add(status);
  }
}

class _LifecycleServer {
  _LifecycleServer._(this.server);

  final HttpServer server;
  final Map<String, String> clients = {};
  final List<String?> registerHeaders = [];
  int registers = 0;
  int heartbeats = 0;
  int heartbeatRejects = 0;
  int rejectsRemaining = 0;
  String? lastRegisterHeader;

  String get origin => 'http://127.0.0.1:${server.port}/';

  static Future<_LifecycleServer> start() async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final value = _LifecycleServer._(server);
    server.listen(value._handle);
    return value;
  }

  String _nextSecret() =>
      'device-secret-${registers.toString().padLeft(20, '0')}';

  static String? _secret(String? header, String clientId) {
    if (header == null) return null;
    final dot = header.indexOf('.');
    if (dot <= 0 || header.substring(0, dot) != clientId) return null;
    return header.substring(dot + 1);
  }

  bool _authorized(String? header) {
    if (header == null) return false;
    final dot = header.indexOf('.');
    if (dot <= 0) return false;
    return clients[header.substring(0, dot)] == header.substring(dot + 1);
  }

  Future<void> _handle(HttpRequest request) async {
    final body = await utf8.decoder.bind(request).join();
    final header = request.headers.value('x-crabit-client');
    final path = request.uri.path;
    if (path == '/api/clients/register' && request.method == 'POST') {
      final value = jsonDecode(body) as Map<String, dynamic>;
      final clientId = value['client_id'] as String;
      final supplied = _secret(header, clientId);
      lastRegisterHeader = header;
      registerHeaders.add(header);
      registers++;
      final existing = clients[clientId];
      if (existing != null && supplied != existing) {
        await _reply(request, 409, {'ok': false, 'error': 'conflict'});
        return;
      }
      final secret = _nextSecret();
      clients[clientId] = secret;
      await _reply(request, 200, {
        'ok': true,
        'client_id': clientId,
        'client_secret': secret,
      });
      return;
    }
    if (path == '/api/clients/heartbeat' && request.method == 'POST') {
      if (rejectsRemaining > 0) {
        rejectsRemaining--;
        heartbeatRejects++;
        await _reply(request, 403, {'ok': false, 'error': 'retry'});
        return;
      }
      if (!_authorized(header)) {
        await _reply(request, 403, {'ok': false, 'error': 'unauthorized'});
        return;
      }
      heartbeats++;
      await _reply(request, 200, {'ok': true});
      return;
    }
    if (path == '/api/clients/tasks' && request.method == 'GET') {
      if (!_authorized(header)) {
        await _reply(request, 403, {'ok': false, 'error': 'unauthorized'});
        return;
      }
      await _reply(request, 200, {'ok': true, 'tasks': <Object>[]});
      return;
    }
    await _reply(request, 404, {'ok': false, 'error': 'not found'});
  }

  Future<void> _reply(
    HttpRequest request,
    int status,
    Map<String, Object?> value,
  ) async {
    request.response.statusCode = status;
    request.response.headers.contentType = ContentType.json;
    request.response.write(jsonEncode(value));
    await request.response.close();
  }
}

Future<void> _withRealHttp(Future<void> Function() body) async {
  final previous = HttpOverrides.current;
  HttpOverrides.global = null;
  try {
    await body();
  } finally {
    HttpOverrides.global = previous;
  }
}

Future<void> _pumpUntil(
  WidgetTester tester,
  bool Function() condition,
) async {
  for (var index = 0; index < 100 && !condition(); index++) {
    await tester.pump(const Duration(milliseconds: 10));
  }
  if (!condition()) throw TimeoutException('condition was not reached');
}

Map<String, dynamic> _sharedFlashTask(String id) => {
      'id': id,
      'kind': 'flash',
      'status': 'pending',
      'client_id': workshopProcessDeviceClientId(),
      'tag': 'v0.3.0',
      'manifest_sha256': 'a' * 64,
      'bundle_sha256': 'b' * 64,
      'device_serial': 'ABC123',
    };

Widget _ownedBackendPage(
  WorkshopRuntime runtime,
  _PageApi api,
  WorkshopSharedDeviceExecutor executor,
) =>
    MaterialApp(
      home: LocalSdkWorkshopPage(
        backendRequired: true,
        showDockerReadiness: false,
        remoteRuntimeFactory: (_, __) => runtime,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedDeviceApiFactory: (_, __) => api,
        sharedDeviceExecutor: executor,
      ),
    );

Future<void> _connectOwnedBackend(
  WidgetTester tester,
  WorkshopRuntime runtime,
  _PageApi api,
  WorkshopSharedDeviceExecutor executor,
) async {
  await tester.pumpWidget(_ownedBackendPage(runtime, api, executor));
  await tester.pumpAndSettle();
  await tester.enterText(
    find.byKey(const Key('workshop-backend-address')),
    '127.0.0.1:8770',
  );
  await tester.enterText(
    find.byKey(const Key('workshop-backend-code')),
    '123456',
  );
  await tester.tap(find.byKey(const Key('workshop-connect')));
  await tester.pump();
}

void main() {
  tearDown(WorkshopScriptLink.instance.clear);

  test(
      'a real HTTP client reopens with the previous secret instead of 409',
      () => _withRealHttp(() async {
            final server = await _LifecycleServer.start();
            addTearDown(() => server.server.close(force: true));
            const clientId = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
            final namespace = '${server.origin}|123456';
            final executor = _FakeExecutor();
            final firstApi =
                RemoteSharedDeviceApi(Uri.parse(server.origin), '123456');
            final first = WorkshopSharedDeviceWorker(
              api: firstApi,
              executor: executor,
              clientId: clientId,
              credentialNamespace: namespace,
              pollInterval: const Duration(hours: 1),
              heartbeatInterval: const Duration(hours: 1),
              confirmFlash: (_) async => false,
            );
            await first.start();
            expect(first.started, isTrue);
            expect(server.registers, 1);
            final firstSecret = server.clients[clientId]!;
            first.close();
            await Future<void>.delayed(const Duration(milliseconds: 20));

            final secondApi =
                RemoteSharedDeviceApi(Uri.parse(server.origin), '123456');
            final second = WorkshopSharedDeviceWorker(
              api: secondApi,
              executor: executor,
              clientId: clientId,
              credentialNamespace: namespace,
              pollInterval: const Duration(hours: 1),
              heartbeatInterval: const Duration(hours: 1),
              confirmFlash: (_) async => false,
            );
            await second.start();
            expect(second.clientId, clientId);
            expect(second.started, isTrue);
            expect(server.registers, 2);
            expect(server.registerHeaders.last, '$clientId.$firstSecret');
            second.close();
            await Future<void>.delayed(const Duration(milliseconds: 20));
          }));

  test(
      'a real 409 rotates to an independent client identity',
      () => _withRealHttp(() async {
            final server = await _LifecycleServer.start();
            addTearDown(() => server.server.close(force: true));
            const clientId = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';
            server.clients[clientId] = 'server-only-secret-${'y' * 24}';
            final rotated = <String>[];
            final api =
                RemoteSharedDeviceApi(Uri.parse(server.origin), '123456');
            final worker = WorkshopSharedDeviceWorker(
              api: api,
              executor: _FakeExecutor(),
              clientId: clientId,
              credentialNamespace: '${server.origin}-rotate',
              pollInterval: const Duration(hours: 1),
              heartbeatInterval: const Duration(hours: 1),
              confirmFlash: (_) async => false,
              onClientId: rotated.add,
            );
            await worker.start();
            expect(worker.clientId, isNot(clientId));
            expect(rotated, [worker.clientId]);
            expect(server.clients.containsKey(worker.clientId), isTrue);
            worker.close();
            await Future<void>.delayed(const Duration(milliseconds: 20));
          }));

  test(
      'a 403 heartbeat reauthenticates with the current secret',
      () => _withRealHttp(() async {
            final server = await _LifecycleServer.start();
            addTearDown(() => server.server.close(force: true));
            const clientId = 'cccccccccccccccccccccccccccccccc';
            final api =
                RemoteSharedDeviceApi(Uri.parse(server.origin), '123456');
            final worker = WorkshopSharedDeviceWorker(
              api: api,
              executor: _FakeExecutor(),
              clientId: clientId,
              credentialNamespace: '${server.origin}-reauth',
              pollInterval: const Duration(hours: 1),
              heartbeatInterval: const Duration(milliseconds: 20),
              confirmFlash: (_) async => false,
            );
            await worker.start();
            expect(server.registers, 1);
            final oldSecret = server.clients[clientId]!;
            server.rejectsRemaining = 1;
            final deadline = DateTime.now().add(const Duration(seconds: 3));
            while (server.heartbeatRejects == 0 &&
                DateTime.now().isBefore(deadline)) {
              await Future<void>.delayed(const Duration(milliseconds: 20));
            }
            expect(server.heartbeatRejects, 1);
            while (server.registers < 2 && DateTime.now().isBefore(deadline)) {
              await Future<void>.delayed(const Duration(milliseconds: 20));
            }
            expect(server.registers, 2);
            expect(server.registerHeaders.last, '$clientId.$oldSecret');
            while (!worker.status.contains('授权已刷新') &&
                DateTime.now().isBefore(deadline)) {
              await Future<void>.delayed(const Duration(milliseconds: 20));
            }
            expect(worker.status, contains('授权已刷新'));
            worker.close();
            await Future<void>.delayed(const Duration(milliseconds: 20));
          }));

  test(
      'the script link recovers when the same endpoint is configured again',
      () => _withRealHttp(() async {
            final server =
                await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
            var registers = 0;
            server.listen((request) async {
              await request.drain<void>();
              if (request.uri.path == '/api/script-clients/sync') {
                request.response.headers.contentType = ContentType.json;
                request.response.write(jsonEncode({'ok': true, 'tasks': []}));
                await request.response.close();
                return;
              }
              if (request.uri.path != '/api/script-clients/register') {
                request.response.statusCode = 404;
                await request.response.close();
                return;
              }
              registers++;
              if (registers == 1) {
                request.response.statusCode = 503;
                request.response.headers.contentType = ContentType.json;
                request.response.write(jsonEncode({'error': 'starting'}));
                await request.response.close();
                return;
              }
              request.response.headers.contentType = ContentType.json;
              request.response.write(jsonEncode({
                'ok': true,
                'client_id': 'a' * 32,
                'client_secret': 'script-secret-${'x' * 24}',
              }));
              await request.response.close();
            });
            addTearDown(() => server.close(force: true));
            final api = Uri.parse('http://127.0.0.1:${server.port}/');
            final repository = _EmptyScriptRepository();
            await WorkshopScriptLink.instance.configure(
              api,
              '123456',
              repository: repository,
              interval: const Duration(hours: 1),
            );
            expect(WorkshopScriptLink.instance.configured, isFalse);
            expect(WorkshopScriptLink.instance.status.value, contains('未连接'));

            await WorkshopScriptLink.instance.configure(
              api,
              '123456',
              repository: repository,
              interval: const Duration(hours: 1),
            );
            expect(WorkshopScriptLink.instance.configured, isTrue);
            expect(registers, 2);
            expect(WorkshopScriptLink.instance.status.value, contains('已同步'));
            WorkshopScriptLink.instance.clear();
          }));

  test(
      'an older failed script configuration cannot replace a newer success',
      () => _withRealHttp(() async {
            final oldServer =
                await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
            final received = Completer<void>();
            final release = Completer<void>();
            oldServer.listen((request) async {
              await request.drain<void>();
              if (!received.isCompleted) received.complete();
              await release.future;
              request.response.statusCode = 503;
              request.response.headers.contentType = ContentType.json;
              request.response.write(jsonEncode({'error': 'starting'}));
              await request.response.close();
            });
            addTearDown(() async {
              if (!release.isCompleted) release.complete();
              await oldServer.close(force: true);
            });
            final newServer =
                await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
            newServer.listen((request) async {
              await request.drain<void>();
              request.response.headers.contentType = ContentType.json;
              if (request.uri.path == '/api/script-clients/sync') {
                request.response.write(jsonEncode({'ok': true, 'tasks': []}));
              } else {
                request.response.write(jsonEncode({
                  'ok': true,
                  'client_id': 'a' * 32,
                  'client_secret': 'script-secret-${'x' * 24}',
                }));
              }
              await request.response.close();
            });
            addTearDown(() => newServer.close(force: true));
            final repository = _EmptyScriptRepository();
            final older = WorkshopScriptLink.instance.configure(
              Uri.parse('http://127.0.0.1:${oldServer.port}/'),
              '111111',
              repository: repository,
              interval: const Duration(hours: 1),
            );
            await received.future;
            await WorkshopScriptLink.instance.configure(
              Uri.parse('http://127.0.0.1:${newServer.port}/'),
              '222222',
              repository: repository,
              interval: const Duration(hours: 1),
            );
            expect(WorkshopScriptLink.instance.configured, isTrue);
            expect(WorkshopScriptLink.instance.status.value, contains('已同步'));
            release.complete();
            await older;
            expect(WorkshopScriptLink.instance.configured, isTrue);
            expect(WorkshopScriptLink.instance.status.value, contains('已同步'));
            expect(
              WorkshopScriptLink.instance.status.value,
              isNot(contains('未连接')),
            );
            WorkshopScriptLink.instance.clear();
          }));

  testWidgets('a connected remote runtime is released when the page closes',
      (tester) async {
    final runtime = _OwnedRuntime();
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        backendRequired: true,
        showDockerReadiness: false,
        remoteRuntimeFactory: (_, __) => runtime,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('workshop-backend-address')),
      '127.0.0.1:8770',
    );
    await tester.enterText(
      find.byKey(const Key('workshop-backend-code')),
      '123456',
    );
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    expect(runtime.disposed, isFalse);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpAndSettle();
    expect(runtime.disposed, isTrue);
  });

  testWidgets('an injected runtime belongs to the caller', (tester) async {
    final runtime = _OwnedRuntime();
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpAndSettle();
    expect(runtime.disposed, isFalse);
  });

  testWidgets('a runtime finishing initialize after unmount is released',
      (tester) async {
    final runtime = _OwnedRuntime()..initializeGate = Completer<void>();
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        backendRequired: true,
        showDockerReadiness: false,
        remoteRuntimeFactory: (_, __) => runtime,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('workshop-backend-address')),
      '127.0.0.1:8770',
    );
    await tester.enterText(
      find.byKey(const Key('workshop-backend-code')),
      '123456',
    );
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pump();
    await tester.pumpWidget(const SizedBox.shrink());
    runtime.initializeGate!.complete();
    await tester.pumpAndSettle();
    expect(runtime.disposed, isTrue);
  });

  testWidgets('a failed initialization releases its pending runtime',
      (tester) async {
    final runtime = _OwnedRuntime()..failInitialize = true;
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        backendRequired: true,
        showDockerReadiness: false,
        remoteRuntimeFactory: (_, __) => runtime,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('workshop-backend-address')),
      '127.0.0.1:8770',
    );
    await tester.enterText(
      find.byKey(const Key('workshop-backend-code')),
      '123456',
    );
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    expect(runtime.disposed, isTrue);
    expect(find.byKey(const Key('workshop-connect-error')), findsOneWidget);
  });

  testWidgets(
      'repeated shared opens reuse one worker and switch identities safely',
      (tester) async {
    final lan = _SwitchOwnerLan();
    final api = _PageApi();
    final apiCalls = <String>[];
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: _MinimalRuntime(),
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedAuthorPageLoader: (_, __) async =>
            throw StateError('stop before the shared page'),
        sharedDeviceApiFactory: (uri, token) {
          apiCalls.add('$uri|$token');
          return api;
        },
        sharedDeviceExecutor: _FakeExecutor(),
      ),
    ));
    await tester.pumpAndSettle();

    final open = find.byKey(const Key('workshop-single-owner-open'));
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(apiCalls, hasLength(1));
    expect(api.registers, 1);

    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(apiCalls, hasLength(1),
        reason: 'the same endpoint and token must reuse the live worker');
    expect(api.registers, 1);

    final firstClientId = api.lastClientId;
    lan.ownerToken = 'owner-token-rotated-0123456789';
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(apiCalls, hasLength(2));
    expect(api.registers, 3,
        reason: "a new token scope must not reuse another session's secret");
    expect(api.lastCurrentSecret, isNull);
    expect(api.lastClientId, isNot(firstClientId),
        reason: 'the 409 fallback must rotate to an independent client id');
    expect(api.clients, hasLength(2));
    expect(workshopProcessDeviceClientId(), api.lastClientId);
    expect(find.textContaining('409'), findsNothing);
    expect(find.textContaining('already registered'), findsNothing);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('a long final write summary scrolls on a short landscape',
      (tester) async {
    tester.view.physicalSize = const Size(900, 360);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final lan = _SwitchOwnerLan();
    final api = _PageApi();
    final executor = _FakeExecutor()..summary = '写入计划：${'这是一段很长的准备说明。' * 80}';
    api.queuedTasks = [
      {
        'id': 'f' * 32,
        'kind': 'flash',
        'status': 'pending',
        'client_id': workshopProcessDeviceClientId(),
        'tag': 'v0.3.0',
        'manifest_sha256': 'a' * 64,
        'bundle_sha256': 'b' * 64,
        'device_serial': 'ABC123',
      },
    ];
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: _MinimalRuntime(),
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedAuthorPageLoader: (_, __) async =>
            throw StateError('stop before the shared page'),
        sharedDeviceApiFactory: (_, __) => api,
        sharedDeviceExecutor: executor,
      ),
    ));
    await tester.pumpAndSettle();
    final open = find.byKey(const Key('workshop-single-owner-open'));
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(
      find.descendant(
        of: find.byType(AlertDialog),
        matching: find.byKey(const Key('workshop-shared-device-final-summary')),
      ),
      findsOneWidget,
    );
    await tester.tap(
      find.byKey(const Key('workshop-shared-device-final-confirm')),
    );
    await tester.pumpAndSettle();

    executor.lastPreparation!.finish();
    await tester.pumpAndSettle();
    expect(api.reports, contains('succeeded'));
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('a shared write in flight refuses a device client switch',
      (tester) async {
    final lan = _SwitchOwnerLan();
    final api = _PageApi();
    final executor = _FakeExecutor();
    final apiCalls = <String>[];
    final clientId = workshopProcessDeviceClientId();
    api.queuedTasks = [
      {
        'id': 'd' * 32,
        'kind': 'flash',
        'status': 'pending',
        'client_id': clientId,
        'tag': 'v0.3.0',
        'manifest_sha256': 'a' * 64,
        'bundle_sha256': 'b' * 64,
        'device_serial': 'ABC123',
      },
    ];
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: _MinimalRuntime(),
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedAuthorPageLoader: (_, __) async =>
            throw StateError('stop before the shared page'),
        sharedDeviceApiFactory: (uri, token) {
          apiCalls.add('$uri|$token');
          return api;
        },
        sharedDeviceExecutor: executor,
      ),
    ));
    await tester.pumpAndSettle();

    final open = find.byKey(const Key('workshop-single-owner-open'));
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(apiCalls, hasLength(1));
    expect(api.registers, 1);
    expect(find.byKey(const Key('workshop-shared-device-final-confirm')),
        findsOneWidget);

    await tester
        .tap(find.byKey(const Key('workshop-shared-device-final-confirm')));
    await tester.pump();
    expect(api.reports, contains('running'));

    lan.ownerToken = 'owner-token-during-write-0123456789';
    await tester.tap(open);
    await tester.pumpAndSettle();
    expect(apiCalls, hasLength(1),
        reason: 'an in-flight write must not be replaced by a second worker');
    expect(api.registers, 1);
    expect(find.textContaining('共享写入进行中'), findsOneWidget);

    executor.lastPreparation!.finish();
    await tester.pumpAndSettle();
    expect(api.reports, contains('succeeded'));

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('a failing shutdown still releases an owned runtime on dispose',
      (tester) async {
    final runtime = _OwnedRuntime();
    final lan = _FailingStopLan();
    addTearDown(lan.dispose);
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        backendRequired: true,
        showDockerReadiness: false,
        lanWorkshopController: lan,
        remoteRuntimeFactory: (_, __) => runtime,
        modelBuilder: (_, __) => const SizedBox.expand(),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('workshop-backend-address')),
      '127.0.0.1:8770',
    );
    await tester.enterText(
      find.byKey(const Key('workshop-backend-code')),
      '123456',
    );
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    expect(runtime.disposed, isFalse);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpAndSettle();
    expect(runtime.disposed, isTrue);
  });

  testWidgets(
      'an owned runtime survives a pending preparation and discard failure',
      (tester) async {
    final runtime = _SharedRuntime();
    final api = _PageApi()..queuedTasks = [_sharedFlashTask('5' * 32)];
    final executor = _FakeExecutor()
      ..prepareGate = Completer<void>()
      ..discardError = StateError('discard failed');
    await _connectOwnedBackend(tester, runtime, api, executor);
    await _pumpUntil(tester, () => executor.prepares == 1);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
    expect(runtime.disposed, isFalse);
    expect(api.closed, isFalse);

    executor.prepareGate!.complete();
    await tester.pumpAndSettle();
    expect(executor.writes, 0);
    expect(executor.discards, 1);
    expect(api.accepts, 0);
    expect(api.closed, isTrue);
    expect(runtime.disposed, isTrue);
  });

  testWidgets('dispose cancels a pending confirmation before any write',
      (tester) async {
    final runtime = _SharedRuntime();
    final api = _PageApi()..queuedTasks = [_sharedFlashTask('6' * 32)];
    final executor = _FakeExecutor();
    await _connectOwnedBackend(tester, runtime, api, executor);
    await _pumpUntil(
      tester,
      () => find
          .byKey(const Key('workshop-shared-device-final-confirm'))
          .evaluate()
          .isNotEmpty,
    );

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpAndSettle();
    expect(executor.writes, 0);
    expect(api.accepts, 0);
    expect(api.closed, isTrue);
    expect(runtime.disposed, isTrue);
  });

  testWidgets('a late bundle error after dispose still releases the runtime',
      (tester) async {
    final runtime = _SharedRuntime();
    final api = _PageApi()
      ..queuedTasks = [_sharedFlashTask('8' * 32)]
      ..bundleGate = Completer<void>();
    final executor = _FakeExecutor();
    await _connectOwnedBackend(tester, runtime, api, executor);
    await _pumpUntil(tester, () => api.bundles == 1);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
    expect(runtime.disposed, isFalse);
    api.bundleGate!.completeError(StateError('late bundle failure'));
    await tester.pumpAndSettle();
    expect(executor.prepares, 0);
    expect(executor.writes, 0);
    expect(api.accepts, 0);
    expect(api.closed, isTrue);
    expect(runtime.disposed, isTrue);
  });

  testWidgets('the panel keeps its own client while a write outlives the page',
      (tester) async {
    final lan = _SwitchOwnerLan();
    final workerApi = _PageApi();
    final panelApi = _PanelApi();
    final executor = _FakeExecutor();
    final runtime = _OwnedRuntime();
    workerApi.queuedTasks = [
      {
        'id': '9' * 32,
        'kind': 'flash',
        'status': 'pending',
        'client_id': workshopProcessDeviceClientId(),
        'tag': 'v0.3.0',
        'manifest_sha256': 'a' * 64,
        'bundle_sha256': 'b' * 64,
        'device_serial': 'ABC123',
      },
    ];
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        runtime: runtime,
        lanWorkshopController: lan,
        showDockerReadiness: false,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedAuthorPageLoader: (_, __) async =>
            throw StateError('stop before the shared page'),
        sharedDeviceApiFactory: (_, __) => workerApi,
        sharedDevicePanelApiFactory: (_, __) => panelApi,
        sharedDeviceExecutor: executor,
      ),
    ));
    await tester.pumpAndSettle();
    final open = find.byKey(const Key('workshop-single-owner-open'));
    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();
    await tester
        .tap(find.byKey(const Key('workshop-shared-device-final-confirm')));
    await tester.pump();
    expect(workerApi.reports, contains('running'));

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pumpAndSettle();
    expect(panelApi.disposed, isTrue);
    expect(workerApi.closed, isFalse);
    expect(runtime.disposed, isFalse);

    executor.lastPreparation!.finish();
    await tester.pumpAndSettle();
    expect(workerApi.closed, isTrue);
  });

  testWidgets('a shared write blocks disconnecting the backend',
      (tester) async {
    final runtime = _SharedRuntime();
    final workerApi = _PageApi();
    final panelApi = _PanelApi();
    final executor = _FakeExecutor();
    workerApi.queuedTasks = [
      {
        'id': '7' * 32,
        'kind': 'flash',
        'status': 'pending',
        'client_id': workshopProcessDeviceClientId(),
        'tag': 'v0.3.0',
        'manifest_sha256': 'a' * 64,
        'bundle_sha256': 'b' * 64,
        'device_serial': 'ABC123',
      },
    ];
    await tester.pumpWidget(MaterialApp(
      home: LocalSdkWorkshopPage(
        backendRequired: true,
        showDockerReadiness: false,
        remoteRuntimeFactory: (_, __) => runtime,
        modelBuilder: (_, __) => const SizedBox.expand(),
        sharedDeviceApiFactory: (_, __) => workerApi,
        sharedDevicePanelApiFactory: (_, __) => panelApi,
        sharedDeviceExecutor: executor,
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const Key('workshop-backend-address')),
      '127.0.0.1:8770',
    );
    await tester.enterText(
      find.byKey(const Key('workshop-backend-code')),
      '123456',
    );
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    await tester
        .tap(find.byKey(const Key('workshop-shared-device-final-confirm')));
    await tester.pump();
    expect(workerApi.reports, contains('running'));

    final disconnect = find.byKey(const Key('workshop-disconnect'));
    await tester.tap(disconnect);
    await tester.pumpAndSettle();
    expect(workerApi.closed, isFalse);
    expect(panelApi.disposed, isFalse);
    expect(runtime.disposed, isFalse);
    expect(find.byKey(const Key('workshop-backend-address')), findsNothing);

    executor.lastPreparation!.finish();
    await tester.pumpAndSettle();
    expect(workerApi.reports, contains('succeeded'));
    await tester.tap(disconnect);
    await tester.pumpAndSettle();
    expect(workerApi.closed, isTrue);
    expect(runtime.disposed, isTrue);
  });
}
