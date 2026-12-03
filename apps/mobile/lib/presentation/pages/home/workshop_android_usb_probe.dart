import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'workshop_android_dfu.dart';
import 'workshop_android_dfu_panel.dart';

const _usbChannel = MethodChannel('crabit/workshop_usb');
final _serialPattern = RegExp(r'^[0-9a-fA-F]{12}$');
final _buildPattern = RegExp(r'^[0-9a-fA-F]{32}$');

/// Shows the debug-only DFU roundtrip in debug builds and the baseline
/// read-only OTG probe in release builds.
class WorkshopAndroidUsbProbe extends StatelessWidget {
  const WorkshopAndroidUsbProbe({
    super.key,
    this.controller,
    this.debugOverride,
  });

  final WorkshopDfuController? controller;

  /// Tests use this to exercise both branches; production follows kDebugMode.
  final bool? debugOverride;

  @override
  Widget build(BuildContext context) {
    if (debugOverride ?? kDebugMode) {
      return WorkshopAndroidDfuPanel(controller: controller);
    }
    return const _ReleaseWorkshopUsbProbe();
  }
}

class _ReleaseWorkshopUsbProbe extends StatefulWidget {
  const _ReleaseWorkshopUsbProbe();

  @override
  State<_ReleaseWorkshopUsbProbe> createState() =>
      _ReleaseWorkshopUsbProbeState();
}

class _ReleaseWorkshopUsbProbeState extends State<_ReleaseWorkshopUsbProbe> {
  bool _busy = false;
  String? _status;

  Future<void> _probe() async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _status = null;
    });
    String status;
    try {
      final info = await _usbChannel.invokeMapMethod<String, Object?>('probe');
      final serial = info?['serial'];
      final scheme = info?['scheme'];
      final layout = info?['layout'];
      final build = info?['build_id'];
      if (serial is! String ||
          !_serialPattern.hasMatch(serial) ||
          scheme != 'a7' ||
          layout is! int ||
          layout != 3 ||
          build is! String ||
          !_buildPattern.hasMatch(build)) {
        throw const FormatException('未确认 A7 布局 3 和固件版本。');
      }
      status = '已连接手表 $serial · A7 布局 $layout\n当前版本：$build';
    } on PlatformException catch (error) {
      status = '读取失败：${error.message ?? '请检查 OTG 连接和 USB 授权。'}';
    } on FormatException catch (error) {
      status = '读取失败：${error.message}';
    } catch (_) {
      status = '当前无法读取手表，请检查 App 版本和 OTG 连接。';
    }
    if (!mounted) return;
    setState(() {
      _busy = false;
      _status = status;
    });
  }

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          OutlinedButton.icon(
            key: const Key('workshop-probe-release'),
            onPressed: _busy ? null : _probe,
            icon: const Icon(Icons.usb, size: 18),
            label: Text(_busy ? '正在读取手表…' : '检查 Android OTG 手表连接'),
          ),
          const Text('用 OTG 数据线把手表接到手机。此功能只读 A7 设备信息；'
              '写入请完成 ② 打包后使用 ③ 连接手表并写入。'),
          if (_status case final status?) SelectableText(status),
        ],
      );
}
