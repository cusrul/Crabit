import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show DeviceOrientation;
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_join_payload.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_join_scanner.dart';

const _token = 'join-token-0123456789abcdef';

String _validPayload({String token = _token}) => encodeWorkshopJoinPayload(
      api: Uri.parse('http://192.168.1.20:8770/'),
      code: token,
    );

class _FakeScannerPlatform extends MobileScannerPlatform {
  final StreamController<BarcodeCapture?> _barcodes =
      StreamController<BarcodeCapture?>.broadcast();
  final StreamController<TorchState> _torch =
      StreamController<TorchState>.broadcast();
  final StreamController<double> _zoom = StreamController<double>.broadcast();

  int startCalls = 0;
  int stopCalls = 0;
  bool failNextStartWithPermissionDenied = false;

  @override
  Stream<BarcodeCapture?> get barcodesStream => _barcodes.stream;

  @override
  Stream<TorchState> get torchStateStream => _torch.stream;

  @override
  Stream<double> get zoomScaleStateStream => _zoom.stream;

  @override
  Future<MobileScannerViewAttributes> start(StartOptions startOptions) async {
    startCalls++;
    if (failNextStartWithPermissionDenied) {
      failNextStartWithPermissionDenied = false;
      throw const MobileScannerException(
        errorCode: MobileScannerErrorCode.permissionDenied,
      );
    }
    return const MobileScannerViewAttributes(
      cameraDirection: CameraFacing.back,
      currentTorchMode: TorchState.off,
      size: Size(1280, 720),
      numberOfCameras: 1,
      initialDeviceOrientation: DeviceOrientation.portraitUp,
    );
  }

  @override
  Future<void> stop() async {
    stopCalls++;
  }

  @override
  Future<void> pause() async {}

  @override
  Future<void> dispose() async {}

  @override
  Widget buildCameraView() =>
      const SizedBox.expand(key: Key('fake-camera-preview'));

  @override
  Future<void> updateScanWindow(Rect? window) async {}

  void emit(List<String> rawValues) {
    _barcodes.add(BarcodeCapture(
      barcodes: [
        for (final raw in rawValues) Barcode(rawValue: raw),
      ],
    ));
  }
}

class _Harness {
  _Harness(this.navigatorKey);

  final GlobalKey<NavigatorState> navigatorKey;
  String? result;
  bool done = false;
}

Future<_Harness> _openScanner(WidgetTester tester) async {
  final navigatorKey = GlobalKey<NavigatorState>();
  await tester.pumpWidget(MaterialApp(
    navigatorKey: navigatorKey,
    home: const Scaffold(body: Center(child: Text('home'))),
  ));
  final harness = _Harness(navigatorKey);
  final pushed = navigatorKey.currentState!.push<String>(
    MaterialPageRoute<String>(
      builder: (_) => const WorkshopJoinScannerPage(),
    ),
  );
  unawaited(pushed.then((value) {
    harness.result = value;
    harness.done = true;
  }));
  await tester.pumpAndSettle();
  return harness;
}

void main() {
  late _FakeScannerPlatform platform;

  setUp(() {
    MobileScannerController.resetPlatformSessionOwner();
    platform = _FakeScannerPlatform();
    MobileScannerPlatform.instance = platform;
  });

  testWidgets('accepts the valid barcode when a capture also has garbage',
      (tester) async {
    final harness = await _openScanner(tester);
    final valid = _validPayload();

    platform.emit(['not a crabit workshop code', valid]);
    await tester.pumpAndSettle();

    expect(harness.done, isTrue);
    expect(harness.result, valid);
    expect(find.text('home'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('keeps scanning after an invalid code without echoing it',
      (tester) async {
    final harness = await _openScanner(tester);
    const secret = 'https://secret.example/not-a-join';

    platform.emit([secret]);
    await tester.pumpAndSettle();

    expect(harness.done, isFalse);
    expect(find.textContaining('不是有效的工坊连接二维码'), findsOneWidget);
    expect(find.textContaining(secret), findsNothing);

    final valid = _validPayload();
    platform.emit([valid]);
    await tester.pumpAndSettle();

    expect(harness.done, isTrue);
    expect(harness.result, valid);
  });

  testWidgets('ignores a late valid frame after the route accepted a code',
      (tester) async {
    final harness = await _openScanner(tester);
    final first = _validPayload();
    final late = _validPayload(token: 'late-join-token-0123456789');

    platform.emit([first]);
    await tester.pump();
    platform.emit([late]);
    await tester.pumpAndSettle();

    expect(harness.done, isTrue);
    expect(harness.result, first);
    expect(find.text('home'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('ignores a late valid frame after the route was dismissed',
      (tester) async {
    final harness = await _openScanner(tester);

    harness.navigatorKey.currentState!.pop();
    await tester.pump();
    platform.emit([_validPayload()]);
    await tester.pumpAndSettle();

    expect(harness.done, isTrue);
    expect(harness.result, isNull);
    expect(find.text('home'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('stops the camera while inactive and resumes it when visible',
      (tester) async {
    addTearDown(() => tester.binding.handleAppLifecycleStateChanged(
          AppLifecycleState.resumed,
        ));
    final harness = await _openScanner(tester);
    expect(platform.startCalls, 1);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    await tester.pump();
    expect(platform.stopCalls, 1);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(platform.startCalls, 2);

    platform.emit([_validPayload()]);
    await tester.pumpAndSettle();
    expect(harness.done, isTrue);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(platform.startCalls, 2);
  });

  testWidgets('does not restart the camera for a covered scanner route',
      (tester) async {
    addTearDown(() => tester.binding.handleAppLifecycleStateChanged(
          AppLifecycleState.resumed,
        ));
    final harness = await _openScanner(tester);
    harness.navigatorKey.currentState!.push<void>(
      MaterialPageRoute<void>(
        builder: (_) => const Scaffold(body: Center(child: Text('overlay'))),
      ),
    );
    await tester.pumpAndSettle();

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    await tester.pump();
    expect(platform.stopCalls, 1);

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(platform.startCalls, 1);
  });

  testWidgets('offers a retry after a denied camera permission',
      (tester) async {
    platform.failNextStartWithPermissionDenied = true;
    await _openScanner(tester);

    expect(platform.startCalls, 1);
    expect(find.textContaining('相机权限被拒绝'), findsOneWidget);
    expect(
      find.byKey(const Key('workshop-join-camera-retry')),
      findsOneWidget,
    );

    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(platform.startCalls, 1);

    await tester.tap(find.byKey(const Key('workshop-join-camera-retry')));
    await tester.pumpAndSettle();

    expect(platform.startCalls, 2);
    expect(find.byKey(const Key('fake-camera-preview')), findsOneWidget);
    expect(find.textContaining('相机权限被拒绝'), findsNothing);
  });

  testWidgets('returns to manual entry after a denied camera permission',
      (tester) async {
    platform.failNextStartWithPermissionDenied = true;
    final harness = await _openScanner(tester);

    await tester.tap(find.byKey(const Key('workshop-join-camera-back')));
    await tester.pumpAndSettle();

    expect(harness.done, isTrue);
    expect(harness.result, isNull);
    expect(find.text('home'), findsOneWidget);
  });
}
