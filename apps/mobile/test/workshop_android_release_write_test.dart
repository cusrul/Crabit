import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_android_local_update.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_android_release_write.dart';

const _channel = MethodChannel('crabit/workshop_usb');
const _tag = 'local-1.2.3';
const _manifest =
    '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef';
const _serial = '0123456789ab';
const _build = 'abcdef0123456789abcdef0123456789';

final _prebuilt = WorkshopAndroidPrebuiltRelease(
  tag: _tag,
  manifestSha256: _manifest,
  zipBase64: 'AA==',
);

Map<String, Object?> _release() => {
      'tag': _tag,
      'manifest_sha256': _manifest,
      'build_id': _build,
    };

Map<String, Object?> _plan({String blocked = ''}) => {
      'token': blocked.isEmpty ? 'approved-token' : '',
      'tag': _tag,
      'manifest_sha256': _manifest,
      'serial': _serial,
      'current_build': '11111111111111111111111111111111',
      'target_build': _build,
      'app': 'write',
      'bw16': 'write',
      'blocked': blocked,
    };

Map<String, Object?> _written() => {
      'serial': _serial,
      'tag': _tag,
      'app': 'verified',
      'bw16': 'checksums_verified_bridge_exited',
    };

void _mockUsb(
  Future<Object?> Function(MethodCall call) handler,
) {
  TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
      .setMockMethodCallHandler(_channel, handler);
  addTearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_channel, null);
  });
}

