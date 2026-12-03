import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

/// One locally built release delivered by the LAN backend, already pinned to
/// its trusted manifest digest. The phone re-validates every byte natively.
class WorkshopAndroidPrebuiltRelease {
  const WorkshopAndroidPrebuiltRelease({
    required this.tag,
    required this.manifestSha256,
    required this.zipBase64,
  });

  final String tag;
  final String manifestSha256;
  final String zipBase64;
}

/// Explicit local UI only: the Workshop AI has no route to this channel.
class WorkshopAndroidLocalUpdate extends StatefulWidget {
  const WorkshopAndroidLocalUpdate({super.key, this.prebuilt});

  /// A release that the backend just built; it is staged automatically.
  final WorkshopAndroidPrebuiltRelease? prebuilt;

  @override
  State<WorkshopAndroidLocalUpdate> createState() =>
      _WorkshopAndroidLocalUpdateState();
}

class _WorkshopAndroidLocalUpdateState
    extends State<WorkshopAndroidLocalUpdate> {
  static const _usb = MethodChannel('crabit/workshop_usb');
  final _tag = TextEditingController();
  final _digest = TextEditingController();
  Map<String, Object?>? _release;
  Map<String, Object?>? _plan;
  bool _romPlan = false;
  String _status = '先填入可信来源提供的 release tag 和清单 SHA-256。';
  bool _busy = false;
  bool _stopped = false;

  @override
  void initState() {
    super.initState();
    final prebuilt = widget.prebuilt;
    if (prebuilt != null) {
      _tag.text = prebuilt.tag;
      _digest.text = prebuilt.manifestSha256;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _stagePrebuilt(prebuilt);
      });
    }
  }

  @override
  void dispose() {
    _tag.dispose();
    _digest.dispose();
    super.dispose();
  }

  Future<void> _run(
    String method,
    Map<String, Object?> args,
    void Function(Map<String, Object?>) success,
  ) async {
    if (_busy || _stopped) return;
    final writing = method == 'writeRelease' || method == 'writeRomRecovery';
    setState(() {
      _busy = true;
      _plan = null;
      _romPlan = false;
      _status = writing ? '正在更新，请勿断开 USB 或退出。' : '正在检查…';
    });
    try {
      final result = await _usb.invokeMapMethod<String, Object?>(method, args);
      if (mounted) setState(() => success(result ?? const {}));
    } on PlatformException catch (error) {
      if (!mounted) return;
      setState(() {
        if (writing || method == 'abortRomDownload') _stopped = true;
        _status = error.message ?? error.code;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        if (writing || method == 'abortRomDownload') _stopped = true;
        _status = '操作未确认：$error';
      });
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _stage() {
    setState(() => _release = null);
    return _run(
      'stageRelease',
      {'tag': _tag.text.trim(), 'manifest_sha256': _digest.text.trim()},
      (value) {
        _release = value;
        _status = '已校验 ${value['tag']}。如果计划要写 BW16，请先选择固定加载器。';
      },
    );
  }

  Future<void> _stagePrebuilt(WorkshopAndroidPrebuiltRelease prebuilt) => _run(
        'stageReleaseBytes',
        {
          'tag': prebuilt.tag,
          'manifest_sha256': prebuilt.manifestSha256,
          'zip_b64': prebuilt.zipBase64,
        },
        (value) {
          _release = value;
          _status = '已校验 ${value['tag']}。如果计划要写 BW16，请先选择固定加载器。';
        },
      );

  Future<void> _planUpdate({bool rom = false}) =>
      _run(rom ? 'planRomRecovery' : 'planRelease', _release!, (value) {
        _plan = value;
        _romPlan = rom;
        final blocked = value['blocked'];
        _status = blocked is String && blocked.isNotEmpty
            ? '计划被阻止：$blocked'
            : '${value['serial']} · ${rom ? 'ROM DFU 恢复：' : ''}'
                'STM32 ${_action(value['app'])}；'
                'BW16 ${_action(value['bw16'])}。';
      });

  static String _action(Object? value) => value == 'write' ? '写入' : '跳过';

  Future<void> _write() async {
    final plan = _plan;
    final rom = _romPlan;
    final token = plan?['token'];
    if (plan == null || token is! String || token.isEmpty) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(rom ? '从 ROM DFU 恢复指定 release？' : '写入指定 release？'),
        content: Text(
          '${plan['tag']}\n手表 ${plan['serial']}\n'
          'STM32 ${_action(plan['app'])}（${rom ? 'ROM DFU' : plan['current_build']} → ${plan['target_build']}）\n'
          'BW16 主 + 扩展 ${_action(plan['bw16'])}。\n'
          '没有整片恢复或自动重试；失败会停止后续步骤。',
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消')),
          FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('开始写入')),
        ],
      ),
    );
    if (confirmed != true || !mounted || !identical(plan, _plan)) return;
    await _run(rom ? 'writeRomRecovery' : 'writeRelease', plan, (value) {
      final app = value['app'] == 'verified' ? '回读及启动版本核对通过' : '跳过';
      final pair = value['bw16'] == 'checksums_verified_bridge_exited'
          ? '主/扩展校验通过，已退出桥接；未验证正常启动'
          : '跳过';
      _status = '${value['tag']} · STM32 $app；BW16 $pair。';
    });
  }

  @override
  Widget build(BuildContext context) {
    final enabled = !_busy && !_stopped;
    final token = _plan?['token'];
    return PopScope(
      canPop: !_busy,
      child: AlertDialog(
        title: const Text('本地固件更新'),
        scrollable: true,
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            TextField(
              enabled: enabled,
              controller: _tag,
              decoration: const InputDecoration(labelText: '本地 release tag'),
              onChanged: (_) => setState(() {
                _release = null;
                _plan = null;
              }),
            ),
            TextField(
              enabled: enabled,
              controller: _digest,
              decoration: const InputDecoration(labelText: '清单 SHA-256'),
              onChanged: (_) => setState(() {
                _release = null;
                _plan = null;
              }),
            ),
            OutlinedButton(
                onPressed: enabled ? _stage : null,
                child: const Text('选择并校验固件 ZIP')),
            OutlinedButton(
              onPressed: enabled
                  ? () => _run('pickBw16Loader', const {}, (value) {
                        _status = '加载器校验通过：${value['file_name']}';
                      })
                  : null,
              child: const Text('选择 BW16 RAM 加载器'),
            ),
            OutlinedButton(
              onPressed: enabled && _release != null ? _planUpdate : null,
              child: const Text('生成计划（不写入）'),
            ),
            OutlinedButton(
              onPressed: enabled && _release != null
                  ? () => _planUpdate(rom: true)
                  : null,
              child: const Text('生成 ROM DFU 恢复计划（不写入）'),
            ),
            FilledButton(
              onPressed: enabled && token is String && token.isNotEmpty
                  ? _write
                  : null,
              child: const Text('写入此计划'),
            ),
            SelectableText(_status),
          ],
        ),
        actions: [
          TextButton(
              onPressed: _busy ? null : () => Navigator.pop(context),
              child: const Text('关闭')),
        ],
      ),
    );
  }
}

/// Workshop step ③ on Android: the phone verifies and writes a release that
/// the desktop workshop packed. It never packs, rebuilds or recovers a chip.
class WorkshopAndroidLocalUpdateEntry extends StatelessWidget {
  const WorkshopAndroidLocalUpdateEntry({super.key});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Container(
      key: const Key('workshop-android-local-update'),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        border: Border.all(color: theme.colorScheme.outlineVariant),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text('③ 写入手表（USB OTG）', style: theme.textTheme.titleSmall),
          const SizedBox(height: 4),
          Text(
            '在电脑工坊「② 打包两块芯片的固件」之后，把 release ZIP 和可信来源给出的'
            '清单 SHA-256 带到手机。手机只校验、规划和写入，不重新打包，也不整片恢复。',
            style: theme.textTheme.bodySmall,
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            key: const Key('workshop-android-local-update-open'),
            onPressed: () => showDialog<void>(
              context: context,
              barrierDismissible: false,
              builder: (_) => const WorkshopAndroidLocalUpdate(),
            ),
            icon: const Icon(Icons.system_update_alt, size: 18),
            label: const Text('打开本地固件更新'),
          ),
        ],
      ),
    );
  }
}
