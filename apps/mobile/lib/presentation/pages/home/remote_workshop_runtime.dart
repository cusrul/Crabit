import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

import 'workshop_runtime.dart';

/// Default JSON timeout. Build and preview routes have their own, longer
/// limits because the backend runs Docker jobs behind them.
const _jsonTimeout = Duration(seconds: 20);
const _freezeTimeout = Duration(seconds: 150);
const _buildTimeout = Duration(seconds: 320);
const _bundleTimeout = Duration(seconds: 90);
const _releaseTimeout = Duration(minutes: 40);
const _previewConnectTimeout = Duration(seconds: 20);
const _previewFirstFrameTimeout = Duration(seconds: 155);
const _ackTimeout = Duration(seconds: 3);
const _chatStartTimeout = Duration(minutes: 22);
const _chatRequestTimeout = Duration(seconds: 60);
// The backend caps text at 8000 Unicode code points; Dart counts UTF-16 units.
const _maxChatText = 16000;

const _maxJsonBytes = 4 * 1024 * 1024;
const _maxBundleBytes = 32 * 1024 * 1024;
const _maxReleaseBytes = 8 * 1024 * 1024;

final _versionId = RegExp(r'^[0-9a-f]{32}$');
final _digest = RegExp(r'^[0-9a-f]{64}$');
final _proposalId = RegExp(r'^[0-9a-f]{32}$');
final _releaseTag = RegExp(r'^local-[A-Za-z0-9][A-Za-z0-9.+_-]{0,121}$');

/// Parses the address typed into the phone form.
///
/// Accepts `host:port`, `http://host:port/`, and `https://host:port/`. A port
/// is required: the backend prints one, and defaulting to 80 would silently
/// target a different service. Paths, queries, fragments and URL user-info
/// are rejected rather than silently discarded.
Uri parseWorkshopBackendUri(String input) {
  final text = input.trim();
  if (text.isEmpty) {
    throw const FormatException('请输入电脑上的后端地址。');
  }
  final withScheme = text.contains('://') ? text : 'http://$text';
  final uri = Uri.tryParse(withScheme);
  if (uri == null) {
    throw const FormatException('后端地址格式无效。');
  }
  final scheme = uri.scheme.toLowerCase();
  if (scheme != 'http' && scheme != 'https') {
    throw const FormatException('后端地址只支持 http 或 https。');
  }
  if (uri.host.isEmpty) {
    throw const FormatException('后端地址缺少主机名。');
  }
  if (uri.userInfo.isNotEmpty) {
    throw const FormatException('后端地址不能包含用户名或密码。');
  }
  if (!uri.hasPort) {
    throw const FormatException('后端地址需要端口，例如 192.0.2.1:8770。');
  }
  if (uri.hasQuery || uri.hasFragment) {
    throw const FormatException('后端地址不能包含查询参数或片段。');
  }
  if (uri.path.isNotEmpty && uri.path != '/') {
    throw const FormatException('后端地址不应包含路径。');
  }
  return Uri(scheme: scheme, host: uri.host, port: uri.port, path: '/');
}

/// A frozen or restored version owned by a LAN backend.
///
/// This handle deliberately has no directory or WSL path: only an opaque
/// backend id and its digest. The A7 deployment API stays Windows-only and
/// therefore only accepts the local [WorkshopVersion] type.
class RemoteWorkshopVersion implements WorkshopVersionHandle {
  RemoteWorkshopVersion(
    this.runtime,
    this.id,
    this.digest, {
    WorkshopSavedBuild? archivedBuild,
  }) : _archivedBuild = archivedBuild;

  final RemoteWorkshopRuntime runtime;
  final String id;
  @override
  final String digest;
  final WorkshopSavedBuild? _archivedBuild;

  @override
  WorkshopSavedBuild? get archivedBuild => _archivedBuild;

  @override
  String get label => digest.substring(0, 12);

  @override
  String get runtimeKey => 'remote:$id';

  /// Convenience for diagnostics and the preview WebSocket route.
  String get versionId => id;