Future<void> _open(WidgetTester tester) async {
  final open = find.byKey(const Key('workshop-android-release-write-open'));
  await tester.ensureVisible(open);
  await tester.tap(open);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('step three stays disabled until a pack exists', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(
        body: WorkshopAndroidReleaseWriteEntry(prebuilt: null),
      ),
    ));

    expect(find.text('先完成 ② 打包，再用 OTG 连接手表写入。'), findsOneWidget);
    final button = tester.widget<OutlinedButton>(
      find.byKey(const Key('workshop-android-release-write-open')),
    );
    expect(button.onPressed, isNull);
  });

  testWidgets('the product dialog stages only and hides recovery diagnostics',
      (tester) async {
    final calls = <String>[];
    Map<Object?, Object?>? staged;
    _mockUsb((call) async {
      calls.add(call.method);
      if (call.method == 'stageReleaseBytes') {
        staged = call.arguments as Map<Object?, Object?>;
      }
      return switch (call.method) {
        'stageReleaseBytes' => _release(),
        _ => null,
      };
    });

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: WorkshopAndroidReleaseWriteEntry(prebuilt: _prebuilt),
      ),
    ));
    await _open(tester);

    expect(find.byType(AlertDialog), findsOneWidget);
    expect(calls, ['stageReleaseBytes', 'planRelease']);
    expect(staged?['tag'], _tag);
    expect(staged?['zip_b64'], 'AA==');
    expect(find.textContaining('ROM'), findsNothing);
    expect(find.textContaining('恢复'), findsNothing);
    expect(find.textContaining('诊断'), findsNothing);
    expect(find.textContaining('实验室'), findsNothing);
    expect(find.textContaining(_manifest), findsNothing);

    final write = tester.widget<FilledButton>(
      find.byKey(const Key('workshop-android-release-write-start')),
    );
    expect(write.onPressed, isNull);
  });

  testWidgets('a plan is shown and writing waits for confirmation',
      (tester) async {
    final calls = <String>[];
    _mockUsb((call) async {
      calls.add(call.method);
      return switch (call.method) {
        'stageReleaseBytes' => _release(),
        'planRelease' => _plan(),
        'writeRelease' => _written(),
        _ => null,
      };
    });

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: WorkshopAndroidReleaseWriteEntry(prebuilt: _prebuilt),
      ),
    ));
    await _open(tester);

    expect(calls, ['stageReleaseBytes', 'planRelease']);
    expect(find.textContaining(_serial), findsOneWidget);
    expect(find.textContaining('STM32 主控 App'), findsOneWidget);

    await tester.tap(
      find.byKey(const Key('workshop-android-release-write-start')),
    );
    await tester.pumpAndSettle();

    expect(find.text('确认写入这块手表？'), findsOneWidget);
    expect(calls, ['stageReleaseBytes', 'planRelease']);

    await tester.tap(
      find.byKey(const Key('workshop-android-release-write-confirm')),
    );
    await tester.pumpAndSettle();

    expect(calls, ['stageReleaseBytes', 'planRelease', 'writeRelease']);
    expect(find.textContaining('写入完成'), findsOneWidget);
  });

  testWidgets('a failed write stops the session without retrying',
      (tester) async {
    final calls = <String>[];
    _mockUsb((call) async {
      calls.add(call.method);
      return switch (call.method) {
        'stageReleaseBytes' => _release(),
        'planRelease' => _plan(),
        'writeRelease' => throw PlatformException(
            code: 'update_failed',
            message: '写入已停止；本次会话仅允许只读检查',
          ),
        _ => null,
      };
    });

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: WorkshopAndroidReleaseWriteEntry(prebuilt: _prebuilt),
      ),
    ));
    await _open(tester);
    await tester.tap(
      find.byKey(const Key('workshop-android-release-write-start')),
    );
    await tester.pumpAndSettle();
    await tester.tap(
      find.byKey(const Key('workshop-android-release-write-confirm')),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-android-release-write-stopped')),
        findsOneWidget);
    expect(find.textContaining('不要重试、拔插或复位'), findsOneWidget);
    expect(find.textContaining('联系工程支持'), findsOneWidget);
    expect(find.textContaining('重新打开 App'), findsNothing);
    final write = tester.widget<FilledButton>(
      find.byKey(const Key('workshop-android-release-write-start')),
    );
    expect(write.onPressed, isNull);
    await tester.tap(
      find.byKey(const Key('workshop-android-release-write-start')),
      warnIfMissed: false,
    );
    await tester.pumpAndSettle();
    expect(calls.where((method) => method == 'writeRelease').length, 1);
  });

  testWidgets('a watch already in recovery is referred to support',
      (tester) async {
    final calls = <String>[];
    _mockUsb((call) async {
      calls.add(call.method);
      if (call.method == 'stageReleaseBytes') return _release();
      throw PlatformException(code: 'dfu_present', message: '请先断开它');
    });
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: WorkshopAndroidReleaseWriteEntry(prebuilt: _prebuilt),
      ),
    ));
    await _open(tester);
    expect(find.textContaining('处于恢复模式'), findsOneWidget);
    expect(find.textContaining('联系工程支持'), findsOneWidget);
    expect(find.textContaining('请先断开它'), findsNothing);
    expect(calls, ['stageReleaseBytes', 'planRelease']);
  });

  testWidgets('a missing bundled component asks for an app update, not a file',
      (tester) async {
    final calls = <String>[];
    _mockUsb((call) async {
      calls.add(call.method);
      if (call.method == 'stageReleaseBytes') return _release();
      throw PlatformException(
        code: 'bundled_loader_missing',
        message: 'App 缺少内置烧录组件，请安装包含该组件的版本；尚未写入',
      );
    });

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: WorkshopAndroidReleaseWriteEntry(prebuilt: _prebuilt),
      ),
    ));
    await _open(tester);

    expect(find.byKey(const Key('workshop-android-release-write-loader')),
        findsNothing);
    expect(find.textContaining('App 缺少内置烧录组件'), findsOneWidget);
    final write = tester.widget<FilledButton>(
      find.byKey(const Key('workshop-android-release-write-start')),
    );
    expect(write.onPressed, isNull);
    expect(calls.contains('writeRelease'), isFalse);
    expect(calls, ['stageReleaseBytes', 'planRelease']);
  });
}
