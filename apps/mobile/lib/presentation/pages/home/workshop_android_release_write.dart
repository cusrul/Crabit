import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'workshop_android_local_update.dart';

const _usbChannel = MethodChannel('crabit/workshop_usb');

/// Workshop step ③ for ordinary builds: verify the release that the desktop
/// just packed, read the connected watch, then write only after an explicit
/// confirmation. Diagnostics, ROM recovery and the debug panel stay separate.
class WorkshopAndroidReleaseWriteEntry extends StatelessWidget {
  const WorkshopAndroidReleaseWriteEntry({
    super.key,
    required this.prebuilt,
  });

  final WorkshopAndroidPrebuiltRelease? prebuilt;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final ready = prebuilt != null;
    return Container(
      key: const Key('workshop-android-release-write'),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        border: Border.all(color: theme.colorScheme.outlineVariant),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text('③ 连接手表并写入', style: theme.textTheme.titleSmall),
          const SizedBox(height: 4),
          Text(
            ready
                ? '已完成 ② 打包（${prebuilt!.tag}）。连接 OTG 后先检查手表，'
                    '确认目标与产物后再写入。'
                : '先完成 ② 打包，再用 OTG 连接手表写入。',
            style: theme.textTheme.bodySmall,
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            key: const Key('workshop-android-release-write-open'),
            onPressed: ready
                ? () => showDialog<void>(
                      context: context,
                      barrierDismissible: false,
                      builder: (_) => WorkshopAndroidReleaseWrite(
                        prebuilt: prebuilt!,
                      ),
                    )
                : null,
            icon: const Icon(Icons.usb, size: 18),
            label: const Text('连接手表并写入'),
          ),
        ],
      ),
    );
  }
}

class WorkshopAndroidReleaseWrite extends StatefulWidget {
  const WorkshopAndroidReleaseWrite({
    super.key,
    required this.prebuilt,
  });

  final WorkshopAndroidPrebuiltRelease prebuilt;

  @override
  State<WorkshopAndroidReleaseWrite> createState() =>
      _WorkshopAndroidReleaseWriteState();
}

