import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/remote_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';

const _code = '123456';
const _base = 'http://192.168.1.20:8770/';
const _versionId = '0123456789abcdef0123456789abcdef';
const _digest =
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';

class _RecordedRequest {
  _RecordedRequest(this.method, this.uri, this.headers, this.body);

  final String method;
  final Uri uri;
  final Map<String, String> headers;
  final Uint8List body;

  Map<String, dynamic> get json =>
      jsonDecode(utf8.decode(body)) as Map<String, dynamic>;

  String get route => '$method ${uri.path}';
}

class _Reply {
  _Reply(this.status, this.bytes);

  factory _Reply.json(Object value) =>
      _Reply(200, utf8.encode(jsonEncode(value)));

  factory _Reply.error(int status, String message) => _Reply(
        status,
        utf8.encode(jsonEncode({'ok': false, 'error': message})),
      );

  final int status;
  final Uint8List bytes;
}

class _FakeHeaders extends Fake implements HttpHeaders {
  final values = <String, String>{};

  @override
  void set(String name, Object value, {bool preserveHeaderCase = false}) {
    values[name.toLowerCase()] = '$value';
  }
}

class _FakeRequest extends Fake implements HttpClientRequest {
  _FakeRequest(this.client, this.method, this.uri);

  final _FakeClient client;
  @override
  final String method;
  @override
  final Uri uri;
  @override
  final HttpHeaders headers = _FakeHeaders();
  @override
  int contentLength = -1;
  final _body = BytesBuilder(copy: false);

  @override
  void add(List<int> data) => _body.add(data);

  @override
  Future<HttpClientResponse> close() async {
    final recorded = _RecordedRequest(
      method,
      uri,
      Map<String, String>.of((headers as _FakeHeaders).values),
      _body.takeBytes(),
    );
    client.requests.add(recorded);
    final reply = client.responder(recorded);
    return _FakeResponse(reply.status, reply.bytes);
  }
}

class _FakeResponse extends Fake implements HttpClientResponse {
  _FakeResponse(this.statusCode, this._bytes);

  @override
  final int statusCode;
  final Uint8List _bytes;

  @override
  StreamSubscription<List<int>> listen(
    void Function(List<int> event)? onData, {
    Function? onError,
    void Function()? onDone,
    bool? cancelOnError,
  }) =>
      Stream<List<int>>.value(_bytes).listen(
        onData,
        onError: onError,
        onDone: onDone,
        cancelOnError: cancelOnError,
      );
}

class _FakeClient extends Fake implements HttpClient {
  _FakeClient(this.responder);

  final _Reply Function(_RecordedRequest request) responder;
  final requests = <_RecordedRequest>[];

  @override
  Future<HttpClientRequest> openUrl(String method, Uri url) async =>
      _FakeRequest(this, method, url);

  @override
  void close({bool force = false}) {}
}

class _FakeSocket extends Fake implements WebSocket {
  final incoming = StreamController<dynamic>();
  final sent = <dynamic>[];
  bool closed = false;

  @override
  int get readyState => closed ? WebSocket.closed : WebSocket.open;

  @override
  StreamSubscription<dynamic> listen(
    void Function(dynamic event)? onData, {
    Function? onError,
    void Function()? onDone,
    bool? cancelOnError,
  }) =>
      incoming.stream.listen(
        onData,
        onError: onError,
        onDone: onDone,
        cancelOnError: cancelOnError,
      );

  @override
  void add(dynamic data) => sent.add(data);

  @override
  Future<void> close([int? code, String? reason]) async {
    closed = true;
    if (!incoming.isClosed) await incoming.close();
  }

  @override
  Future<void> get done => Future<void>.value();
}

_Reply _notFound(_RecordedRequest request) =>
    _Reply.error(404, 'no route for ${request.route}');

_Reply _healthy(_RecordedRequest request) => _Reply.json({
      'ok': true,
      'app': 'crabit-workshop',
      'version': 1,
    });

