import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_device_client.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_device_executors.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('crabit/workshop_usb');
  final calls = <String>[];
  var planCalls = 0;
  var planBlocked = false;
  var unauthorized = false;

  setUp(() {
    calls.clear();
    planCalls = 0;
    planBlocked = false;
    unauthorized = false;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
      calls.add(call.method);
      switch (call.method) {
        case 'probeSilent':
        case 'probe':
          if (unauthorized) {
            throw PlatformException(
              code: 'permission_required',
              message: '需要在手机上允许 USB/OTG 访问',
            );
          }
          return <String, Object?>{
            'serial': '208F398D4834',
            'scheme': 'a7',
            'layout': 3,
            'build_id': 'a' * 32,
          };
        case 'plane':
          return null;
        case 'stageReleaseBytes':
          return <String, Object?>{
            'tag': 'local-0.3.0-local.1a2b3c4d',
            'manifest_sha256': 'c' * 64,
            'build_id': 'b' * 32,
          };
        case 'pickBw16Loader':
          return <String, Object?>{'file_name': 'loader.bin'};
        case 'planRelease':
          planCalls++;
          if (planBlocked && planCalls == 1) {
            return <String, Object?>{
              'serial': '208F398D4834',
              'blocked': '缺少已校验的 BW16 RAM loader；两个芯片都不会写',
              'token': '',
            };
          }
          return <String, Object?>{
            'serial': '208F398D4834',
            'blocked': '',
            'token': 't' * 32,
            'tag': 'local-0.3.0-local.1a2b3c4d',
            'manifest_sha256': 'c' * 64,
            'current_build': 'a' * 32,
            'target_build': 'b' * 32,
            'app': 'write',
            'bw16': 'write',
          };
        case 'writeRelease':
          return <String, Object?>{
            'app': 'verified',
            'bw16': 'checksums_verified_bridge_exited',
          };
      }
      throw PlatformException(code: 'unexpected', message: call.method);
    });
  });

  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, null);
  });

  test('automatic inspection is silent and explicit inspection may ask',
      () async {
    final executor = AndroidSharedDeviceExecutor();
    final snapshot = await executor.inspect();
    expect(snapshot.ready, isTrue);
    expect(calls, ['probeSilent']);
    await executor.inspectExplicitly();
    expect(calls, ['probeSilent', 'probe']);
    expect(await inspectWorkshopDeviceSilently(executor),
        isA<WorkshopDeviceSnapshot>());
    expect(calls.last, 'probeSilent');
  });

  test('an unauthorized silent check is reported as authorization, not absent',
      () async {
    unauthorized = true;
    final snapshot = await AndroidSharedDeviceExecutor().inspect();
    expect(snapshot.state, 'unauthorized');
    expect(calls, ['probeSilent']);
  });

  test('a pair uses the native bundled loader without opening a picker',
      () async {
    final executor = AndroidSharedDeviceExecutor();
    final preparation = await executor.prepare(
      WorkshopFlashTask(
        id: 'b' * 32,
        status: 'pending',
        clientId: 'a' * 32,
        tag: 'local-0.3.0-local.1a2b3c4d',
        manifestSha256: 'c' * 64,
        bundleSha256: 'd' * 64,
        deviceSerial: '208F398D4834',
      ),
      Uint8List.fromList([1, 2, 3]),
    );
    expect(calls, [
      'stageReleaseBytes',
      'planRelease',
    ]);
    expect(planCalls, 1);
    expect(preparation.deviceSerial, '208F398D4834');
    expect(preparation.summary, contains('蓝牙'));
    final outcome = await preparation.write();
    expect(outcome.succeeded, isTrue);
    expect(calls.last, 'writeRelease');
  });

  test('a missing loader blocks preparation without a picker or write',
      () async {
    planBlocked = true;
    await expectLater(
      AndroidSharedDeviceExecutor().prepare(
        WorkshopFlashTask(
          id: 'b' * 32,
          status: 'pending',
          clientId: 'a' * 32,
          tag: 'local-0.3.0-local.1a2b3c4d',
          manifestSha256: 'c' * 64,
          bundleSha256: 'd' * 64,
          deviceSerial: '205C317E5234',
        ),
        Uint8List.fromList([1, 2, 3]),
      ),
      throwsStateError,
    );
    expect(calls, ['stageReleaseBytes', 'planRelease']);
  });
}
