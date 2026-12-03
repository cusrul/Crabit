import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_android_dfu.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_android_usb_probe.dart';

const _serial = '0123456789AB';
final _build = 'a' * 32;

Map<String, Object?> _pinReply({
  String serial = _serial,
  int layout = 3,
  String? build,
}) =>
    {
      'serial': serial,
      'scheme': 'a7',
      'layout': layout,
      'build_id': build ?? _build,
      'phase': 'checked',
    };

class _FakeGateway implements WorkshopDfuGateway {
  final calls = <String>[];
  WorkshopDfuPin? enteredPin;
  Future<Map<String, Object?>> Function()? probeHandler;
  Future<Map<String, Object?>> Function(WorkshopDfuPin)? enterHandler;
  Future<Map<String, Object?>> Function()? returnHandler;
  Future<Map<String, Object?>> Function()? pickLoaderHandler;
  Future<Map<String, Object?>> Function(WorkshopDfuPin)? preflightHandler;

  @override
  Future<Map<String, Object?>> probe() {
    calls.add('probe');
    return probeHandler?.call() ?? Future.value(_pinReply());
  }

  @override
  Future<Map<String, Object?>> enter(WorkshopDfuPin pin) {
    calls.add('enter');
    enteredPin = pin;
    return enterHandler?.call(pin) ??
        Future.value({
          'serial': pin.serial,
          'layout': pin.layout,
          'build_id': pin.build,
          'phase': 'entered',
          'dfu_permission': true,
        });
  }

  @override
  Future<Map<String, Object?>> returnNormal() {
    calls.add('return');
    return returnHandler?.call() ??
        Future.value({
          'serial': _serial,
          'scheme': 'a7',
          'layout': 3,
          'build_id': _build,
          'phase': 'returned',
        });
  }

  @override
  Future<Map<String, Object?>> pickBw16Loader() {
    calls.add('pickLoader');
    return pickLoaderHandler?.call() ??
        Future.value({
          'file_name': 'imgtool_flashloader_amebad.bin',
          'sha256': workshopBw16LoaderSha256,
          'length': workshopBw16LoaderLength,
          'address': workshopBw16LoaderAddress,
        });
  }

  @override
  Future<Map<String, Object?>> bw16RamPreflight(WorkshopDfuPin pin) {
    calls.add('preflight');
    return preflightHandler?.call(pin) ??
        Future.value({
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
        });
  }
}

Future<WorkshopDfuController> _checked(_FakeGateway gateway) async {
  final controller = WorkshopDfuController(gateway: gateway);
  await controller.probe();
  expect(controller.phase, WorkshopDfuPhase.checked);
  return controller;
}

Future<WorkshopDfuController> _entered(_FakeGateway gateway) async {
  final controller = await _checked(gateway);
  await controller.enter();
  expect(controller.phase, WorkshopDfuPhase.entered);
  return controller;
}

