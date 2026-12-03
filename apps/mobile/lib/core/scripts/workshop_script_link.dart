import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/foundation.dart';
import 'package:hive/hive.dart';

import '../managers/storage_manager.dart';
import 'usb_script.dart';
import 'usb_script_repository.dart';
import '../usb/usb_script_protocol.dart';
import 'workshop_client_identity.dart';

const _maxJsonBytes = 4 * 1024 * 1024;
const _taskIdPattern = r'^[0-9a-f]{32}$';
const _scriptIdPattern = r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$';

final _taskId = RegExp(_taskIdPattern);
final _scriptId = RegExp(_scriptIdPattern);

class WorkshopScriptHttpException implements Exception {
  const WorkshopScriptHttpException(this.status, this.message);

  final int status;
  final String message;

  @override
  String toString() => message;
}

class WorkshopScriptTask {
  const WorkshopScriptTask({
    required this.id,
    required this.mode,
    required this.scriptId,
    required this.title,
    required this.body,
    required this.bodySha256,
    this.baseRevision,
    this.baseSha256,
  });

  final String id;
  final String mode;
  final String scriptId;
  final String title;
  final String body;
  final String bodySha256;
  final int? baseRevision;
  final String? baseSha256;

  factory WorkshopScriptTask.fromJson(Map<dynamic, dynamic> value) {
    final id = value['id'];
    final mode = value['mode'];
    final scriptId = value['script_id'];
    final title = value['title'];
    final body = value['body'];
    final bodySha256 = value['body_sha256'];
    final baseRevision = value['base_revision'];
    final baseSha256 = value['base_sha256'];
    if (id is! String ||
        !_taskId.hasMatch(id) ||
        (mode != 'add' && mode != 'modify') ||
        scriptId is! String ||
        !_scriptId.hasMatch(scriptId) ||
        title is! String ||
        title.isEmpty ||
        title.length > 60 ||
        body is! String ||
        body.isEmpty ||
        bodySha256 is! String ||
        !RegExp(r'^[0-9a-f]{64}$').hasMatch(bodySha256) ||
        (mode == 'modify' &&
            (baseRevision is! int ||
                baseRevision < 1 ||
                baseSha256 is! String ||
                !RegExp(r'^[0-9a-f]{64}$').hasMatch(baseSha256)))) {
      throw const FormatException('共享脚本任务格式无效。');
    }
    return WorkshopScriptTask(
      id: id,
      mode: mode as String,
      scriptId: scriptId,
      title: title,
      body: body,
      bodySha256: bodySha256,
      baseRevision: baseRevision as int?,
      baseSha256: baseSha256 as String?,
    );
  }
}

abstract interface class WorkshopScriptApi {
  Future<Map<String, dynamic>> register({
    required String clientId,
    required String name,
    required String platform,
    required String appVersion,
    String? currentSecret,
  });

  void close();

  Future<List<Map<String, dynamic>>> sync({
    required String clientId,
    required String secret,
    required List<Map<String, Object?>> scripts,
  });

  Future<void> report({
    required String clientId,
    required String secret,
    required String taskId,
    required String status,
    required String detail,
    int? revision,
    required String bodySha256,
  });
}

class RemoteWorkshopScriptApi implements WorkshopScriptApi {
  RemoteWorkshopScriptApi(
    Uri baseUri,
    String code, {
    HttpClient Function()? httpClientFactory,
  })  : baseUri = _normalise(baseUri),
        _code = code.trim(),
        _client = (httpClientFactory ?? HttpClient.new)() {
    if (_code.isEmpty) throw const FormatException('配对码不能为空。');
  }

  final Uri baseUri;
  final String _code;
  final HttpClient _client;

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

  Future<Map<String, dynamic>> _json(
    String method,
    String path, {
    Map<String, Object?>? body,
    String? client,
  }) async {
    try {
      final request = await _client.openUrl(method, baseUri.resolve(path));
      request.headers.clear();
      _headers(client).forEach(request.headers.set);
      if (body != null) {
        request.headers.contentType = ContentType.json;
        final payload = utf8.encode(jsonEncode(body));
        request.contentLength = payload.length;
        request.add(payload);
      }
      final response = await request.close();
      final raw = await _read(response);
      if (response.statusCode < 200 || response.statusCode >= 300) {
        final message =
            _errorText(raw) ?? '工坊后端拒绝了脚本库请求（${response.statusCode}）。';
        throw WorkshopScriptHttpException(response.statusCode, message);
      }
      if (raw.isEmpty) return const {};
      final value = jsonDecode(utf8.decode(raw));
      if (value is! Map) throw const FormatException('工坊后端回复格式无效。');
      return Map<String, dynamic>.from(value);
    } on WorkshopScriptHttpException {
      rethrow;
    } on FormatException {
      rethrow;
    } on Object catch (error) {
      throw WorkshopScriptHttpException(0, '无法连接工坊脚本库：$error');
    }
  }

