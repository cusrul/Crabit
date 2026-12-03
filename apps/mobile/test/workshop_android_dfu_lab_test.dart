import 'dart:async';

import 'package:crabit_watch_app/presentation/pages/home/workshop_android_dfu_lab.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_android_dfu_panel.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

const _serial = '0123456789AB';
final _baselineSha = 'b' * 64;

void main() {
  const channel = MethodChannel('crabit/workshop_usb');
  final binding = TestWidgetsFlutterBinding.ensureInitialized();
  final messenger = binding.defaultBinaryMessenger;

  final calls = <MethodCall>[];
  final clipboard = <String>[];
  Completer<Map<String, Object?>>? baselineGate;
  Map<String, Object?> baselineReply = const {};
  Map<String, Object?> compareReply = const {};
  Map<String, Object?> eraseReply = const {};
  Map<String, Object?> reportReply = const {};
  PlatformException? eraseError;

  setUp(() {
    calls.clear();
    clipboard.clear();
    baselineGate = null;
    baselineReply = {'serial': _serial, 'flash_sha256': 'a' * 64};
    compareReply = {
      'serial': _serial,
      'flash_sha256': 'c' * 64,
      'changed_pages': [2, 5],
    };
    eraseReply = {
      'serial': _serial,
      'page': 10,
      'profile': 'guard50',
      'blank': true,
    };
    reportReply = {'report': 'A7 LAB REPORT\nserial=$_serial'};
    eraseError = null;

    messenger.setMockMethodCallHandler(channel, (call) async {
      calls.add(call);
      switch (call.method) {
        case 'a7LabBaseline':
          final gate = baselineGate;
          if (gate != null) return gate.future;
          return baselineReply;
        case 'a7LabCompare':
          return compareReply;
        case 'a7LabErase':
          final error = eraseError;
          if (error != null) throw error;
          return eraseReply;
        case 'a7LabReport':
          return reportReply;
      }
      throw StateError(call.method);
    });
    messenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') {
        final arguments = call.arguments as Map;
        clipboard.add(arguments['text'] as String);
      }
      return null;
    });
  });

  tearDown(() {
    messenger.setMockMethodCallHandler(channel, null);
    messenger.setMockMethodCallHandler(SystemChannels.platform, null);
  });

  Future<void> pumpLab(WidgetTester tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            padding: EdgeInsets.all(16),
            child: WorkshopAndroidDfuLab(),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
  }

  Future<void> enterField(
    WidgetTester tester,
    String key,
    String text,
  ) async {
    final field = find.byKey(Key(key));
    await tester.ensureVisible(field);
    await tester.enterText(field, text);
    await tester.pump();
  }

  Future<void> tapKey(WidgetTester tester, String key) async {
    final target = find.byKey(Key(key));
    await tester.ensureVisible(target);
    await tester.tap(target);
    await tester.pumpAndSettle();
  }

  Future<void> tapText(WidgetTester tester, String text) async {
    final target = find.text(text);
    await tester.ensureVisible(target);
    await tester.tap(target);
    await tester.pumpAndSettle();
  }

  Future<void> fillEraseInputs(
    WidgetTester tester, {
    String serial = _serial,
    String sha = '',
    String page = '10',
    String profile = 'guard50',
  }) async {
    await enterField(
      tester,
      'a7-lab-erase-serial',
      serial,
    );
    await enterField(
      tester,
      'a7-lab-erase-sha',
      sha.isEmpty ? _baselineSha : sha,
    );
    await enterField(tester, 'a7-lab-erase-page', page);
    await tapText(tester, profile);
  }

  testWidgets('states its constraints and sends nothing on mount',
      (tester) async {
    await pumpLab(tester);

    expect(find.textContaining('仅 Debug'), findsOneWidget);
    expect(find.textContaining('当前 208F398D4834 永不作为擦除目标'), findsOneWidget);
    expect(find.textContaining('不会自动执行'), findsOneWidget);
    expect(find.byKey(const Key('a7-lab-baseline')), findsOneWidget);
    expect(find.byKey(const Key('a7-lab-compare')), findsOneWidget);
    expect(find.byKey(const Key('a7-lab-erase')), findsOneWidget);
    expect(find.byKey(const Key('a7-lab-report')), findsOneWidget);
    expect(calls, isEmpty);
  });

  testWidgets(
      'baseline is read-only, normalizes the serial and never fills erase',
      (tester) async {
    await pumpLab(tester);
    await enterField(tester, 'a7-lab-read-serial', '0123456789ab');

    await tapKey(tester, 'a7-lab-baseline');

    expect(calls.single.method, 'a7LabBaseline');
    expect(calls.single.arguments, {'serial': _serial});
    expect(find.byKey(const Key('a7-lab-baseline-result')), findsOneWidget);
    expect(find.textContaining('无变更页'), findsOneWidget);
    expect(find.textContaining('未返回列表'), findsOneWidget);
    expect(
      tester
          .widget<TextField>(find.byKey(const Key('a7-lab-erase-serial')))
          .controller!
          .text,
      isEmpty,
    );
    expect(
      tester
          .widget<TextField>(find.byKey(const Key('a7-lab-erase-sha')))
          .controller!
          .text,
      isEmpty,
    );
  });

  testWidgets('compare reports the changed pages without resetting',
      (tester) async {
    await pumpLab(tester);
    await enterField(tester, 'a7-lab-read-serial', _serial);

    await tapKey(tester, 'a7-lab-compare');

    expect(calls.single.method, 'a7LabCompare');
    expect(calls.single.arguments, {'serial': _serial});
    expect(find.byKey(const Key('a7-lab-compare-result')), findsOneWidget);
    expect(find.textContaining('变更页：2, 5'), findsOneWidget);
    expect(find.textContaining('未复位、未擦除'), findsOneWidget);
  });

  testWidgets('erase needs a separate confirmation and runs only once',
      (tester) async {
    await pumpLab(tester);
    await fillEraseInputs(tester);
    expect(calls, isEmpty);

    await tapKey(tester, 'a7-lab-erase');
    expect(find.text('擦除一页 A7 Flash？'), findsOneWidget);
    expect(calls, isEmpty);
    await tapText(tester, '取消');
    expect(calls, isEmpty);

    await tapKey(tester, 'a7-lab-erase');
    await tapText(tester, '擦除此页');

    expect(calls.single.method, 'a7LabErase');
    expect(calls.single.arguments, {
      'serial': _serial,
      'page': 10,
      'baseline_sha256': _baselineSha,
      'profile': 'guard50',
    });
    expect(find.textContaining('空白回读通过'), findsOneWidget);
    expect(
      tester
          .widget<FilledButton>(find.byKey(const Key('a7-lab-erase')))
          .onPressed,
      isNull,
    );
  });

  testWidgets('the current watch is refused before any native call',
      (tester) async {
    await pumpLab(tester);
    await fillEraseInputs(tester, serial: '208F398D4834');

    await tapKey(tester, 'a7-lab-erase');

    expect(find.text('擦除一页 A7 Flash？'), findsNothing);
    expect(calls, isEmpty);
    final status =
        tester.widget<SelectableText>(find.byKey(const Key('a7-lab-status')));
    expect(status.data, contains('是当前使用的手表'));
  });

  testWidgets('a failed erase stops retries but keeps report export',
      (tester) async {
    eraseError = PlatformException(
      code: 'not_enrolled',
      message: '仅限已登记的一次性测试手表',
    );
    await pumpLab(tester);
    await fillEraseInputs(tester);

    await tapKey(tester, 'a7-lab-erase');
    await tapText(tester, '擦除此页');

    expect(calls.single.method, 'a7LabErase');
    expect(find.textContaining('已停止，不会自动重试'), findsOneWidget);
    expect(
      tester
          .widget<FilledButton>(find.byKey(const Key('a7-lab-erase')))
          .onPressed,
      isNull,
    );

    final reportButton = find.byKey(const Key('a7-lab-report'));
    expect(tester.widget<OutlinedButton>(reportButton).onPressed, isNotNull);
    await tapKey(tester, 'a7-lab-report');

    expect(calls.map((call) => call.method), ['a7LabErase', 'a7LabReport']);
    expect(clipboard.single, reportReply['report']);
    expect(find.textContaining('诊断报告已复制到剪贴板'), findsOneWidget);
    expect(
      tester
          .widget<SelectableText>(find.byKey(const Key('a7-lab-report-result')))
          .data,
      reportReply['report'],
    );
  });

  testWidgets('the debug panel opens the lab behind an explicit dialog',
      (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: WorkshopAndroidDfuPanel(),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    final open = find.byKey(const Key('workshop-dfu-lab'));
    expect(open, findsOneWidget);
    expect(find.byType(WorkshopAndroidDfuLab), findsNothing);
    expect(calls, isEmpty);

    await tester.ensureVisible(open);
    await tester.tap(open);
    await tester.pumpAndSettle();

    expect(find.byType(WorkshopAndroidDfuLab), findsOneWidget);
    expect(calls, isEmpty);

    final gate = Completer<Map<String, Object?>>();
    baselineGate = gate;
    await enterField(tester, 'a7-lab-read-serial', _serial);
    final baseline = find.byKey(const Key('a7-lab-baseline'));
    await tester.ensureVisible(baseline);
    await tester.tap(baseline);
    await tester.pump();

    expect(calls.single.method, 'a7LabBaseline');
    final close = find.widgetWithText(TextButton, '关闭');
    expect(tester.widget<TextButton>(close).onPressed, isNull);

    gate.complete({'serial': _serial, 'flash_sha256': 'a' * 64});
    await tester.pumpAndSettle();
    expect(tester.widget<TextButton>(close).onPressed, isNotNull);

    await tapText(tester, '关闭');
    expect(find.byType(WorkshopAndroidDfuLab), findsNothing);
  });

  testWidgets('a pending read disables every overlapping action',
      (tester) async {
    final gate = Completer<Map<String, Object?>>();
    baselineGate = gate;
    await pumpLab(tester);
    await enterField(tester, 'a7-lab-read-serial', _serial);

    final baseline = find.byKey(const Key('a7-lab-baseline'));
    await tester.ensureVisible(baseline);
    await tester.tap(baseline);
    await tester.pump();

    expect(calls.single.method, 'a7LabBaseline');
    expect(
      tester
          .widget<OutlinedButton>(find.byKey(const Key('a7-lab-compare')))
          .onPressed,
      isNull,
    );
    expect(
      tester
          .widget<FilledButton>(find.byKey(const Key('a7-lab-erase')))
          .onPressed,
      isNull,
    );
    expect(
      tester
          .widget<OutlinedButton>(find.byKey(const Key('a7-lab-report')))
          .onPressed,
      isNull,
    );

    gate.complete({'serial': _serial, 'flash_sha256': 'a' * 64});
    await tester.pumpAndSettle();

    expect(
      tester
          .widget<OutlinedButton>(find.byKey(const Key('a7-lab-compare')))
          .onPressed,
      isNotNull,
    );
    expect(
      tester
          .widget<OutlinedButton>(find.byKey(const Key('a7-lab-report')))
          .onPressed,
      isNotNull,
    );
  });
}