void main() {
  test('probe pins the A7 layout 3 identity before any transition', () async {
    final gateway = _FakeGateway();
    final controller = WorkshopDfuController(gateway: gateway);
    addTearDown(controller.dispose);

    await controller.probe();

    expect(gateway.calls, ['probe']);
    expect(controller.phase, WorkshopDfuPhase.checked);
    expect(controller.pin?.serial, _serial);
    expect(controller.pin?.layout, 3);
    expect(controller.pin?.build, _build);
    expect(controller.canEnter, isTrue);
    expect(controller.canReturn, isFalse);
  });

  test('probe rejects a non-A7 or non-layout-3 reply', () async {
    for (final reply in [
      _pinReply(layout: 1),
      {..._pinReply(), 'scheme': 'stock'},
      {..._pinReply(), 'build_id': 'not-a-build'},
    ]) {
      final gateway = _FakeGateway()..probeHandler = () async => reply;
      final controller = WorkshopDfuController(gateway: gateway);
      addTearDown(controller.dispose);

      await controller.probe();

      expect(controller.phase, WorkshopDfuPhase.idle);
      expect(controller.pin, isNull);
      expect(controller.canEnter, isFalse);
      expect(controller.canReturn, isFalse);
    }
  });

  test('a rejected probe keeps a checked session', () async {
    final gateway = _FakeGateway();
    final controller = await _checked(gateway);
    addTearDown(controller.dispose);

    gateway.probeHandler =
        () async => throw PlatformException(code: 'device_missing');
    await controller.probe();

    expect(controller.phase, WorkshopDfuPhase.checked);
    expect(controller.pin?.serial, _serial);
    expect(controller.canEnter, isTrue);
    expect(controller.errorCode, 'device_missing');
  });

  test(
    'enter needs an explicit probe and sends only the pinned identity',
    () async {
      final gateway = _FakeGateway();
      final controller = WorkshopDfuController(gateway: gateway);
      addTearDown(controller.dispose);

      await controller.enter();
      expect(gateway.calls, isEmpty);

      await controller.probe();
      await controller.enter();

      expect(gateway.calls, ['probe', 'enter']);
      expect(gateway.enteredPin?.serial, _serial);
      expect(gateway.enteredPin?.layout, 3);
      expect(gateway.enteredPin?.build, _build);
      expect(controller.phase, WorkshopDfuPhase.entered);
      expect(controller.canReturn, isTrue);
      expect(controller.canEnter, isFalse);
    },
  );

  test('failed ROM preparation blocks mode actions and the picker', () async {
    final gateway = _FakeGateway()
      ..enterHandler = (_) async => throw PlatformException(
            code: 'dfu_clear',
            details: {'entry_attempted': true, 'return_blocked': true},
          );
    final controller = await _checked(gateway);
    addTearDown(controller.dispose);

    await controller.enter();

    expect(controller.phase, WorkshopDfuPhase.uncertain);
    expect(controller.canProbe, isTrue);
    expect(controller.canEnter, isFalse);
    expect(controller.canReturn, isFalse);
    expect(controller.canPickLoader, isFalse);
    expect(controller.canRamPreflight, isFalse);
  });

  test(
    'enter keeps a recovery return available after a post-entry failure',
    () async {
      for (final code in [
        'transition_timeout',
        'open_failed',
        'claim_failed',
        'interface_missing',
        'dfu_profile',
        'dfu_state',
        'dfu_identity_mismatch',
      ]) {
        final gateway = _FakeGateway()
          ..enterHandler = (_) async => throw PlatformException(
                code: code,
                details: {'entry_attempted': true},
              );
        final controller = await _checked(gateway);
        addTearDown(controller.dispose);

        await controller.enter();

        expect(controller.phase, WorkshopDfuPhase.entered, reason: code);
        expect(controller.canReturn, isTrue, reason: code);
        expect(gateway.calls, ['probe', 'enter'], reason: code);
        expect(gateway.calls, isNot(contains('return')), reason: code);
      }
    },
  );

  test('enter accepts an entered_unverified permission reply', () async {
    final gateway = _FakeGateway()
      ..enterHandler = (pin) async => {
            'serial': pin.serial,
            'layout': pin.layout,
            'build_id': pin.build,
            'phase': 'entered_unverified',
            'dfu_permission': false,
          };
    final controller = await _checked(gateway);
    addTearDown(controller.dispose);

    await controller.enter();

    expect(controller.phase, WorkshopDfuPhase.entered);
    expect(controller.canReturn, isTrue);
    expect(controller.status, contains('尚未授权'));
  });

  test('enter keeps a recovery return only when the native side attempted it',
      () async {
    final gateway = _FakeGateway()
      ..enterHandler = (_) async => throw PlatformException(
            code: 'open_failed',
            details: {'entry_attempted': false},
          );
    final controller = await _checked(gateway);
    addTearDown(controller.dispose);

    await controller.enter();

    expect(controller.phase, WorkshopDfuPhase.checked);
    expect(controller.canReturn, isFalse);
    expect(gateway.calls, ['probe', 'enter']);
  });

  test('enter does not accept a reply for another serial', () async {
    final gateway = _FakeGateway()
      ..enterHandler = (pin) async => {
            'serial': 'FFFFFFFFFFFF',
            'layout': pin.layout,
            'build_id': pin.build,
            'phase': 'entered',
            'dfu_permission': true,
          };
    final controller = await _checked(gateway);
    addTearDown(controller.dispose);

    await controller.enter();

    expect(controller.phase, WorkshopDfuPhase.entered);
    expect(controller.canReturn, isTrue);
    expect(controller.status, contains('序列号'));
    expect(gateway.calls, isNot(contains('return')));
  });

  test(
    'pre-entry ambiguity and disconnects fail closed without a return call',
    () async {
      for (final code in [
        'ambiguous_device',
        'device_missing',
        'permission_denied',
      ]) {
        final gateway = _FakeGateway()
          ..enterHandler = (_) async => throw PlatformException(code: code);
        final controller = await _checked(gateway);
        addTearDown(controller.dispose);

        await controller.enter();

        expect(controller.phase, WorkshopDfuPhase.checked, reason: code);
        expect(controller.canReturn, isFalse, reason: code);
        expect(gateway.calls, ['probe', 'enter'], reason: code);
      }
    },
  );

  test(
    'return needs a proven entry and never triggers entry by itself',
    () async {
      final gateway = _FakeGateway();
      final controller = await _checked(gateway);
      addTearDown(controller.dispose);

      await controller.returnNormal();
      expect(gateway.calls, ['probe']);

      await controller.enter();
      await controller.returnNormal();

      expect(gateway.calls, ['probe', 'enter', 'return']);
      expect(controller.phase, WorkshopDfuPhase.returned);
      expect(controller.pin?.serial, _serial);
      expect(controller.pin?.build, _build);
      expect(controller.canReturn, isFalse);
    },
  );

  test('return rejects a changed serial, layout or build', () async {
    final replies = [
      {
        'serial': 'FFFFFFFFFFFF',
        'scheme': 'a7',
        'layout': 3,
        'build_id': _build,
        'phase': 'returned',
      },
      {
        'serial': _serial,
        'scheme': 'a7',
        'layout': 1,
        'build_id': _build,
        'phase': 'returned',
      },
      {
        'serial': _serial,
        'scheme': 'a7',
        'layout': 3,
        'build_id': 'b' * 32,
        'phase': 'returned',
      },
    ];
    for (final reply in replies) {
      final gateway = _FakeGateway()..returnHandler = () async => reply;
      final controller = await _entered(gateway);
      addTearDown(controller.dispose);
      gateway.calls.clear();

      await controller.returnNormal();

      expect(controller.phase, WorkshopDfuPhase.uncertain);
      expect(controller.canReturn, isFalse);
      expect(controller.canProbe, isTrue);
      expect(gateway.calls, ['return']);
    }
  });

  test('return timeouts after a leave are uncertain and not retryable',
      () async {
    for (final code in ['return_timeout', 'identity_mismatch', 'dfu_missing']) {
      final gateway = _FakeGateway()
        ..returnHandler = () async => throw PlatformException(
              code: code,
              details: {'leave_issued': true},
            );
      final controller = await _entered(gateway);
      addTearDown(controller.dispose);

      await controller.returnNormal();

      expect(controller.phase, WorkshopDfuPhase.uncertain, reason: code);
      expect(controller.canReturn, isFalse, reason: code);
      expect(controller.canProbe, isTrue, reason: code);
      expect(controller.status, contains('不要盲目重试'), reason: code);
      expect(gateway.calls, ['probe', 'enter', 'return'], reason: code);
    }
  });

  test('a return failure before the leave keeps an explicit retry', () async {
    final gateway = _FakeGateway()
      ..returnHandler = () async => throw PlatformException(
            code: 'dfu_state',
            details: {'leave_issued': false},
          );
    final controller = await _entered(gateway);
    addTearDown(controller.dispose);

    await controller.returnNormal();

    expect(controller.phase, WorkshopDfuPhase.entered);
    expect(controller.canReturn, isTrue);
  });

  test(
    'return permission refusal keeps the explicit return available',
    () async {
      final gateway = _FakeGateway()
        ..returnHandler = () async => throw PlatformException(
              code: 'permission_denied',
              details: {'leave_issued': false},
            );
      final controller = await _entered(gateway);
      addTearDown(controller.dispose);

      await controller.returnNormal();

      expect(controller.phase, WorkshopDfuPhase.entered);
      expect(controller.canReturn, isTrue);
      expect(gateway.calls, ['probe', 'enter', 'return']);
    },
  );

  test('a rejected probe cannot re-enable an uncertain return', () async {
    for (final code in [
      'device_missing',
      'permission_denied',
      'permission_timeout',
    ]) {
      final gateway = _FakeGateway()
        ..returnHandler = () async => throw PlatformException(
              code: 'return_timeout',
              details: {'leave_issued': true},
            );
      final controller = await _entered(gateway);
      addTearDown(controller.dispose);

      await controller.returnNormal();
      expect(controller.phase, WorkshopDfuPhase.uncertain, reason: code);
      gateway.calls.clear();

      gateway.probeHandler = () async => throw PlatformException(
          code: code, details: {'entry_attempted': true});
      await controller.probe();

      expect(controller.phase, WorkshopDfuPhase.uncertain, reason: code);
      expect(controller.canReturn, isFalse, reason: code);
      expect(controller.pin?.serial, _serial, reason: code);
      expect(gateway.calls, ['probe'], reason: code);
    }
  });

  test('a matching read-only probe closes an uncertain return', () async {
    final gateway = _FakeGateway()
      ..returnHandler = () async => throw PlatformException(
            code: 'return_timeout',
            details: {'leave_issued': true},
          );
    final controller = await _entered(gateway);
    addTearDown(controller.dispose);

    await controller.returnNormal();
    expect(controller.phase, WorkshopDfuPhase.uncertain);

    await controller.probe();

    expect(controller.phase, WorkshopDfuPhase.returned);
    expect(controller.canReturn, isFalse);
    expect(controller.pin?.build, _build);
  });

  test('a mismatched probe cannot close an uncertain return', () async {
    final gateway = _FakeGateway()
      ..returnHandler = () async => throw PlatformException(
            code: 'return_timeout',
            details: {'leave_issued': true},
          );
    final controller = await _entered(gateway);
    addTearDown(controller.dispose);

    await controller.returnNormal();
    gateway.probeHandler = () async => _pinReply(build: 'b' * 32);
    await controller.probe();

    expect(controller.phase, WorkshopDfuPhase.uncertain);
    expect(controller.canReturn, isFalse);
    expect(controller.status, contains('不一致'));
  });

  test('a probe while entered is allowed and preserves a live session',
      () async {
    final gateway = _FakeGateway();
    final controller = await _entered(gateway);
    addTearDown(controller.dispose);

    gateway.probeHandler =
        () async => throw PlatformException(code: 'dfu_preexisting');
    await controller.probe();

    expect(controller.phase, WorkshopDfuPhase.entered);
    expect(controller.canReturn, isTrue);
    expect(controller.pin?.serial, _serial);
    expect(controller.errorCode, 'dfu_preexisting');
  });

  test('a matching probe from entered confirms the return', () async {
    final gateway = _FakeGateway();
    final controller = await _entered(gateway);
    addTearDown(controller.dispose);

    gateway.probeHandler = () async => _pinReply();
    await controller.probe();

    expect(controller.phase, WorkshopDfuPhase.returned);
    expect(controller.canReturn, isFalse);
    expect(controller.pin?.build, _build);
  });

  test('a mismatched probe from entered keeps the session evidence', () async {
    final gateway = _FakeGateway();
    final controller = await _entered(gateway);
    addTearDown(controller.dispose);

    gateway.probeHandler = () async => _pinReply(build: 'b' * 32);
    await controller.probe();

    expect(controller.phase, WorkshopDfuPhase.entered);
    expect(controller.canReturn, isTrue);
    expect(controller.pin?.build, _build);
    expect(controller.status, contains('不一致'));
  });

  test('a second operation is refused while one is pending', () async {
    final probeGate = Completer<Map<String, Object?>>();
    final gateway = _FakeGateway()..probeHandler = () => probeGate.future;
    final controller = WorkshopDfuController(gateway: gateway);
    addTearDown(controller.dispose);

    final first = controller.probe();
    await controller.enter();
    await controller.returnNormal();
    expect(gateway.calls, ['probe']);

    probeGate.complete(_pinReply());
    await first;
    expect(controller.phase, WorkshopDfuPhase.checked);
  });

  testWidgets('the debug panel separates probe, enter and return actions', (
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

    final enter = find.byKey(const Key('workshop-dfu-enter'));
    final returned = find.byKey(const Key('workshop-dfu-return'));
    expect(tester.widget<OutlinedButton>(enter).onPressed, isNull);
    expect(tester.widget<OutlinedButton>(returned).onPressed, isNull);

    await tester.tap(find.byKey(const Key('workshop-dfu-probe')));
    await tester.pumpAndSettle();

    expect(gateway.calls, ['probe']);
    expect(tester.widget<OutlinedButton>(enter).onPressed, isNotNull);
    expect(tester.widget<OutlinedButton>(returned).onPressed, isNull);
    expect(find.textContaining('已固定手表 $_serial'), findsOneWidget);
  });

  testWidgets('release build keeps the baseline read-only probe', (
    tester,
  ) async {
    final calls = <MethodCall>[];
    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(workshopUsbChannel, (call) async {
      calls.add(call);
      return _pinReply();
    });
    addTearDown(
      () => messenger.setMockMethodCallHandler(workshopUsbChannel, null),
    );

    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: WorkshopAndroidUsbProbe(debugOverride: false),
        ),
      ),
    );

    expect(find.byKey(const Key('workshop-dfu-enter')), findsNothing);
    expect(find.byKey(const Key('workshop-dfu-return')), findsNothing);
    final probe = find.byKey(const Key('workshop-probe-release'));
    expect(probe, findsOneWidget);

    await tester.tap(probe);
    await tester.pumpAndSettle();

    expect(calls.single.method, 'probe');
    expect(find.textContaining('已连接手表 $_serial'), findsOneWidget);
  });
}
