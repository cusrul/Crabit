import 'dart:async';

import 'package:flutter/material.dart';

import 'workshop_shared_device_client.dart';

abstract interface class WorkshopSharedDevicePanelApi {
  void dispose();

  Future<Map<String, dynamic>> clients();
  Future<Map<String, dynamic>> releases();
  Future<Map<String, dynamic>> tasks();
  Future<Map<String, dynamic>> requestCheck();
  Future<Map<String, dynamic>> requestFlash({
    required String tag,
    String? clientId,
    String? deviceSerial,
  });
}

class RemoteSharedDevicePanelApi implements WorkshopSharedDevicePanelApi {
  RemoteSharedDevicePanelApi(this._api);

  final RemoteSharedDeviceApi _api;
  bool _disposed = false;

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _api.close();
  }

  @override
  Future<Map<String, dynamic>> clients() => _api.listClients();

  @override
  Future<Map<String, dynamic>> releases() => _api.listReleases();

  @override
  Future<Map<String, dynamic>> tasks() => _api.listTasks();

  @override
  Future<Map<String, dynamic>> requestCheck() => _api.requestCheck();

  @override
  Future<Map<String, dynamic>> requestFlash({
    required String tag,
    String? clientId,
    String? deviceSerial,
  }) =>
      _api.requestFlash(
        tag: tag,
        clientId: clientId,
        deviceSerial: deviceSerial,
      );
}

class WorkshopSharedDevicePanel extends StatefulWidget {
  const WorkshopSharedDevicePanel({
    super.key,
    required this.api,
    this.pollInterval = const Duration(seconds: 3),
    this.checkLocal,
    this.localResult,
    this.onRetryReport,
  });

  final WorkshopSharedDevicePanelApi api;
  final Duration pollInterval;
  final Future<WorkshopDeviceSnapshot> Function()? checkLocal;
  final WorkshopFlashExecution? localResult;
  final Future<WorkshopFlashReport> Function()? onRetryReport;

  @override
  State<WorkshopSharedDevicePanel> createState() =>
      _WorkshopSharedDevicePanelState();
}

class _WorkshopSharedDevicePanelState extends State<WorkshopSharedDevicePanel> {
  Timer? _timer;
  bool _busy = false;
  bool _refreshing = false;
  bool _reporting = false;
  String? _actionError;
  String? _pollError;
  String? _reportMessage;
  List<Map<String, dynamic>> _clients = const [];
  List<Map<String, dynamic>> _releases = const [];
  List<Map<String, dynamic>> _tasks = const [];

