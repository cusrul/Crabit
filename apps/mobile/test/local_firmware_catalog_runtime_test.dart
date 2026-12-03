import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';

void main() {
  test('Windows host catalog reads local paths without initializing builds',
      () async {
    final folder = await Directory.systemTemp.createTemp('crabit 目录 ');
    addTearDown(() => folder.delete(recursive: true));
    await File('${folder.path}/manifest.json').writeAsString(jsonEncode({
      'schema': 1,
      'version': '0.3.0',
      'channel': 'preview',
      'published_at': '2026-11-24T00:00:00Z',
      'flash_scheme': 'a7',
      'layout': 'stm32-a7-three-page-v3',
      'layout_id': 3,
      'artifacts': [
        {
          'role': 'app',
          'target': 'stm32-watch-a7',
          'file': 'stm32-app.elf',
          'sha256': 'a' * 64,
          'bytes': 15,
          'app': {'id': 'timer', 'title': 'Timer'},
          'build_id': '0' * 32,
          'write': {
            'scheme': 'a7',
            'writes': ['app', 'commit'],
            'preserves': ['boot', 'identity', 'kv', 'store', 'settings'],
          },
        }
      ],
    }));
    final runtime = LocalSdkWorkshopRuntime();
    final releases = await runtime.listFirmware(
      repo: 'cusrul/Crabit',
      limit: 20,
      localPath: folder.path,
    );
    expect(releases.single.tag, 'local-0.3.0');
    await expectLater(
      runtime.listFirmware(
        repo: 'cusrul/Crabit',
        limit: 20,
        localPath: '${folder.path}/missing',
      ),
      throwsA(isA<StateError>()),
    );
  }, skip: !Platform.isWindows ||
      const String.fromEnvironment('CRABIT_WORKSHOP_ROOT').isEmpty);
}
