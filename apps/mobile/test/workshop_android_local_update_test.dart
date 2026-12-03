import 'package:crabit_watch_app/presentation/pages/home/workshop_android_local_update.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  const channel = MethodChannel('crabit/workshop_usb');
  final binding = TestWidgetsFlutterBinding.ensureInitialized();
  final messenger = binding.defaultBinaryMessenger;
  final release = {
    'tag': 'local-0.3.0-test',
    'manifest_sha256': 'a' * 64,
    'build_id': 'b' * 32,
  };
  final calls = <MethodCall>[];
  var blocked = '';
  var token = 'test-token';
  setUp(() {
    calls.clear();
    blocked = '';
    token = 'test-token';
    messenger.setMockMethodCallHandler(channel, (call) async {
      calls.add(call);
      switch (call.method) {
        case 'stageRelease':
          return release;
        case 'planRelease':
        case 'planRomRecovery':
          return {
            ...release,
            'token': token,
            'serial': '208F398D4834',
            'app': 'write',
            'bw16': 'write',
            'current_build': 'c' * 32,
            'target_build': release['build_id'],
            'blocked': blocked,
          };
        case 'writeRelease':
        case 'writeRomRecovery':
          throw PlatformException(code: 'failed', message: '已停止，不会自动重试');
      }
      throw StateError(call.method);
    });
  });
  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  Future<void> tap(WidgetTester tester, String label) async {
    final target = find.text(label);
    await tester.ensureVisible(target);
    await tester.tap(target);
    await tester.pumpAndSettle();
  }

  Future<void> stageAndPlan(WidgetTester tester, {bool rom = false}) async {
    await tester.pumpWidget(
      const MaterialApp(home: Scaffold(body: WorkshopAndroidLocalUpdate())),
    );
    await tester.enterText(find.byType(TextField).at(0), release['tag']!);
    await tester.enterText(
      find.byType(TextField).at(1),
      release['manifest_sha256']!,
    );
    await tap(tester, '选择并校验固件 ZIP');
    await tap(tester, rom ? '生成 ROM DFU 恢复计划（不写入）' : '生成计划（不写入）');
  }

  testWidgets('blocked plan never enables writing', (tester) async {
    blocked = '缺少加载器';
    token = '';
    await stageAndPlan(tester);
    expect(find.text('计划被阻止：缺少加载器'), findsOneWidget);
    expect(
      tester
          .widget<FilledButton>(find.widgetWithText(FilledButton, '写入此计划'))
          .onPressed,
      isNull,
    );
    expect(calls.map((call) => call.method), ['stageRelease', 'planRelease']);
  });

  testWidgets('only confirmed exact plan writes, then failure closes retry', (
    tester,
  ) async {
    await stageAndPlan(tester);
    await tap(tester, '写入此计划');
    await tap(tester, '取消');
    expect(calls.map((call) => call.method), ['stageRelease', 'planRelease']);
    await tap(tester, '写入此计划');
    await tap(tester, '开始写入');
    expect(calls.last.method, 'writeRelease');
    expect(calls.last.arguments['token'], 'test-token');
    expect(calls.last.arguments['tag'], release['tag']);
    expect(calls.last.arguments['manifest_sha256'], release['manifest_sha256']);
    expect(find.text('已停止，不会自动重试'), findsOneWidget);
    expect(
      tester
          .widget<OutlinedButton>(
            find.widgetWithText(OutlinedButton, '生成计划（不写入）'),
          )
          .onPressed,
      isNull,
    );
    expect(calls.where((call) => call.method == 'writeRelease').length, 1);
  });

  testWidgets('ROM recovery requires its own plan and explicit write', (
    tester,
  ) async {
    await stageAndPlan(tester, rom: true);
    expect(
        calls.map((call) => call.method), ['stageRelease', 'planRomRecovery']);
    await tap(tester, '写入此计划');
    expect(find.text('从 ROM DFU 恢复指定 release？'), findsOneWidget);
    await tap(tester, '开始写入');
    expect(calls.last.method, 'writeRomRecovery');
    expect(calls.last.arguments['token'], 'test-token');
    expect(calls.last.arguments['tag'], release['tag']);
    expect(calls.last.arguments['manifest_sha256'], release['manifest_sha256']);
    expect(calls.where((call) => call.method == 'writeRelease'), isEmpty);
    expect(find.text('已停止，不会自动重试'), findsOneWidget);
  });

  testWidgets('a prebuilt release is staged from bytes without a picker', (
    tester,
  ) async {
    messenger.setMockMethodCallHandler(channel, (call) async {
      calls.add(call);
      if (call.method == 'stageReleaseBytes') return release;
      throw StateError(call.method);
    });
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: WorkshopAndroidLocalUpdate(
            prebuilt: WorkshopAndroidPrebuiltRelease(
              tag: 'local-0.3.0-test',
              manifestSha256:
                  'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
              zipBase64: 'AAAA',
            ),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(calls.single.method, 'stageReleaseBytes');
    expect(calls.single.arguments['tag'], 'local-0.3.0-test');
    expect(calls.single.arguments['zip_b64'], 'AAAA');
    expect(find.textContaining('已校验 local-0.3.0-test'), findsOneWidget);
  });

  testWidgets('workshop step 3 opens the local update dialog', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
          home: Scaffold(body: WorkshopAndroidLocalUpdateEntry())),
    );
    expect(
        find.byKey(const Key('workshop-android-local-update')), findsOneWidget);
    expect(find.text('③ 写入手表（USB OTG）'), findsOneWidget);
    await tester
        .tap(find.byKey(const Key('workshop-android-local-update-open')));
    await tester.pumpAndSettle();
    expect(find.text('本地固件更新'), findsOneWidget);
    expect(find.text('选择并校验固件 ZIP'), findsOneWidget);
    expect(find.text('写入此计划'), findsOneWidget);
    expect(calls, isEmpty);
  });
}