  static String? _errorText(List<int> raw) {
    try {
      final value = jsonDecode(utf8.decode(raw));
      if (value is Map && value['error'] is String) {
        return value['error'] as String;
      }
    } on Object {
      return null;
    }
    return null;
  }

  static Future<List<int>> _read(HttpClientResponse response) async {
    final builder = BytesBuilder(copy: false);
    await for (final chunk in response) {
      if (builder.length + chunk.length > _maxJsonBytes) {
        throw const FormatException('工坊后端回复过大。');
      }
      builder.add(chunk);
    }
    return builder.takeBytes();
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
        '/api/script-clients/register',
        client: currentSecret == null ? null : '$clientId.$currentSecret',
        body: {
          'client_id': clientId,
          'name': name,
          'platform': platform,
          'app_version': appVersion,
        },
      );

  @override
  void close() => _client.close(force: true);

  @override
  Future<List<Map<String, dynamic>>> sync({
    required String clientId,
    required String secret,
    required List<Map<String, Object?>> scripts,
  }) async {
    final value = await _json(
      'POST',
      '/api/script-clients/sync',
      client: '$clientId.$secret',
      body: {'scripts': scripts},
    );
    final records = value['tasks'];
    if (records is! List) throw const FormatException('共享脚本任务列表格式无效。');
    return [
      for (final record in records)
        if (record is Map) Map<String, dynamic>.from(record),
    ];
  }

  @override
  Future<void> report({
    required String clientId,
    required String secret,
    required String taskId,
    required String status,
    required String detail,
    int? revision,
    required String bodySha256,
  }) async {
    await _json(
      'POST',
      '/api/script-clients/tasks/$taskId',
      client: '$clientId.$secret',
      body: {
        'status': status,
        'detail': detail,
        'body_sha256': bodySha256,
        if (revision != null) 'revision': revision,
      },
    );
  }
}

class WorkshopScriptLibraryClient {
  WorkshopScriptLibraryClient({
    required this.api,
    required this.repository,
    required this.clientId,
    required this.name,
    required this.platform,
    this.interval = const Duration(seconds: 3),
    this.onChanged,
    this.onClientId,
  });

  final WorkshopScriptApi api;
  final UsbScriptRepository repository;
  String clientId;
  final String name;
  final String platform;
  final Duration interval;
  final void Function()? onChanged;
  final void Function(String)? onClientId;

  String? _secret;
  Timer? _timer;
  bool _busy = false;
  bool _closed = false;
  String _status = '未连接';

  String get status => _status;

  Future<void> start() async {
    if (_closed) return;
    await _register();
    if (_closed) return;
    await _tick();
    if (_closed) return;
    _timer = Timer.periodic(interval, (_) => unawaited(_tick()));
  }

  Future<void> _register({bool rotate = false}) async {
    if (rotate) {
      clientId = createUsbScriptId();
      _secret = null;
    }
    try {
      final value = await api.register(
        clientId: clientId,
        name: name,
        platform: platform,
        appVersion: '1',
        currentSecret: _secret,
      );
      final secret = value['client_secret'];
      if (secret is! String || secret.length < 24 || secret.length > 128) {
        throw const FormatException('脚本库客户端凭据格式无效。');
      }
      _secret = secret;
      onClientId?.call(clientId);
    } on WorkshopScriptHttpException catch (error) {
      if (error.status == 409 && !rotate) {
        await _register(rotate: true);
        return;
      }
      rethrow;
    }
  }

  ({List<Map<String, Object?>> records, int skipped}) _payload(
    List<UsbScript> scripts,
  ) {
    final now = DateTime.now().millisecondsSinceEpoch;
    final records = <Map<String, Object?>>[];
    var skipped = 0;
    for (final script in scripts) {
      try {
        validateUsbScript(script.body, capability: UsbKeyboardCapability.standardV1);
      } on UsbScriptValidationException {
        skipped++;
        continue;
      }
      if (!_scriptId.hasMatch(script.id) ||
          script.title.isEmpty ||
          script.title.length > 60) {
        skipped++;
        continue;
      }
      records.add({
        'id': script.id,
        'title': script.title,
        'body': script.body,
        'revision': script.revision,
        if (script.previousBody != null) 'previous_body': script.previousBody,
        if (script.previousTitle != null)
          'previous_title': script.previousTitle,
        'updated_at': script.updatedAt > 0 ? script.updatedAt : now,
      });
    }
    return (records: records, skipped: skipped);
  }

