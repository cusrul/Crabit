import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

const _maxJsonBytes = 4 * 1024 * 1024;
const _maxReleaseBytes = 32 * 1024 * 1024;
const _defaultConnectTimeout = Duration(seconds: 10);
const _defaultRequestTimeout = Duration(seconds: 30);
const _defaultBundleTimeout = Duration(minutes: 3);
const _idPattern = r'^[0-9a-f]{32}$';
const _digestPattern = r'^[0-9a-f]{64}$';

final _clientId = RegExp(_idPattern);
final _taskId = RegExp(_idPattern);
final _digest = RegExp(_digestPattern);
final _tag = RegExp(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$');
final _serial = RegExp(r'^[A-Za-z0-9:_-]{1,64}$');

void _ignoreTransientFailure(Object error) {}

class WorkshopApiException implements Exception {
  const WorkshopApiException(this.status, this.message);

  final int status;
  final String message;

  @override
  String toString() => message;
}

class WorkshopDeviceSnapshot {
  const WorkshopDeviceSnapshot({
    required this.state,
    required this.checkedAt,
    this.serial,
    this.scheme,
    this.layout,
    this.build,
    this.detail,
  });

  final String state;
  final DateTime checkedAt;
  final String? serial;
  final String? scheme;
  final int? layout;
  final String? build;
  final String? detail;

  bool get ready => state == 'ready' && serial != null;

  Map<String, Object?> toJson() => {
        'state': state,
        'checked_at': checkedAt.millisecondsSinceEpoch ~/ 1000,
        if (serial != null) 'serial': serial,
        if (scheme != null) 'scheme': scheme,
        if (layout != null) 'layout': layout,
        if (build != null) 'build': build,
        if (detail != null) 'detail': detail,
      };
}

class WorkshopFlashTask {
  const WorkshopFlashTask({
    required this.id,
    required this.status,
    required this.clientId,
    required this.tag,
    required this.manifestSha256,
    required this.bundleSha256,
    required this.deviceSerial,
  });

  final String id;
  final String status;
  final String clientId;
  final String tag;
  final String manifestSha256;
  final String bundleSha256;
  final String deviceSerial;

  factory WorkshopFlashTask.fromJson(Map<dynamic, dynamic> value) {
    final id = value['id'];
    final status = value['status'];
    final clientId = value['client_id'];
    final tag = value['tag'];
    final manifest = value['manifest_sha256'];
    final bundle = value['bundle_sha256'];
    final serial = value['device_serial'];
    if (id is! String ||
        !_taskId.hasMatch(id) ||
        status is! String ||
        clientId is! String ||
        !_clientId.hasMatch(clientId) ||
        tag is! String ||
        !_tag.hasMatch(tag) ||
        manifest is! String ||
        !_digest.hasMatch(manifest) ||
        bundle is! String ||
        !_digest.hasMatch(bundle) ||
        serial is! String ||
        !_serial.hasMatch(serial)) {
      throw const FormatException('共享写入任务格式无效。');
    }
    return WorkshopFlashTask(
      id: id,
      status: status,
      clientId: clientId,
      tag: tag,
      manifestSha256: manifest,
      bundleSha256: bundle,
      deviceSerial: serial,
    );
  }
}

class WorkshopFlashPrompt {
  const WorkshopFlashPrompt({
    required this.tag,
    required this.deviceSerial,
    required this.manifestSha256,
    required this.clientName,
    required this.summary,
  });

  final String tag;
  final String deviceSerial;
  final String manifestSha256;
  final String clientName;
  final String summary;
}

class WorkshopFlashOutcome {
  const WorkshopFlashOutcome({
    required this.succeeded,
    required this.detail,
    this.readback,
  });

  final bool succeeded;
  final String detail;
  final String? readback;
}

enum WorkshopFlashSync { pending, synced, unsynced }

class WorkshopFlashExecution {
  const WorkshopFlashExecution({
    required this.outcome,
    required this.taskId,
    required this.tag,
    required this.deviceSerial,
    required this.manifestSha256,
    this.sync = WorkshopFlashSync.pending,
    this.syncError,
  });

  final WorkshopFlashOutcome outcome;
  final String taskId;
  final String tag;
  final String deviceSerial;
  final String manifestSha256;
  final WorkshopFlashSync sync;
  final String? syncError;

  WorkshopFlashExecution synced() => WorkshopFlashExecution(
        outcome: outcome,
        taskId: taskId,
        tag: tag,
        deviceSerial: deviceSerial,
        manifestSha256: manifestSha256,
        sync: WorkshopFlashSync.synced,
      );

  WorkshopFlashExecution unsynced(Object error) => WorkshopFlashExecution(
        outcome: outcome,
        taskId: taskId,
        tag: tag,
        deviceSerial: deviceSerial,
        manifestSha256: manifestSha256,
        sync: WorkshopFlashSync.unsynced,
        syncError: '$error',
      );
}

enum WorkshopFlashReportStatus { accepted, rejected, failed }

class WorkshopFlashReport {
  const WorkshopFlashReport(this.status, {this.message});

  final WorkshopFlashReportStatus status;
  final String? message;
}

abstract interface class WorkshopFlashPreparation {
  String get deviceSerial;
  String get summary;
  Future<WorkshopFlashOutcome> write();

  /// Removes any local staging data when the write is not attempted.
  Future<void> discard();
}

abstract interface class WorkshopSharedDeviceExecutor {
  String get clientName;
  String get platform;

  Future<WorkshopDeviceSnapshot> inspect();

  Future<WorkshopFlashPreparation> prepare(
    WorkshopFlashTask task,
    Uint8List bundle,
  );
}

abstract interface class SilentWorkshopDeviceInspector {
  Future<WorkshopDeviceSnapshot> inspectSilently();
}

Future<WorkshopDeviceSnapshot> inspectWorkshopDeviceSilently(
  WorkshopSharedDeviceExecutor executor,
) {
  if (executor is SilentWorkshopDeviceInspector) {
    return (executor as SilentWorkshopDeviceInspector).inspectSilently();
  }
  return executor.inspect();
}

abstract interface class WorkshopSharedDeviceApi {
  void close();

  Future<Map<String, dynamic>> register({
    required String clientId,
    required String name,
    required String platform,
    required String appVersion,
    String? currentSecret,
  });

  Future<void> heartbeat({
    required String clientId,
    required String secret,
    required WorkshopDeviceSnapshot device,
  });

  Future<List<Map<String, dynamic>>> tasks({
    required String clientId,
    required String secret,
  });

  Future<Uint8List> taskBundle({
    required String clientId,
    required String secret,
    required String taskId,
    required int maxBytes,
  });

  Future<void> accept({
    required String clientId,
    required String secret,
    required String taskId,
    required String deviceSerial,
    required String manifestSha256,
  });

  Future<void> reject({
    required String clientId,
    required String secret,
    required String taskId,
    required String detail,
  });

  Future<void> report({
    required String clientId,
    required String secret,
    required String taskId,
    required String status,
    required String detail,
    String? readback,
  });
}

class _InFlightRequest {
  HttpClientRequest? request;
  StreamSubscription<List<int>>? subscription;
  void Function()? onAbort;
  bool _aborted = false;
  final Completer<void> _abort = Completer<void>();

  bool get aborted => _aborted;

  Future<void> get abortSignal => _abort.future;

  void attach(HttpClientRequest value) {
    if (_aborted) {
      _abortRequest(value);
      return;
    }
    request = value;
  }

  void abort() {
    if (_aborted) return;
    _aborted = true;
    if (!_abort.isCompleted) _abort.complete();
    onAbort?.call();
    final active = subscription;
    subscription = null;
    if (active != null) unawaited(active.cancel());
    final value = request;
    if (value != null) _abortRequest(value);
  }

  static void _abortRequest(HttpClientRequest value) {
    try {
      value.abort();
    } on Object catch (_) {
      return;
    }
  }
}

class RemoteSharedDeviceApi implements WorkshopSharedDeviceApi {
  RemoteSharedDeviceApi(
    Uri baseUri,
    String code, {
    HttpClient Function()? httpClientFactory,
    this.connectTimeout = _defaultConnectTimeout,
    this.requestTimeout = _defaultRequestTimeout,
    this.bundleTimeout = _defaultBundleTimeout,
  })  : baseUri = _normalise(baseUri),
        _code = code.trim(),
        _client = (httpClientFactory ?? HttpClient.new)() {
    if (_code.isEmpty) throw const FormatException('配对码不能为空。');
    _client.connectionTimeout = connectTimeout;
  }

  final Uri baseUri;
  final String _code;
  final HttpClient _client;
  final Duration connectTimeout;
  final Duration requestTimeout;
  final Duration bundleTimeout;
  final Set<_InFlightRequest> _inFlight = <_InFlightRequest>{};
  bool _closed = false;

  @override
  void close() {
    if (_closed) return;
    _closed = true;
    for (final active in _inFlight.toList()) {
      active.abort();
    }
    _inFlight.clear();
    _client.close(force: true);
  }

  static Uri _normalise(Uri value) {
    final scheme = value.scheme.toLowerCase();
    if ((scheme != 'http' && scheme != 'https') ||
        value.host.isEmpty ||
        !value.hasPort ||
        value.userInfo.isNotEmpty ||
        value.hasQuery ||
        value.hasFragment ||
        (value.path.isNotEmpty && value.path != '/')) {
      throw const FormatException('工坊后端地址无效。');
    }
    return Uri(scheme: scheme, host: value.host, port: value.port, path: '/');
  }

  Map<String, String> _headers(String? client) => {
        'x-crabit-code': _code,
        'Accept': 'application/json',
        if (client != null) 'x-crabit-client': client,
      };

  String _clientHeader(String clientId, String secret) => '$clientId.$secret';

  Future<Map<String, dynamic>> _json(
    String method,
    String path, {
    Map<String, Object?>? body,
    String? client,
    int maxBytes = _maxJsonBytes,
    Duration? timeout,
  }) async {
    if (_closed) throw StateError('共享设备连接已关闭。');
    final deadline = timeout ?? requestTimeout;
    final watch = Stopwatch()..start();
    Duration remaining() {
      final left = deadline - watch.elapsed;
      if (left <= Duration.zero) throw TimeoutException('共享设备后端请求超时。');
      return left;
    }

    final active = _InFlightRequest();
    _inFlight.add(active);
    try {
      final opening = _client.openUrl(method, baseUri.resolve(path));
      unawaited(opening.then(active.attach, onError: (Object _) {}));
      final request = await _untilAbort(active, opening.timeout(remaining()));
      if (_closed) throw StateError('共享设备连接已关闭。');
      request.headers.clear();
      _headers(client).forEach(request.headers.set);
      if (body != null) {
        request.headers.contentType = ContentType.json;
        final payload = utf8.encode(jsonEncode(body));
        request.contentLength = payload.length;
        request.add(payload);
      }
      final response =
          await _untilAbort(active, request.close().timeout(remaining()));
      final raw = await _read(response, maxBytes, remaining(), active);
      if (response.statusCode < 200 || response.statusCode >= 300) {
        String message = '工坊后端拒绝了请求（${response.statusCode}）。';
        try {
          final value = jsonDecode(utf8.decode(raw));
          if (value is Map && value['error'] is String) {
            message = value['error'] as String;
          }
        } on Object catch (error) {
          _ignoreTransientFailure(error);
        }
        throw WorkshopApiException(response.statusCode, message);
      }
      if (raw.isEmpty) return const {};
      final value = jsonDecode(utf8.decode(raw));
      if (value is! Map) throw const FormatException('工坊后端回复格式无效。');
      return Map<String, dynamic>.from(value);
    } on TimeoutException {
      active.abort();
      throw const WorkshopApiException(0, '共享设备后端请求超时。');
    } finally {
      _inFlight.remove(active);
    }
  }

  static int _encodedJsonLimit(int rawBytes) =>
      ((rawBytes + 2) ~/ 3) * 4 + 4096;

  static Future<T> _untilAbort<T>(
    _InFlightRequest active,
    Future<T> operation,
  ) {
    if (active.aborted) {
      return Future<T>.error(StateError('共享设备连接已关闭。'));
    }
    return Future.any<T>([
      operation,
      active.abortSignal.then<T>((_) => throw StateError('共享设备连接已关闭。')),
    ]);
  }

  static Future<Uint8List> _read(
    HttpClientResponse response,
    int maxBytes,
    Duration timeout,
    _InFlightRequest active,
  ) {
    if (active.aborted) {
      return Future<Uint8List>.error(StateError('共享设备连接已关闭。'));
    }
    final builder = BytesBuilder(copy: false);
    final done = Completer<Uint8List>();
    Timer? timer;
    late final StreamSubscription<List<int>> subscription;
    void fail(Object error) {
      if (!done.isCompleted) done.completeError(error);
    }

    active.onAbort = () {
      timer?.cancel();
      fail(StateError('共享设备连接已关闭。'));
    };
    timer = Timer(timeout, () {
      fail(TimeoutException('共享设备后端回复超时。'));
      active.abort();
    });
    subscription = response.listen(
      (chunk) {
        if (done.isCompleted) return;
        if (builder.length + chunk.length > maxBytes) {
          timer?.cancel();
          fail(const FormatException('工坊后端回复过大。'));
          active.abort();
          return;
        }
        builder.add(chunk);
      },
      onError: (Object error, StackTrace stack) {
        timer?.cancel();
        fail(error);
      },
      onDone: () {
        timer?.cancel();
        if (!done.isCompleted) done.complete(builder.takeBytes());
      },
      cancelOnError: true,
    );
    active.subscription = subscription;
    return done.future;
  }

  @override
  Future<Map<String, dynamic>> register({
    required String clientId,
    required String name,
    required String platform,
    required String appVersion,
    String? currentSecret,
  }) =>
      _json(
        'POST',
        '/api/clients/register',
        client: currentSecret == null
            ? null
            : _clientHeader(clientId, currentSecret),
        body: {
          'client_id': clientId,
          'name': name,
          'platform': platform,
          'app_version': appVersion,
        },
      );

  Future<Map<String, dynamic>> listClients() => _json('GET', '/api/clients');

  Future<Map<String, dynamic>> listReleases() =>
      _json('GET', '/api/firmware/library');

  Future<Map<String, dynamic>> listTasks() => _json('GET', '/api/shared/tasks');

  Future<Map<String, dynamic>> requestCheck() =>
      _json('POST', '/api/shared/check', body: const {});

  Future<Map<String, dynamic>> requestFlash({
    required String tag,
    String? clientId,
    String? deviceSerial,
  }) =>
      _json('POST', '/api/shared/tasks/flash', body: {
        'tag': tag,
        if (clientId != null) 'client_id': clientId,
        if (deviceSerial != null) 'device_serial': deviceSerial,
      });

  @override
  Future<void> heartbeat({
    required String clientId,
    required String secret,
    required WorkshopDeviceSnapshot device,
  }) async {
    await _json(
      'POST',
      '/api/clients/heartbeat',
      client: _clientHeader(clientId, secret),
      body: {'device': device.toJson()},
    );
  }

  @override
  Future<List<Map<String, dynamic>>> tasks({
    required String clientId,
    required String secret,
  }) async {
    final value = await _json(
      'GET',
      '/api/clients/tasks',
      client: _clientHeader(clientId, secret),
    );
    final records = value['tasks'];
    if (records is! List) throw const FormatException('共享任务列表格式无效。');
    return [
      for (final record in records)
        if (record is Map) Map<String, dynamic>.from(record),
    ];
  }

  @override
  Future<Uint8List> taskBundle({
    required String clientId,
    required String secret,
    required String taskId,
    required int maxBytes,
  }) async {
    final value = await _json(
      'GET',
      '/api/clients/tasks/$taskId/release',
      client: _clientHeader(clientId, secret),
      maxBytes: _encodedJsonLimit(maxBytes),
      timeout: bundleTimeout,
    );
    final encoded = value['zip_b64'];
    final bytes = value['bytes'];
    final digest = value['bundle_sha256'];
    if (encoded is! String ||
        bytes is! int ||
        bytes <= 0 ||
        bytes > maxBytes ||
        digest is! String ||
        !_digest.hasMatch(digest)) {
      throw const FormatException('共享固件包格式无效。');
    }
    final Uint8List payload;
    try {
      payload = base64Decode(encoded);
    } on FormatException {
      throw const FormatException('共享固件包不是有效的 base64。');
    }
    if (payload.length != bytes ||
        payload.length > maxBytes ||
        sha256.convert(payload).toString() != digest) {
      throw const FormatException('共享固件包摘要不匹配。');
    }
    return payload;
  }

  @override
  Future<void> accept({
    required String clientId,
    required String secret,
    required String taskId,
    required String deviceSerial,
    required String manifestSha256,
  }) async {
    await _json(
      'POST',
      '/api/clients/tasks/$taskId/accept',
      client: _clientHeader(clientId, secret),
      body: {
        'device_serial': deviceSerial,
        'manifest_sha256': manifestSha256,
      },
    );
  }

  @override
  Future<void> reject({
    required String clientId,
    required String secret,
    required String taskId,
    required String detail,
  }) async {
    await _json(
      'POST',
      '/api/clients/tasks/$taskId/reject',
      client: _clientHeader(clientId, secret),
      body: {'detail': detail},
    );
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
    await _json(
      'POST',
      '/api/clients/tasks/$taskId/status',
      client: _clientHeader(clientId, secret),
      body: {
        'status': status,
        'detail': detail,
        if (readback != null) 'readback': readback,
      },
    );
  }
}

typedef WorkshopFlashConfirmer = Future<bool> Function(
    WorkshopFlashPrompt prompt);

final Map<String, String> _deviceSecrets = <String, String>{};

class WorkshopSharedDeviceWorker {
  WorkshopSharedDeviceWorker({
    required this.api,
    required this.executor,
    required this.confirmFlash,
    this.pollInterval = const Duration(seconds: 1),
    this.heartbeatInterval = const Duration(seconds: 5),
    this.onChanged,
    String? clientId,
    this.clientName,
    this.credentialNamespace = '',
    this.onClientId,
  }) : clientId = clientId ?? _randomId();

  final WorkshopSharedDeviceApi api;
  final WorkshopSharedDeviceExecutor executor;
  final WorkshopFlashConfirmer confirmFlash;
  final Duration pollInterval;
  final Duration heartbeatInterval;
  final void Function()? onChanged;
  String clientId;
  final String? clientName;
  final String credentialNamespace;
  final void Function(String)? onClientId;

  String get displayName => clientName ?? executor.clientName;

  String? _secret;
  WorkshopDeviceSnapshot? _device;
  Timer? _poll;
  Timer? _heartbeat;
  bool _busy = false;
  bool _closed = false;
  bool _closing = false;
  bool _writeActive = false;
  bool _authFailed = false;
  bool _reauthenticating = false;
  bool _started = false;
  Future<void>? _starting;
  Future<void>? _beating;
  String? _flashingTaskId;
  final Set<String> _attemptedFlashingTasks = <String>{};
  final Completer<void> _finished = Completer<void>();
  String _status = '';
  WorkshopFlashExecution? _lastFlashResult;

  String get status => _status;

  WorkshopFlashExecution? get lastFlashResult => _lastFlashResult;

  Future<void> get finished => _finished.future;

  bool get started => _started;

  bool get writeActive => _writeActive || _flashingTaskId != null;

  String get _secretKey => '$credentialNamespace|$clientId';

  static String _randomId() {
    final random = Random.secure();
    return [
      for (var i = 0; i < 16; i++)
        random.nextInt(256).toRadixString(16).padLeft(2, '0'),
    ].join();
  }

  Future<void> start() {
    if (_closed || _started) return Future<void>.value();
    return _starting ??= _start().whenComplete(() => _starting = null);
  }

  Future<void> _start() async {
    await _register();
    if (_closed) return;
    await _refreshDevice();
    if (_closed) return;
    _started = true;
    _poll = Timer.periodic(pollInterval, (_) => unawaited(_tick()));
    _heartbeat = Timer.periodic(heartbeatInterval, (_) => unawaited(_beat()));
    await _tick();
  }

  Future<void> _register({bool allowRotate = true}) async {
    final current = _deviceSecrets[_secretKey] ?? _secret;
    try {
      final values = await api.register(
        clientId: clientId,
        name: displayName,
        platform: executor.platform,
        appVersion: '1',
        currentSecret: current,
      );
      _acceptSecret(values);
    } on WorkshopApiException catch (error) {
      if (allowRotate && error.status == 409) {
        _deviceSecrets.remove(_secretKey);
        clientId = _randomId();
        _secret = null;
        onClientId?.call(clientId);
        await _register(allowRotate: false);
        return;
      }
      rethrow;
    }
  }

  void _acceptSecret(Map<String, dynamic> values) {
    final secret = values['client_secret'];
    if (secret is! String || secret.length < 24 || secret.length > 128) {
      throw const FormatException('工坊客户端凭据格式无效。');
    }
    _secret = secret;
    _deviceSecrets[_secretKey] = secret;
    _authFailed = false;
  }

  Future<bool> _reauthenticate() async {
    if (_reauthenticating) return false;
    _reauthenticating = true;
    try {
      await _register(allowRotate: !writeActive);
      _setStatus('工坊授权已刷新；不会重写已确认的写入或迁移任务。');
      return true;
    } on Object {
      _authFailed = true;
      _secret = null;
      _setStatus('工坊授权已失效：本次没有自动改写或迁移任务，请重新连接。');
      return false;
    } finally {
      _reauthenticating = false;
    }
  }

  Future<void> _refreshDevice() async {
    final snapshot = await executor.inspect();
    _device = snapshot;
    await _beat();
    onChanged?.call();
  }

  Future<void> _beat() =>
      _beating ??= _beatOnce().whenComplete(() => _beating = null);

  Future<void> _beatOnce() async {
    final secret = _secret;
    final device = _device;
    if ((_closed && !_writeActive) ||
        _authFailed ||
        secret == null ||
        device == null) {
      return;
    }
    try {
      await api.heartbeat(clientId: clientId, secret: secret, device: device);
    } on WorkshopApiException catch (error) {
      if (error.status == 401 || error.status == 403) {
        final recovered = await _reauthenticate();
        if (recovered) return;
      }
      _ignoreTransientFailure(error);
    } on Object catch (error) {
      _ignoreTransientFailure(error);
    }
  }

  Future<void> _tick() async {
    if (_closed || _busy || _secret == null) return;
    _busy = true;
    try {
      final tasks = await api.tasks(clientId: clientId, secret: _secret!);
      for (final raw in tasks) {
        if (_closed) return;
        final kind = raw['kind'];
        final status = raw['status'];
        if (kind == 'inspect' && status == 'pending') {
          await _inspectTask(raw);
        } else if (kind == 'flash' && status == 'pending') {
          final task = WorkshopFlashTask.fromJson(raw);
          if (task.id != _flashingTaskId &&
              _attemptedFlashingTasks.add(task.id)) {
            await _flashTask(task);
          }
        }
      }
    } on WorkshopApiException catch (error) {
      if (error.status == 401 || error.status == 403) {
        await _reauthenticate();
      } else {
        _setStatus(error.message);
      }
    } on Object catch (error) {
      _setStatus('$error');
    } finally {
      _busy = false;
    }
  }

  Future<void> _inspectTask(Map<String, dynamic> raw) async {
    final id = raw['id'];
    final secret = _secret;
    if (id is! String || !_taskId.hasMatch(id) || secret == null) return;
    final WorkshopDeviceSnapshot snapshot;
    try {
      snapshot = await executor.inspect();
      _device = snapshot;
      await _beat();
    } on Object catch (error) {
      _setStatus('检查失败：$error');
      try {
        await api.report(
          clientId: clientId,
          secret: _secret ?? secret,
          taskId: id,
          status: 'failed',
          detail: '$error',
        );
      } on Object catch (_) {
        onChanged?.call();
        return;
      }
      onChanged?.call();
      return;
    }
    final detail = _describe(snapshot);
    final localStatus =
        snapshot.ready ? '已检查手表 ${snapshot.serial}' : '检查完成：${snapshot.state}';
    _setStatus(localStatus);
    try {
      await api.report(
        clientId: clientId,
        secret: _secret ?? secret,
        taskId: id,
        status: 'succeeded',
        detail: detail,
        readback: detail,
      );
    } on Object catch (error) {
      _setStatus('$localStatus（检查结果尚未同步：$error）');
    }
    onChanged?.call();
  }

  Future<void> _flashTask(WorkshopFlashTask task) async {
    final secret = _secret;
    if (secret == null) return;
    _flashingTaskId = task.id;
    WorkshopFlashPreparation? preparation;
    var writeStarted = false;
    WorkshopFlashOutcome? localOutcome;
    try {
      _setStatus('正在核对 ${task.tag} 与手表 ${task.deviceSerial}…');
      final bundle = await api.taskBundle(
        clientId: clientId,
        secret: _secret ?? secret,
        taskId: task.id,
        maxBytes: _maxReleaseBytes,
      );
      if (_closed) return;
      preparation = await executor.prepare(task, bundle);
      if (_closed) return;
      if (!_sameWatchSerial(preparation.deviceSerial, task.deviceSerial)) {
        throw StateError('连接的手表与请求绑定的手表不一致，未写入。');
      }
      final snapshot = WorkshopDeviceSnapshot(
        state: 'ready',
        checkedAt: DateTime.now(),
        serial: preparation.deviceSerial,
        detail: '正在等待用户确认',
      );
      _device = snapshot;
      await _beat();
      final confirmed = await confirmFlash(
        WorkshopFlashPrompt(
          tag: task.tag,
          deviceSerial: task.deviceSerial,
          manifestSha256: task.manifestSha256,
          clientName: displayName,
          summary: preparation.summary,
        ),
      );
      if (_closed) return;
      if (!confirmed) {
        await api.reject(
          clientId: clientId,
          secret: _secret ?? secret,
          taskId: task.id,
          detail: '用户在 $displayName 取消了这次写入。',
        );
        _setStatus('已取消，未写入任何内容。');
        return;
      }
      _writeActive = true;
      await api.accept(
        clientId: clientId,
        secret: _secret ?? secret,
        taskId: task.id,
        deviceSerial: preparation.deviceSerial,
        manifestSha256: task.manifestSha256,
      );
      await api.report(
        clientId: clientId,
        secret: _secret ?? secret,
        taskId: task.id,
        status: 'running',
        detail: '执行端已确认，正在写入。',
      );
      _setStatus('正在写入，请保持连接和 App 运行。');
      writeStarted = true;
      localOutcome = await preparation.write();
      _lastFlashResult = _executionFor(task, localOutcome);
      _setStatus(localOutcome.detail);
      await _reportFlashOutcome(secret, task, localOutcome);
    } on Object catch (error) {
      if (localOutcome == null) {
        final failed = WorkshopFlashOutcome(
          succeeded: false,
          detail: writeStarted ? '写入失败：$error' : '写入未完成：$error',
        );
        localOutcome = failed;
        _lastFlashResult = _executionFor(task, failed);
        _setStatus(failed.detail);
        await _reportFlashOutcome(secret, task, failed);
      } else {
        _setStatus('${localOutcome.detail}（结果尚未同步：$error）');
      }
    } finally {
      try {
        if (preparation != null && !writeStarted) {
          try {
            await preparation.discard();
          } on Object catch (error) {
            _ignoreTransientFailure(error);
          }
        }
      } finally {
        _flashingTaskId = null;
        _writeActive = false;
        try {
          if (!_closed) {
            await _refreshDevice();
          }
        } on Object catch (error) {
          _ignoreTransientFailure(error);
        } finally {
          if (_closing) _finishClose();
          onChanged?.call();
        }
      }
    }
  }

  Future<void> _reportFlashOutcome(
    String secret,
    WorkshopFlashTask task,
    WorkshopFlashOutcome outcome,
  ) async {
    final current = _lastFlashResult;
    try {
      await api.report(
        clientId: clientId,
        secret: _secret ?? secret,
        taskId: task.id,
        status: outcome.succeeded ? 'succeeded' : 'failed',
        detail: outcome.detail,
        readback: outcome.readback,
      );
      if (identical(_lastFlashResult, current)) {
        _lastFlashResult = current?.synced() ??
            _executionFor(
              task,
              outcome,
              sync: WorkshopFlashSync.synced,
            );
      }
    } on Object catch (error) {
      if (identical(_lastFlashResult, current)) {
        _lastFlashResult =
            (current ?? _executionFor(task, outcome)).unsynced(error);
      }
      _setStatus('${outcome.detail}（结果尚未同步到共享设备：$error）');
    }
  }

  Future<WorkshopFlashReport> retryLastFlashReport() async {
    final result = _lastFlashResult;
    if (result == null) {
      return const WorkshopFlashReport(
        WorkshopFlashReportStatus.failed,
        message: '没有可重新上报的本地写入结果。',
      );
    }
    if (result.sync == WorkshopFlashSync.synced) {
      return const WorkshopFlashReport(
        WorkshopFlashReportStatus.accepted,
        message: '结果已经同步。',
      );
    }
    final secret = _secret;
    if (secret == null) {
      return const WorkshopFlashReport(
        WorkshopFlashReportStatus.failed,
        message: '共享设备连接不可用，本地结果仍保留。',
      );
    }
    try {
      await api.report(
        clientId: clientId,
        secret: secret,
        taskId: result.taskId,
        status: result.outcome.succeeded ? 'succeeded' : 'failed',
        detail: result.outcome.detail,
        readback: result.outcome.readback,
      );
      if (identical(_lastFlashResult, result)) {
        _lastFlashResult = result.synced();
      }
      _setStatus('${result.outcome.detail}（结果已同步）');
      return const WorkshopFlashReport(WorkshopFlashReportStatus.accepted);
    } on WorkshopApiException catch (error) {
      if (identical(_lastFlashResult, result)) {
        _lastFlashResult = result.unsynced(error);
      }
      final rejected = error.status >= 400 &&
          error.status < 500 &&
          error.status != 408 &&
          error.status != 429;
      _setStatus('${result.outcome.detail}（重新上报未完成：${error.message}）');
      return WorkshopFlashReport(
        rejected
            ? WorkshopFlashReportStatus.rejected
            : WorkshopFlashReportStatus.failed,
        message: error.message,
      );
    } on Object catch (error) {
      if (identical(_lastFlashResult, result)) {
        _lastFlashResult = result.unsynced(error);
      }
      _setStatus('${result.outcome.detail}（重新上报未完成：$error）');
      return WorkshopFlashReport(
        WorkshopFlashReportStatus.failed,
        message: '$error',
      );
    }
  }

  static WorkshopFlashExecution _executionFor(
    WorkshopFlashTask task,
    WorkshopFlashOutcome outcome, {
    WorkshopFlashSync sync = WorkshopFlashSync.pending,
    String? syncError,
  }) =>
      WorkshopFlashExecution(
        outcome: outcome,
        taskId: task.id,
        tag: task.tag,
        deviceSerial: task.deviceSerial,
        manifestSha256: task.manifestSha256,
        sync: sync,
        syncError: syncError,
      );

  static bool _sameWatchSerial(String? left, String? right) {
    if (left == null || right == null) return false;
    return left.trim().toUpperCase() == right.trim().toUpperCase();
  }

  static String _describe(WorkshopDeviceSnapshot snapshot) {
    if (!snapshot.ready) return 'state=${snapshot.state}';
    return 'serial=${snapshot.serial} scheme=${snapshot.scheme ?? ''} '
        'layout=${snapshot.layout ?? ''} build=${snapshot.build ?? ''}';
  }

  void _setStatus(String value) {
    _status = value;
    onChanged?.call();
  }

  void close() {
    if (_closed) return;
    _closed = true;
    _poll?.cancel();
    _poll = null;
    if (writeActive) {
      _closing = true;
      return;
    }
    _finishClose();
  }

  void _finishClose() {
    _started = false;
    _heartbeat?.cancel();
    _heartbeat = null;
    _closing = false;
    try {
      api.close();
    } on Object catch (error) {
      _ignoreTransientFailure(error);
    } finally {
      if (!_finished.isCompleted) _finished.complete();
    }
  }
}
