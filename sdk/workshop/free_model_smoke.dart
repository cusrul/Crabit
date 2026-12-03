// Test-only client for the pinned official OpenCode session API. The workshop
// itself sends no model requests; its authoring UI is the official Web UI.
import 'dart:convert';
import 'dart:io';

import '../../apps/mobile/lib/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'smoke_wsl.dart';

Future<WorkshopVersion> editTimerWithFreeModel(
  LocalSdkWorkshopRuntime runtime,
  String original,
  String expected,
) async {
  const modelId = 'deepseek-v4.1-flash-free';
  const providerId = 'opencode';
  final author = await runtime.startAuthor();
  final http = HttpClient()
    ..connectionTimeout = const Duration(seconds: 10)
    ..findProxy = (_) => 'DIRECT';
  try {
    final origin = author.url;
    final pair = author.pairUrl ?? (await author.pair());
    bool isLocal(Uri url) =>
        origin.scheme == 'http' &&
        origin.host == '127.0.0.1' &&
        url.origin == origin.origin &&
        url.userInfo.isEmpty;
    if (!isLocal(pair)) throw StateError('Refusing non-local pairing');

    final request = await http.getUrl(pair);
    request.followRedirects = false;
    request.headers.set(HttpHeaders.acceptHeader, 'text/html');
    final response = await request.close().timeout(const Duration(seconds: 15));
    final paired =
        response.statusCode == 200 ||
        (response.statusCode >= 300 && response.statusCode < 400);
    final cookies = response.cookies;
    await response.drain<void>().timeout(const Duration(seconds: 15));
    if (!paired || cookies.isEmpty) throw StateError('OpenCode pairing failed');

    Future<Object?> api(String path, [Map<String, Object>? body]) async {
      final url = origin.resolve(path);
      if (!isLocal(url)) throw StateError('Refusing non-local API request');
      final req = await http.openUrl(body == null ? 'GET' : 'POST', url);
      req.followRedirects = false;
      req.cookies.addAll(cookies);
      if (body != null) {
        req.headers.contentType = ContentType.json;
        req.add(utf8.encode(jsonEncode(body)));
      }
      final res = await req.close().timeout(const Duration(seconds: 20));
      final text = await res
          .transform(utf8.decoder)
          .join()
          .timeout(const Duration(seconds: 20));
      if (res.statusCode < 200 || res.statusCode >= 300) {
        throw StateError(
          'OpenCode ${body == null ? 'GET' : 'POST'} failed: '
          'HTTP ${res.statusCode}',
        );
      }
      final payload = text.isEmpty ? null : jsonDecode(text);
      return payload is Map && payload.containsKey('data')
          ? payload['data']
          : payload;
    }

    final session = await api('/api/session', {
      'title': 'Crabit Timer free model smoke',
      'location': {'directory': '/workspace'},
      'model': {'id': modelId, 'providerID': providerId},
    });
    final model = session is Map ? session['model'] : null;
    final id = session is Map ? session['id'] : null;
    if (model is! Map ||
        model['id'] != modelId ||
        model['providerID'] != providerId ||
        id is! String ||
        id.isEmpty) {
      throw StateError('The official free model could not be selected');
    }

    final before = await readSmokeDraft(runtime.draftWslDirectory);
    if (before['app.h'] != base64Encode(utf8.encode(original))) {
      throw StateError('The seeded Timer draft changed before the test');
    }
    await api('/api/session/${Uri.encodeComponent(id)}/prompt', {
      'text':
          '只修改当前目录的 app.h：把界面标题 new Text("TIMER", 8) 中的 '
          'TIMER 改成 WORKS。请实际编辑文件，不要改其他文件，'
          '也不要读取当前目录以外的文件。',
    });
    final wait = Stopwatch()..start();
    while (wait.elapsed < const Duration(minutes: 2)) {
      await Future<void>.delayed(const Duration(seconds: 2));
      final active = await api('/api/session/active');
      if (active is Map && active.isEmpty) {
        final frozen = await runtime.freeze(author);
        final after = await readSmokeDraft('${frozen.snapshot}/app');
        if (after['app.h'] == base64Encode(utf8.encode(expected)) &&
            before.length == after.length &&
            before.entries.every(
              (entry) =>
                  entry.key == 'app.h' || after[entry.key] == entry.value,
            )) {
          stdout.writeln('$providerId/$modelId: only the Timer title changed');
          return frozen;
        }
        throw StateError(
          'Free model finished without the expected single edit',
        );
      }
    }
    throw StateError('Free model did not finish within the test budget');
  } finally {
    http.close(force: true);
    await author.close();
  }
}