  @override
  void initState() {
    super.initState();
    unawaited(_refresh());
    _timer = Timer.periodic(widget.pollInterval, (_) => unawaited(_refresh()));
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  Future<void> _refresh() async {
    if (!mounted || _refreshing) return;
    _refreshing = true;
    try {
      final values = await Future.wait([
        widget.api.clients(),
        widget.api.releases(),
        widget.api.tasks(),
      ]);
      if (!mounted) return;
      setState(() {
        _clients = _records(values[0], 'clients');
        _releases = _records(values[1], 'releases');
        _tasks = _records(values[2], 'tasks');
        _pollError = null;
      });
    } on Object catch (error) {
      if (mounted) setState(() => _pollError = '$error');
    } finally {
      _refreshing = false;
    }
  }

  List<Map<String, dynamic>> _records(Map<String, dynamic> value, String key) {
    final records = value[key];
    if (records is! List) throw const FormatException('共享工坊列表格式无效。');
    return [
      for (final record in records)
        if (record is Map) Map<String, dynamic>.from(record),
    ];
  }

  Future<void> _check() async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _actionError = null;
    });
    try {
      await widget.checkLocal?.call();
      await widget.api.requestCheck();
      await _refresh();
    } on Object catch (error) {
      if (mounted) setState(() => _actionError = '$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _retryReport() async {
    final retry = widget.onRetryReport;
    if (retry == null || _reporting) return;
    setState(() {
      _reporting = true;
      _reportMessage = null;
    });
    try {
      final report = await retry();
      if (!mounted) return;
      setState(() {
        _reportMessage = switch (report.status) {
          WorkshopFlashReportStatus.accepted => '已重新上报原结果。',
          WorkshopFlashReportStatus.rejected =>
            '服务端拒绝了这次结果：${report.message ?? '未知原因'}。本机记录仍保留。',
          WorkshopFlashReportStatus.failed =>
            '重新上报失败：${report.message ?? '未知原因'}。本机记录仍保留。',
        };
      });
    } on Object catch (error) {
      if (mounted) {
        setState(() => _reportMessage = '重新上报失败：$error。本机记录仍保留。');
      }
    } finally {
      if (mounted) setState(() => _reporting = false);
    }
  }

  Widget _localResultCard(
    WorkshopFlashExecution local,
    ThemeData theme,
  ) {
    final succeeded = local.outcome.succeeded;
    final synced = local.sync == WorkshopFlashSync.synced;
    final title = '${succeeded ? '已完成写入' : '写入未成功'}，'
        '${synced ? '结果已同步' : '结果尚未同步'}';
    final readback = local.outcome.readback;
    return Padding(
      key: const Key('workshop-shared-device-local-result'),
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            title,
            key: const Key('workshop-shared-device-local-outcome'),
            style: theme.textTheme.bodyMedium?.copyWith(
              color: succeeded
                  ? theme.colorScheme.primary
                  : theme.colorScheme.error,
              fontWeight: FontWeight.w600,
            ),
          ),
          Text(
            '版本 ${local.tag} · 手表 ${local.deviceSerial}',
            style: theme.textTheme.bodySmall,
          ),
          if (readback != null)
            SelectableText(
              '回读：$readback',
              key: const Key('workshop-shared-device-local-readback'),
              style: theme.textTheme.bodySmall,
            ),
          if (!synced && local.syncError != null)
            Text(
              '上次同步未完成：${local.syncError}',
              style: theme.textTheme.bodySmall,
            ),
          if (_reportMessage case final message?)
            Text(
              message,
              key: const Key('workshop-shared-device-report-message'),
              style: theme.textTheme.bodySmall,
            ),
          if (!synced && widget.onRetryReport != null)
            OutlinedButton(
              key: const Key('workshop-shared-device-retry-report'),
              onPressed: _reporting ? null : _retryReport,
              child: Text(_reporting ? '正在上报…' : '重新上报结果'),
            ),
          Text(
            '本机内存中的写入记录；退出 App 后不保留，不会自动重试或重写。',
            key: const Key('workshop-shared-device-local-storage-note'),
            style: theme.textTheme.bodySmall,
          ),
        ],
      ),
    );
  }

  List<Map<String, dynamic>> get _readyTargets => [
        for (final client in _clients)
          if (client['online'] == true &&
              client['device'] is Map &&
              (client['device'] as Map)['fresh'] == true &&
              (client['device'] as Map)['state'] == 'ready' &&
              (client['device'] as Map)['serial'] is String)
            client,
      ];

  Future<void> _requestWrite(String tag) async {
    setState(() => _actionError = null);
    final targets = _readyTargets;
    if (targets.isEmpty) {
      setState(() => _actionError = '没有在线客户端报告刚刚检查过的手表。请先连接并检查。');
      return;
    }
    final target = targets.length == 1
        ? targets.first
        : await showDialog<Map<String, dynamic>>(
            context: context,
            builder: (context) => SimpleDialog(
              title: const Text('选择执行写入的设备'),
              children: [
                for (final client in targets)
                  SimpleDialogOption(
                    onPressed: () => Navigator.pop(context, client),
                    child: Text(
                      '${_friendlyName(client)}（${_platformLabel(client['platform'])}）\n'
                      '手表 ${(client['device'] as Map)['serial']}'
                      ' · 客户端 ${_shortId(client['client_id'])}',
                    ),
                  ),
              ],
            ),
          );
    if (target == null || !mounted) return;
    final device = Map<String, dynamic>.from(target['device'] as Map);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('写入这块手表？'),
        content: SingleChildScrollView(
          key: const Key('workshop-shared-device-request-summary'),
          child: Text(
            '版本：$tag\n'
            '执行端：${_friendlyName(target)}（${_platformLabel(target['platform'])}）'
            ' · 客户端 ${_shortId(target['client_id'])}\n'
            '手表：${device['serial']}\n\n'
            '这里只是创建请求。执行端会再次核对同一块手表和固件，'
            '并由用户最后确认；不会自动重试或改投其他设备。',
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            key: const Key('workshop-shared-device-request-confirm'),
            onPressed: () => Navigator.pop(context, true),
            child: const Text('继续'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    setState(() => _busy = true);
    try {
      await widget.api.requestFlash(
        tag: tag,
        clientId: target['client_id'] as String,
        deviceSerial: device['serial'] as String,
      );
      await _refresh();
    } on Object catch (error) {
      if (mounted) setState(() => _actionError = '$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  static String _deviceText(Map<String, dynamic> client) {
    final device = client['device'];
    if (device is! Map) return '尚未检查手表';
    final fresh = device['fresh'] == true;
    return switch (device['state']) {
      'ready' => fresh ? '手表已连接' : '请重新检查手表',
      'unauthorized' => '请在这台设备上允许 USB 访问',
      'absent' => '未检测到手表，请检查连接',
      'error' => '暂时无法检查手表，请稍后重试',
      _ => '连接手表后，点“检查手表”',
    };
  }

  static String _platformLabel(Object? platform) => switch (platform) {
        'android' => '手机',
        'windows' => '电脑',
        _ => '设备',
      };

  static String? _serialTail(Object? serial) {
    if (serial is! String) return null;
    final value = serial.trim();
    if (value.isEmpty) return null;
    return value.length <= 4 ? value : value.substring(value.length - 4);
  }

  static String _friendlyName(Map<String, dynamic> client) {
    final name = client['name'];
    if (name is String) {
      final head = name.split(' · ').first.trim();
      if (head.isNotEmpty && !RegExp(r'^[0-9a-fA-F]{8,}$').hasMatch(head)) {
        return head;
      }
    }
    return _platformLabel(client['platform']);
  }

  static String _shortId(Object? clientId) {
    if (clientId is! String || clientId.isEmpty) return '未知';
    return clientId.length <= 6 ? clientId : clientId.substring(0, 6);
  }

  static String _clientTitle(Map<String, dynamic> client) {
    final device = client['device'];
    final tail = _serialTail(device is Map ? device['serial'] : null);
    final suffix = tail == null ? '' : ' · $tail';
    return '${_friendlyName(client)}$suffix';
  }

  static bool _isFlash(Map<String, dynamic> task) => task['kind'] == 'flash';

  static String _taskTitle(Map<String, dynamic> task) {
    final flash = _isFlash(task);
    return switch (task['status']) {
      'pending' => flash ? '等待执行端确认写入' : '等待执行端确认检查',
      'accepted' => flash ? '执行端正在准备写入' : '执行端正在准备检查',
      'running' || 'writing' => '正在写入，请勿断开',
      'succeeded' => flash ? '本次写入已完成' : '本次检查已完成',
      'failed' => flash ? '本次写入未成功' : '本次检查未成功',
      'rejected' => '已取消',
      'stopped' => flash ? '本次写入已停止' : '本次检查已停止',
      'interrupted' => flash ? '本次写入未完成' : '本次检查未完成',
      'expired' => '已过期',
      _ => '状态待确认',
    };
  }

  static String? _taskSubtitle(Map<String, dynamic> task) {
    final platform = task['platform'];
    final tag = task['tag'];
    final via = platform is String ? '通过${_platformLabel(platform)}' : null;
    final version = tag is String && tag.trim().isNotEmpty ? '版本 $tag' : null;
    if (via == null && version == null) return null;
    return [if (via != null) via, if (version != null) version].join(' · ');
  }

  static Color? _taskColor(BuildContext context, Object? status) {
    if (status == 'failed' || status == 'interrupted') {
      return Theme.of(context).colorScheme.error;
    }
    return null;
  }

  List<Map<String, dynamic>> get _visibleFlashTasks {
    final flashes = _tasks.where((task) => task['kind'] == 'flash').toList();
    final active = flashes
        .where((task) => const {'pending', 'accepted', 'running', 'writing'}
            .contains(task['status']))
        .toList();
    return active.isNotEmpty ? active : flashes.take(1).toList();
  }

  Widget _taskTile(Map<String, dynamic> task) {
    final theme = Theme.of(context);
    final subtitle = _taskSubtitle(task);
    final color = _taskColor(context, task['status']);
    final failed =
        task['status'] == 'failed' || task['status'] == 'interrupted';
    final succeeded = task['status'] == 'succeeded';
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.only(top: 2),
            child: Icon(
              failed
                  ? Icons.error_outline
                  : succeeded
                      ? Icons.check_circle_outline
                      : Icons.schedule,
              size: 18,
              color: color,
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Wrap(
                  crossAxisAlignment: WrapCrossAlignment.center,
                  spacing: 6,
                  runSpacing: 2,
                  children: [
                    Text(
                      _taskTitle(task),
                      style: theme.textTheme.bodyMedium?.copyWith(
                        color: color,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    if (failed)
                      Text('原因见详细信息', style: theme.textTheme.bodySmall),
                  ],
                ),
                if (subtitle != null)
                  Text(subtitle, style: theme.textTheme.bodySmall),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _clientTile(Map<String, dynamic> client) {
    final theme = Theme.of(context);
    final device = client['device'];
    final state = device is Map ? device['state'] as String? : null;
    final color = state == 'unauthorized' || state == 'error'
        ? theme.colorScheme.error
        : null;
    return ListTile(
      dense: true,
      contentPadding: EdgeInsets.zero,
      leading: Icon(
        client['platform'] == 'android' ? Icons.phone_android : Icons.computer,
        size: 18,
      ),
      title: Text(
        '${_clientTitle(client)}${client['online'] == true ? '' : ' · 已离线'}',
        maxLines: 1,
        overflow: TextOverflow.ellipsis,
      ),
      subtitle: Text(
        _deviceText(client),
        style: theme.textTheme.bodySmall?.copyWith(color: color),
      ),
    );
  }

  Widget _releaseTile(Map<String, dynamic> release) {
    final tag = release['tag'];
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SelectableText(
            tag is String ? tag : '未命名版本',
            style: Theme.of(context).textTheme.bodyMedium,
          ),
          const SizedBox(height: 6),
          OutlinedButton(
            key: Key('workshop-shared-device-write-${release['id']}'),
            onPressed:
                _busy || tag is! String ? null : () => _requestWrite(tag),
            child: const Text('写入手表'),
          ),
        ],
      ),
    );
  }

  Widget _sectionNote(String text, ThemeData theme) => Align(
        alignment: Alignment.centerLeft,
        child: Text(text, style: theme.textTheme.bodySmall),
      );

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final visibleTasks = _visibleFlashTasks;
    return Card(
      key: const Key('workshop-shared-device-panel'),
      margin: EdgeInsets.zero,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text('手表', style: theme.textTheme.titleSmall),
                ),
                IconButton(
                  key: const Key('workshop-shared-device-refresh'),
                  tooltip: '刷新',
                  onPressed: _busy ? null : _refresh,
                  icon: const Icon(Icons.refresh, size: 18),
                ),
              ],
            ),
            OutlinedButton.icon(
              key: const Key('workshop-shared-device-check'),
              onPressed: _busy ? null : _check,
              icon: const Icon(Icons.usb, size: 18),
              label: Text(_busy ? '正在处理…' : '检查手表'),
            ),
            if (_actionError != null || _pollError != null) ...[
              const SizedBox(height: 4),
              Text(
                _actionError != null
                    ? '操作未完成，请检查连接后重试。原因可在“详细信息”中查看。'
                    : '暂时无法刷新设备状态，正在自动重试。',
                key: const Key('workshop-shared-device-error'),
                style: theme.textTheme.bodySmall
                    ?.copyWith(color: theme.colorScheme.error),
              ),
            ],
            const SizedBox(height: 8),
            if (_clients.isEmpty)
              _sectionNote('还没有连接的手机或电脑，请先扫码配对。', theme)
            else
              for (final client in _clients) _clientTile(client),
            if (widget.localResult case final local?)
              _localResultCard(local, theme),
            for (final task in visibleTasks) _taskTile(task),
            ExpansionTile(
              key: const Key('workshop-shared-device-releases'),
              tilePadding: EdgeInsets.zero,
              title: Text('选择版本写入（${_releases.length}）'),
              children: [
                if (_releases.isEmpty)
                  _sectionNote(
                    '在聊天中说“打包并保存版本”，完成后可在这里写入。',
                    theme,
                  )
                else
                  for (final release in _releases)
                    Align(
                      alignment: Alignment.centerLeft,
                      child: _releaseTile(release),
                    ),
              ],
            ),
            ExpansionTile(
              key: const Key('workshop-shared-device-history'),
              tilePadding: EdgeInsets.zero,
              title: const Text('操作记录'),
              children: [
                if (_tasks.isEmpty)
                  _sectionNote('还没有写入或检查任务。', theme)
                else
                  for (final task in _tasks.take(8)) _taskTile(task),
              ],
            ),
            ExpansionTile(
              key: const Key('workshop-shared-device-details'),
              tilePadding: EdgeInsets.zero,
              title: const Text('详细信息'),
              children: [
                if (_actionError case final error?) SelectableText('操作：$error'),
                if (_pollError case final error?) SelectableText('刷新：$error'),
                for (final client in _clients)
                  SelectableText(
                    '${client['name']} · ${client['platform']}\n'
                    '${client['device']}',
                  ),
                for (final release in _releases)
                  SelectableText(
                    '${release['tag']}\n清单 ${release['manifest_sha256']} · ${release['bytes']} 字节',
                  ),
                for (final task in _tasks.take(8))
                  SelectableText(
                    '${task['id']} · ${_taskTitle(task)}\n'
                    '${task['client_name'] ?? ''} · ${task['platform'] ?? ''}\n'
                    '手表 ${task['device_serial'] ?? '未绑定'} · ${task['tag'] ?? '无版本'}\n'
                    '${task['detail'] ?? ''}',
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