class _WorkshopAndroidReleaseWriteState
    extends State<WorkshopAndroidReleaseWrite> {
  Map<String, Object?>? _release;
  Map<String, Object?>? _plan;
  bool _busy = false;
  bool _stopped = false;
  bool _done = false;
  String _status = '正在核对工坊刚打包的固件…';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _stage();
    });
  }

  Future<void> _run(
    String method,
    Map<String, Object?> args,
    void Function(Map<String, Object?>) success,
  ) async {
    if (_busy || _stopped || _done) return;
    final writing = method == 'writeRelease';
    setState(() {
      _busy = true;
      if (!writing) {
        _plan = null;
      }
      _status = writing ? '正在写入，请保持 OTG 连接，不要退出。' : '正在检查…';
    });
    try {
      final result = await _usbChannel.invokeMapMethod<String, Object?>(
        method,
        args,
      );
      if (mounted) setState(() => success(result ?? const {}));
    } on PlatformException catch (error) {
      if (!mounted) return;
      setState(() {
        if (writing) _stopped = true;
        _status = _friendlyError(error);
      });
    } on MissingPluginException {
      if (!mounted) return;
      setState(() {
        if (writing) _stopped = true;
        _status = '当前 App 版本没有可用的手表写入组件。请更新 App 后再试；'
            '本次没有写入任何内容。';
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        if (writing) _stopped = true;
        _status = writing ? '写入未完成。' : '操作未完成，请检查 OTG 连接和 USB 授权后重试。';
      });
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _stage() => _run(
        'stageReleaseBytes',
        {
          'tag': widget.prebuilt.tag,
          'manifest_sha256': widget.prebuilt.manifestSha256,
          'zip_b64': widget.prebuilt.zipBase64,
        },
        (value) {
          _release = value;
          _status = '固件已核对，正在检查手表…';
          // The desktop entry plans as soon as a version is chosen. Do the
          // same here so connecting the watch (and its USB grant) is the only
          // step before the single write confirmation.
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (mounted && _release != null && !_busy && !_stopped && !_done) {
              unawaited(_generatePlan());
            }
          });
        },
      );

  Future<void> _generatePlan() {
    final release = _release;
    if (release == null) return Future<void>.value();
    return _run('planRelease', release, (value) {
      _plan = value;
      final blocked = value['blocked'];
      final token = value['token'];
      _status = blocked is String && blocked.isNotEmpty
          ? '暂时不能写入：$blocked'
          : token is String && token.isNotEmpty
              ? '已读取手表并生成计划。请核对后确认写入。'
              : '无需写入。';
    });
  }

  Future<void> _confirmWrite() async {
    final plan = _plan;
    final token = plan?['token'];
    if (plan == null || token is! String || token.isEmpty) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('确认写入这块手表？'),
        content: Text(
          '目标手表：${plan['serial']}\n'
          '产物版本：${plan['tag']}\n'
          '${_artifacts(plan)}\n\n'
          '写入时请保持 OTG 连接。失败会停止，不会自动重试。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            key: const Key('workshop-android-release-write-confirm'),
            onPressed: () => Navigator.pop(context, true),
            child: const Text('开始写入'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted || !identical(plan, _plan)) return;
    await _run('writeRelease', plan, (value) {
      _done = true;
      final app = value['app'] == 'verified' ? '已核对' : '已跳过';
      final pair = value['bw16'] == 'checksums_verified_bridge_exited'
          ? '校验通过（未验证正常启动）'
          : '已跳过';
      _status = '写入完成：STM32 $app；蓝牙 $pair。';
    });
  }

  static String _friendlyError(PlatformException error) {
    if (error.code == 'dfu_present') {
      return '手表处于恢复模式。此版本不能恢复手表；请保留现场并联系工程支持。';
    }
    final message = error.message;
    if (message != null && message.isNotEmpty) return message;
    return switch (error.code) {
      'update_stopped' => '写入已停止，请保留现场并联系工程支持。',
      'plan_not_approved' => '写入计划已失效，请重新检查手表后再试。',
      'loader_not_selected' => '缺少已核对的蓝牙写入组件。',
      _ => '操作失败，请检查 OTG 连接和 USB 授权。',
    };
  }

  static String _artifacts(Map<String, Object?> plan) {
    final app = plan['app'] == 'write';
    final pair = plan['bw16'] == 'write';
    if (!app && !pair) return '手表已是最新版本，不需要写入。';
    if (app && pair) return '将写入：STM32 主控 App、蓝牙主程序与扩展区。';
    if (app) return '将写入：STM32 主控 App。';
    return '将写入：蓝牙主程序与扩展区。';
  }

  static String _short(Object? value) {
    if (value is! String || value.isEmpty) return '未知';
    return value.length <= 12 ? value : value.substring(0, 12);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final plan = _plan;
    final token = plan?['token'];
    final blocked = plan?['blocked'];
    final blockedText = blocked is String ? blocked : '';
    final canWrite = !_busy &&
        !_stopped &&
        !_done &&
        plan != null &&
        token is String &&
        token.isNotEmpty &&
        blockedText.isEmpty;
    return PopScope(
      canPop: !_busy,
      child: AlertDialog(
        title: const Text('连接手表并写入'),
        scrollable: true,
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              '产物版本：${widget.prebuilt.tag}',
              style: theme.textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
            Text(_status,
                key: const Key('workshop-android-release-write-status')),
            if (plan != null) ...[
              const SizedBox(height: 8),
              Text(
                '目标手表：${plan['serial']}'
                '（当前 ${_short(plan['current_build'])} → '
                '产物 ${_short(plan['target_build'])}）',
                key: const Key('workshop-android-release-write-target'),
              ),
              const SizedBox(height: 4),
              Text(_artifacts(plan)),
            ],
            if (blocked is String && blocked.isNotEmpty) ...[
              const SizedBox(height: 4),
              Text(
                '可执行下一步：$blocked',
                key: const Key('workshop-android-release-write-blocked'),
                style: theme.textTheme.bodySmall
                    ?.copyWith(color: theme.colorScheme.error),
              ),
            ],
            if (_stopped) ...[
              const SizedBox(height: 8),
              Text(
                '写入已停止。请保留现场，不要重试、拔插或复位。'
                '此版本不能恢复手表，请联系工程支持。',
                key: const Key('workshop-android-release-write-stopped'),
                style: theme.textTheme.bodySmall
                    ?.copyWith(color: theme.colorScheme.error),
              ),
            ],
            const SizedBox(height: 12),
            if (plan == null || blockedText.isNotEmpty) ...[
              OutlinedButton(
                key: const Key('workshop-android-release-write-check'),
                onPressed: _busy || _stopped || _done || _release == null
                    ? null
                    : _generatePlan,
                child: Text(
                  plan == null ? '检查手表并生成写入计划' : '重新检查手表',
                ),
              ),
              const SizedBox(height: 8),
            ],
            FilledButton(
              key: const Key('workshop-android-release-write-start'),
              onPressed: canWrite ? _confirmWrite : null,
              child: const Text('写入到手表'),
            ),
          ],
        ),
        actions: [
          TextButton(
            key: const Key('workshop-android-release-write-close'),
            onPressed: _busy ? null : () => Navigator.pop(context),
            child: const Text('关闭'),
          ),
        ],
      ),
    );
  }
}