  Future<void> _tick() async {
    final secret = _secret;
    if (_closed || _busy || secret == null) return;
    _busy = true;
    try {
      final scripts = await repository.load();
      final prepared = _payload(scripts);
      final tasks = await api.sync(
        clientId: clientId,
        secret: secret,
        scripts: prepared.records,
      );
      for (final raw in tasks) {
        if (_closed) return;
        await _apply(WorkshopScriptTask.fromJson(raw));
      }
      if (tasks.isEmpty) {
        _status = prepared.skipped == 0
            ? '已同步 · ${prepared.records.length} 个本地脚本'
            : '已同步 · ${prepared.records.length} 个脚本，'
                '${prepared.skipped} 个旧草稿未通过协议校验';
      }
      onChanged?.call();
    } on WorkshopScriptHttpException catch (error) {
      if (error.status == 403 && !_closed) {
        try {
          await _register(rotate: true);
          _status = '已重新连接';
        } on Object catch (registerError) {
          _status = '脚本库未连接：$registerError';
        }
      } else {
        _status = error.message;
      }
      onChanged?.call();
    } on Object catch (error) {
      _status = '脚本库同步未完成：$error';
      onChanged?.call();
    } finally {
      _busy = false;
    }
  }

  Future<void> _apply(WorkshopScriptTask task) async {
    final secret = _secret;
    if (secret == null) return;
    final UsbScriptRemoteResult result;
    try {
      validateUsbScript(task.body, capability: UsbKeyboardCapability.standardV1);
      result = await repository.applyRemote(UsbScriptRemoteEdit(
        taskId: task.id,
        mode: task.mode,
        scriptId: task.scriptId,
        title: task.title,
        body: task.body,
        bodySha256: task.bodySha256,
        baseRevision: task.baseRevision,
        baseSha256: task.baseSha256,
      ));
    } on Object catch (error) {
      await _reportFailure(task, secret, '$error');
      _status = '脚本库未应用：$error';
      onChanged?.call();
      return;
    }
    if (!result.saved) {
      await _reportFailure(task, secret, result.detail);
      _status = '脚本库未应用：${result.detail}';
      onChanged?.call();
      return;
    }
    try {
      await api.report(
        clientId: clientId,
        secret: secret,
        taskId: task.id,
        status: 'applied',
        detail: task.mode == 'add' ? '已新增到本地脚本库' : '已更新本地脚本库',
        revision: result.revision,
        bodySha256: result.bodySha256,
      );
      _status = '已保存 ${task.title}（版本 ${result.revision}），未上传或执行';
    } on Object catch (error) {
      _status = '已保存 ${task.title}（版本 ${result.revision}），'
          '回执尚未确认，稍后重试：$error';
    }
    onChanged?.call();
  }

  Future<void> _reportFailure(
    WorkshopScriptTask task,
    String secret,
    String detail,
  ) async {
    try {
      await api.report(
        clientId: clientId,
        secret: secret,
        taskId: task.id,
        status: 'failed',
        detail: detail,
        bodySha256: task.bodySha256,
      );
    } on Object {
      return;
    }
  }

  void close() {
    _closed = true;
    _timer?.cancel();
    _timer = null;
    api.close();
  }
}

class WorkshopScriptLink {
  WorkshopScriptLink._();

  static final WorkshopScriptLink instance = WorkshopScriptLink._();

  WorkshopScriptLibraryClient? _client;
  Uri? _api;
  String? _token;
  String? _clientId;
  final ValueNotifier<int> changes = ValueNotifier<int>(0);
  final ValueNotifier<String> status = ValueNotifier<String>('未连接共享工坊');

  bool get configured => _client != null;

  String? get clientId => _client?.clientId;

  Future<void> configure(
    Uri api,
    String token, {
    UsbScriptRepository? repository,
    String? clientId,
    Duration interval = const Duration(seconds: 2),
  }) async {
    if (_client != null && _api == api && _token == token) return;
    clear();
    WorkshopScriptLibraryClient? client;
    try {
      final repo = repository ??
          HiveUsbScriptRepository(Hive.box(StorageManager.boxSettings));
      final id = clientId ?? (_clientId ??= workshopProcessClientId());
      client = WorkshopScriptLibraryClient(
        api: RemoteWorkshopScriptApi(api, token),
        repository: repo,
        clientId: id,
        name: workshopClientName(id, _platformName()),
        platform: _platformName(),
        interval: interval,
        onChanged: () => changes.value++,
        onClientId: (value) => _clientId = value,
      );
      _api = api;
      _token = token;
      _client = client;
      status.value = '正在连接共享脚本库…';
      await client.start();
      if (identical(_client, client)) status.value = client.status;
    } on Object catch (error) {
      if (identical(_client, client)) {
        _client = null;
        _api = null;
        _token = null;
        status.value = '脚本库未连接：$error';
      }
      client?.close();
    }
  }

  void clear() {
    _client?.close();
    _client = null;
    _api = null;
    _token = null;
    status.value = '未连接共享工坊';
  }

  static String _platformName() {
    if (Platform.isAndroid) return 'android';
    if (Platform.isWindows) return 'windows';
    if (Platform.isLinux) return 'linux';
    if (Platform.isMacOS) return 'macos';
    return 'other';
  }
}
