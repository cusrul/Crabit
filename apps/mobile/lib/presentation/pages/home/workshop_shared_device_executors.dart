import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/services.dart';

import 'local_sdk_workshop_runtime.dart';
import 'workshop_shared_device_client.dart';

const _usbChannel = MethodChannel('crabit/workshop_usb');
const _firmwareRepo = 'cusrul/Crabit';

class AndroidSharedDeviceExecutor
    implements WorkshopSharedDeviceExecutor, SilentWorkshopDeviceInspector {
  @override
  String get clientName => 'Android 手机';

  @override
  String get platform => 'android';

  @override
  Future<WorkshopDeviceSnapshot> inspect() => inspectSilently();

  @override
  Future<WorkshopDeviceSnapshot> inspectSilently() => _inspect('probeSilent');

  Future<WorkshopDeviceSnapshot> inspectExplicitly() => _inspect('probe');

  Future<WorkshopDeviceSnapshot> _inspect(String method) async {
    try {
      final value = await _usbChannel.invokeMapMethod<String, Object?>(
        method,
      );
      return _snapshot(value ?? const {});
    } on PlatformException catch (error) {
      return _failure(error);
    } on MissingPluginException {
      return WorkshopDeviceSnapshot(
        state: 'error',
        checkedAt: DateTime.now(),
        detail: '当前 App 没有可用的 USB 检查组件。',
      );
    } on Object catch (error) {
      return WorkshopDeviceSnapshot(
        state: 'error',
        checkedAt: DateTime.now(),
        detail: '$error',
      );
    }
  }

  WorkshopDeviceSnapshot _snapshot(Map<String, Object?> value) {
    final serial = value['serial'];
    final scheme = value['scheme'];
    final layout = value['layout'];
    final build = value['build_id'];
    if (serial is String &&
        RegExp(r'^[0-9a-fA-F]{12}$').hasMatch(serial) &&
        scheme == 'a7' &&
        layout is int &&
        layout == 3 &&
        build is String &&
        RegExp(r'^[0-9a-fA-F]{32}$').hasMatch(build)) {
      return WorkshopDeviceSnapshot(
        state: 'ready',
        checkedAt: DateTime.now(),
        serial: serial,
        scheme: scheme as String,
        layout: layout,
        build: build,
      );
    }
    return WorkshopDeviceSnapshot(
      state: 'error',
      checkedAt: DateTime.now(),
      detail: '未确认 A7 布局 3 和固件版本。',
    );
  }

  WorkshopDeviceSnapshot _failure(PlatformException error) {
    final code = error.code;
    final message = error.message ?? '';
    if (code.startsWith('permission') || message.contains('授权')) {
      return WorkshopDeviceSnapshot(
        state: 'unauthorized',
        checkedAt: DateTime.now(),
        detail: message.isEmpty ? '需要在手机上允许 USB/OTG 访问。' : message,
      );
    }
    if (code == 'no_device' ||
        code == 'not_connected' ||
        code == 'device_missing' ||
        message.contains('未找到') ||
        message.contains('没有连接')) {
      return WorkshopDeviceSnapshot(
        state: 'absent',
        checkedAt: DateTime.now(),
        detail: message.isEmpty ? '没有检测到通过 OTG 连接的手表。' : message,
      );
    }
    return WorkshopDeviceSnapshot(
      state: 'error',
      checkedAt: DateTime.now(),
      detail: message.isEmpty ? code : message,
    );
  }

  @override
  Future<WorkshopFlashPreparation> prepare(
    WorkshopFlashTask task,
    Uint8List bundle,
  ) async {
    final release = await _usbChannel.invokeMapMethod<String, Object?>(
      'stageReleaseBytes',
      {
        'tag': task.tag,
        'manifest_sha256': task.manifestSha256,
        'zip_b64': base64Encode(bundle),
      },
    );
    if (release == null) throw StateError('手机没有确认固件包。');
    final plan = await _usbChannel.invokeMapMethod<String, Object?>(
      'planRelease',
      Map<String, Object?>.from(release),
    );
    if (plan == null) throw StateError('手机没有返回写入计划。');
    final serial = plan['serial'];
    final blocked = plan['blocked'];
    if (blocked is String && blocked.isNotEmpty) {
      throw StateError('现在不能写入：$blocked');
    }
    final token = plan['token'];
    if (serial is! String || token is! String || token.isEmpty) {
      throw StateError('手机没有生成可写入的计划。');
    }
    return _AndroidPreparation(
      deviceSerial: serial,
      summary: '将写入：${_artifacts(plan)}；当前 ${_short(plan['current_build'])}'
          ' → 产物 ${_short(plan['target_build'])}。',
      plan: plan,
    );
  }

  static String _artifacts(Map<String, Object?> plan) {
    final app = plan['app'] == 'write';
    final pair = plan['bw16'] == 'write';
    if (app && pair) return 'STM32 主控 App、蓝牙主程序与扩展区';
    if (app) return 'STM32 主控 App';
    if (pair) return '蓝牙主程序与扩展区';
    return '无需写入';
  }

  static String _short(Object? value) {
    if (value is! String || value.isEmpty) return '未知';
    return value.length <= 12 ? value : value.substring(0, 12);
  }
}

