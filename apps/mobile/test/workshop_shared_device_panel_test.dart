import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_device_client.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_device_panel.dart';

class FakePanelApi implements WorkshopSharedDevicePanelApi {
  bool disposed = false;
  int checks = 0;
  int clientLoads = 0;
  String taskStatus = 'pending';
  String? olderTaskStatus;
  String taskDetail = '执行端尚未确认这次请求';
  String tag = 'local-0.3.0-local.1a2b3c4d';
  String serial = '208F398D4834';
  String clientName = 'Android 手机 · android · 18a759';
  int extraReadyClients = 0;
  bool failCheck = false;
  bool failFlash = false;
  bool failRefresh = false;
  String checkError = 'check unavailable';
  String flashError = 'flash request rejected';
  String refreshError = 'poll unavailable';
  final List<(String, String?, String?)> requests = [];

  void _refreshing() {
    if (failRefresh) throw StateError(refreshError);
  }

  @override
  void dispose() => disposed = true;

  @override
  Future<Map<String, dynamic>> clients() async {
    clientLoads++;
    _refreshing();
    return {
      'ok': true,
      'clients': [
        {
          'client_id': 'a' * 32,
          'name': clientName,
          'platform': 'android',
          'online': true,
          'device': {
            'state': 'ready',
            'serial': serial,
            'fresh': true,
            'age_seconds': 2,
          },
        },
        for (var index = 0; index < extraReadyClients; index++)
          {
            'client_id': 'f' * 32,
            'name': 'Windows 电脑 · windows · 0f0f0f',
            'platform': 'windows',
            'online': true,
            'device': {
              'state': 'ready',
              'serial': 'WINDOWS1234',
              'fresh': true,
              'age_seconds': 3,
            },
          },
        {
          'client_id': 'b' * 32,
          'name': 'Windows 电脑 · windows · 0b0b0b',
          'platform': 'windows',
          'online': true,
          'device': {
            'state': 'unauthorized',
            'fresh': true,
            'age_seconds': 4,
            'detail': '需要允许 USB 访问',
          },
        },
      ],
    };
  }

  @override
  Future<Map<String, dynamic>> releases() async {
    _refreshing();
    return {
      'ok': true,
      'releases': [
        {
          'id': 'c' * 64,
          'tag': tag,
          'manifest_sha256': 'c' * 64,
          'bytes': 1234,
        }
      ],
    };
  }

  @override
  Future<Map<String, dynamic>> tasks() async {
    _refreshing();
    return {
      'ok': true,
      'tasks': [
        {
          'id': 'd' * 32,
          'kind': 'flash',
          'status': taskStatus,
          'client_name': clientName,
          'platform': 'android',
          'device_serial': serial,
          'tag': tag,
          'detail': taskDetail,
        },
        if (olderTaskStatus case final older?)
          {
            'id': 'e' * 32,
            'kind': 'flash',
            'status': older,
            'client_name': clientName,
            'platform': 'android',
            'device_serial': serial,
            'tag': tag,
            'detail': '旧任务',
          },
      ],
    };
  }

  @override
  Future<Map<String, dynamic>> requestCheck() async {
    checks++;
    if (failCheck) throw StateError(checkError);
    return {'ok': true};
  }

  @override
  Future<Map<String, dynamic>> requestFlash({
    required String tag,
    String? clientId,
    String? deviceSerial,
  }) async {
    requests.add((tag, clientId, deviceSerial));
    if (failFlash) throw StateError(flashError);
    return {'ok': true};
  }
}

Widget panel(
  FakePanelApi api, {
  Duration pollInterval = const Duration(hours: 1),
  Future<WorkshopDeviceSnapshot> Function()? checkLocal,
  WorkshopFlashExecution? localResult,
  Future<WorkshopFlashReport> Function()? onRetryReport,
}) =>
    MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WorkshopSharedDevicePanel(
            api: api,
            pollInterval: pollInterval,
            checkLocal: checkLocal,
            localResult: localResult,
            onRetryReport: onRetryReport,
          ),
        ),
      ),
    );

Widget narrowPanel(FakePanelApi api) => MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WorkshopSharedDevicePanel(
            api: api,
            pollInterval: const Duration(hours: 1),
          ),
        ),
      ),
    );

