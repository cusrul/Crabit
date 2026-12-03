import 'package:flutter/material.dart';

import '../../core/device/device_center_controller.dart';

/// Displays one on-demand diagnostic result supplied by the real controller.
class DeviceReadingCard extends StatelessWidget {
  const DeviceReadingCard({
    super.key,
    required this.controller,
    required this.topic,
    required this.title,
    required this.description,
    required this.action,
    required this.icon,
    required this.buttonKey,
  });

  final DeviceCenterController controller;
  final String topic, title, description, action, buttonKey;
  final IconData icon;

  @override
  Widget build(BuildContext context) {
    final reading = controller.resultFor(topic);
    final colors = Theme.of(context).colorScheme;
    final style = Theme.of(context).textTheme;
    final unavailable = reading?.event.value.startsWith('unavailable') ?? false;
    final summary = reading == null
        ? '尚未读取'
        : unavailable
            ? '快照暂不可用'
            : topic == 'diag/echo'
                ? '回显一致'
                : '已收到状态回复';

    return Container(
      padding: const EdgeInsets.fromLTRB(16, 14, 16, 12),
      decoration: BoxDecoration(
        color: colors.surfaceContainerLow,
        borderRadius: BorderRadius.circular(18),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(children: [
            Container(
              width: 34,
              height: 34,
              decoration: BoxDecoration(
                color: colors.primary.withValues(alpha: 0.10),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Icon(icon, color: colors.primary, size: 19),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(title, style: style.titleSmall),
                  const SizedBox(height: 2),
                  Text(
                    description,
                    style: style.bodySmall
                        ?.copyWith(color: colors.onSurfaceVariant),
                  ),
                ],
              ),
            ),
          ]),
          const SizedBox(height: 10),
          Row(children: [
            Expanded(
              child: Text(
                reading == null
                    ? summary
                    : '$summary · ${_receivedAt(reading.event.timestamp)}',
                style: style.bodySmall?.copyWith(
                  fontWeight: FontWeight.w500,
                  color: unavailable ? colors.error : colors.onSurfaceVariant,
                ),
              ),
            ),
            if (reading != null)
              TextButton(
                key: PageStorageKey('raw-toggle-$topic'),
                onPressed: () => _showRaw(context, reading),
                child: const Text('原始返回'),
              ),
            const SizedBox(width: 4),
            FilledButton.tonal(
              key: ValueKey(buttonKey),
              onPressed:
                  controller.canRead ? () => controller.readDiagnostic(topic) : null,
              style: FilledButton.styleFrom(
                visualDensity: VisualDensity.compact,
                padding: const EdgeInsets.symmetric(horizontal: 14),
              ),
              child: Text(reading == null ? action : '重新读取'),
            ),
          ]),
        ],
      ),
    );
  }

  void _showRaw(BuildContext context, DeviceReading reading) {
    final style = Theme.of(context).textTheme;
    final colors = Theme.of(context).colorScheme;
    final unavailable = reading.event.value.startsWith('unavailable');
    showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      builder: (context) => Padding(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 28),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(title, style: style.titleMedium),
            const SizedBox(height: 4),
            Text(
              '${reading.elapsed.inMilliseconds} ms · 请求 '
              '${reading.event.requestId ?? "未提供"}',
              style: style.bodySmall,
            ),
            const SizedBox(height: 12),
            Flexible(
              child: SingleChildScrollView(
                child: SelectableText(
                  reading.event.value.isEmpty ? '返回内容为空' : reading.event.value,
                  style: style.bodySmall,
                ),
              ),
            ),
            if (unavailable) ...[
              const SizedBox(height: 8),
              Text(
                '这不是传感器读取成功；请稍后手动重试。',
                style: style.bodySmall?.copyWith(color: colors.error),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

String _receivedAt(DateTime value) {
  String two(int number) => number.toString().padLeft(2, '0');
  return '${two(value.hour)}:${two(value.minute)}:${two(value.second)}';
}
