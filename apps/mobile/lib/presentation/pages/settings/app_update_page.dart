import 'package:flutter/material.dart';

import '../../../core/update/app_update_models.dart';
import '../../../core/update/app_update_service.dart';
import '../../widgets/app_page.dart';

class AppUpdatePage extends StatefulWidget {
  const AppUpdatePage({super.key, this.controller});

  final AppUpdateController? controller;

  @override
  State<AppUpdatePage> createState() => _AppUpdatePageState();
}

class _AppUpdatePageState extends State<AppUpdatePage> {
  late final AppUpdateController _controller =
      widget.controller ?? AppUpdateService();

  AppVersion? _version;
  AppUpdateCheck? _check;
  String _message = '';
  bool _busy = false;
  bool _permissionNeeded = false;
  double? _progress;
  double? _lastReportedProgress;

  @override
  void initState() {
    super.initState();
    _loadVersion();
  }

  Future<void> _loadVersion() async {
    try {
      final version = await _controller.currentVersion();
      if (!mounted) return;
      setState(() => _version = version);
    } on Object catch (error) {
      if (!mounted) return;
      setState(() => _message = '无法读取当前版本：$error');
    }
  }

  Future<void> _checkForUpdate() async {
    setState(() {
      _busy = true;
      _check = null;
      _message = '';
      _permissionNeeded = false;
      _progress = null;
    });
    try {
      final result = await _controller.check();
      if (!mounted) return;
      setState(() {
        _check = result;
        _message = result.message;
      });
    } on Object catch (error) {
      if (!mounted) return;
      setState(() => _message = '检查更新失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _downloadAndInstall() async {
    final release = _check?.release;
    if (release == null) return;
    setState(() {
      _busy = true;
      _message = '正在下载新版本…';
      _permissionNeeded = false;
      _progress = 0;
      _lastReportedProgress = null;
    });
    try {
      await _controller.downloadAndInstall(
        release,
        onProgress: (received, total) {
          if (!mounted) return;
          final value = total > 0 ? received / total : null;
          if (value != null && value < 1) {
            final previous = _lastReportedProgress;
            if (previous != null && value - previous < 0.01) return;
          }
          _lastReportedProgress = value;
          setState(() => _progress = value);
        },
      );
      if (!mounted) return;
      setState(() {
        _message = '更新已开始。手机请在系统安装界面确认；电脑会自动关闭并替换程序文件。';
        _progress = null;
      });
    } on AppUpdatePermissionException catch (error) {
      if (!mounted) return;
      setState(() {
        _message = error.message;
        _permissionNeeded = true;
        _progress = null;
      });
    } on AppUpdateException catch (error) {
      if (!mounted) return;
      setState(() {
        _message = error.message;
        _progress = null;
      });
    } on Object catch (error) {
      if (!mounted) return;
      setState(() {
        _message = '更新失败：$error';
        _progress = null;
      });
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final release = _check?.release;
    return AppPage(
      title: '软件更新',
      child: ListView(
        padding: const EdgeInsets.only(top: 20, bottom: 40),
        children: [
          Text('软件更新', style: theme.textTheme.headlineLarge),
          const SizedBox(height: 8),
          const Text('检查手机或电脑上的 Crabit 是否有新版本。下载完成后由系统安装界面确认。'),
          const SizedBox(height: 20),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(20),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      const Icon(Icons.system_update_alt, size: 28),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            const Text('当前版本'),
                            Text(
                              _version?.label ?? '读取中…',
                              key: const Key('app-update-version'),
                              style: theme.textTheme.titleLarge,
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),
                  if (_message.isNotEmpty)
                    Text(
                      _message,
                      key: const Key('app-update-status'),
                      style: theme.textTheme.bodyMedium,
                    ),
                  if (_progress != null) ...[
                    const SizedBox(height: 12),
                    LinearProgressIndicator(value: _progress),
                  ],
                  const SizedBox(height: 16),
                  if (release != null) ...[
                    Text(
                      '发现新版本 ${release.versionName} (${release.versionCode})',
                      style: theme.textTheme.titleMedium,
                    ),
                    if (release.notes.isNotEmpty) ...[
                      const SizedBox(height: 8),
                      Text(release.notes),
                    ],
                    const SizedBox(height: 12),
                    FilledButton.icon(
                      key: const Key('app-update-install'),
                      onPressed: _busy ? null : _downloadAndInstall,
                      icon: const Icon(Icons.download),
                      label: const Text('下载并安装'),
                    ),
                    const SizedBox(height: 4),
                    TextButton.icon(
                      key: const Key('app-update-recheck'),
                      onPressed: _busy ? null : _checkForUpdate,
                      icon: const Icon(Icons.refresh),
                      label: const Text('重新检查'),
                    ),
                  ] else
                    OutlinedButton.icon(
                      key: const Key('app-update-check'),
                      onPressed: _busy ? null : _checkForUpdate,
                      icon: const Icon(Icons.refresh),
                      label: const Text('检查更新'),
                    ),
                  if (_permissionNeeded) ...[
                    const SizedBox(height: 8),
                    TextButton.icon(
                      key: const Key('app-update-permission'),
                      onPressed: () => _controller.openInstallSettings(),
                      icon: const Icon(Icons.settings),
                      label: const Text('打开安装权限设置'),
                    ),
                  ],
                  if (_busy && _progress == null) ...[
                    const SizedBox(height: 12),
                    const LinearProgressIndicator(),
                  ],
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),
          Text(
            '提示：Android 每次更新都会显示系统安装确认；Windows 更新会关闭应用并自动替换程序文件。',
            style: theme.textTheme.bodySmall,
          ),
        ],
      ),
    );
  }
}