  @override
  Future<WorkshopFlashBundle> fetchFlashBundle() => runtime._bundle(id);
}

/// A scoped text chat hosted by the LAN backend.
///
/// The backend keeps OpenCode loopback-bound and exposes only the bounded
/// chat routes, so this handle never carries a web URL or pairing link.
/// Author tools are executed inside the backend container; there is no client
/// pipe to drive, so the handler stays null and tool-only operations throw.
class _RemoteWorkshopAuthor
    implements WorkshopAuthor, WorkshopScopedChat, WorkshopChatProposals {
  _RemoteWorkshopAuthor(this.runtime, {required this.sharedWeb});

  final RemoteWorkshopRuntime runtime;
  final bool sharedWeb;
  @override
  bool usable = true;
  @override
  bool chatStarted = false;
  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  @override
  Uri get url => runtime.baseUri;

  @override
  Uri? get pairUrl => null;

  @override
  Future<Uri> pair() async {
    throw UnsupportedError('远程创作使用内置聊天，不提供 OpenCode 网页配对。');
  }

  @override
  Future<bool> startChat() async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    final data = await runtime._json(
      'POST',
      '/api/chat/start',
      timeout: _chatStartTimeout,
    );
    chatStarted = data['started'] == true;
    return chatStarted;
  }

  @override
  Future<void> stopChat() async {
    final data = await runtime._json('POST', '/api/chat/stop');
    if (data['started'] != false) {
      throw StateError('后端没有确认创作会话已停止。');
    }
    chatStarted = false;
  }

  @override
  Future<List<WorkshopChatMessage>> chatMessages() async {
    final data = await runtime._json('GET', '/api/chat/messages');
    final records = data['messages'];
    if (records is! List) throw StateError('后端聊天记录格式无效。');
    final messages = <WorkshopChatMessage>[];
    for (final record in records) {
      if (record is! Map) throw StateError('后端聊天记录格式无效。');
      final role = record['role'];
      final text = record['text'];
      if ((role != 'user' && role != 'assistant') ||
          text is! String ||
          text.isEmpty ||
          text.length > _maxChatText) {
        throw StateError('后端聊天记录格式无效。');
      }
      messages.add(WorkshopChatMessage(role: role as String, text: text));
    }
    return messages;
  }

  @override
  Future<void> sendChat(String text) async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    await runtime._json(
      'POST',
      '/api/chat/message',
      body: {'text': text},
      timeout: _chatRequestTimeout,
    );
  }

  @override
  Future<WorkshopChatProposal?> pendingChatProposal() async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    final data = await runtime._json('GET', '/api/chat/proposal');
    if (data['ok'] != true) throw StateError('后端提案响应格式无效。');
    final record = data['proposal'];
    if (record == null) return null;
    if (record is! Map) throw StateError('后端提案格式无效。');
    final id = record['id'];
    final tag = record['tag'];
    final manifest = record['manifest_sha256'];
    if (id is! String ||
        !_proposalId.hasMatch(id) ||
        tag is! String ||
        !_releaseTag.hasMatch(tag) ||
        manifest is! String ||
        !_digest.hasMatch(manifest)) {
      throw StateError('后端提案格式无效。');
    }
    return WorkshopChatProposal(
      id: id,
      tag: tag,
      manifestSha256: manifest,
    );
  }

  @override
  Future<WorkshopChatRelease> openChatProposal(String id) async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    if (!_proposalId.hasMatch(id)) throw StateError('提案编号无效。');
    final data = await runtime._json(
      'POST',
      '/api/chat/proposal/open',
      body: {'id': id},
      timeout: _chatRequestTimeout,
      maxBytes: _maxReleaseBytes,
    );
    if (data['ok'] != true) throw StateError('后端没有确认提案。');
    final tag = data['tag'];
    final manifest = data['manifest_sha256'];
    final encoded = data['zip_b64'];
    final bytes = data['bytes'];
    if (tag is! String ||
        !_releaseTag.hasMatch(tag) ||
        manifest is! String ||
        !_digest.hasMatch(manifest) ||
        encoded is! String ||
        bytes is! int ||
        bytes <= 0 ||
        bytes > _maxReleaseBytes) {
      throw StateError('后端固件包格式无效。');
    }
    Uint8List payload;
    try {
      payload = base64Decode(encoded);
    } on FormatException {
      throw StateError('后端固件包不是有效的 base64。');
    }
    if (payload.length != bytes) {
      throw StateError('后端固件包长度与回执不一致。');
    }
    return WorkshopChatRelease(
      tag: tag,
      manifestSha256: manifest,
      zipBase64: encoded,
      bytes: bytes,
    );
  }

  @override
  Future<void> rejectChatProposal(String id) async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    if (!_proposalId.hasMatch(id)) throw StateError('提案编号无效。');
    final data = await runtime._json(
      'POST',
      '/api/chat/proposal/reject',
      body: {'id': id},
    );
    if (data['ok'] != true) throw StateError('后端没有确认拒绝提案。');
  }

  @override
  Future<void> close() async {
    if (!usable) return;
    if (sharedWeb) {
      // Closing the embedded page must not stop the one container another
      // device may still be using. Windows owns cleanup when it turns LAN off.
      usable = false;
      return;
    }
    await stopChat();
    usable = false;
  }
}

