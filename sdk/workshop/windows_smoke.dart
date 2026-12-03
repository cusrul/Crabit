// Windows-only acceptance of the same runtime used by Flutter.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import '../../apps/mobile/lib/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'free_model_smoke.dart';
import 'smoke_wsl.dart';

void check(bool success, String message) {
  if (!success) throw StateError(message);
}

Future<void> main(List<String> args) async {
  final freeModel = args.length == 1 && args.single == '--free-model';
  check(args.isEmpty || freeModel, 'Use no arguments or --free-model');
  final volume = Platform.environment['CRABIT_VERSION_STORE_TEST_VOLUME'] ?? '';
  check(
    RegExp(
          r'^crabit-sdk-workshop-versions-test-[a-z0-9][a-z0-9_.-]{0,63}$',
        ).hasMatch(volume) &&
        (await smokeWsl(
              'import os; print(os.getenv("CRABIT_VERSION_STORE_TEST_VOLUME", ""))',
              [],
            )).trim() ==
            volume,
    'Set a unique CRABIT_VERSION_STORE_TEST_VOLUME and forward it via WSLENV.',
  );
  final runtime = LocalSdkWorkshopRuntime();
  await runtime.initialize();
  final app = '${runtime.draftWslDirectory}/app.h';
  final original = utf8.decode(
    base64Decode((await readSmokeDraft(runtime.draftWslDirectory))['app.h']!),
  );
  check(original.contains('new Text("TIMER", 8)'), 'Unexpected Timer source');
  final baseline = await runtime.freeze(null);
  final expected = original.replaceFirst(
    'new Text("TIMER", 8)',
    'new Text("WORKS", 8)',
  );
  final WorkshopVersion revised;
  if (freeModel) {
    revised = await editTimerWithFreeModel(runtime, original, expected);
  } else {
    await writeSmokeDraft(app, expected);
    revised = await runtime.freeze(null);
  }
  check(baseline.digest != revised.digest, 'Edit did not change snapshot ID');
  stdout.writeln('baseline=${baseline.digest}\nrevised=${revised.digest}');

  final baselinePreview = await runtime.preview(baseline);
  final oldFrames = StreamIterator(baselinePreview.frames);
  WorkshopPreview? revisedPreview;
  StreamIterator<List<int>>? revisedFrames;
  WorkshopPreview? brokenPreview;
  WorkshopVersion? broken;
  WorkshopVersion? restored;
  WorkshopPreview? restoredPreview;
  StreamIterator<List<int>>? restoredFrames;
  LocalSdkWorkshopRuntime? reopened;
  try {
    check(
      await oldFrames.moveNext().timeout(const Duration(seconds: 150)),
      'No baseline frame',
    );
    final newPreview = revisedPreview = await runtime.preview(revised);
    final playedFrames = revisedFrames = StreamIterator(newPreview.frames);
    check(
      await playedFrames.moveNext().timeout(const Duration(seconds: 150)),
      'No revised frame',
    );
    check(
      base64Encode(playedFrames.current) != base64Encode(oldFrames.current),
      'Revised title did not change the real NanoUI frame',
    );
    newPreview.send('OK');
    check(
      await playedFrames.moveNext().timeout(const Duration(seconds: 5)),
      'Revised preview did not respond to OK',
    );
    stdout.writeln('Real NanoUI first-frame difference and OK were verified');

    await runtime.build(baseline);
    final older = baseline.archivedBuild!;
    await runtime.build(revised);
    final archived = revised.archivedBuild!;
    final freshRuntime = reopened = LocalSdkWorkshopRuntime();
    await freshRuntime.initialize();
    final justBuilt = (await freshRuntime.listBuilds())
        .where((entry) => entry.id == archived.id || entry.id == older.id)
        .toList();
    check(
      justBuilt.length == 2 &&
          justBuilt.first.matches(archived) &&
          justBuilt.last.matches(older),
      'Separate builds did not survive in newest-first order',
    );
    final entry = justBuilt.first;
    check(entry.matches(archived), 'Archive changed across runtime instances');
    final previous = restored = await freshRuntime.openBuild(entry);
    final reopenedPreview = restoredPreview = await freshRuntime.preview(
      previous,
    );
    final reopenedFrames = restoredFrames = StreamIterator(
      reopenedPreview.frames,
    );
    check(
      await reopenedFrames.moveNext().timeout(const Duration(seconds: 150)),
      'Restored Docker version returned no frame',
    );
    check(
      base64Encode(reopenedFrames.current) != base64Encode(oldFrames.current),
      'Restored version did not restore the edited title',
    );
    final bundle = await previous.fetchFlashBundle();
    check(
      bundle.elf.isNotEmpty && bundle.artifact.isNotEmpty,
      'Empty archive bundle',
    );
    stdout.writeln('reopened=${entry.id}, elf_sha256=${entry.elfSha256}');

    final forbidden = '${runtime.draftWslDirectory}/CMakeLists.txt';
    await writeSmokeDraft(forbidden, 'not allowed');
    await expectFailure(
      () => runtime.freeze(null),
      'forbidden draft file',
      'Only app.json',
    );
    await deleteSmokeDraftFile(forbidden);

    await writeSmokeDraft(app, '$original\n#error WORKSHOP_SMOKE_BROKEN\n');
    final bad = broken = await runtime.freeze(null);
    final failure = brokenPreview = await runtime.preview(bad);
    final brokenFrame = StreamIterator(failure.frames);
    check(
      !await brokenFrame.moveNext().timeout(const Duration(seconds: 150)),
      'Broken source returned a preview frame',
    );
    await expectFailure(
      () => runtime.build(bad),
      'broken target build',
      'WORKSHOP_SMOKE_BROKEN',
    );
    check(
      !(await freshRuntime.listBuilds()).any(
        (entry) => entry.digest == bad.digest,
      ),
      'Failed target appeared in successful builds',
    );
    await failure.close();
    check(
      failure.diagnostics.contains('WORKSHOP_SMOKE_BROKEN'),
      'Preview failed without the expected compiler diagnostic',
    );
    check(
      (await freshRuntime.listBuilds())
          .singleWhere((b) => b.id == entry.id)
          .matches(archived),
      'Prior archive changed',
    );
    newPreview.send('BACK');
    check(
      await playedFrames.moveNext().timeout(const Duration(seconds: 5)),
      'Previous preview stopped after broken draft',
    );
    stdout.writeln(
      'Bad structure and bad target rejected; old version preserved',
    );
  } finally {
    // Start closing the sockets before cancelling the paused frame readers.
    // Waiting on a paused WebSocket subscription first can stall teardown.
    await Future.wait([
      if (brokenPreview != null) brokenPreview.close(),
      if (restoredPreview != null) restoredPreview.close(),
      if (restoredFrames != null)
        restoredFrames.cancel().timeout(const Duration(seconds: 5)),
      if (revisedPreview != null) revisedPreview.close(),
      baselinePreview.close(),
      if (revisedFrames != null)
        revisedFrames.cancel().timeout(const Duration(seconds: 5)),
      oldFrames.cancel().timeout(const Duration(seconds: 5)),
    ]);
    await Future.wait([
      runtime.releaseVersion(baseline),
      runtime.releaseVersion(revised),
      if (broken != null) runtime.releaseVersion(broken),
      if (restored != null) reopened!.releaseVersion(restored),
    ]);
  }
  stdout.writeln('Workshop smoke passed; preview processes closed');
  await stdout.flush();
  // Windows can retain native WebSocket or process pipe handles longer than
  // their Dart close futures. This standalone CLI owns the process and has
  // completed its cleanup; do not leave CI waiting on the Dart event loop.
  exit(0);
}

Future<void> expectFailure(
  Future<Object?> Function() action,
  String label,
  String diagnostic,
) async {
  try {
    await action();
  } catch (error) {
    check('$error'.contains(diagnostic), 'Unexpected error for $label: $error');
    stdout.writeln('Rejected: $label');
    return;
  }
  throw StateError('Did not reject: $label');
}
