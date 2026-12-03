import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_device_client.dart';

class FakeApi implements WorkshopSharedDeviceApi {
  String secret = 's' * 32;
  Map<String, dynamic> device = {};
  final List<(String, String, String)> accepts = [];
  final List<(String, String)> rejects = [];
  final List<(String, String, String)> reports = [];
  List<Map<String, dynamic>> queuedTasks = [];
  Uint8List bundle = Uint8List.fromList([1, 2, 3]);
  bool closed = false;
  int closeCalls = 0;
  int heartbeats = 0;
  int registers = 0;
  int taskPolls = 0;
  int bundles = 0;
  int heartbeatActive = 0;
  int maxHeartbeatActive = 0;
  Completer<void>? registrationGate;
  Completer<void>? heartbeatGate;
  Completer<void>? bundleGate;
  Set<String> failingReportStatuses = {};
  WorkshopApiException? nextReportError;
  WorkshopApiException? heartbeatError;
  WorkshopApiException? tasksError;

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
    await registrationGate?.future;
    return {'ok': true, 'client_id': clientId, 'client_secret': secret};
  }

  @override
  Future<void> heartbeat({
    required String clientId,
    required String secret,
    required WorkshopDeviceSnapshot device,
  }) async {
    final error = heartbeatError;
    if (error != null) throw error;
    heartbeatActive++;
    if (heartbeatActive > maxHeartbeatActive) {
      maxHeartbeatActive = heartbeatActive;
    }
    try {
      await heartbeatGate?.future;
      heartbeats++;
      this.device = device.toJson();
    } finally {
      heartbeatActive--;
    }
  }

  @override
  Future<List<Map<String, dynamic>>> tasks({
    required String clientId,
    required String secret,
  }) async {
    final error = tasksError;
    if (error != null) throw error;
    taskPolls++;
    return queuedTasks;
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
    return bundle;
  }

  @override
  Future<void> accept({
    required String clientId,
    required String secret,
    required String taskId,
    required String deviceSerial,
    required String manifestSha256,
  }) async {
    accepts.add((taskId, deviceSerial, manifestSha256));
  }

  @override
  Future<void> reject({
    required String clientId,
    required String secret,
    required String taskId,
    required String detail,
  }) async {
    rejects.add((taskId, detail));
  }

  @override
  Future<void> report({
    required String clientId,
    required String secret,
    required String taskId,
    required String status,
    required String detail,
    String? readback,
  }) async {
    reports.add((taskId, status, detail));
    final next = nextReportError;
    if (next != null) {
      nextReportError = null;
      throw next;
    }
    if (failingReportStatuses.contains(status)) {
      throw const WorkshopApiException(503, 'report unavailable');
    }
  }
}

class FakeExecutor implements WorkshopSharedDeviceExecutor {
  FakeExecutor({this.preparedSerial = '208F398D4834'});

  final String preparedSerial;
  int inspections = 0;
  int prepares = 0;
  int writes = 0;
  int discards = 0;
  bool succeed = true;
  Object? discardError;
  Completer<void>? prepareGate;
  Completer<WorkshopFlashOutcome>? writeGate;

  @override
  String get clientName => '测试手机';

  @override
  String get platform => 'android';

  @override
  Future<WorkshopDeviceSnapshot> inspect() async {
    inspections++;
    return WorkshopDeviceSnapshot(
      state: 'ready',
      checkedAt: DateTime.now(),
      serial: '208F398D4834',
      scheme: 'a7',
      layout: 3,
      build: 'a' * 32,
    );
  }

  @override
  Future<WorkshopFlashPreparation> prepare(
    WorkshopFlashTask task,
    Uint8List bundle,
  ) async {
    prepares++;
    await prepareGate?.future;
    return _Preparation(this, preparedSerial);
  }
}

class _Preparation implements WorkshopFlashPreparation {
  _Preparation(this.executor, this.deviceSerial);

  final FakeExecutor executor;
  @override
  final String deviceSerial;
  @override
  String get summary => '测试计划';

