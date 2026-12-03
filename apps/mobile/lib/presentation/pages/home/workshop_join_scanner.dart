import 'dart:async';

import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import 'workshop_join_payload.dart';

class WorkshopJoinScannerPage extends StatefulWidget {
  const WorkshopJoinScannerPage({super.key});

  @override
  State<WorkshopJoinScannerPage> createState() =>
      _WorkshopJoinScannerPageState();
}

class _WorkshopJoinScannerPageState extends State<WorkshopJoinScannerPage>
    with WidgetsBindingObserver {
  late final MobileScannerController _controller = MobileScannerController(
    formats: const [BarcodeFormat.qrCode],
    detectionSpeed: DetectionSpeed.noDuplicates,
  );
  bool _done = false;
  bool _leaving = false;
  bool _retrying = false;
  String? _error;

  bool get _active => mounted && !_done && !_leaving;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    _leaving = true;
    WidgetsBinding.instance.removeObserver(this);
    unawaited(_controller.dispose());
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (!_active || !_controller.value.hasCameraPermission) return;
    switch (state) {
      case AppLifecycleState.inactive:
        unawaited(_stopCamera());
        return;
      case AppLifecycleState.resumed:
        if (ModalRoute.of(context)?.isCurrent ?? true) {
          unawaited(_startCamera());
        }
        return;
      case AppLifecycleState.detached:
      case AppLifecycleState.hidden:
      case AppLifecycleState.paused:
        return;
    }
  }

  Future<void> _startCamera() async {
    if (!_active || _retrying) return;
    _retrying = true;
    try {
      await _controller.start();
    } on MobileScannerException {
      // The controller publishes the failure through its value, and the
      // error builder offers retry or a return to manual entry.
    } finally {
      _retrying = false;
    }
  }

  Future<void> _stopCamera() async {
    if (!mounted || _leaving) return;
    try {
      await _controller.stop();
    } on MobileScannerException {
      // A disposed or already stopped controller needs no further handling.
    }
  }

  void _leave([String? result]) {
    if (!mounted || _leaving) return;
    _leaving = true;
    _done = result != null;
    Navigator.of(context).pop(result);
  }

  void _onDetect(BarcodeCapture capture) {
    if (!_active) return;
    String? accepted;
    var sawInvalid = false;
    for (final barcode in capture.barcodes) {
      final raw = barcode.rawValue;
      if (raw == null || raw.isEmpty) continue;
      try {
        decodeWorkshopJoinPayload(raw);
      } on FormatException {
        sawInvalid = true;
        continue;
      }
      accepted = raw;
      break;
    }
    if (accepted != null) {
      _leave(accepted);
      return;
    }
    if (sawInvalid && mounted && !_done && !_leaving) {
      setState(() => _error = '这不是有效的工坊连接二维码，请继续对准电脑上的二维码。');
    }
  }

  Widget _cameraError(BuildContext context, MobileScannerException error) {
    final permissionDenied =
        error.errorCode == MobileScannerErrorCode.permissionDenied;
    final canRetry = error.errorCode != MobileScannerErrorCode.unsupported;
    final message = switch (error.errorCode) {
      MobileScannerErrorCode.permissionDenied =>
        '相机权限被拒绝。请允许相机权限后点“重试”，或返回后手动输入地址和配对码。',
      MobileScannerErrorCode.unsupported => '这台设备不能使用相机扫码。请返回后手动输入地址和配对码。',
      _ => '无法打开相机。请检查系统相机权限后重试，或返回后手动输入。',
    };
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(message, textAlign: TextAlign.center),
            const SizedBox(height: 16),
            if (canRetry) ...[
              FilledButton.icon(
                key: const Key('workshop-join-camera-retry'),
                onPressed: () => unawaited(_startCamera()),
                icon: const Icon(Icons.refresh),
                label: const Text('重试'),
              ),
              const SizedBox(height: 8),
            ],
            OutlinedButton(
              key: const Key('workshop-join-camera-back'),
              onPressed: () => _leave(),
              child: Text(permissionDenied ? '返回手动输入' : '返回'),
            ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) => PopScope<String?>(
        onPopInvokedWithResult: (didPop, _) {
          if (didPop) _leaving = true;
        },
        child: Scaffold(
          appBar: AppBar(title: const Text('扫描电脑上的二维码')),
          body: Stack(
            fit: StackFit.expand,
            children: [
              MobileScanner(
                controller: _controller,
                useAppLifecycleState: false,
                onDetect: _onDetect,
                errorBuilder: _cameraError,
              ),
              IgnorePointer(
                child: Center(
                  child: Container(
                    width: 240,
                    height: 240,
                    decoration: BoxDecoration(
                      border: Border.all(color: Colors.white, width: 3),
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                ),
              ),
              if (_error case final error?)
                Align(
                  alignment: Alignment.bottomCenter,
                  child: Container(
                    width: double.infinity,
                    color: Colors.black54,
                    padding: const EdgeInsets.all(16),
                    child: Text(
                      error,
                      textAlign: TextAlign.center,
                      style: const TextStyle(color: Colors.white),
                    ),
                  ),
                ),
            ],
          ),
        ),
      );
}
