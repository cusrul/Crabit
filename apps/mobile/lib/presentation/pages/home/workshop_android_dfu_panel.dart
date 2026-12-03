import 'dart:convert';

import 'package:flutter/foundation.dart' show kDebugMode;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'workshop_android_dfu.dart';
import 'workshop_android_dfu_lab.dart';

class WorkshopAndroidDfuPanel extends StatefulWidget {
  const WorkshopAndroidDfuPanel({super.key, this.controller});

  final WorkshopDfuController? controller;

  @override
  State<WorkshopAndroidDfuPanel> createState() =>
      _WorkshopAndroidDfuPanelState();
}

class _WorkshopAndroidDfuPanelState extends State<WorkshopAndroidDfuPanel> {
  late final WorkshopDfuController _controller =
      widget.controller ?? WorkshopDfuController();

  @override
  void dispose() {
    if (widget.controller == null) _controller.dispose();
    super.dispose();
  }

  Future<void> _enter() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('进入 ROM DFU？'),
        content: Text(
          '手机会先固定当前序列号、A7 布局和构建号，再让手表离开正常模式。'
          '${_controller.willQualifyRead ? '本次会回读两个 App 页并比较摘要，不擦写 Flash。' : ''}'
          '进入后不会自动返回；请在手表的 DFU 会话结束后按“返回正常模式”。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('进入'),
          ),
        ],
      ),
    );
    if (confirmed == true) await _controller.enter();
  }

  Future<void> _return() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('返回正常模式？'),
        content: const Text(
          '只对本次已证明的 ROM DFU 会话有效。'
          'App 会重新核对同一序列号、DFU 状态和固定布局，'
          '把跳转指针固定到 0x08000000，然后发送不写 Flash 的正常启动交接。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('返回'),
          ),
        ],
      ),
    );
    if (confirmed == true) await _controller.returnNormal();
  }

  String? _romProbeText;

  Future<void> _romProbe() async {
    setState(() => _romProbeText = '正在执行只读 DfuSe 命令探测…');
    try {
      final reply = await workshopUsbChannel
              .invokeMapMethod<String, Object?>('dfuCommandProbe') ??
          const <String, Object?>{};
      setState(() {
        _romProbeText = const JsonEncoder.withIndent('  ').convert(reply);
      });
    } on PlatformException catch (error) {
      setState(() {
        _romProbeText = '探测失败：${error.code}\n${error.message ?? ''}';
      });
    } catch (error) {
      setState(() => _romProbeText = '探测失败：$error');
    }
  }

  Future<void> _preflight() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('执行 BW16 RAM 预检？'),
        content: const Text(
          '只把手表已选中的本地加载器写入固定 RAM 地址 0x082000 并启动、同步，'
          '不发送 SPI 初始化、擦除、Flash 写入、恢复、复位或供电命令。'
          '成功后只退出桥接，不代表 BW16 已正常启动；失败时不会自动重试。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('预检'),
          ),
        ],
      ),
    );
    if (confirmed == true) await _controller.ramPreflight();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return AnimatedBuilder(
      animation: _controller,
      builder: (context, _) => SingleChildScrollView(
        key: const Key('workshop-dfu-panel-scroll'),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              'Android OTG DFU 往返诊断（仅 Debug）',
              style: theme.textTheme.titleSmall,
            ),
            const SizedBox(height: 4),
            Text(
              '只做 正常 CDC → ROM DFU → 正常 CDC，不擦除、不下载、不编程。'
              '进入和返回是两个独立按键，不会自动执行。',
              style: theme.textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              key: const Key('workshop-dfu-probe'),
              onPressed: _controller.canProbe ? _controller.probe : null,
              icon: const Icon(Icons.usb, size: 18),
              label: Text(_controller.busy ? '正在操作…' : '检查手表（只读）'),
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              key: const Key('workshop-dfu-enter'),
              onPressed: _controller.canEnter ? _enter : null,
              icon: const Icon(Icons.login, size: 18),
              label: const Text('进入 ROM DFU'),
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              key: const Key('workshop-dfu-return'),
              onPressed: _controller.canReturn ? _return : null,
              icon: const Icon(Icons.logout, size: 18),
              label: const Text('返回正常模式'),
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              key: const Key('workshop-dfu-rom-probe'),
              onPressed: _controller.busy ? null : _romProbe,
              icon: const Icon(Icons.bug_report, size: 18),
              label: const Text('ROM DfuSe 命令探测（只读）'),
            ),
            if (_romProbeText case final text?) ...[
              const SizedBox(height: 8),
              SelectableText(text,
                  key: const Key('workshop-dfu-rom-probe-result')),
            ],
            const SizedBox(height: 12),
            const Divider(),
            const SizedBox(height: 4),
            Text(
              'BW16 RAM 预检（仅 Debug，不擦写 Flash）',
              style: theme.textTheme.titleSmall,
            ),
            const SizedBox(height: 4),
            Text(
              '先从手机本地选择批准的 4688 字节加载器；SHA-256 在打开 USB 前固定。'
              '预检只发送 RAM 写入、启动和同步，成功后仅退出桥接。',
              style: theme.textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              key: const Key('workshop-bw16-loader'),
              onPressed:
                  _controller.canPickLoader ? _controller.pickLoader : null,
              icon: const Icon(Icons.folder_open, size: 18),
              label: Text(
                _controller.loader == null
                    ? '选择本地 BW16 加载器'
                    : '已选择：${_controller.loader!.fileName}',
              ),
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              key: const Key('workshop-bw16-preflight'),
              onPressed: _controller.canRamPreflight ? _preflight : null,
              icon: const Icon(Icons.memory, size: 18),
              label: const Text('执行 BW16 RAM 预检'),
            ),
            if (_controller.status case final status?) ...[
              const SizedBox(height: 8),
              SelectableText(status, key: const Key('workshop-dfu-status')),
            ],
            if (kDebugMode) ...[
              const SizedBox(height: 8),
              OutlinedButton.icon(
                key: const Key('workshop-dfu-lab'),
                onPressed: _controller.busy
                    ? null
                    : () => showDialog<void>(
                          context: context,
                          barrierDismissible: false,
                          builder: (dialogContext) {
                            var labBusy = false;
                            return StatefulBuilder(
                              builder: (context, setDialogState) => PopScope(
                                canPop: !labBusy,
                                child: AlertDialog(
                                  title: const Text('A7 OTG 诊断实验（仅 Debug）'),
                                  scrollable: true,
                                  content: WorkshopAndroidDfuLab(
                                    onBusyChanged: (busy) {
                                      if (busy == labBusy ||
                                          !dialogContext.mounted) {
                                        return;
                                      }
                                      setDialogState(() => labBusy = busy);
                                    },
                                  ),
                                  actions: [
                                    TextButton(
                                      onPressed: labBusy
                                          ? null
                                          : () => Navigator.pop(dialogContext),
                                      child: const Text('关闭'),
                                    ),
                                  ],
                                ),
                              ),
                            );
                          },
                        ),
                icon: const Icon(Icons.science_outlined, size: 18),
                label: const Text('A7 OTG 诊断实验（仅 Debug）'),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
