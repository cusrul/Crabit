import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_android_dfu.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_android_usb_probe.dart';

const _serial = '0123456789AB';
final _build = List.filled(32, 'a').join();

Map<String, Object?> _pinReply() => {
      'serial': _serial,
      'scheme': 'a7',
      'layout': 3,
      'build_id': _build,
      'phase': 'checked',
    };

Map<String, Object?> _loaderReply({String? sha}) => {
      'file_name': 'imgtool_flashloader_amebad.bin',
      'sha256': sha ?? workshopBw16LoaderSha256,
      'length': workshopBw16LoaderLength,
      'address': workshopBw16LoaderAddress,
    };

Map<String, Object?> _preflightReply(WorkshopDfuPin pin) => {
      'serial': pin.serial,
      'scheme': 'a7',
      'layout': pin.layout,
      'build_id': pin.build,
      'phase': 'preflight_passed',
      'loader_sha256': workshopBw16LoaderSha256,
      'loader_length': workshopBw16LoaderLength,
      'loader_address': workshopBw16LoaderAddress,
      'baud': 115200,
      'ram_outcome': 'pass',
      'bridge_exit_outcome': 'exited',
      'retry_safe': true,
    };

class _FakeGateway implements WorkshopDfuGateway {
  final calls = <String>[];
  Future<Map<String, Object?>> Function()? pickLoaderHandler;
  Future<Map<String, Object?>> Function(WorkshopDfuPin)? preflightHandler;

  @override
  Future<Map<String, Object?>> probe() async {
    calls.add('probe');
    return _pinReply();
  }

  @override
  Future<Map<String, Object?>> enter(WorkshopDfuPin pin) async {
    calls.add('enter');
    return {
      'serial': pin.serial,
      'layout': pin.layout,
      'build_id': pin.build,
      'phase': 'entered',
      'dfu_permission': true,
    };
  }

  @override
  Future<Map<String, Object?>> returnNormal() async {
    calls.add('return');
    return {
      'serial': _serial,
      'scheme': 'a7',
      'layout': 3,
      'build_id': _build,
      'phase': 'returned',
    };
  }

  @override
  Future<Map<String, Object?>> pickBw16Loader() {
    calls.add('pickLoader');
    return pickLoaderHandler?.call() ?? Future.value(_loaderReply());
  }

  @override
  Future<Map<String, Object?>> bw16RamPreflight(WorkshopDfuPin pin) {
    calls.add('preflight');
    return preflightHandler?.call(pin) ?? Future.value(_preflightReply(pin));
  }
}

Future<WorkshopDfuController> _ready(_FakeGateway gateway) async {
  final controller = WorkshopDfuController(gateway: gateway);
  await controller.probe();
  expect(controller.phase, WorkshopDfuPhase.checked);
  await controller.pickLoader();
  expect(controller.loader, isNotNull);
  return controller;
}