/// The explicit `author-web` variant of the scoped author session.
///
/// Only this subtype is exposed as [WorkshopAuthorWebSession], so an older
/// backend keeps the previous text chat and can never be mistaken for a
/// shared web session.
class _RemoteWorkshopSharedAuthor extends _RemoteWorkshopAuthor
    implements WorkshopAuthorWebSession {
  _RemoteWorkshopSharedAuthor(super.runtime) : super(sharedWeb: true);

  @override
  Future<Uri> openAuthorWebPage() async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    return runtime.requestAuthorWebEntry();
  }

  @override
  Future<String?> authorPreviewVersion() async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    final data = await runtime._json('GET', '/api/chat/author-preview');
    if (data['ok'] != true) throw StateError('后端预览候选响应格式无效。');
    final value = data['version'];
    if (value == null) return null;
    if (value is! String || !_versionId.hasMatch(value)) {
      throw StateError('后端预览候选格式无效。');
    }
    return value;
  }

  @override
  Future<WorkshopPreview> previewAuthorCandidate(String versionId) async {
    if (!usable) throw StateError('OpenCode 创作会话已断开。');
    if (!_versionId.hasMatch(versionId)) throw StateError('预览候选编号无效。');
    return runtime._connectPreview(versionId);
  }
}

class _RemoteWorkshopPreview implements WorkshopPreview {
  _RemoteWorkshopPreview(
    this._socket,
    this._firstFrame,
    this._iterator,
  ) {
    // A controller (not an async* generator) keeps cancellation immediate:
    // an async* stream cannot be interrupted while it awaits moveNext().
    unawaited(_pump());
  }

  final WebSocket _socket;
  Uint8List? _firstFrame;
  final StreamIterator<dynamic> _iterator;
  final _frames = StreamController<Uint8List>();
  Future<void>? _closing;
  bool _closed = false;
  int _keySequence = 0;
  Completer<void>? _keyAck;

  @override
  String get diagnostics => '';

  @override
  Stream<Uint8List> get frames => _frames.stream;

