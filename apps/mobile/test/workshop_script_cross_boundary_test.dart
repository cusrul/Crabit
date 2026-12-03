import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:hive/hive.dart';

import 'package:crabit_watch_app/core/scripts/usb_script.dart';
import 'package:crabit_watch_app/core/scripts/usb_script_repository.dart';
import 'package:crabit_watch_app/core/scripts/workshop_script_link.dart';

Future<String> _nextLine(
  List<String> buffered,
  List<Completer<String>> waiting,
) {
  if (buffered.isNotEmpty) return Future.value(buffered.removeAt(0));
  final completer = Completer<String>();
  waiting.add(completer);
  return completer.future;
}

void _pushLine(
  String line,
  List<String> buffered,
  List<Completer<String>> waiting,
) {
  if (waiting.isNotEmpty) {
    waiting.removeAt(0).complete(line);
  } else {
    buffered.add(line);
  }
}

Directory _repoRoot() {
  var directory = Directory.current;
  while (true) {
    if (File('${directory.path}/sdk/workshop/backend.py').existsSync()) {
      return directory;
    }
    final parent = directory.parent;
    if (parent.path == directory.path) {
      throw StateError('repository root not found');
    }
    directory = parent;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('MCP edits the real backend and land in a temporary Hive library',
      () async {
    final previousOverrides = HttpOverrides.current;
    HttpOverrides.global = null;
    final root = _repoRoot();
    final harness = await Process.start(
      Platform.environment['CRABIT_PYTHON'] ?? 'python',
      ['-B', '${root.path}/sdk/workshop/script_cross_boundary_harness.py'],
      workingDirectory: root.path,
      environment: {'PYTHONIOENCODING': 'utf-8'},
    );
    final buffered = <String>[];
    final waiting = <Completer<String>>[];
    final stderrText = StringBuffer();
    final subscription = harness.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen((line) => _pushLine(line, buffered, waiting));
    final stderrSubscription =
        harness.stderr.transform(utf8.decoder).listen(stderrText.write);
    final directory =
        await Directory.systemTemp.createTemp('crabit-script-e2e-');
    Hive.init(directory.path);
    final box = await Hive.openBox('settings');
    WorkshopScriptLibraryClient? client;
    try {
      final ready = jsonDecode(
        await _nextLine(buffered, waiting).timeout(const Duration(seconds: 20)),
      ) as Map<String, dynamic>;
      expect(ready['ready'], isTrue);
      final repository = HiveUsbScriptRepository(box);
      await repository.save(const UsbScript(
        id: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
        title: '原有脚本',
        body: 'STRING before',
      ));
      final api = RemoteWorkshopScriptApi(
        Uri.parse('http://127.0.0.1:${ready['port']}'),
        ready['code'] as String,
      );
      client = WorkshopScriptLibraryClient(
        api: api,
        repository: repository,
        clientId: 'cccccccccccccccccccccccccccccccc',
        name: '跨边界测试客户端',
        platform: 'windows',
        interval: const Duration(milliseconds: 20),
      );
      await client.start();
      expect(client.status, contains('已同步'));

      Future<Map<String, dynamic>> call(
        String name,
        Map<String, Object?> arguments,
      ) async {
        harness.stdin.writeln(jsonEncode({
          'id': 1,
          'command': name,
          'arguments': arguments,
        }));
        final value = jsonDecode(
          await _nextLine(buffered, waiting)
              .timeout(const Duration(seconds: 20)),
        ) as Map<String, dynamic>;
        expect(value['error'], isNull, reason: '$value');
        final result = value['result'] as Map<String, dynamic>;
        expect(result['isError'], isFalse, reason: '$result');
        return result;
      }

      await call('save_local_script', {
        'mode': 'add',
        'title': '新增脚本',
        'body': 'STRING added',
      });
      await _waitFor(() => repository
          .load()
          .then((items) => items.any((item) => item.title == '新增脚本')));
      final added =
          (await repository.load()).firstWhere((item) => item.title == '新增脚本');
      expect(added.body, 'STRING added');

      await call('save_local_script', {
        'mode': 'modify',
        'script_id': added.id,
        'title': '改名脚本',
        'body': 'STRING changed',
      });
      final changed =
          (await repository.load()).firstWhere((item) => item.id == added.id);
      expect(changed.title, '改名脚本');
      expect(changed.body, 'STRING changed');
      expect(changed.revision, 2);
      expect(changed.previousBody, 'STRING added');

      final listed = await call('list_local_scripts', {
        'client_id': 'cccccccccccccccccccccccccccccccc',
      });
      final text = (listed['content'] as List).first['text'] as String;
      expect(text, contains('改名脚本'));
      expect(text, contains('revision 2'));
    } finally {
      client?.close();
      await subscription.cancel();
      await stderrSubscription.cancel();
      await box.close();
      await directory.delete(recursive: true);
      harness.kill();
      await harness.exitCode
          .timeout(const Duration(seconds: 5), onTimeout: () => -1);
      HttpOverrides.global = previousOverrides;
    }
  }, timeout: const Timeout(Duration(minutes: 2)));
}

Future<void> _waitFor(FutureOr<bool> Function() condition) async {
  final deadline = DateTime.now().add(const Duration(seconds: 5));
  while (true) {
    if (await condition()) return;
    if (DateTime.now().isAfter(deadline)) {
      throw TimeoutException('condition was not reached');
    }
    await Future<void>.delayed(const Duration(milliseconds: 20));
  }
}