void main() {
  test('preflight needs both a pinned watch and a selected loader', () async {
    final gateway = _FakeGateway();
    final controller = WorkshopDfuController(gateway: gateway);
    addTearDown(controller.dispose);

    expect(controller.canRamPreflight, isFalse);
    await controller.ramPreflight();
    expect(gateway.calls, isEmpty);

    await controller.pickLoader();
    expect(controller.canRamPreflight, isFalse);

    await controller.probe();
    expect(controller.canRamPreflight, isTrue);
    await controller.ramPreflight();

    expect(gateway.calls, ['pickLoader', 'probe', 'preflight']);
    expect(controller.ramOutcome, 'pass');
    expect(controller.bridgeExitOutcome, 'exited');
    expect(controller.status, contains('未发送擦除'));
    expect(controller.phase, WorkshopDfuPhase.checked);
  });

  test('a loader with a different SHA-256 is rejected locally', () async {
    final gateway = _FakeGateway()
      ..pickLoaderHandler =
          () async => _loaderReply(sha: List.filled(64, '0').join());
    final controller = WorkshopDfuController(gateway: gateway);
    addTearDown(controller.dispose);

    await controller.pickLoader();

    expect(controller.loader, isNull);
    expect(controller.errorCode, 'loader_hash_mismatch');
    expect(controller.canRamPreflight, isFalse);
    expect(gateway.calls, ['pickLoader']);
  });

  test('a bridge exit failure keeps RAM pass visible and blocks retry',
      () async {
    final gateway = _FakeGateway()
      ..preflightHandler = (pin) async => throw PlatformException(
            code: 'bridge_exit_failed',
            details: {
              'ram_outcome': 'pass',
              'bridge_exit_outcome': 'failed',
              'retry_safe': false,
            },
          );
    final controller = await _ready(gateway);
    addTearDown(controller.dispose);

    await controller.ramPreflight();

    expect(controller.ramOutcome, 'pass');
    expect(controller.bridgeExitOutcome, 'failed');
    expect(controller.canRamPreflight, isFalse);
    expect(controller.status, contains('RAM：通过'));
    expect(controller.status, contains('桥：退出失败'));
    expect(controller.status, contains('手动确认'));
    expect(controller.status, contains('重启 App'));
    final before = gateway.calls.length;

    await controller.ramPreflight();

    expect(gateway.calls.length, before);
    expect(controller.status, contains('桥：退出失败'));
  });

  test('a latched bridge uncertainty disables retry and asks for app restart',
      () async {
    final gateway = _FakeGateway()
      ..preflightHandler = (pin) async => throw PlatformException(
            code: 'bridge_state_uncertain',
            message: '上一次桥接结果不确定',
            details: {
              'ram_outcome': 'not_started',
              'bridge_enter_outcome': 'not_attempted',
              'bridge_exit_outcome': 'not_confirmed',
              'retry_safe': false,
            },
          );
    final controller = await _ready(gateway);
    addTearDown(controller.dispose);

    await controller.ramPreflight();

    expect(controller.errorCode, 'bridge_state_uncertain');
    expect(controller.canRamPreflight, isFalse);
    expect(controller.status, contains('已停止自动重试'));
    expect(controller.status, contains('重启 App'));
    expect(controller.status, contains('手动处理'));
    final before = gateway.calls.length;

    await controller.ramPreflight();

    expect(gateway.calls.length, before);
    expect(controller.status, contains('重启 App'));
  });

  test('a preflight reply for another identity is uncertain', () async {
    final gateway = _FakeGateway()
      ..preflightHandler = (pin) async => {
            ..._preflightReply(pin),
            'serial': 'FFFFFFFFFFFF',
          };
    final controller = await _ready(gateway);
    addTearDown(controller.dispose);

    await controller.ramPreflight();

    expect(controller.errorCode, 'bad_reply');
    expect(controller.canRamPreflight, isFalse);
    expect(controller.status, contains('已停止自动重试'));
  });

  testWidgets('the debug panel offers explicit loader and preflight actions', (
    tester,
  ) async {
    final gateway = _FakeGateway();
    final controller = WorkshopDfuController(gateway: gateway);
    addTearDown(controller.dispose);

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: WorkshopAndroidUsbProbe(
            controller: controller,
            debugOverride: true,
          ),
        ),
      ),
    );

    final loader = find.byKey(const Key('workshop-bw16-loader'));
    final preflight = find.byKey(const Key('workshop-bw16-preflight'));
    expect(loader, findsOneWidget);
    expect(preflight, findsOneWidget);
    expect(tester.widget<OutlinedButton>(preflight).onPressed, isNull);

    await tester.tap(find.byKey(const Key('workshop-dfu-probe')));
    await tester.pumpAndSettle();
    await tester.tap(loader);
    await tester.pumpAndSettle();

    expect(tester.widget<OutlinedButton>(preflight).onPressed, isNotNull);
    await tester.tap(preflight);
    await tester.pumpAndSettle();
    expect(find.text('执行 BW16 RAM 预检？'), findsOneWidget);

    await tester.tap(find.text('预检'));
    await tester.pumpAndSettle();

    expect(gateway.calls, ['probe', 'pickLoader', 'preflight']);
    expect(find.textContaining('RAM 预检通过'), findsOneWidget);
  });

  testWidgets('a short viewport scrolls to the loader and preflight actions', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 420);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final gateway = _FakeGateway();
    final controller = WorkshopDfuController(gateway: gateway);
    addTearDown(controller.dispose);

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: WorkshopAndroidUsbProbe(
            controller: controller,
            debugOverride: true,
          ),
        ),
      ),
    );
    expect(tester.takeException(), isNull);
    final position = tester
        .state<ScrollableState>(
          find.descendant(
            of: find.byKey(const Key('workshop-dfu-panel-scroll')),
            matching: find.byType(Scrollable),
          ),
        )
        .position;
    expect(position.maxScrollExtent, greaterThan(0));

    final loader = find.byKey(const Key('workshop-bw16-loader'));
    final preflight = find.byKey(const Key('workshop-bw16-preflight'));

    await tester.tap(find.byKey(const Key('workshop-dfu-probe')));
    await tester.pumpAndSettle();
    await tester.ensureVisible(loader);
    await tester.tap(loader);
    await tester.pumpAndSettle();
    await tester.ensureVisible(preflight);
    await tester.tap(preflight);
    await tester.pumpAndSettle();

    expect(position.pixels, greaterThan(0));
    expect(find.text('执行 BW16 RAM 预检？'), findsOneWidget);
    await tester.tap(find.text('预检'));
    await tester.pumpAndSettle();

    expect(gateway.calls, ['probe', 'pickLoader', 'preflight']);
    expect(find.textContaining('RAM 预检通过'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('a parent scroll view still reaches the short panel actions', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 420);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final gateway = _FakeGateway();
    final controller = WorkshopDfuController(gateway: gateway);
    addTearDown(controller.dispose);

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: WorkshopAndroidUsbProbe(
              controller: controller,
              debugOverride: true,
            ),
          ),
        ),
      ),
    );
    expect(tester.takeException(), isNull);
    final parentPosition = tester
        .state<ScrollableState>(
          find.ancestor(
            of: find.byType(WorkshopAndroidUsbProbe),
            matching: find.byType(Scrollable),
          ),
        )
        .position;

    final preflight = find.byKey(const Key('workshop-bw16-preflight'));
    await tester.ensureVisible(preflight);
    await tester.pumpAndSettle();
    expect(parentPosition.pixels, greaterThan(0));
    await tester.ensureVisible(find.byKey(const Key('workshop-dfu-probe')));
    await tester.tap(find.byKey(const Key('workshop-dfu-probe')));
    await tester.pumpAndSettle();
    final loader = find.byKey(const Key('workshop-bw16-loader'));
    await tester.ensureVisible(loader);
    await tester.tap(loader);
    await tester.pumpAndSettle();
    await tester.ensureVisible(preflight);
    await tester.tap(preflight);
    await tester.pumpAndSettle();

    expect(find.text('执行 BW16 RAM 预检？'), findsOneWidget);
    await tester.tap(find.text('预检'));
    await tester.pumpAndSettle();

    expect(gateway.calls, ['probe', 'pickLoader', 'preflight']);
    expect(find.textContaining('RAM 预检通过'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('release keeps every BW16 preflight action hidden', (
    tester,
  ) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: WorkshopAndroidUsbProbe(debugOverride: false),
        ),
      ),
    );

    expect(find.byKey(const Key('workshop-bw16-loader')), findsNothing);
    expect(find.byKey(const Key('workshop-bw16-preflight')), findsNothing);
  });
}