void main() {
  final localResult = WorkshopFlashExecution(
    outcome: const WorkshopFlashOutcome(
      succeeded: true,
      detail: '写入完成',
      readback: 'serial=208F398D4834',
    ),
    taskId: 'd' * 32,
    tag: 'local-0.3.0-local.1a2b3c4d',
    deviceSerial: '208F398D4834',
    manifestSha256: 'c' * 64,
    sync: WorkshopFlashSync.unsynced,
    syncError: 'report unavailable',
  );

  testWidgets(
      'a local completed write stays visible beside an interrupted task', (
    tester,
  ) async {
    final api = FakePanelApi()..taskStatus = 'interrupted';
    await tester.pumpWidget(panel(api, localResult: localResult));
    await tester.pumpAndSettle();
    expect(find.text('本次写入未完成'), findsOneWidget);
    expect(find.text('已完成写入，结果尚未同步'), findsOneWidget);
    expect(find.textContaining('serial=208F398D4834'), findsOneWidget);
    expect(
      find.byKey(const Key('workshop-shared-device-local-storage-note')),
      findsOneWidget,
    );
  });

  testWidgets('a rejected result report keeps the local write fact', (
    tester,
  ) async {
    var calls = 0;
    final api = FakePanelApi()..taskStatus = 'interrupted';
    await tester.pumpWidget(panel(
      api,
      localResult: localResult,
      onRetryReport: () async {
        calls++;
        return const WorkshopFlashReport(
          WorkshopFlashReportStatus.rejected,
          message: 'task is already terminal',
        );
      },
    ));
    await tester.pumpAndSettle();
    final retry = find.byKey(const Key('workshop-shared-device-retry-report'));
    await tester.ensureVisible(retry);
    await tester.tap(retry);
    await tester.pumpAndSettle();
    expect(calls, 1);
    expect(find.textContaining('服务端拒绝了这次结果'), findsOneWidget);
    expect(find.text('已完成写入，结果尚未同步'), findsOneWidget);
  });

  testWidgets(
      'lists clients and saved firmware after the author page is closed', (
    tester,
  ) async {
    final api = FakePanelApi();
    await tester.pumpWidget(panel(api));
    await tester.pumpAndSettle();

    expect(find.text('Android 手机 · 4834'), findsOneWidget);
    expect(find.textContaining('请在这台设备上允许 USB 访问'), findsOneWidget);
    expect(find.textContaining('local-0.3.0-local.1a2b3c4d'), findsWidgets);
    expect(find.text('等待执行端确认写入'), findsOneWidget);
    expect(find.textContaining('18a759'), findsNothing);
    expect(find.textContaining('208F398D4834'), findsNothing);
    expect(find.textContaining('清单'), findsNothing);
    expect(find.textContaining(api.taskDetail), findsNothing);
    expect(find.text('写入手表'), findsNothing);

    final details = find.byKey(const Key('workshop-shared-device-details'));
    await tester.ensureVisible(details);
    await tester.tap(details);
    await tester.pumpAndSettle();
    expect(find.textContaining('18a759'), findsWidgets);
    expect(find.textContaining('208F398D4834'), findsWidgets);

    final releases = find.byKey(const Key('workshop-shared-device-releases'));
    await tester.ensureVisible(releases);
    await tester.tap(releases);
    await tester.pumpAndSettle();
    expect(find.text('写入手表'), findsOneWidget);

    var explicitChecks = 0;
    await tester.pumpWidget(
      panel(
        api,
        checkLocal: () async {
          explicitChecks++;
          return WorkshopDeviceSnapshot(
            state: 'unauthorized',
            checkedAt: DateTime.now(),
            detail: '需要允许 USB 访问',
          );
        },
      ),
    );
    await tester.pumpAndSettle();
    final loads = api.clientLoads;
    final check = find.byKey(const Key('workshop-shared-device-check'));
    await tester.ensureVisible(check);
    await tester.tap(check);
    await tester.pumpAndSettle();
    expect(api.checks, 1);
    expect(explicitChecks, 1);
    expect(api.clientLoads, greaterThan(loads));
  });

  testWidgets('failed write stays visible but raw diagnostics are collapsed',
      (tester) async {
    final api = FakePanelApi()
      ..taskStatus = 'failed'
      ..taskDetail = 'firmware flash-a7 failed: internal diagnostic';
    await tester.pumpWidget(panel(api));
    await tester.pumpAndSettle();
    expect(find.text('本次写入未成功'), findsOneWidget);
    expect(find.text('原因见详细信息'), findsOneWidget);
    expect(find.textContaining('internal diagnostic'), findsNothing);
    final details = find.byKey(const Key('workshop-shared-device-details'));
    await tester.ensureVisible(details);
    await tester.tap(details);
    await tester.pumpAndSettle();
    expect(find.textContaining('internal diagnostic'), findsOneWidget);
    expect(find.textContaining('清单'), findsOneWidget);
    expect(api.requests, isEmpty);
    expect(api.checks, 0);
  });

  testWidgets('a direct write request asks once and binds the single watch', (
    tester,
  ) async {
    final api = FakePanelApi();
    await tester.pumpWidget(panel(api));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('workshop-shared-device-releases')));
    await tester.pumpAndSettle();
    await tester.ensureVisible(
      find.byKey(Key('workshop-shared-device-write-${'c' * 64}')),
    );
    await tester.tap(
      find.byKey(Key('workshop-shared-device-write-${'c' * 64}')),
    );
    await tester.pumpAndSettle();
    expect(find.text('写入这块手表？'), findsOneWidget);
    expect(find.textContaining('local-0.3.0-local.1a2b3c4d'), findsWidgets);
    expect(find.textContaining('Android 手机（手机）'), findsOneWidget);
    expect(find.textContaining('208F398D4834'), findsOneWidget);
    await tester.tap(
      find.byKey(const Key('workshop-shared-device-request-confirm')),
    );
    await tester.pumpAndSettle();
    expect(api.requests.single.$1, 'local-0.3.0-local.1a2b3c4d');
    expect(api.requests.single.$2, 'a' * 32);
    expect(api.requests.single.$3, '208F398D4834');
  });

  testWidgets('multiple ready clients show full identities before binding', (
    tester,
  ) async {
    final api = FakePanelApi()..extraReadyClients = 1;
    await tester.pumpWidget(panel(api));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('workshop-shared-device-releases')));
    await tester.pumpAndSettle();
    await tester.ensureVisible(
      find.byKey(Key('workshop-shared-device-write-${'c' * 64}')),
    );
    await tester.tap(
      find.byKey(Key('workshop-shared-device-write-${'c' * 64}')),
    );
    await tester.pumpAndSettle();

    expect(find.text('选择执行写入的设备'), findsOneWidget);
    expect(find.textContaining('208F398D4834'), findsOneWidget);
    expect(find.textContaining('WINDOWS1234'), findsOneWidget);
    await tester.tap(find.textContaining('WINDOWS1234'));
    await tester.pumpAndSettle();

    expect(find.text('写入这块手表？'), findsOneWidget);
    expect(find.textContaining('Windows 电脑（电脑）'), findsOneWidget);
    expect(find.textContaining('WINDOWS1234'), findsOneWidget);
    await tester.tap(
      find.byKey(const Key('workshop-shared-device-request-confirm')),
    );
    await tester.pumpAndSettle();
    expect(api.requests.single.$1, 'local-0.3.0-local.1a2b3c4d');
    expect(api.requests.single.$2, 'f' * 32);
    expect(api.requests.single.$3, 'WINDOWS1234');
  });

  testWidgets('a failed check survives successful polls until the next action',
      (tester) async {
    final api = FakePanelApi()..failCheck = true;
    await tester.pumpWidget(
      panel(api, pollInterval: const Duration(seconds: 3)),
    );
    await tester.pumpAndSettle();
    final check = find.byKey(const Key('workshop-shared-device-check'));
    await tester.ensureVisible(check);
    await tester.tap(check);
    await tester.pumpAndSettle();
    expect(
        find.byKey(const Key('workshop-shared-device-error')), findsOneWidget);
    expect(find.textContaining('操作未完成'), findsOneWidget);
    expect(find.textContaining(api.checkError), findsNothing);

    api.failCheck = false;
    for (var poll = 0; poll < 2; poll++) {
      await tester.pump(const Duration(seconds: 3));
      await tester.pumpAndSettle();
    }
    expect(
        find.byKey(const Key('workshop-shared-device-error')), findsOneWidget);
    expect(find.textContaining('操作未完成'), findsOneWidget);

    final details = find.byKey(const Key('workshop-shared-device-details'));
    await tester.ensureVisible(details);
    await tester.tap(details);
    await tester.pumpAndSettle();
    expect(find.textContaining(api.checkError), findsOneWidget);

    await tester.ensureVisible(check);
    await tester.tap(check);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-shared-device-error')), findsNothing);
  });

  testWidgets('a rejected write reason survives successful polls',
      (tester) async {
    final api = FakePanelApi()..failFlash = true;
    await tester.pumpWidget(
      panel(api, pollInterval: const Duration(seconds: 3)),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('workshop-shared-device-releases')));
    await tester.pumpAndSettle();
    final write = find.byKey(Key('workshop-shared-device-write-${'c' * 64}'));
    await tester.ensureVisible(write);
    await tester.tap(write);
    await tester.pumpAndSettle();
    await tester.tap(
      find.byKey(const Key('workshop-shared-device-request-confirm')),
    );
    await tester.pumpAndSettle();
    expect(
        find.byKey(const Key('workshop-shared-device-error')), findsOneWidget);
    expect(find.textContaining('操作未完成'), findsOneWidget);

    for (var poll = 0; poll < 2; poll++) {
      await tester.pump(const Duration(seconds: 3));
      await tester.pumpAndSettle();
    }
    expect(
        find.byKey(const Key('workshop-shared-device-error')), findsOneWidget);

    final details = find.byKey(const Key('workshop-shared-device-details'));
    await tester.ensureVisible(details);
    await tester.tap(details);
    await tester.pumpAndSettle();
    expect(find.textContaining(api.flashError), findsOneWidget);

    final check = find.byKey(const Key('workshop-shared-device-check'));
    await tester.ensureVisible(check);
    await tester.tap(check);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-shared-device-error')), findsNothing);
  });

  testWidgets('a polling failure clears after a successful refresh',
      (tester) async {
    final api = FakePanelApi()..failRefresh = true;
    await tester.pumpWidget(
      panel(api, pollInterval: const Duration(seconds: 3)),
    );
    await tester.pumpAndSettle();
    expect(
        find.byKey(const Key('workshop-shared-device-error')), findsOneWidget);
    expect(find.textContaining('暂时无法刷新设备状态'), findsOneWidget);

    api.failRefresh = false;
    await tester.pump(const Duration(seconds: 3));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-shared-device-error')), findsNothing);
  });

  testWidgets('a running backend task stays active ahead of older results',
      (tester) async {
    final api = FakePanelApi()
      ..taskStatus = 'running'
      ..olderTaskStatus = 'succeeded';
    await tester.pumpWidget(panel(api));
    await tester.pumpAndSettle();
    expect(find.text('正在写入，请勿断开'), findsOneWidget);
    expect(find.text('本次写入已完成'), findsNothing);
  });

  testWidgets('a stopped backend task is identified without a raw status',
      (tester) async {
    final api = FakePanelApi()..taskStatus = 'stopped';
    await tester.pumpWidget(panel(api));
    await tester.pumpAndSettle();
    expect(find.text('本次写入已停止'), findsOneWidget);
    expect(find.text('状态待确认'), findsNothing);
  });

  testWidgets('a long write summary scrolls inside a short landscape dialog',
      (tester) async {
    tester.view.physicalSize = const Size(640, 320);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = FakePanelApi()
      ..tag = 'local-0.3.0-local.${'a' * 96}'
      ..clientName = '我的特别特别长的安卓手机名称 · android · 18a759';
    await tester.pumpWidget(narrowPanel(api));
    await tester.pumpAndSettle();
    final releases = find.byKey(const Key('workshop-shared-device-releases'));
    await tester.ensureVisible(releases);
    await tester.tap(releases);
    await tester.pumpAndSettle();
    final write = find.byKey(Key('workshop-shared-device-write-${'c' * 64}'));
    await tester.ensureVisible(write);
    await tester.tap(write);
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(
      find.descendant(
        of: find.byType(AlertDialog),
        matching: find.byKey(
          const Key('workshop-shared-device-request-summary'),
        ),
      ),
      findsOneWidget,
    );
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    expect(api.requests, isEmpty);
  });

  for (final width in [320.0, 430.0]) {
    testWidgets('long names and tags fit a ${width.toInt()} wide scaled column',
        (tester) async {
      tester.view.physicalSize = Size(width, 800);
      tester.view.devicePixelRatio = 1;
      tester.platformDispatcher.textScaleFactorTestValue = 1.3;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
      final api = FakePanelApi()
        ..clientName = '我的特别特别长的安卓手机名称 · android · 18a759'
        ..tag = 'local-0.3.0-local.${'a' * 96}'
        ..taskStatus = 'succeeded';

      await tester.pumpWidget(narrowPanel(api));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('本次写入已完成'), findsOneWidget);

      final releases = find.byKey(const Key('workshop-shared-device-releases'));
      await tester.ensureVisible(releases);
      await tester.tap(releases);
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      final write = find.byKey(Key('workshop-shared-device-write-${'c' * 64}'));
      await tester.ensureVisible(write);
      expect(write.hitTestable(), findsOneWidget);

      await tester.tap(write);
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(find.text('写入这块手表？'), findsOneWidget);
      expect(find.textContaining(api.tag), findsWidgets);
      expect(find.textContaining('208F398D4834'), findsOneWidget);
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.requests, isEmpty);

      final details = find.byKey(const Key('workshop-shared-device-details'));
      await tester.ensureVisible(details);
      await tester.tap(details);
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });
  }
}