class _AndroidPreparation implements WorkshopFlashPreparation {
  _AndroidPreparation({
    required this.deviceSerial,
    required this.summary,
    required Map<String, Object?> plan,
  }) : _plan = plan;

  @override
  final String deviceSerial;
  @override
  final String summary;
  final Map<String, Object?> _plan;

  @override
  Future<void> discard() async {}

  @override
  Future<WorkshopFlashOutcome> write() async {
    final value = await _usbChannel.invokeMapMethod<String, Object?>(
      'writeRelease',
      _plan,
    );
    if (value == null) {
      return const WorkshopFlashOutcome(
        succeeded: false,
        detail: '手机没有返回写入结果。',
      );
    }
    final app = value['app'] == 'verified' ? 'STM32 已核对' : 'STM32 已跳过';
    final pair = value['bw16'] == 'checksums_verified_bridge_exited'
        ? '蓝牙校验通过（未验证正常启动）'
        : '蓝牙已跳过';
    return WorkshopFlashOutcome(
      succeeded: true,
      detail: '写入完成：$app；$pair。',
      readback: '$app；$pair',
    );
  }
}

class WindowsSharedDeviceExecutor implements WorkshopSharedDeviceExecutor {
  WindowsSharedDeviceExecutor({LocalSdkWorkshopRuntime? runtime})
      : _runtime = runtime ?? LocalSdkWorkshopRuntime();

  final LocalSdkWorkshopRuntime _runtime;

  @override
  String get clientName => 'Windows 电脑';

  @override
  String get platform => 'windows';

  @override
  Future<WorkshopDeviceSnapshot> inspect() async {
    try {
      final value = await _runtime.probeFirmwareDevice();
      final serial = value['serial'];
      final scheme = value['scheme'];
      final layout = value['layout_id'];
      final build = value['build'];
      final status = value['status'];
      if (serial is String &&
          RegExp(r'^[A-Za-z0-9:_-]{1,64}$').hasMatch(serial) &&
          scheme == 'a7' &&
          layout == 3) {
        return WorkshopDeviceSnapshot(
          state: 'ready',
          checkedAt: DateTime.now(),
          serial: serial,
          scheme: scheme as String,
          layout: layout as int,
          build: build is String ? build : null,
        );
      }
      return WorkshopDeviceSnapshot(
        state: status == 'legacy' ? 'error' : 'absent',
        checkedAt: DateTime.now(),
        serial: serial is String ? serial : null,
        detail: status is String && status.isNotEmpty
            ? '手表状态：$status'
            : '没有检测到兼容 A7 的手表。',
      );
    } on Object catch (error) {
      return WorkshopDeviceSnapshot(
        state: 'error',
        checkedAt: DateTime.now(),
        detail: '$error',
      );
    }
  }