  @override
  Future<void> discard() async {
    executor.discards++;
    final error = executor.discardError;
    if (error != null) throw error;
  }

  @override
  Future<WorkshopFlashOutcome> write() async {
    executor.writes++;
    final gate = executor.writeGate;
    if (gate != null) return gate.future;
    return WorkshopFlashOutcome(
      succeeded: executor.succeed,
      detail: executor.succeed ? '写入完成' : '写入失败',
      readback: 'serial=$deviceSerial',
    );
  }
}

Map<String, dynamic> flashTask({String serial = '208F398D4834'}) => {
      'id': 'b' * 32,
      'kind': 'flash',
      'status': 'pending',
      'client_id': 'a' * 32,
      'client_name': '测试手机',
      'platform': 'android',
      'device_serial': serial,
      'tag': 'local-0.3.0-local.1a2b3c4d',
      'manifest_sha256': 'c' * 64,
      'bundle_sha256': 'd' * 64,
    };

Future<void> waitFor(bool Function() condition) async {
  final deadline = DateTime.now().add(const Duration(seconds: 2));
  while (!condition()) {
    if (DateTime.now().isAfter(deadline)) {
      throw TimeoutException('condition was not reached');
    }
    await Future<void>.delayed(const Duration(milliseconds: 10));
  }
}

class _ControlledOpen {
  final _completer = Completer<HttpClientRequest>();

  Future<HttpClientRequest> get future => _completer.future;

  void complete(HttpClientRequest request) => _completer.complete(request);

  void fail(Object error) => _completer.completeError(error);
}

class _ControlledHttpClient implements HttpClient {
  final List<_ControlledOpen> opens = <_ControlledOpen>[];
  int closes = 0;

  @override
  Future<HttpClientRequest> openUrl(String method, Uri url) {
    final open = _ControlledOpen();
    opens.add(open);
    return open.future;
  }

  @override
  void close({bool force = false}) => closes++;

