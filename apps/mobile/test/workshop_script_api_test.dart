import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/scripts/workshop_script_link.dart';

void main() {
  test('the remote script API uses the paired client routes and header',
      () async {
    final requests = <(String, String, String?, String)>[];
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((request) async {
      final body = await utf8.decoder.bind(request).join();
      requests.add((
        request.method,
        request.uri.path,
        request.headers.value('x-crabit-client'),
        body,
      ));
      request.response.headers.contentType = ContentType.json;
      if (request.uri.path.endsWith('/register')) {
        request.response.write(jsonEncode({
          'ok': true,
          'client_secret': 's' * 32,
        }));
      } else if (request.uri.path.endsWith('/sync')) {
        request.response.write(jsonEncode({'ok': true, 'tasks': []}));
      } else {
        request.response.write(jsonEncode({'ok': true}));
      }
      await request.response.close();
    });

    final api = RemoteWorkshopScriptApi(
      Uri.parse('http://127.0.0.1:${server.port}'),
      '123456',
    );
    final registered = await api.register(
      clientId: 'c' * 32,
      name: '测试脚本库',
      platform: 'android',
      appVersion: '1',
    );
    expect(registered['client_secret'], 's' * 32);

    final tasks = await api.sync(
      clientId: 'c' * 32,
      secret: 's' * 32,
      scripts: const [],
    );
    expect(tasks, isEmpty);

    await api.report(
      clientId: 'c' * 32,
      secret: 's' * 32,
      taskId: 'b' * 32,
      status: 'applied',
      detail: '',
      revision: 1,
      bodySha256: 'a' * 64,
    );

    expect(requests.map((item) => item.$1), ['POST', 'POST', 'POST']);
    expect(requests.map((item) => item.$2), [
      '/api/script-clients/register',
      '/api/script-clients/sync',
      '/api/script-clients/tasks/${'b' * 32}',
    ]);
    expect(requests[0].$3, isNull);
    expect(requests[1].$3, '${'c' * 32}.${'s' * 32}');
    expect(requests[2].$3, '${'c' * 32}.${'s' * 32}');
    expect(jsonDecode(requests[2].$4), containsPair('revision', 1));
  });

  test('a rejected script route surfaces the status only', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((request) async {
      await request.drain<void>();
      request.response.statusCode = 403;
      request.response.headers.contentType = ContentType.json;
      request.response
          .write(jsonEncode({'error': 'client credentials are invalid'}));
      await request.response.close();
    });
    final api = RemoteWorkshopScriptApi(
      Uri.parse('http://127.0.0.1:${server.port}'),
      '123456',
    );
    await expectLater(
      api.sync(clientId: 'c' * 32, secret: 's' * 32, scripts: const []),
      throwsA(
        isA<WorkshopScriptHttpException>()
            .having((error) => error.status, 'status', 403)
            .having((error) => error.message, 'message', contains('invalid')),
      ),
    );
  });
}
