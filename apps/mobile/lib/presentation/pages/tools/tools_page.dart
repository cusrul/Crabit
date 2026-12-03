import 'package:flutter/material.dart';

import '../../widgets/app_page.dart';
import '../ble/sniffer_page.dart';
import '../misc/debug_page.dart';
import 'badusb_page.dart';

/// Hub for the developer tools that used to occupy their own destinations.
/// Phones cannot fit six navigation destinations with readable labels, and
/// these pages are occasional utilities rather than daily surfaces.
class ToolsPage extends StatelessWidget {
  const ToolsPage({super.key});

  @override
  Widget build(BuildContext context) => AppPage(
        title: '工具',
        child: ListView(
          padding: const EdgeInsets.only(top: 20, bottom: 32),
          children: [
            Text('开发工具', style: Theme.of(context).textTheme.headlineLarge),
            const SizedBox(height: 8),
            Text(
              '日常配对与查看手表用不到这些页面。',
              style: TextStyle(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
                fontSize: 16,
              ),
            ),
            const SizedBox(height: 24),
            _ToolCard(
              key: const Key('tools-usb'),
              icon: Icons.keyboard_outlined,
              title: 'USB 工具',
              subtitle: '编写并运行 USB 脚本',
              page: const BadUsbPage(),
            ),
            const SizedBox(height: 12),
            _ToolCard(
              key: const Key('tools-wireless'),
              icon: Icons.wifi_tethering_outlined,
              title: '无线记录',
              subtitle: '抓取并保存无线数据包',
              page: const SnifferPage(),
            ),
            const SizedBox(height: 12),
            _ToolCard(
              key: const Key('tools-debug'),
              icon: Icons.terminal,
              title: '调试',
              subtitle: '抓包、诊断和链路记录',
              page: const DebugPage(),
            ),
          ],
        ),
      );
}

class _ToolCard extends StatelessWidget {
  const _ToolCard({
    super.key,
    required this.icon,
    required this.title,
    required this.subtitle,
    required this.page,
  });

  final IconData icon;
  final String title;
  final String subtitle;
  final Widget page;

  @override
  Widget build(BuildContext context) => Card(
        child: ListTile(
          leading: Icon(icon),
          title: Text(title),
          subtitle: Text(subtitle),
          trailing: const Icon(Icons.chevron_right),
          onTap: () => Navigator.of(context).push<void>(
            MaterialPageRoute<void>(builder: (_) => page),
          ),
        ),
      );
}