  @override
  set connectionTimeout(Duration? value) {}

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _ControlledHeaders implements HttpHeaders {
  @override
  void clear() {}

  @override
  void set(String name, Object value, {bool preserveHeaderCase = false}) {}

  @override
  set contentType(ContentType? value) {}

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _ControlledRequest implements HttpClientRequest {
  _ControlledRequest({_ControlledResponse? response}) : _response = response;

  final _ControlledResponse? _response;
  final _headers = _ControlledHeaders();
  bool aborted = false;

  @override
  HttpHeaders get headers => _headers;

  @override
  int contentLength = 0;

  @override
  void add(List<int> data) {}

  @override
  Future<HttpClientResponse> close() async {
    final response = _response;
    if (response == null) return Completer<HttpClientResponse>().future;
    return response;
  }

  @override
  void abort([Object? exception, StackTrace? stackTrace]) {
    aborted = true;
    _response?.cancel();
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _ControlledResponse implements HttpClientResponse {
  final _body = StreamController<List<int>>();
  bool listened = false;

  @override
  int statusCode = 200;

  @override
  StreamSubscription<List<int>> listen(
    void Function(List<int> event)? onData, {
    Function? onError,
    void Function()? onDone,
    bool? cancelOnError,
  }) {
    listened = true;
    return _body.stream.listen(
      onData,
      onError: onError,
      onDone: onDone,
      cancelOnError: cancelOnError,
    );
  }

  void cancel() {
    if (!_body.isClosed) unawaited(_body.close());
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  test('concurrent starts share one registration', () async {
    final gate = Completer<void>();
    final api = FakeApi()..registrationGate = gate;
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: FakeExecutor(),
      confirmFlash: (_) async => false,
    );
    addTearDown(worker.close);
    final first = worker.start();
    final second = worker.start();
    gate.complete();
    await Future.wait([first, second]);
    expect(api.registers, 1);
  });

  test('closing while confirmation is pending never accepts or writes',
      () async {
    final api = FakeApi()..queuedTasks = [flashTask()];
    final executor = FakeExecutor();
    final confirmation = Completer<bool>();
    var prompted = false;
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) {
        prompted = true;
        return confirmation.future;
      },
    );
    addTearDown(worker.close);
    final started = worker.start();
    await waitFor(() => prompted);
    worker.close();
    confirmation.complete(true);
    await started;
    expect(api.accepts, isEmpty);
    expect(executor.writes, 0);
  });

  test('a flash task is not accepted until the user confirms', () async {
    final api = FakeApi()..queuedTasks = [flashTask()];
    final executor = FakeExecutor();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => false,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(() => api.rejects.isNotEmpty);
    expect(api.accepts, isEmpty);
    expect(executor.writes, 0);
  });

  test(
      'confirmation accepts the bound target before writing and reports success',
      () async {
    final api = FakeApi()..queuedTasks = [flashTask()];
    final executor = FakeExecutor();
    final prompts = <WorkshopFlashPrompt>[];
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (prompt) async {
        prompts.add(prompt);
        return true;
      },
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(
      () => api.reports.any((item) => item.$2 == 'succeeded'),
    );
    expect(prompts.single.deviceSerial, '208F398D4834');
    expect(api.accepts.single.$2, '208F398D4834');
    expect(executor.writes, 1);
    expect(
      api.reports.map((item) => item.$2),
      containsAllInOrder(['running', 'succeeded']),
    );
  });

  test('a changed watch serial stops before confirmation and never writes',
      () async {
    final api = FakeApi()..queuedTasks = [flashTask(serial: '999999999999')];
    final executor = FakeExecutor();
    var confirmed = false;
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async {
        confirmed = true;
        return true;
      },
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(() => api.reports.any((item) => item.$2 == 'failed'));
    expect(confirmed, isFalse);
    expect(api.accepts, isEmpty);
    expect(executor.writes, 0);
  });

  test('closing during preparation waits for the task to settle', () async {
    final api = FakeApi()..queuedTasks = [flashTask()];
    final executor = FakeExecutor()..prepareGate = Completer<void>();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    final starting = worker.start();
    await waitFor(() => executor.prepares == 1);
    worker.close();
    var finished = false;
    unawaited(worker.finished.then((_) => finished = true));
    await pumpEventQueue();
    expect(finished, isFalse);
    expect(worker.writeActive, isTrue);
    executor.prepareGate!.complete();
    await worker.finished.timeout(const Duration(seconds: 1));
    await starting;
    expect(finished, isTrue);
    expect(executor.writes, 0);
    expect(executor.discards, 1);
    expect(api.accepts, isEmpty);
    expect(api.closed, isTrue);
  });

  test('a bundle error after close still settles the worker', () async {
    final api = FakeApi()
      ..queuedTasks = [flashTask()]
      ..bundleGate = Completer<void>();
    final executor = FakeExecutor();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    final starting = worker.start();
    await waitFor(() => api.bundles == 1);
    worker.close();
    var finished = false;
    unawaited(worker.finished.then((_) => finished = true));
    await pumpEventQueue();
    expect(finished, isFalse);
    api.bundleGate!.completeError(StateError('bundle failed late'));
    await worker.finished.timeout(const Duration(seconds: 1));
    await starting;
    expect(finished, isTrue);
    expect(executor.writes, 0);
    expect(api.closed, isTrue);
  });

  test('a failed discard still settles and keeps the cancel result', () async {
    final api = FakeApi()..queuedTasks = [flashTask()];
    final executor = FakeExecutor()
      ..discardError = StateError('discard failed');
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => false,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    await worker.start();
    await waitFor(() => api.rejects.isNotEmpty && !worker.writeActive);
    expect(executor.discards, 1);
    expect(executor.writes, 0);
    expect(worker.status, contains('已取消'));
    worker.close();
    await worker.finished.timeout(const Duration(seconds: 1));
    expect(api.closed, isTrue);
  });

  test('closing the worker twice settles and closes once', () async {
    final api = FakeApi();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: FakeExecutor(),
      confirmFlash: (_) async => false,
      pollInterval: const Duration(hours: 1),
      heartbeatInterval: const Duration(hours: 1),
    );
    await worker.start();
    worker.close();
    worker.close();
    await worker.finished.timeout(const Duration(seconds: 1));
    expect(api.closeCalls, 1);
  });

  test('an inspect task reports the actual client-side check', () async {
    final api = FakeApi()
      ..queuedTasks = [
        {
          'id': 'e' * 32,
          'kind': 'inspect',
          'status': 'pending',
          'client_id': 'a' * 32,
          'client_name': '测试手机',
          'platform': 'android',
        }
      ];
    final executor = FakeExecutor();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => false,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(() => api.reports.isNotEmpty);
    expect(api.reports.single.$2, 'succeeded');
    expect(api.reports.single.$3, contains('serial=208F398D4834'));
    expect(api.device['state'], 'ready');
  });

  test(
      'closing during a write keeps the heartbeat until the result is reported',
      () async {
    final api = FakeApi()..queuedTasks = [flashTask()];
    final executor = FakeExecutor()..writeGate = Completer();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(milliseconds: 20),
    );
    final starting = worker.start();
    await waitFor(() => api.reports.any((item) => item.$2 == 'running'));
    final before = api.heartbeats;
    worker.close();
    await Future<void>.delayed(const Duration(milliseconds: 60));
    expect(api.heartbeats, greaterThan(before));
    expect(api.closed, isFalse);
    expect(worker.writeActive, isTrue);
    executor.writeGate!.complete(const WorkshopFlashOutcome(
      succeeded: true,
      detail: '写入完成',
      readback: 'serial=208F398D4834',
    ));
    await waitFor(() => api.reports.any((item) => item.$2 == 'succeeded'));
    await waitFor(() => api.closed);
    await starting;
    expect(worker.status, contains('写入完成'));
    expect(api.registers, 1);
  });