Map<String, dynamic> _record({
  String id = _versionId,
  String digest = _digest,
  int payload = 1000,
}) =>
    {
      'id': id,
      'app_id': 'timer',
      'app_sha256': digest,
      'sdk_image_id': 'sha256:${'b' * 64}',
      'build_id': 'c' * 32,
      'built_at': DateTime.utc(2026, 11, 24, 10).toIso8601String(),
      'elf_sha256': 'd' * 64,
      'artifact_sha256': 'e' * 64,
      'receipt_sha256': 'f' * 64,
      'payload_bytes': payload,
      'capacity_bytes': 221184,
      'spare_raw_bytes': 221184 - payload,
    };

void main() {
  group('parseWorkshopBackendUri', () {
    test('accepts host:port and full http URLs', () {
      expect(
        parseWorkshopBackendUri('192.168.1.20:8770'),
        Uri.parse('http://192.168.1.20:8770/'),
      );
      expect(
        parseWorkshopBackendUri(' http://192.168.1.20:8770 '),
        Uri.parse('http://192.168.1.20:8770/'),
      );
      expect(
        parseWorkshopBackendUri('https://[fe80::1]:8770/'),
        Uri.parse('https://[fe80::1]:8770/'),
      );
    });

    test('rejects ambiguous addresses', () {
      expect(() => parseWorkshopBackendUri(''), throwsFormatException);
      expect(
        () => parseWorkshopBackendUri('192.168.1.20'),
        throwsFormatException,
      );
      expect(
        () => parseWorkshopBackendUri('ftp://192.168.1.20:8770'),
        throwsFormatException,
      );
      expect(
        () => parseWorkshopBackendUri('http://user:pass@192.168.1.20:8770'),
        throwsFormatException,
      );
      expect(
        () => parseWorkshopBackendUri('http://192.168.1.20:8770/api'),
        throwsFormatException,
      );
      expect(
        () => parseWorkshopBackendUri('http://192.168.1.20:8770/?code=1'),
        throwsFormatException,
      );
    });
  });

  test('every route, health included, sends x-crabit-code', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'GET /api/versions') {
        return _Reply.json({
          'versions': [_record()],
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    await runtime.initialize();
    final builds = await runtime.listBuilds();

    expect(builds.single.id, _versionId);
    expect(client.requests.first.route, 'GET /api/health');
    // Health is public but carries the code when the client has one, so a
    // wrong pairing code is refused during connect.
    expect(client.requests.first.headers['x-crabit-code'], _code);
    expect(client.requests.last.route, 'GET /api/versions');
    expect(client.requests.last.headers['x-crabit-code'], _code);
    expect(client.requests.last.uri.host, '192.168.1.20');
    expect(client.requests.last.uri.port, 8770);
  });

  test('a wrong pairing code fails during initialize', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') {
        return _Reply.error(403, 'forbidden');
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    await expectLater(
      runtime.initialize(),
      throwsA(isA<StateError>()
          .having((error) => error.message, 'message', '配对码不正确或已失效。')),
    );
    // The code never appears in the surfaced message.
    expect(client.requests.single.headers['x-crabit-code'], _code);
  });

  test('maps freeze, build trial/publish and release to the contract',
      () async {
    final builds = <_RecordedRequest>[];
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/freeze') {
        return _Reply.json({
          'version': {
            'id': _versionId,
            'app_sha256': _digest,
            'sdk_image_id': 'sha256:${'b' * 64}',
            'created_at': DateTime.utc(2026, 11, 24).toIso8601String(),
          },
        });
      }
      if (request.route == 'POST /api/build') {
        builds.add(request);
        return _Reply.json({
          'receipt': {'ok': true, 'sha256': 'd' * 64}
        });
      }
      if (request.route == 'POST /api/release') {
        return _Reply.json({'ok': true});
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final version = await runtime.freeze(null);
    expect(version.digest, _digest);
    expect(version.runtimeKey, 'remote:$_versionId');

    final trial = await runtime.trialBuild(version);
    expect(trial['sha256'], 'd' * 64);
    expect(builds.single.json, {'version': _versionId, 'publish': false});

    await runtime.publishTrial(version);
    expect(builds, hasLength(2));
    expect(builds.last.json, {'version': _versionId, 'publish': true});

    await runtime.releaseVersion(version);
    expect(client.requests.last.route, 'POST /api/release');
    expect(client.requests.last.json, {'id': _versionId});
  });

  test('local release posts the frozen version and pins the returned ZIP',
      () async {
    final zip = Uint8List.fromList(List<int>.generate(48, (index) => index));
    _RecordedRequest? posted;
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/freeze') {
        return _Reply.json({
          'version': {
            'id': _versionId,
            'app_sha256': _digest,
            'sdk_image_id': 'sha256:${'b' * 64}',
            'created_at': DateTime.utc(2026, 11, 24).toIso8601String(),
          },
        });
      }
      if (request.route == 'POST /api/local-release') {
        posted = request;
        return _Reply.json({
          'ok': true,
          'version': '0.3.0-local.83da4d17',
          'tag': 'local-0.3.0-local.83da4d17',
          'build_id': 'c' * 32,
          'manifest_sha256': _digest,
          'bytes': zip.length,
          'zip_b64': base64Encode(zip),
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final version = await runtime.freeze(null);
    final bundle = await runtime.buildLocalRelease(version);

    expect(posted?.json, {'version': _versionId});
    expect(bundle['tag'], 'local-0.3.0-local.83da4d17');
    expect(bundle['manifest_sha256'], _digest);
    expect(bundle['build_id'], 'c' * 32);
    expect(base64Decode(bundle['zip_b64'] as String), zip);
  });

  test('local release refuses a ZIP that does not match its receipt', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/freeze') {
        return _Reply.json({
          'version': {
            'id': _versionId,
            'app_sha256': _digest,
            'sdk_image_id': 'sha256:${'b' * 64}',
            'created_at': DateTime.utc(2026, 11, 24).toIso8601String(),
          },
        });
      }
      if (request.route == 'POST /api/local-release') {
        return _Reply.json({
          'ok': true,
          'version': '0.3.0-local.83da4d17',
          'tag': 'local-0.3.0-local.83da4d17',
          'build_id': 'c' * 32,
          'manifest_sha256': _digest,
          'bytes': 999,
          'zip_b64': base64Encode([1, 2, 3]),
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final version = await runtime.freeze(null);
    await expectLater(
      runtime.buildLocalRelease(version),
      throwsA(isA<StateError>()
          .having((error) => error.message, 'message', '后端本地固件长度与回执不一致。')),
    );
  });

  test('openBuild uses /api/open and refuses a changed digest', () async {
    final build = WorkshopSavedBuild.fromArchive(_record());
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/open') {
        return _Reply.json({
          'version': {
            'id': _versionId,
            'digest': _digest,
            'app_id': 'timer',
            'build_id': 'c' * 32,
            'built_at': DateTime.utc(2026, 11, 24).toIso8601String(),
            'archived': true,
          },
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final version = await runtime.openBuild(build);
    expect(version.archivedBuild, same(build));
    expect(client.requests.last.route, 'POST /api/open');
    expect(client.requests.last.json, {'version': _versionId});

    final changed = WorkshopSavedBuild(
      id: build.id,
      appId: build.appId,
      digest: 'f' * 64,
      builtAt: build.builtAt,
      sdkImageId: build.sdkImageId,
      buildId: build.buildId,
      elfSha256: build.elfSha256,
      artifactSha256: build.artifactSha256,
      receiptSha256: build.receiptSha256,
      payloadBytes: build.payloadBytes,
      capacityBytes: build.capacityBytes,
      spareRawBytes: build.spareRawBytes,
    );
    await expectLater(runtime.openBuild(changed), throwsStateError);
  });

  test('authoring:false is remembered and never requests session or pair',
      () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') {
        return _Reply.json({
          'ok': true,
          'app': 'crabit-workshop',
          'version': 1,
          'mode': 'lan',
          'authoring': false,
          'features': ['preview', 'freeze', 'local-release'],
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    await runtime.initialize();
    expect(runtime.authoringAvailable, isFalse);
    await expectLater(
      runtime.startAuthor(),
      throwsA(isA<UnsupportedError>()),
    );
    expect(
        client.requests.map((request) => request.route), ['GET /api/health']);
  });

  test('an old backend without authoring keeps the full capability', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    await runtime.initialize();
    expect(runtime.authoringAvailable, isTrue);
  });

  test('authoring:false does not block freeze for preview or packaging',
      () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') {
        return _Reply.json({
          'ok': true,
          'app': 'crabit-workshop',
          'version': 1,
          'mode': 'lan',
          'authoring': false,
          'features': ['preview', 'freeze', 'local-release'],
        });
      }
      if (request.route == 'POST /api/freeze') {
        return _Reply.json({
          'version': {
            'id': _versionId,
            'app_sha256': _digest,
          },
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final version = await runtime.freeze(null);
    expect(version.digest, _digest);
    expect(
      client.requests.map((request) => request.route),
      ['GET /api/health', 'POST /api/freeze'],
    );
  });

  test('author starts a scoped text chat and never requests stock web routes',
      () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') {
        return _Reply.json({
          'ok': true,
          'app': 'crabit-workshop',
          'version': 1,
          'mode': 'lan',
          'authoring': true,
          'features': ['preview', 'freeze', 'local-release', 'authoring'],
        });
      }
      if (request.route == 'POST /api/chat/start') {
        return _Reply.json({'ok': true, 'started': true});
      }
      if (request.route == 'GET /api/chat/messages') {
        return _Reply.json({
          'ok': true,
          'messages': [
            {'role': 'user', 'text': '把时钟数字调大'},
            {'role': 'assistant', 'text': '已经调大数字。'},
          ],
        });
      }
      if (request.route == 'POST /api/chat/message') {
        return _Reply.json({'ok': true});
      }
      if (request.route == 'POST /api/chat/stop') {
        return _Reply.json({'ok': true, 'started': false});
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final author = await runtime.startAuthor();
    expect(author, isA<WorkshopScopedChat>());
    final chat = author as WorkshopScopedChat;
    expect(chat.chatStarted, isTrue);
    expect(author.pairUrl, isNull);
    expect(author.toolHandler, isNull);
    await expectLater(author.pair(), throwsA(isA<UnsupportedError>()));

    final messages = await chat.chatMessages();
    expect(
      messages.map((message) => '${message.role}:${message.text}'),
      ['user:把时钟数字调大', 'assistant:已经调大数字。'],
    );

    await chat.sendChat('把背景改成深色');
    expect(
      client.requests
          .firstWhere(
            (request) => request.route == 'POST /api/chat/message',
          )
          .json,
      {'text': '把背景改成深色'},
    );

    await chat.stopChat();
    expect(chat.chatStarted, isFalse);
    expect(
      client.requests.map((request) => request.route),
      isNot(contains('GET /api/session')),
    );
    expect(
      client.requests.map((request) => request.route),
      isNot(contains('POST /api/pair')),
    );
    await expectLater(
      runtime.freezeForTool(author),
      throwsA(
        isA<StateError>().having(
          (error) => error.message,
          'message',
          contains('不支持客户端 OpenCode 工具调用'),
        ),
      ),
    );
  });

  test('author-web issues a same-origin page and detaches without stopping',
      () async {
    final socket = _FakeSocket();
    socket.incoming.add(Uint8List.fromList(List<int>.filled(1024, 7)));
    Uri? previewUri;
    Map<String, String>? previewHeaders;
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') {
        return _Reply.json({
          'ok': true,
          'app': 'crabit-workshop',
          'version': 1,
          'mode': 'lan',
          'authoring': true,
          'features': [
            'preview',
            'freeze',
            'local-release',
            'authoring',
            'author-web',
          ],
        });
      }
      if (request.route == 'POST /api/chat/start') {
        return _Reply.json({'ok': true, 'started': true});
      }
      if (request.route == 'POST /api/chat/web') {
        return _Reply.json({
          'ok': true,
          'url': 'http://192.168.1.20:8770/author/open/ticket',
        });
      }
      if (request.route == 'GET /api/chat/author-preview') {
        return _Reply.json({'ok': true, 'version': _versionId});
      }
      if (request.route == 'POST /api/chat/stop') {
        return _Reply.json({'ok': true, 'started': false});
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
      webSocketConnector: (uri, headers) async {
        previewUri = uri;
        previewHeaders = headers;
        return socket;
      },
    );

    await runtime.initialize();
    expect(runtime.authorWebAvailable, isTrue);
    final author = await runtime.startAuthor();
    expect(author, isA<WorkshopScopedChat>());
    expect(author, isA<WorkshopAuthorWebSession>());
    final web = author as WorkshopAuthorWebSession;

    final page = await web.openAuthorWebPage();
    expect(page, Uri.parse('http://192.168.1.20:8770/author/open/ticket'));
    expect(await web.authorPreviewVersion(), _versionId);

    final preview = await web.previewAuthorCandidate(_versionId);
    expect(previewUri!.path, '/preview');
    expect(previewUri!.queryParameters['version'], _versionId);
    expect(previewHeaders, {'x-crabit-code': _code});
    expect(socket.sent, isEmpty);
    await preview.close();

    await author.close();
    expect(
      client.requests.map((request) => request.route),
      isNot(contains('POST /api/chat/stop')),
    );
    expect(
      client.requests.map((request) => request.route),
      isNot(contains('POST /api/release')),
    );
  });

  test('desktop author-web loads capabilities before requesting its entry',
      () async {
    final client = _FakeClient((request) => switch (request.route) {
          'GET /api/health' => _Reply.json({
              'ok': true,
              'app': 'crabit-workshop',
              'version': 1,
              'mode': 'lan',
              'authoring': true,
              'features': ['authoring', 'author-web'],
            }),
          'POST /api/chat/web' => _Reply.json({
              'ok': true,
              'url': 'http://192.168.1.20:8770/author/open/ticket',
            }),
          _ => _notFound(request),
        });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );
    addTearDown(runtime.dispose);

    expect(
      await runtime.requestAuthorWebEntry(),
      Uri.parse('http://192.168.1.20:8770/author/open/ticket'),
    );
    expect(client.requests.map((request) => request.route), [
      'GET /api/health',
      'POST /api/chat/web',
    ]);
  });

  test('author-web rejects a page outside the configured origin', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') {
        return _Reply.json({
          'ok': true,
          'app': 'crabit-workshop',
          'version': 1,
          'mode': 'lan',
          'authoring': true,
          'features': [
            'preview',
            'freeze',
            'local-release',
            'authoring',
            'author-web'
          ],
        });
      }
      if (request.route == 'POST /api/chat/start') {
        return _Reply.json({'ok': true, 'started': true});
      }
      if (request.route == 'POST /api/chat/web') {
        return _Reply.json({
          'ok': true,
          'url': 'http://192.168.1.99:8770/author/open/ticket',
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final author = await runtime.startAuthor() as WorkshopAuthorWebSession;
    await expectLater(author.openAuthorWebPage(), throwsStateError);
  });

  test('an older backend without author-web keeps scoped text chat', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') {
        return _Reply.json({
          'ok': true,
          'app': 'crabit-workshop',
          'version': 1,
          'mode': 'lan',
          'authoring': true,
          'features': ['preview', 'freeze', 'local-release', 'authoring'],
        });
      }
      if (request.route == 'POST /api/chat/start') {
        return _Reply.json({'ok': true, 'started': true});
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    await runtime.initialize();
    expect(runtime.authorWebAvailable, isFalse);
    final author = await runtime.startAuthor();
    expect(author, isA<WorkshopScopedChat>());
    expect(author, isNot(isA<WorkshopAuthorWebSession>()));
  });

  test('authoring start failure exposes no web session or pairing link',
      () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/chat/start') {
        return _Reply.error(409, 'Scoped chat is not running');
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    await expectLater(runtime.startAuthor(), throwsStateError);
    expect(
      client.requests.map((request) => request.route),
      ['GET /api/health', 'POST /api/chat/start'],
    );
  });

  test('scoped chat rejects non-text message records', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/chat/start') {
        return _Reply.json({'ok': true, 'started': true});
      }
      if (request.route == 'GET /api/chat/messages') {
        return _Reply.json({
          'ok': true,
          'messages': [
            {'role': 'tool', 'text': 'shell output'},
          ],
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    final chat = await runtime.startAuthor() as WorkshopScopedChat;
    await expectLater(chat.chatMessages(), throwsStateError);
  });

  test('scoped chat retrieves and opens only an authenticated proposal',
      () async {
    final payload = utf8.encode('PK-test-release');
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/chat/start') {
        return _Reply.json({'ok': true, 'started': true});
      }
      if (request.route == 'GET /api/chat/proposal') {
        return _Reply.json({
          'ok': true,
          'proposal': {
            'id': _versionId,
            'tag': 'local-0.3.0-local.1a2b3c4d',
            'manifest_sha256': _digest,
            'created_at': '2026-11-28T10:00:00Z',
          },
        });
      }
      if (request.route == 'POST /api/chat/proposal/open') {
        return _Reply.json({
          'ok': true,
          'tag': 'local-0.3.0-local.1a2b3c4d',
          'manifest_sha256': _digest,
          'zip_b64': base64Encode(payload),
          'bytes': payload.length,
        });
      }
      if (request.route == 'POST /api/chat/proposal/reject') {
        return _Reply.json({'ok': true});
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );
    final author = await runtime.startAuthor();
    final proposals = author as WorkshopChatProposals;

    final pending = await proposals.pendingChatProposal();
    expect(pending!.id, _versionId);
    expect(pending.tag, 'local-0.3.0-local.1a2b3c4d');
    expect(pending.manifestSha256, _digest);

    final release = await proposals.openChatProposal(_versionId);
    expect(release.tag, pending.tag);
    expect(release.manifestSha256, _digest);
    expect(base64Decode(release.zipBase64), payload);
    expect(release.bytes, payload.length);
    final open = client.requests.firstWhere(
      (request) => request.route == 'POST /api/chat/proposal/open',
    );
    expect(open.json, {'id': _versionId});

    await proposals.rejectChatProposal(_versionId);
    expect(
      client.requests
          .firstWhere(
            (request) => request.route == 'POST /api/chat/proposal/reject',
          )
          .json,
      {'id': _versionId},
    );
  });

  test('scoped chat rejects malformed or unpaired proposal replies', () async {
    var reply = <String, dynamic>{
      'ok': true,
      'proposal': {
        'id': 'not-an-id',
        'tag': 'local-0.3.0-local.1a2b3c4d',
        'manifest_sha256': _digest,
      },
    };
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'POST /api/chat/start') {
        return _Reply.json({'ok': true, 'started': true});
      }
      if (request.route == 'GET /api/chat/proposal') {
        return _Reply.json(reply);
      }
      if (request.route == 'POST /api/chat/proposal/open') {
        return _Reply.json({
          'ok': true,
          'tag': 'local-0.3.0-local.1a2b3c4d',
          'manifest_sha256': _digest,
          'zip_b64': base64Encode([1, 2, 3]),
          'bytes': 4,
        });
      }
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );
    final proposals = await runtime.startAuthor() as WorkshopChatProposals;

    await expectLater(proposals.pendingChatProposal(), throwsStateError);
    await expectLater(
      proposals.openChatProposal('not-an-id'),
      throwsStateError,
    );
    await expectLater(
      proposals.openChatProposal(_versionId),
      throwsStateError,
    );
    reply = {
      'ok': true,
      'proposal': {
        'id': _versionId,
        'tag': 'C:/outside/release.zip',
        'manifest_sha256': _digest,
      },
    };
    await expectLater(proposals.pendingChatProposal(), throwsStateError);

    expect(
      client.requests.where(
        (request) => request.route == 'POST /api/chat/proposal/open',
      ),
      hasLength(1),
    );
  });

  test('preview streams binary frames and acknowledges key events', () async {
    final socket = _FakeSocket();
    Uri? connected;
    Map<String, String>? connectedHeaders;
    final first = Uint8List.fromList(List<int>.filled(1024, 1));
    final second = Uint8List.fromList(List<int>.filled(1024, 2));
    socket.incoming.add(first);
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => _FakeClient(_notFound),
      webSocketConnector: (uri, headers) async {
        connected = uri;
        connectedHeaders = headers;
        return socket;
      },
    );
    final version = RemoteWorkshopVersion(runtime, _versionId, _digest);

    final preview = await runtime.preview(version);
    expect(connected!.scheme, 'ws');
    expect(connected!.path, '/preview');
    expect(connected!.queryParameters['version'], _versionId);
    expect(connected!.queryParameters.containsKey('code'), isFalse);
    expect(connectedHeaders, {'x-crabit-code': _code});

    final frames = <Uint8List>[];
    final subscription = preview.frames.listen(frames.add);
    socket.incoming.add(second);
    await Future<void>.delayed(Duration.zero);
    expect(frames, hasLength(2));
    expect(frames.first, first);
    expect(frames.last, second);

    final simulated = preview.simulate('UP');
    socket.incoming.add('ack:1');
    await simulated;
    expect(socket.sent, ['key:1:UP']);

    preview.send('OK');
    expect(socket.sent.last, 'OK');

    await subscription.cancel();
    await preview.close();
    expect(socket.closed, isTrue);
  });

  test('bundle verifies both digests before returning the firmware', () async {
    final artifact = Uint8List.fromList([1, 2, 3, 4]);
    final elf = Uint8List.fromList([9, 8, 7, 6, 5]);
    Map<String, dynamic> bundle() {
      final record = _record();
      record['artifact_sha256'] = sha256.convert(artifact).toString();
      record['elf_sha256'] = sha256.convert(elf).toString();
      return {
        'version': record,
        'artifact_b64': base64Encode(artifact),
        'elf_b64': base64Encode(elf),
      };
    }

    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      if (request.route == 'GET /api/bundle') return _Reply.json(bundle());
      return _notFound(request);
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );
    final version = RemoteWorkshopVersion(runtime, _versionId, _digest);

    final fetched = await version.fetchFlashBundle();
    expect(fetched.artifact, artifact);
    expect(fetched.elf, elf);
    expect(client.requests.last.uri.queryParameters['version'], _versionId);
    expect(client.requests.last.headers['x-crabit-code'], _code);

    final corrupt = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      final bad = bundle();
      bad['artifact_b64'] = base64Encode([0, 0, 0]);
      return _Reply.json(bad);
    });
    final corruptRuntime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => corrupt,
    );
    await expectLater(
      RemoteWorkshopVersion(corruptRuntime, _versionId, _digest)
          .fetchFlashBundle(),
      throwsStateError,
    );
  });

  test('HTTP errors are mapped and never echo the pairing code', () async {
    final client = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      return _Reply.error(403, 'forbidden for $_code');
    });
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );

    await expectLater(
      runtime.listBuilds(),
      throwsA(
        isA<StateError>().having(
          (error) => error.message,
          'message',
          allOf(contains('forbidden'), isNot(contains(_code))),
        ),
      ),
    );

    final malformed = _FakeClient((request) {
      if (request.route == 'GET /api/health') return _healthy(request);
      return _Reply(200, utf8.encode('not json'));
    });
    final malformedRuntime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => malformed,
    );
    await expectLater(malformedRuntime.listBuilds(), throwsStateError);
  });

  test('a non-workshop health response is rejected', () async {
    final client = _FakeClient((request) => _Reply.json({
          'ok': true,
          'app': 'something-else',
          'version': 1,
        }));
    final runtime = RemoteWorkshopRuntime(
      Uri.parse(_base),
      _code,
      httpClientFactory: () => client,
    );
    await expectLater(runtime.initialize(), throwsStateError);
  });
}
