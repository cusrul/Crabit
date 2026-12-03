import 'package:crabit_watch_app/presentation/pages/home/workshop_public_firmware_write.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  const channel = MethodChannel('crabit/workshop_usb');
  const identity = {
    'tag': 'v0.3.0-rc.1',
    'manifest_sha256': 'digest',
  };
  const plan = {
    ...identity,
    'token': 'one-shot',
    'serial': 'watch-1',
    'layout': 3,
    'current_build': 'current',
    'target_build': 'target',
    'app': 'write',
    'bw16': 'skip',
    'blocked': '',
  };
  final calls = <MethodCall>[];
  var rejectSignature = false;
  var failWrite = false;
  var blocked = false;

  setUp(() {
    calls.clear();
    rejectSignature = failWrite = blocked = false;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
      calls.add(call);
      switch (call.method) {
        case 'stagePublicRelease':
          if (rejectSignature) {
            throw PlatformException(code: 'invalid_signature');
          }
          return {...identity, 'build_id': 'target'};
        case 'planRelease':
          return blocked
              ? {...plan, 'blocked': '无法确认当前构建号', 'token': ''}
              : plan;
        case 'writeRelease':
          if (failWrite) throw PlatformException(code: 'write_failed');
          return {
            'serial': 'watch-1',
            'tag': identity['tag'],
            'app': 'verified',
            'bw16': 'skipped',
          };
        default:
          fail('Unexpected method ${call.method}');
      }
    });
  });

  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, null);
  });

  Future<void> openAndCheck(WidgetTester tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(
        body: WorkshopPublicFirmwareWrite(
          tag: 'v0.3.0-rc.1',
          manifestSha256: 'digest',
        ),
      ),
    ));
    expect(calls, isEmpty);
    await tester.tap(find.text('验签固件'));
    await tester.pumpAndSettle();
  }

  Future<void> planWatch(WidgetTester tester) async {
    await tester.tap(find.text('检查手表并生成计划'));
    await tester.pumpAndSettle();
  }

  testWidgets('planning and cancelling never write; confirmation binds scope',
      (tester) async {
    await openAndCheck(tester);
    expect(calls.map((c) => c.method), ['stagePublicRelease']);
    expect(find.textContaining('验签通过'), findsOneWidget);
    expect(find.text('核对并写入'), findsNothing);
    await planWatch(tester);
    expect(calls.map((c) => c.method), ['stagePublicRelease', 'planRelease']);
    await tester.tap(find.text('核对并写入'));
    await tester.pumpAndSettle();
    expect(find.textContaining('watch-1'), findsWidgets);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    expect(calls, hasLength(2));
    await tester.tap(find.text('核对并写入'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('确认写入'));
    await tester.pumpAndSettle();
    expect(calls.last.method, 'writeRelease');
    expect(calls.last.arguments, plan);
    expect(find.textContaining('写入完成'), findsOneWidget);
    expect(find.text('核对并写入'), findsNothing);
  });

  testWidgets('an untrusted manifest stops before any device plan',
      (tester) async {
    rejectSignature = true;
    await openAndCheck(tester);
    expect(calls.map((c) => c.method), ['stagePublicRelease']);
    expect(find.text('检查手表并生成计划'), findsNothing);
    expect(find.text('核对并写入'), findsNothing);
  });

  testWidgets('a blocked plan exposes no write', (tester) async {
    blocked = true;
    await openAndCheck(tester);
    await planWatch(tester);
    expect(calls, hasLength(2));
    expect(find.textContaining('不能写入'), findsOneWidget);
    expect(find.text('核对并写入'), findsNothing);
  });

  testWidgets('a write failure ends the dialog workflow without retry',
      (tester) async {
    failWrite = true;
    await openAndCheck(tester);
    await planWatch(tester);
    await tester.tap(find.text('核对并写入'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('确认写入'));
    await tester.pumpAndSettle();
    expect(calls, hasLength(3));
    expect(find.textContaining('不会自动重试'), findsOneWidget);
    expect(find.text('核对并写入'), findsNothing);
  });
}