  test('a bundle larger than 3 MB survives the base64 JSON envelope', () async {
    final bytes = Uint8List(3 * 1024 * 1024 + 512 * 1024);
    for (var index = 0; index < bytes.length; index++) {
      bytes[index] = index % 251;
    }
    final digest = sha256.convert(bytes).toString();
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((request) async {
      await request.drain<void>();
      request.response.headers.contentType = ContentType.json;
      request.response.write(jsonEncode({
        'ok': true,
        'id': 'b' * 32,
        'tag': 'local-0.3.0-local.1a2b3c4d',
        'manifest_sha256': 'c' * 64,
        'bundle_sha256': digest,
        'bytes': bytes.length,
        'zip_b64': base64Encode(bytes),
      }));
      await request.response.close();
    });
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:${server.port}'),
      '123456',
    );
    final bundle = await api.taskBundle(
      clientId: 'a' * 32,
      secret: 's' * 32,
      taskId: 'b' * 32,
      maxBytes: 32 * 1024 * 1024,
    );
    expect(bundle.length, bytes.length);
    expect(sha256.convert(bundle).toString(), digest);
    api.close();
  });

  test('a lost client authorization reauthenticates without rewriting',
      () async {
    final api = FakeApi()
      ..heartbeatError = const WorkshopApiException(401, 'unauthorized')
      ..tasksError = const WorkshopApiException(401, 'unauthorized')
      ..queuedTasks = [flashTask()];
    final executor = FakeExecutor();
    var confirmed = false;
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async {
        confirmed = true;
        return true;
      },
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(milliseconds: 20),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(() => api.registers >= 2);
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(api.registers, greaterThan(1));
    expect(api.accepts, isEmpty);
    expect(executor.writes, 0);
    expect(confirmed, isFalse);
  });

  test('a completed write stays succeeded when its report is rejected',
      () async {
    final api = FakeApi()
      ..queuedTasks = [flashTask()]
      ..failingReportStatuses = {'succeeded'};
    final executor = FakeExecutor();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(
        () => worker.lastFlashResult?.sync == WorkshopFlashSync.unsynced);
    expect(executor.writes, 1);
    expect(worker.lastFlashResult!.outcome.succeeded, isTrue);
    expect(worker.lastFlashResult!.outcome.readback, 'serial=208F398D4834');
    expect(api.reports.map((item) => item.$2), isNot(contains('failed')));
    expect(
        api.reports.map((item) => item.$2),
        containsAllInOrder(
          ['running', 'succeeded'],
        ));
    expect(worker.status, contains('写入完成'));
    expect(worker.status, contains('尚未同步'));
  });

  test('a failed local write is still distinct when its report is rejected',
      () async {
    final api = FakeApi()
      ..queuedTasks = [flashTask()]
      ..failingReportStatuses = {'failed'};
    final executor = FakeExecutor()..succeed = false;
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(
        () => worker.lastFlashResult?.sync == WorkshopFlashSync.unsynced);
    expect(executor.writes, 1);
    expect(worker.lastFlashResult!.outcome.succeeded, isFalse);
    expect(worker.lastFlashResult!.outcome.detail, '写入失败');
    expect(api.reports.map((item) => item.$2), ['running', 'failed']);
    expect(worker.status, contains('写入失败'));
    expect(worker.status, contains('尚未同步'));
  });

  test('a stale pending flash task is never written twice', () async {
    final api = FakeApi()..queuedTasks = [flashTask()];
    final executor = FakeExecutor();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(() => api.reports.any((item) => item.$2 == 'succeeded'));
    await waitFor(() => api.taskPolls >= 5);
    expect(executor.writes, 1);
    expect(api.accepts, hasLength(1));
  });

  test('a manual report retries the original result without writing again',
      () async {
    final task = flashTask();
    final api = FakeApi()
      ..queuedTasks = [task]
      ..failingReportStatuses = {'succeeded'};
    final executor = FakeExecutor();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(
        () => worker.lastFlashResult?.sync == WorkshopFlashSync.unsynced);
    api.failingReportStatuses = {};
    final report = await worker.retryLastFlashReport();
    expect(report.status, WorkshopFlashReportStatus.accepted);
    expect(executor.writes, 1);
    expect(worker.lastFlashResult!.sync, WorkshopFlashSync.synced);
    expect(worker.lastFlashResult!.taskId, task['id']);
    expect(worker.lastFlashResult!.tag, task['tag']);
    expect(worker.lastFlashResult!.deviceSerial, task['device_serial']);
    expect(api.reports.where((item) => item.$2 == 'succeeded'), hasLength(2));
  });

  test('a terminal rejection keeps the local result unsynced', () async {
    final api = FakeApi()
      ..queuedTasks = [flashTask()]
      ..failingReportStatuses = {'succeeded'};
    final executor = FakeExecutor();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: executor,
      confirmFlash: (_) async => true,
      pollInterval: const Duration(milliseconds: 10),
      heartbeatInterval: const Duration(seconds: 5),
    );
    addTearDown(worker.close);
    await worker.start();
    await waitFor(
        () => worker.lastFlashResult?.sync == WorkshopFlashSync.unsynced);
    api.failingReportStatuses = {};
    api.nextReportError =
        const WorkshopApiException(409, 'task is already terminal');
    final report = await worker.retryLastFlashReport();
    expect(report.status, WorkshopFlashReportStatus.rejected);
    expect(worker.lastFlashResult!.sync, WorkshopFlashSync.unsynced);
    expect(worker.lastFlashResult!.outcome.succeeded, isTrue);
    expect(worker.lastFlashResult!.syncError, contains('terminal'));
    expect(executor.writes, 1);
  });

  test('heartbeats never overlap and resume after the held beat returns',
      () async {
    final api = FakeApi()..heartbeatGate = Completer<void>();
    final worker = WorkshopSharedDeviceWorker(
      api: api,
      executor: FakeExecutor(),
      confirmFlash: (_) async => false,
      pollInterval: const Duration(hours: 1),
      heartbeatInterval: const Duration(milliseconds: 10),
    );
    addTearDown(worker.close);
    final starting = worker.start();
    await waitFor(() => api.heartbeatActive == 1);
    api.heartbeatGate!.complete();
    await starting;

    api.heartbeatGate = Completer<void>();
    await waitFor(() => api.heartbeatActive == 1);
    await Future<void>.delayed(const Duration(milliseconds: 80));
    expect(api.maxHeartbeatActive, 1);
    api.heartbeatGate!.complete();
    await waitFor(() => api.heartbeats >= 2);
  });

  test('a stalled heartbeat reaches its deadline and the next poll recovers',
      () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final release = Completer<void>();
    var calls = 0;
    server.listen((request) async {
      await request.drain<void>();
      final call = calls++;
      if (call == 0) {
        await release.future;
      }
      try {
        request.response.headers.contentType = ContentType.json;
        request.response.write(jsonEncode({'ok': true}));
        await request.response.close();
      } on Object catch (_) {
        return;
      }
    });
    addTearDown(() async {
      if (!release.isCompleted) release.complete();
      await server.close(force: true);
    });
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:${server.port}'),
      '123456',
      requestTimeout: const Duration(milliseconds: 80),
      connectTimeout: const Duration(milliseconds: 80),
    );
    addTearDown(api.close);
    final device = WorkshopDeviceSnapshot(
      state: 'ready',
      checkedAt: DateTime.now(),
      serial: '208F398D4834',
    );
    await expectLater(
      api.heartbeat(clientId: 'a' * 32, secret: 's' * 32, device: device),
      throwsA(isA<WorkshopApiException>()),
    );
    await api.heartbeat(clientId: 'a' * 32, secret: 's' * 32, device: device);
    expect(calls, 2);
  });

  test('close aborts a response stream that never finishes', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    final release = Completer<void>();
    server.listen((request) async {
      await request.drain<void>();
      request.response.headers.contentType = ContentType.json;
      request.response.write('{"ok":');
      await request.response.flush();
      await release.future;
      try {
        await request.response.close();
      } on Object catch (_) {
        return;
      }
    });
    addTearDown(() async {
      if (!release.isCompleted) release.complete();
      await server.close(force: true);
    });
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:${server.port}'),
      '123456',
      requestTimeout: const Duration(seconds: 5),
      connectTimeout: const Duration(seconds: 5),
      bundleTimeout: const Duration(seconds: 5),
    );
    final pending = api.taskBundle(
      clientId: 'a' * 32,
      secret: 's' * 32,
      taskId: 'b' * 32,
      maxBytes: 1024,
    );
    await Future<void>.delayed(const Duration(milliseconds: 30));
    api.close();
    await expectLater(
      pending.timeout(const Duration(seconds: 1)),
      throwsA(anything),
    );
  });

  test('an open that never returns stops at the request deadline', () async {
    final client = _ControlledHttpClient();
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:8770'),
      '123456',
      httpClientFactory: () => client,
      requestTimeout: const Duration(milliseconds: 30),
      connectTimeout: const Duration(milliseconds: 30),
    );
    addTearDown(api.close);
    await expectLater(
      api.listClients(),
      throwsA(isA<WorkshopApiException>()
          .having((error) => error.status, 'status', 0)),
    );
  });

  test('a request returned after the open deadline is aborted', () async {
    final client = _ControlledHttpClient();
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:8770'),
      '123456',
      httpClientFactory: () => client,
      requestTimeout: const Duration(milliseconds: 30),
      connectTimeout: const Duration(milliseconds: 30),
    );
    addTearDown(api.close);
    final pending = api.listClients();
    await expectLater(pending, throwsA(isA<WorkshopApiException>()));
    final request = _ControlledRequest();
    client.opens.single.complete(request);
    await pumpEventQueue();
    expect(request.aborted, isTrue);
  });

  test('closing aborts a request that arrives after close', () async {
    final client = _ControlledHttpClient();
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:8770'),
      '123456',
      httpClientFactory: () => client,
      requestTimeout: const Duration(minutes: 1),
      connectTimeout: const Duration(minutes: 1),
    );
    final pending = api.listClients();
    await pumpEventQueue();
    api.close();
    await expectLater(pending, throwsA(isA<StateError>()));
    final request = _ControlledRequest();
    client.opens.single.complete(request);
    await pumpEventQueue();
    expect(request.aborted, isTrue);
  });

  test('an open error arriving after close is contained', () async {
    final client = _ControlledHttpClient();
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:8770'),
      '123456',
      httpClientFactory: () => client,
      requestTimeout: const Duration(minutes: 1),
      connectTimeout: const Duration(minutes: 1),
    );
    final pending = api.listClients();
    await pumpEventQueue();
    api.close();
    await expectLater(pending, throwsA(isA<StateError>()));
    client.opens.single.fail(StateError('late open failure'));
    await pumpEventQueue();
  });

  test('a response that stalls after headers reaches its body deadline',
      () async {
    final client = _ControlledHttpClient();
    final response = _ControlledResponse();
    final request = _ControlledRequest(response: response);
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:8770'),
      '123456',
      httpClientFactory: () => client,
      requestTimeout: const Duration(milliseconds: 30),
      connectTimeout: const Duration(milliseconds: 30),
    );
    addTearDown(api.close);
    final pending = api.heartbeat(
      clientId: 'a' * 32,
      secret: 's' * 32,
      device: WorkshopDeviceSnapshot(
        state: 'ready',
        checkedAt: DateTime.now(),
        serial: '208F398D4834',
      ),
    );
    await pumpEventQueue();
    client.opens.single.complete(request);
    await expectLater(pending, throwsA(isA<WorkshopApiException>()));
    expect(response.listened, isTrue);
  });

  test('closing ends a call whose body is still open', () async {
    final client = _ControlledHttpClient();
    final response = _ControlledResponse();
    final request = _ControlledRequest(response: response);
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:8770'),
      '123456',
      httpClientFactory: () => client,
      requestTimeout: const Duration(minutes: 1),
      connectTimeout: const Duration(minutes: 1),
    );
    final pending = api.heartbeat(
      clientId: 'a' * 32,
      secret: 's' * 32,
      device: WorkshopDeviceSnapshot(
        state: 'ready',
        checkedAt: DateTime.now(),
        serial: '208F398D4834',
      ),
    );
    await pumpEventQueue();
    client.opens.single.complete(request);
    await pumpEventQueue();
    expect(response.listened, isTrue);
    api.close();
    await expectLater(pending, throwsA(isA<StateError>()));
    expect(request.aborted, isTrue);
  });

  test('close is idempotent', () {
    final client = _ControlledHttpClient();
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:8770'),
      '123456',
      httpClientFactory: () => client,
    );
    api.close();
    api.close();
    expect(client.closes, 1);
  });

  test('the bundle keeps its own longer deadline than a JSON call', () async {
    final bytes = Uint8List.fromList([1, 2, 3, 4]);
    final digest = sha256.convert(bytes).toString();
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    server.listen((request) async {
      await request.drain<void>();
      await Future<void>.delayed(const Duration(milliseconds: 120));
      try {
        request.response.headers.contentType = ContentType.json;
        request.response.write(jsonEncode({
          'ok': true,
          'id': 'b' * 32,
          'tag': 'local-0.3.0-local.1a2b3c4d',
          'manifest_sha256': 'c' * 64,
          'bundle_sha256': digest,
          'bytes': bytes.length,
          'zip_b64': base64Encode(bytes),
        }));
        await request.response.close();
      } on Object catch (_) {
        return;
      }
    });
    addTearDown(() => server.close(force: true));
    final api = RemoteSharedDeviceApi(
      Uri.parse('http://127.0.0.1:${server.port}'),
      '123456',
      requestTimeout: const Duration(milliseconds: 40),
      connectTimeout: const Duration(milliseconds: 40),
      bundleTimeout: const Duration(seconds: 1),
    );
    addTearDown(api.close);
    final bundle = await api.taskBundle(
      clientId: 'a' * 32,
      secret: 's' * 32,
      taskId: 'b' * 32,
      maxBytes: 1024,
    );
    expect(bundle, bytes);
  });
}