  Future<void> _pump() async {
    final first = _firstFrame;
    _firstFrame = null;
    if (first != null && !_closed) _frames.add(first);
    try {
      while (!_closed && await _iterator.moveNext()) {
        final message = _iterator.current;
        if (message is String) {
          if (message == 'ack:$_keySequence') {
            final ack = _keyAck;
            if (ack != null && !ack.isCompleted) ack.complete();
            continue;
          }
          throw const FormatException('NanoUI 预览帧格式错误。');
        }
        if (message is List<int> && message.length == 1024) {
          if (!_closed) _frames.add(Uint8List.fromList(message));
          continue;
        }
        throw const FormatException('NanoUI 预览帧格式错误。');
      }
      if (!_frames.isClosed) await _frames.close();
    } catch (error, stack) {
      if (!_frames.isClosed) {
        _frames.addError(error, stack);
        await _frames.close();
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
      await ack.future.timeout(_ackTimeout);
    } on TimeoutException {
      throw StateError('模拟器没有确认按键。');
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
    _closed = true;
    try {
      await _iterator.cancel();
      await _socket.close().timeout(const Duration(seconds: 2));
    } catch (_) {
      // Closing an already broken preview is not an error.
    } finally {
      if (!_frames.isClosed) await _frames.close();
    }
  }
}

/// The App Workshop runtime backed by the one LAN development backend.
///
/// Every JSON route except `/api/health` sends `x-crabit-code`. The backend
/// already owns the OpenCode container and publishes builds itself; this class
/// never spawns processes and never retries a write.
/// A non-2xx answer, kept typed so callers can name the common 403 case.
class _BackendStatusError extends StateError {
  _BackendStatusError(super.message, this.status);

  final int status;
}

abstract interface class WorkshopRuntimeResource {
  void dispose();
}

class RemoteWorkshopRuntime
    implements
        WorkshopRuntime,
        WorkshopAuthoringCapability,
        WorkshopAuthorWebCapability,
        WorkshopRuntimeResource {
  RemoteWorkshopRuntime(
    Uri baseUri,
    String code, {
    HttpClient Function()? httpClientFactory,
    Future<WebSocket> Function(Uri uri, Map<String, String> headers)?
        webSocketConnector,
  })  : baseUri = parseWorkshopBackendUri(baseUri.toString()),
        _code = code.trim(),
        _connect = webSocketConnector ??
            ((uri, headers) =>
                WebSocket.connect(uri.toString(), headers: headers)),
        _client = (httpClientFactory ?? HttpClient.new)() {
    if (_code.isEmpty) {
      throw const FormatException('配对码不能为空。');
    }
  }

  /// Normalised `http(s)://host:port/` base address.
  final Uri baseUri;
  final String _code;
  final Future<WebSocket> Function(Uri uri, Map<String, String> headers)
      _connect;
  final HttpClient _client;
  final _trialReceipts = <String, Map<String, dynamic>>{};
  Future<void>? _initializing;
  bool _healthy = false;
  bool _authoring = true;
  bool _authorWeb = false;

  /// Old backends that omit `authoring` keep the previous full capability.
  @override
  bool get authoringAvailable => _authoring;

  /// Set only when health lists `author-web`; older backends stay on text.
  @override
  bool get authorWebAvailable => _authorWeb;

  String get _authority {
    final host =
        baseUri.host.contains(':') ? '[${baseUri.host}]' : baseUri.host;
    return '$host:${baseUri.port}';
  }

  Uri _uri(String path, [Map<String, String>? query]) => Uri(
      scheme: baseUri.scheme,
      host: baseUri.host,
      port: baseUri.port,
      path: path,
      queryParameters: query);

  String _redact(String text) =>
      _code.isEmpty ? text : text.replaceAll(_code, '******');

  @override
  Future<void> initialize() async {
    if (_healthy) return;
    final pending = _initializing ??= _handshake();
    try {
      await pending;
    } finally {
      if (identical(_initializing, pending)) _initializing = null;
    }
  }

  Future<void> _handshake() async {
    // The backend checks the code on health when one is sent, so a mistyped
    // pairing code fails here instead of leaving a half-working workshop.
    Map<String, dynamic> data;
    try {
      data = await _json('GET', '/api/health', auth: true);
    } on _BackendStatusError catch (error) {
      if (error.status == 403) {
        throw StateError('配对码不正确或已失效。');
      }
      rethrow;
    }
    if (data['ok'] != true || data['app'] != 'crabit-workshop') {
      throw StateError('该地址不是 Crabit App 工坊后端。');
    }
    final authoring = data['authoring'];
    _authoring = authoring is bool ? authoring : true;
    final features = data['features'];
    _authorWeb =
        _authoring && features is List && features.contains('author-web');
    _healthy = true;
  }

  @override
  Future<WorkshopAuthor> startAuthor() async {
    await initialize();
    if (!_authoring) {
      // The LAN backend reports a reduced capability set.  It exposes no
      // stock web UI, pairing link or visual session; preview, freeze and
      // local-release remain fully usable without authoring.
      throw UnsupportedError(
        '这个局域网工坊只开放预览、冻结和打包，不开放 OpenCode 创作。',
      );
    }
    // Start the loopback-only container lazily.  The phone never learns its
    // port or pairing link; it only talks to the bounded chat routes.
    final data = await _json(
      'POST',
      '/api/chat/start',
      timeout: _chatStartTimeout,
    );
    if (data['started'] != true) {
      throw StateError('后端没有确认创作会话已启动。');
    }
    return (_authorWeb
        ? _RemoteWorkshopSharedAuthor(this)
        : _RemoteWorkshopAuthor(this, sharedWeb: false))
      ..chatStarted = true;
  }

  /// Requests the short-lived authenticated entry for the shared web page.
  ///
  /// The backend may start the shared container on the first request.
  Future<Uri> requestAuthorWebEntry() async {
    await initialize();
    if (!_authorWeb) {
      throw UnsupportedError('这个局域网工坊没有开放共享创作网页。');
    }
    final data =
        await _json('POST', '/api/chat/web', timeout: _chatStartTimeout);
    if (data['ok'] != true) {
      throw StateError('后端没有确认共享创作网页。');
    }
    return _validatedAuthorWebUrl(data['url']);
  }

  Uri _validatedAuthorWebUrl(Object? value) {
    final uri = value is String ? Uri.tryParse(value) : null;
    if (uri == null ||
        uri.userInfo.isNotEmpty ||
        (uri.scheme != 'http' && uri.scheme != 'https') ||
        uri.host.isEmpty ||
        uri.path.isEmpty ||
        uri.hasFragment) {
      throw StateError('后端返回的共享创作网页地址无效。');
    }
    final sameOrigin =
        uri.scheme.toLowerCase() == baseUri.scheme.toLowerCase() &&
            uri.host.toLowerCase() == baseUri.host.toLowerCase() &&
            uri.port == baseUri.port;
    if (!sameOrigin) {
      throw StateError('共享创作网页不在当前后端 origin。');
    }
    return uri;
  }

  /// Releases the HTTP client owned by a short-lived runtime instance.
  @override
  void dispose() => _client.close(force: true);

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async {
    await initialize();
    final data = await _json('GET', '/api/versions');
    final records = data['versions'];
    if (records is! List) {
      throw StateError('后端构建列表格式无效。');
    }
    final builds = <WorkshopSavedBuild>[];
    final ids = <String>{};
    for (final record in records) {
      if (record is! Map) throw StateError('后端构建记录格式无效。');
      final build =
          WorkshopSavedBuild.fromArchive(record.cast<String, dynamic>());
      if (!ids.add(build.id)) {
        throw StateError('后端构建列表含有重复版本。');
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
  }) {
    throw UnsupportedError('手机端固件库尚未接入；请先在 Windows 工坊中查看和烧录。');
  }

  @override
  Future<Map<String, dynamic>> probeFirmwareDevice() {
    throw UnsupportedError('手机端不能直接读取 USB 设备；请使用 Windows 工坊。');
  }

  @override
  Future<Map<String, dynamic>> planFirmware({
    required String repo,
    required String tag,
    String? localPath,
  }) {
    throw UnsupportedError('手机端不能读取 USB 设备；请使用 Windows 工坊。');
  }

  @override
  Future<Map<String, dynamic>> stageFirmware({
    required String repo,
    required String tag,
    required String role,
    String? localPath,
    String? expectedManifestSha256,
  }) {
    throw UnsupportedError('手机端固件库尚未接入；请先在 Windows 工坊中查看和烧录。');
  }

  @override
  Future<Map<String, dynamic>> flashFirmwareA7({
    required String stage,
    String? expectedSerial,
  }) {
    throw UnsupportedError('手机端不能直接烧录 A7；请使用 Windows 工坊。');
  }

  @override
  Future<Map<String, dynamic>> flashFirmwareBw16({
    required String stage,
    String? expectedSerial,
  }) {
    throw UnsupportedError('手机端不能直接烧录 BW16；请使用 Windows 工坊。');
  }

  @override
  Future<Map<String, dynamic>> fullFlashImage({
    required String repo,
    String? tag,
    String? localPath,
    String? serial,
  }) {
    throw UnsupportedError('手机端不能准备 USB 整板烧录；请使用 Windows 工坊。');
  }

  @override
  Future<Map<String, dynamic>> flashFirmwareFullDfu({
    required String repo,
    required String serial,
    required String sha256,
    String? tag,
    String? localPath,
  }) {
    throw UnsupportedError('手机端不能执行 USB 整板烧录；请使用 Windows 工坊。');
  }

  @override
  Future<WorkshopVersionHandle> openBuild(WorkshopSavedBuild build) async {
    await initialize();
    final data = await _json('POST', '/api/open', body: {'version': build.id});
    final version = _versionObject(data['version'], archivedRequired: true);
    if (version.digest != build.digest) {
      throw StateError('后端恢复的构建与所选版本不一致。');
    }
    return RemoteWorkshopVersion(
      this,
      version.id,
      version.digest,
      archivedBuild: build,
    );
  }

  @override
  Future<void> releaseVersion(WorkshopVersionHandle version) async {
    if (version is! RemoteWorkshopVersion ||
        !identical(version.runtime, this)) {
      throw StateError('只能释放当前远程后端创建的版本。');
    }
    await initialize();
    await _json('POST', '/api/release', body: {'id': version.id});
  }

  @override
  Future<WorkshopVersionHandle> freeze(WorkshopAuthor? author) async {
    await initialize();
    final data = await _json('POST', '/api/freeze', timeout: _freezeTimeout);
    final version = _versionObject(data['version']);
    return RemoteWorkshopVersion(this, version.id, version.digest);
  }

  @override
  Future<WorkshopVersionHandle> freezeForTool(WorkshopAuthor author) async {
    throw StateError(
      '远程后端不支持客户端 OpenCode 工具调用；请直接在电脑上使用工坊工具。',
    );
  }

  @override
  Future<WorkshopPreview> preview(WorkshopVersionHandle version) async {
    if (version is! RemoteWorkshopVersion ||
        !identical(version.runtime, this)) {
      throw StateError('只能预览当前远程后端创建的版本。');
    }
    return _connectPreview(version.id);
  }

  Future<WorkshopPreview> _connectPreview(String versionId) async {
    final uri = Uri(
      scheme: baseUri.scheme == 'https' ? 'wss' : 'ws',
      host: baseUri.host,
      port: baseUri.port,
      path: '/preview',
      queryParameters: {'version': versionId},
    );
    WebSocket socket;
    try {
      socket = await _connect(uri, {'x-crabit-code': _code})
          .timeout(_previewConnectTimeout);
    } on TimeoutException {
      throw StateError('连接远程预览超时。');
    } on Object catch (error) {
      throw StateError('无法连接远程预览（${_redact('$error')}）。');
    }
    final iterator = StreamIterator<dynamic>(socket);
    try {
      while (true) {
        final more =
            await iterator.moveNext().timeout(_previewFirstFrameTimeout);
        if (!more) {
          throw StateError('远程预览在首帧前已结束。');
        }
        final message = iterator.current;
        if (message is List<int> && message.length == 1024) {
          return _RemoteWorkshopPreview(
            socket,
            Uint8List.fromList(message),
            iterator,
          );
        }
        if (message is String && message.startsWith('ack:')) continue;
        throw const FormatException('NanoUI 预览帧格式错误。');
      }
    } on TimeoutException {
      await iterator.cancel();
      await socket.close().catchError((Object _) {});
      throw StateError('远程预览在 155 秒内没有返回首帧。');
    } on Object {
      await iterator.cancel();
      await socket.close().catchError((Object _) {});
      rethrow;
    }
  }

  @override
  Future<void> build(WorkshopVersionHandle version) async {
    await trialBuild(version);
    await publishTrial(version);
  }

  @override
  Future<Map<String, dynamic>> trialBuild(WorkshopVersionHandle version) async {
    final remote = _requireRemote(version);
    if (remote.archivedBuild != null) {
      throw StateError('只能构建当前窗口的新快照。');
    }
    final cached = _trialReceipts[remote.id];
    if (cached != null) return cached;
    await initialize();
    final data = await _json(
      'POST',
      '/api/build',
      body: {'version': remote.id, 'publish': false},
      timeout: _buildTimeout,
    );
    final receipt = data['receipt'];
    if (receipt is! Map) throw StateError('后端构建回执格式无效。');
    final result = receipt.cast<String, dynamic>();
    if (result['ok'] == false) {
      throw StateError('后端构建失败。');
    }
    _trialReceipts[remote.id] = result;
    return result;
  }

  @override
  Future<void> publishTrial(WorkshopVersionHandle version) async {
    final remote = _requireRemote(version);
    if (remote.archivedBuild != null) {
      throw StateError('已归档的版本不能再交付。');
    }
    await initialize();
    final data = await _json(
      'POST',
      '/api/build',
      body: {'version': remote.id, 'publish': true},
      timeout: _buildTimeout,
    );
    final receipt = data['receipt'];
    if (receipt is! Map) throw StateError('后端交付回执格式无效。');
    _trialReceipts.remove(remote.id);
  }

  @override
  Future<Map<String, dynamic>> buildLocalRelease(
      WorkshopVersionHandle version) async {
    final remote = _requireRemote(version);
    await initialize();
    final data = await _json(
      'POST',
      '/api/local-release',
      body: {'version': remote.id},
      timeout: _releaseTimeout,
      maxBytes: _maxReleaseBytes,
    );
    final tag = data['tag'];
    final manifest = data['manifest_sha256'];
    final buildId = data['build_id'];
    final encoded = data['zip_b64'];
    final bytes = data['bytes'];
    if (tag is! String ||
        !RegExp(r'^local-[A-Za-z0-9][A-Za-z0-9.+_-]{0,121}$').hasMatch(tag) ||
        manifest is! String ||
        !_digest.hasMatch(manifest) ||
        buildId is! String ||
        !_versionId.hasMatch(buildId) ||
        encoded is! String ||
        bytes is! int ||
        bytes <= 0 ||
        bytes > _maxReleaseBytes) {
      throw StateError('后端本地固件包格式无效。');
    }
    Uint8List payload;
    try {
      payload = base64Decode(encoded);
    } on FormatException {
      throw StateError('后端本地固件包不是有效的 base64。');
    }
    if (payload.length != bytes) {
      throw StateError('后端本地固件长度与回执不一致。');
    }
    return {
      'ok': true,
      'tag': tag,
      'build_id': buildId,
      'manifest_sha256': manifest,
      'bytes': payload.length,
      'zip_b64': encoded,
    };
  }

  RemoteWorkshopVersion _requireRemote(WorkshopVersionHandle version) {
    if (version is! RemoteWorkshopVersion ||
        !identical(version.runtime, this)) {
      throw StateError('只能操作当前远程后端创建的版本。');
    }
    return version;
  }

  ({String id, String digest}) _versionObject(
    Object? value, {
    bool archivedRequired = false,
  }) {
    if (value is! Map) throw StateError('后端版本记录格式无效。');
    final map = value.cast<String, dynamic>();
    final id = map['id'];
    final digest = map['app_sha256'] ?? map['digest'];
    if (id is! String ||
        !_versionId.hasMatch(id) ||
        digest is! String ||
        !_digest.hasMatch(digest)) {
      throw StateError('后端版本记录格式无效。');
    }
    if (archivedRequired && map['archived'] != true) {
      throw StateError('后端没有确认这是已归档构建。');
    }
    return (id: id, digest: digest);
  }

  Future<WorkshopFlashBundle> _bundle(String versionId) async {
    await initialize();
    final data = await _json(
      'GET',
      '/api/bundle',
      query: {'version': versionId},
      timeout: _bundleTimeout,
      maxBytes: _maxBundleBytes,
    );
    final record = data['version'];
    final artifactText = data['artifact_b64'];
    final elfText = data['elf_b64'];
    if (record is! Map || artifactText is! String || elfText is! String) {
      throw StateError('后端固件包格式无效。');
    }
    final build =
        WorkshopSavedBuild.fromArchive(record.cast<String, dynamic>());
    Uint8List artifact;
    Uint8List elf;
    try {
      artifact = base64Decode(artifactText);
      elf = base64Decode(elfText);
    } on FormatException {
      throw StateError('后端固件包不是有效的 base64。');
    }
    if (sha256.convert(artifact).toString() != build.artifactSha256 ||
        sha256.convert(elf).toString() != build.elfSha256) {
      throw StateError('后端返回的固件与所选版本不一致。');
    }
    return (artifact: artifact, elf: elf);
  }

  Future<Map<String, dynamic>> _json(
    String method,
    String path, {
    Map<String, dynamic>? body,
    Map<String, String>? query,
    bool auth = true,
    Duration timeout = _jsonTimeout,
    int maxBytes = _maxJsonBytes,
  }) async {
    try {
      return await _performJson(
        method,
        _uri(path, query),
        body: body,
        auth: auth,
        maxBytes: maxBytes,
      ).timeout(timeout);
    } on TimeoutException {
      throw StateError('后端请求超时（${timeout.inSeconds} 秒）：$path');
    }
  }

  Future<Map<String, dynamic>> _performJson(
    String method,
    Uri uri, {
    Map<String, dynamic>? body,
    required bool auth,
    required int maxBytes,
  }) async {
    HttpClientResponse response;
    try {
      final request = await _client.openUrl(method, uri);
      request.headers.set(HttpHeaders.acceptHeader, 'application/json');
      if (auth) request.headers.set('x-crabit-code', _code);
      if (body != null) {
        final bytes = utf8.encode(jsonEncode(body));
        request.headers.set(
          HttpHeaders.contentTypeHeader,
          'application/json; charset=utf-8',
        );
        request.contentLength = bytes.length;
        request.add(bytes);
      } else if (method == 'POST') {
        request.contentLength = 0;
      }
      response = await request.close();
      final raw = await _readBody(response, maxBytes);
      return _decodeResponse(response.statusCode, raw);
    } on StateError {
      rethrow;
    } on Object catch (error) {
      throw StateError(
        '连不上电脑 $_authority。请确认这台设备和电脑连在同一个 Wi-Fi；'
        '如果手机开着 VPN 或加速器，先关掉再试。'
        '（${_redact('$error')}）',
      );
    }
  }

  Future<Uint8List> _readBody(HttpClientResponse response, int maxBytes) {
    final builder = BytesBuilder(copy: false);
    final done = Completer<void>();
    StreamSubscription<List<int>>? subscription;
    subscription = response.listen(
      (chunk) {
        if (builder.length + chunk.length > maxBytes) {
          unawaited(subscription?.cancel());
          if (!done.isCompleted) {
            done.completeError(StateError('后端返回的内容超出工坊限制。'));
          }
          return;
        }
        builder.add(chunk);
      },
      onError: (Object error, StackTrace stack) {
        if (!done.isCompleted) done.completeError(error, stack);
      },
      onDone: () {
        if (!done.isCompleted) done.complete();
      },
      cancelOnError: true,
    );
    return done.future.then((_) => builder.takeBytes());
  }

  Map<String, dynamic> _decodeResponse(int status, Uint8List raw) {
    final text = utf8.decode(raw, allowMalformed: true);
    Map<String, dynamic>? data;
    try {
      final decoded = jsonDecode(text);
      if (decoded is Map) data = decoded.cast<String, dynamic>();
    } on FormatException {
      data = null;
    }
    if (status < 200 || status >= 300) {
      final detail = data?['error'];
      final message =
          detail is String && detail.isNotEmpty ? detail : 'HTTP $status';
      throw _BackendStatusError('后端请求失败：${_redact(message)}', status);
    }
    if (data == null) {
      throw StateError('后端返回了无效的 JSON。');
    }
    return data;
  }
}