  @override
  Future<WorkshopFlashPreparation> prepare(
    WorkshopFlashTask task,
    Uint8List bundle,
  ) async {
    final directory = await Directory.systemTemp.createTemp('crabit-shared-');
    try {
      final zip = File('${directory.path}${Platform.pathSeparator}release.zip');
      await zip.writeAsBytes(bundle, flush: true);
      await _extract(zip.path, directory.path);
      final plan = await _runtime.planFirmware(
        repo: _firmwareRepo,
        tag: task.tag,
        localPath: directory.path,
      );
      final blocked = plan['blocked'];
      if (plan['ok'] != true || (blocked is String && blocked.isNotEmpty)) {
        throw StateError('现在不能写入：${blocked ?? '计划不可用'}');
      }
      final device = plan['device'] is Map
          ? Map<String, dynamic>.from(plan['device'] as Map)
          : <String, dynamic>{};
      final serial = device['serial'];
      if (serial is! String) throw StateError('Windows 没有读取到手表序列号。');
      final steps = [
        for (final step in (plan['steps'] as List? ?? const []))
          if (step is Map && step['action'] == 'write') step,
      ];
      if (steps.isEmpty) throw StateError('手表已经是最新版本，不需要写入。');
      final roles = steps
          .map((step) => step['role'] == 'bw16' ? '蓝牙芯片' : '主控 App')
          .join('、');
      return _WindowsPreparation(
        runtime: _runtime,
        directory: directory,
        deviceSerial: serial,
        summary: '将按顺序写入：$roles。当前 ${_short(device['build'])}'
            ' → 产物 ${_short(task.manifestSha256)}。',
        steps: steps,
        tag: task.tag,
      );
    } catch (_) {
      await directory.delete(recursive: true).catchError((_) => directory);
      rethrow;
    }
  }

  Future<void> _extract(String zip, String target) async {
    final tar = await Process.run('tar', ['-xf', zip, '-C', target]);
    if (tar.exitCode == 0) return;
    final powershell = await Process.run('powershell', [
      '-NoProfile',
      '-NonInteractive',
      '-Command',
      'Expand-Archive -LiteralPath \$args[0] -DestinationPath \$args[1] -Force',
      zip,
      target,
    ]);
    if (powershell.exitCode != 0) {
      throw StateError('无法展开共享固件包。');
    }
  }

  static String _short(Object? value) {
    if (value is! String || value.isEmpty) return '未知';
    return value.length <= 12 ? value : value.substring(0, 12);
  }
}

class _WindowsPreparation implements WorkshopFlashPreparation {
  _WindowsPreparation({
    required LocalSdkWorkshopRuntime runtime,
    required Directory directory,
    required this.deviceSerial,
    required this.summary,
    required List<Map<dynamic, dynamic>> steps,
    required String tag,
  })  : _runtime = runtime,
        _directory = directory,
        _steps = steps,
        _tag = tag;

  final LocalSdkWorkshopRuntime _runtime;
  final Directory _directory;
  final List<Map<dynamic, dynamic>> _steps;
  final String _tag;

  @override
  final String deviceSerial;
  @override
  final String summary;

  @override
  Future<void> discard() async {
    await _directory.delete(recursive: true).catchError((_) => _directory);
  }

  @override
  Future<WorkshopFlashOutcome> write() async {
    final receipts = <String>[];
    try {
      for (final step in _steps) {
        final role = step['role'];
        if (role != 'app' && role != 'bw16') continue;
        final staged = await _runtime.stageFirmware(
          repo: _firmwareRepo,
          tag: _tag,
          role: role as String,
          localPath: _directory.path,
        );
        final stage = staged['stage'];
        if (stage is! String) throw StateError('暂存目录无效。');
        if (role == 'app') {
          final result = await _runtime.flashFirmwareA7(
            stage: stage,
            expectedSerial: deviceSerial,
          );
          receipts.add('App ${result['receipt']}');
        } else {
          final result = await _runtime.flashFirmwareBw16(
            stage: stage,
            expectedSerial: deviceSerial,
          );
          receipts.add('BW16 ${result['receipt']}');
        }
      }
      final after = await _runtime.probeFirmwareDevice();
      final readback = jsonEncode(after);
      return WorkshopFlashOutcome(
        succeeded: true,
        detail: '写入完成：${receipts.join('；')}',
        readback:
            readback.length > 1000 ? readback.substring(0, 1000) : readback,
      );
    } finally {
      await _directory.delete(recursive: true).catchError((_) => _directory);
    }
  }
}
