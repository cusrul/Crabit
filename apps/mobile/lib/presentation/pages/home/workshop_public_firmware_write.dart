import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

class WorkshopPublicFirmwareWrite extends StatefulWidget {
  const WorkshopPublicFirmwareWrite({
    super.key,
    required this.tag,
    required this.manifestSha256,
  });

  final String tag;
  final String manifestSha256;

  @override
  State<WorkshopPublicFirmwareWrite> createState() =>
      _WorkshopPublicFirmwareWriteState();
}

class _WorkshopPublicFirmwareWriteState
    extends State<WorkshopPublicFirmwareWrite> {
  static const _usb = MethodChannel('crabit/workshop_usb');
  Map<String, Object?>? _release;
  Map<String, Object?>? _plan;
  bool _busy = false;
  bool _finished = false;
  String _status = '可先验签，无需连接手表。生成计划时请连接手表 OTG。';

  Map<String, String> get _identity => {
        'tag': widget.tag,
        'manifest_sha256': widget.manifestSha256,
      };

  Future<void> _verify() async {
    if (_busy || _finished) return;
    setState(() {
      _busy = true;
      _release = null;
      _plan = null;
      _status = '正在验签…';
    });
    final identity = _identity;
    try {
      final release = await _usb.invokeMapMethod<String, Object?>(
        'stagePublicRelease',
        identity,
      );
      if (release == null ||
          !identity.entries.every((e) => release[e.key] == e.value) ||
          release['build_id'] is! String) {
        throw const FormatException('固件身份不符');
      }
      if (!mounted) return;
      setState(() {
        _release = Map.unmodifiable(release);
        _status = '验签通过，目标构建：${release['build_id']}。连接手表后可生成计划。';
      });
    } catch (error) {
      if (mounted) setState(() => _status = '验签未完成：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _createPlan() async {
    final release = _release;
    if (_busy || _finished || release == null) return;
    setState(() {
      _busy = true;
      _plan = null;
      _status = '正在检查手表并生成计划…';
    });
    final identity = _identity;
    try {
      final plan =
          await _usb.invokeMapMethod<String, Object?>('planRelease', identity);
      if (plan == null ||
          !identity.entries.every((e) => plan[e.key] == e.value) ||
          plan['target_build'] != release['build_id'] ||
          plan['serial'] is! String ||
          (plan['serial'] as String).isEmpty ||
          plan['layout'] != 3 ||
          !const {'write', 'skip'}.contains(plan['app']) ||
          !const {'write', 'skip'}.contains(plan['bw16']) ||
          plan['blocked'] is! String ||
          plan['token'] is! String) {
        throw const FormatException('手表计划身份或范围无效');
      }
      if (!mounted) return;
      final blocked = plan['blocked'] as String;
      setState(() {
        _plan = Map.unmodifiable(plan);
        _status = blocked.isNotEmpty
            ? '不能写入：$blocked'
            : plan['token'] == ''
                ? '无需写入。'
                : '已生成计划，请核对目标和写入范围。';
      });
    } catch (error) {
      if (mounted) setState(() => _status = '检查未完成：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  String _scope(Map<String, Object?> plan) =>
      '手表：${plan['serial']} · A7 布局 ${plan['layout']}\n'
      '当前构建：${plan['current_build']}\n目标构建：${plan['target_build']}\n'
      'STM32 App：${plan['app'] == 'write' ? '写入' : '跳过'}\n'
      'BW16 主程序及扩展区：${plan['bw16'] == 'write' ? '写入' : '跳过'}';

  Future<void> _confirm(Map<String, Object?> plan) async {
    if (_busy || _finished || !identical(plan, _plan)) return;
    setState(() => _busy = true);
    try {
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('确认写入这块手表？'),
          scrollable: true,
          content: SelectableText(
            'GitHub cusrul/Crabit · ${widget.tag}\n'
            '清单 SHA-256：${widget.manifestSha256}\n\n'
            '${_scope(plan)}\n\n请保持 OTG 连接。失败不会自动重试或恢复。',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('确认写入'),
            ),
          ],
        ),
      );
      if (confirmed != true || !mounted) return;
      setState(() {
        _finished = true;
        _plan = null;
        _status = '正在写入，请保持 OTG 连接。';
      });
      final result =
          await _usb.invokeMapMethod<String, Object?>('writeRelease', plan);
      if (result == null ||
          result['serial'] != plan['serial'] ||
          result['tag'] != plan['tag'] ||
          result['app'] != (plan['app'] == 'write' ? 'verified' : 'skipped') ||
          result['bw16'] !=
              (plan['bw16'] == 'write'
                  ? 'checksums_verified_bridge_exited'
                  : 'skipped')) {
        throw const FormatException('无法核对写入回执');
      }
      if (mounted) {
        setState(() => _status = '写入完成，已核对回执。'
            '${plan['bw16'] == 'write' ? ' BW16 正常启动尚未验证。' : ''}');
      }
    } catch (error) {
      if (mounted) {
        setState(() => _status = '写入未确认：$error。不会自动重试或恢复。');
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final plan = _plan;
    return PopScope(
      canPop: !_busy,
      child: AlertDialog(
        title: Text('公开固件写入 · ${widget.tag}'),
        scrollable: true,
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(_status),
            if (plan != null) Text(_scope(plan)),
            OutlinedButton(
              onPressed: _busy || _finished ? null : _verify,
              child: const Text('验签固件'),
            ),
            if (_release != null)
              OutlinedButton(
                onPressed: _busy || _finished ? null : _createPlan,
                child: const Text('检查手表并生成计划'),
              ),
            if (plan != null && plan['blocked'] == '' && plan['token'] != '')
              FilledButton(
                onPressed: _busy ? null : () => _confirm(plan),
                child: const Text('核对并写入'),
              ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: _busy ? null : () => Navigator.pop(context),
            child: const Text('关闭'),
          ),
        ],
      ),
    );
  }
}
