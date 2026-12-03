// Developer-only entry point used to exercise the real updater without UI
// automation. It is not referenced by lib/main.dart and is not part of a
// normal app build.
//
// Build it explicitly with the same update defines as a release, run it from a
// disposable copy of the build folder, and inspect
// %TEMP%/crabit-update-probe.log.

import 'dart:io';

import 'package:flutter/widgets.dart';

import '../core/update/app_update_service.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final log = File(
    '${Directory.systemTemp.path}${Platform.pathSeparator}'
    'crabit-update-probe.log',
  );
  Future<void> write(String message) async {
    await log.writeAsString(
      '${DateTime.now().toIso8601String()} $message\n',
      mode: FileMode.append,
      flush: true,
    );
  }

  try {
    final service = AppUpdateService();
    final current = await service.currentVersion();
    await write('current ${current.label}');
    final check = await service.check();
    await write('check ${check.status.name} ${check.message}');
    final release = check.release;
    if (release == null) {
      await write('no update');
      exit(0);
    }
    await write(
      'downloading ${release.versionName} (${release.versionCode}) '
      '${release.artifact.url}',
    );
    var last = -1;
    await service.downloadAndInstall(
      release,
      onProgress: (received, total) {
        if (total <= 0) return;
        final percent = received * 100 ~/ total;
        if (percent != last) {
          last = percent;
          // Progress is best-effort; avoid awaiting in the callback.
          log.writeAsStringSync(
            '${DateTime.now().toIso8601String()} download $percent%\n',
            mode: FileMode.append,
            flush: true,
          );
        }
      },
    );
    await write('install returned (expected only on Android)');
    exit(0);
  } on Object catch (error) {
    await write('failed: $error');
    exit(1);
  }
}
