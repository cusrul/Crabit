import 'dart:async';

import 'package:flutter/material.dart';

import 'local_sdk_workshop_runtime.dart';
import 'workshop_a7_deployment.dart';

/// Builds the same controller the panel would create for [version].
///
/// The host page may own this controller so it can read the synchronous
/// `operationActive` flag in its close hook. The panel then receives it through
/// [WorkshopA7DeploymentPanel.controller].
WorkshopA7DeploymentController createWorkshopA7DeploymentController(
  WorkshopVersion version, {
  String? repositoryRoot,
  String? sdkImageId,
  String? pythonExecutable,
  String? operationLockPath,
}) =>
    WorkshopA7DeploymentController(
      version: version,
      repositoryRoot: repositoryRoot ?? workshopRuntimeRoot,
      sdkImageId: sdkImageId,
      pythonExecutable: pythonExecutable,
      operationLockPath: operationLockPath,
    );

/// One compact write entry for the last accepted A7 build.
///
/// The default card is intentionally small: readiness/identity, a prominent
/// USB connection reminder, one primary 「烧录到手表」 button, the result, and a
/// collapsed technical-details section.
///
/// Close-hook integration is unchanged: the host page reads the controller's
/// synchronous `operationActive` in `AppLifecycleListener.onExitRequested` and
/// in its back guard. The panel does not configure the device or cancel a
/// writer. If a build is replaced while a writer/verify is running, the panel
/// keeps showing the live controller instead of detaching it.
class WorkshopA7DeploymentPanel extends StatefulWidget {
  const WorkshopA7DeploymentPanel({
    super.key,
    this.version,
    this.controller,
    this.repositoryRoot,
    this.sdkImageId,
    this.pythonExecutable,
    this.operationLockPath,
    this.autoInspect = true,
    this.enabled = true,
    this.onBusyChanged,
  });

  final WorkshopVersion? version;
  final WorkshopA7DeploymentController? controller;
  final String? repositoryRoot;
  final String? sdkImageId;
  final String? pythonExecutable;
  final String? operationLockPath;
  final bool autoInspect;
  final bool enabled;

  final ValueChanged<bool>? onBusyChanged;

  @override
  State<WorkshopA7DeploymentPanel> createState() =>
      _WorkshopA7DeploymentPanelState();
}

class _WorkshopA7DeploymentPanelState extends State<WorkshopA7DeploymentPanel> {
  WorkshopA7DeploymentController? _controller;
  final _port = TextEditingController();
  bool _lastBusy = false;
  bool _staleVersion = false;
  bool _detailsOpen = false;
  String? _panelError;

  @override
  void initState() {
    super.initState();
    _attach(_makeController());
    _autoInspect();
  }

  WorkshopA7DeploymentController? _makeController() {
    if (widget.controller != null) return widget.controller;
    final version = widget.version;
    if (version == null) return null;
    return createWorkshopA7DeploymentController(
      version,
      repositoryRoot: widget.repositoryRoot,
      sdkImageId: widget.sdkImageId,
      pythonExecutable: widget.pythonExecutable,
      operationLockPath: widget.operationLockPath,
    );
  }

  void _attach(WorkshopA7DeploymentController? controller) {
    _controller = controller;
    controller?.addListener(_changed);
    _lastBusy = controller?.operationActive ?? false;
  }

  void _detach() {
    _controller?.removeListener(_changed);
    _controller = null;
  }

  /// Transient fields never survive a controller or version change.
  void _resetTransient() {
    _port.clear();
    _detailsOpen = false;
    _panelError = null;
    _staleVersion = false;
  }

  void _changed() {
    final busy = _controller?.operationActive ?? false;
    if (busy != _lastBusy) {
      _lastBusy = busy;
      widget.onBusyChanged?.call(busy);
    }
    if (!busy &&
        mounted &&
        widget.controller == null &&
        _controller != null &&
        widget.version?.directory.path != _controller!.version.directory.path) {
      _detach();
      _resetTransient();
      _attach(_makeController());
      _autoInspect();
    }
    if (mounted) setState(() {});
  }

  void _autoInspect() {
    if (!widget.autoInspect || _controller == null) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      unawaited(_inspect());
    });
  }

  Future<void> _inspect() async {
    final controller = _controller;
    if (controller == null) return;
    setState(() => _panelError = null);
    try {
      await controller.inspect();
    } catch (error) {
      // The controller keeps the last error for the panel; surface a generic
      // throw too so no service failure is silent.
      if (mounted && controller.error == null) {
        setState(() => _panelError = '$error');
      }
    }
  }

  @override
  void didUpdateWidget(WorkshopA7DeploymentPanel oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.controller != oldWidget.controller) {
      if (_controller?.operationActive ?? false) {
        // A live writer/verify stays attached; the parent may still show the
        // old version until it settles. Never silently drop its progress.
        setState(() => _staleVersion = true);
        return;
      }
      _detach();
      _deferResetTransient();
      _attach(_makeController());
      _autoInspect();
      return;
    }
    final oldPath = oldWidget.version?.directory.path;
    final newPath = widget.version?.directory.path;
    if (oldPath == newPath) return;
    if (_controller?.operationActive ?? false) {
      setState(() => _staleVersion = true);
      return;
    }
    _detach();
    _deferResetTransient();
    _attach(_makeController());
    _autoInspect();
  }

  /// Clearing the verify port notifies its field, which cannot call setState
  /// during the rebuild that changed the version. Defer the clear to the end
  /// of the frame.
  void _deferResetTransient() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _resetTransient();
    });
  }

  @override
  void dispose() {
    _detach();
    _port.dispose();
    super.dispose();
  }

  bool _isReady(WorkshopA7DeploymentController controller) =>
      controller.inspection?.isReadyForWrite == true &&
      controller.attempt == null &&
      controller.writeOutcome == null &&
      !controller.operationActive;

  Future<void> _startWrite() async {
    final controller = _controller;
    final version = widget.version;
    if (!widget.enabled ||
        _staleVersion ||
        controller == null ||
        !(controller.usesUpdateProtocol ||
            controller.hasProvisionedEnrollment) ||
        version == null) {
      return;
    }
    final inspection = controller.inspection;
    if (inspection == null ||
        !inspection.isReadyForWrite ||
        controller.attempt != null ||
        controller.writeOutcome != null ||
        controller.operationActive) {
      return;
    }
    if (controller.version.directory.path != version.directory.path) {
      setState(() => _panelError = '当前版本已变化；请重新检查后再写入。');
      return;
    }
    setState(() => _panelError = null);
    // This click authorizes only the current build. USB discovery is part of
    // the preflight, never an automatic action when the panel opens.
    try {
      await controller.write(
        confirmedPlan: inspection.plan,
        acknowledgeNoRollback: true,
        acknowledgeCurrentVersion: true,
      );
    } catch (error) {
      // The controller stores the error; surface a generic throw too.
      if (mounted && controller.error == null) {
        setState(() => _panelError = '$error');
      }
    }
  }

  Future<void> _confirmVerify() async {
    if (!widget.enabled) return;
    final controller = _controller;
    final plan = controller?.inspection?.plan;
    final attempt = controller?.attempt;
    final serial = attempt?.serial;
    if (controller == null ||
        plan == null ||
        attempt == null ||
        serial == null) {
      return;
    }
    final controllerVersion = controller.version.directory.path;
    final port = _port.text.trim();
    if (!RegExp(r'^COM[1-9][0-9]*$').hasMatch(port)) {
      setState(() => _panelError = '请填写精确的 COM 端口，例如 COM7。');
      return;
    }
    setState(() => _panelError = null);
    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (context) =>
          _VerifyConfirmationDialog(plan: plan, attempt: attempt, port: port),
    );
    if (confirmed != true || !mounted) return;
    final current = _controller;
    final currentAttempt = current?.attempt;
    if (!widget.enabled ||
        current == null ||
        !identical(current, controller) ||
        current.operationActive ||
        widget.version?.directory.path != controllerVersion ||
        current.inspection?.plan.digest != plan.digest ||
        currentAttempt == null ||
        currentAttempt.recordPath != attempt.recordPath ||
        currentAttempt.planDigest != attempt.planDigest ||
        currentAttempt.versionPath != attempt.versionPath ||
        currentAttempt.serial != serial) {
      setState(() {
        _panelError = '版本或写入记录已变化，本次 verify 确认已失效。';
      });
      return;
    }
    try {
      await controller.verifyApp(port: port);
    } catch (error) {
      if (mounted && controller.error == null) {
        setState(() => _panelError = '$error');
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final version = widget.version;
    final controller = _controller;
    if (version == null || controller == null) {
      return const Card(
        child: Padding(
          padding: EdgeInsets.all(16),
          child: Text('构建成功后，这里显示 A7 写入入口。'),
        ),
      );
    }
    final inspection = controller.inspection;
    final attempt = controller.attempt;
    final outcome = controller.writeOutcome;
    final verify = controller.verifyOutcome;
    final active = controller.operationActive;
    final ready = _isReady(controller);
    final configured =
        controller.usesUpdateProtocol || controller.hasProvisionedEnrollment;
    final theme = Theme.of(context);
    final guidance = _guidance(controller, inspection, attempt, active, ready);
    final status = _statusLine(
      controller,
      inspection,
      attempt,
      outcome,
      active,
    );
    final identity = _identityLine(inspection, attempt);

    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Icon(
                  Icons.watch_outlined,
                  size: 20,
                  color: theme.colorScheme.primary,
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Text('A7 手表写入', style: theme.textTheme.titleMedium),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Text(status),
            if (identity != null) ...[
              const SizedBox(height: 4),
              Text(
                identity,
                style: theme.textTheme.bodySmall,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
            ],
            if (guidance != null) ...[
              const SizedBox(height: 6),
              Text(
                guidance,
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.onSurfaceVariant,
                ),
              ),
            ],
            if (controller.error case final error?) ...[
              const SizedBox(height: 6),
              Text(
                '状态：$error',
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.error,
                ),
              ),
            ],
            if (_panelError case final error?) ...[
              const SizedBox(height: 6),
              Text(
                error,
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.error,
                ),
              ),
            ],
            if (active) ...[
              const SizedBox(height: 10),
              const LinearProgressIndicator(),
              const SizedBox(height: 6),
              Text(_progressText(controller), style: theme.textTheme.bodySmall),
            ],
            if (_staleVersion) ...[
              const SizedBox(height: 6),
              const Text('操作进行中，仍显示上一个版本；请等它返回后再切换。'),
            ],
            if (outcome != null) ...[
              const SizedBox(height: 10),
              Text(
                _outcomeHeadline(outcome),
                style: theme.textTheme.bodyMedium?.copyWith(
                  color: outcome.status == WorkshopA7WriteStatus.outcomeUnknown
                      ? theme.colorScheme.error
                      : null,
                  fontWeight: FontWeight.w600,
                ),
              ),
              if (outcome.message.contains(' Windows：')) ...[
                const SizedBox(height: 6),
                SelectableText(outcome.message),
              ],
            ],
            if (verify != null) ...[
              const SizedBox(height: 6),
              Text(
                'verify-app：${verify.verified ? '自动化运行证明通过' : '未证明运行中的 App'}'
                '（不是物理按键或屏幕验收）',
                style: theme.textTheme.bodySmall,
              ),
            ],
            if (ready && configured && !active) ...[
              const SizedBox(height: 12),
              Container(
                key: const Key('workshop-a7-dfu-notice'),
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: theme.colorScheme.secondaryContainer,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      controller.usesUpdateProtocol
                          ? '请用 USB 连接一块正常开机的手表'
                          : '请先将手表置于 ROM DFU',
                      style: theme.textTheme.titleSmall?.copyWith(
                        color: theme.colorScheme.onSecondaryContainer,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      controller.usesUpdateProtocol
                          ? '点击后自动检查协议并进入 DFU；请保持连接。'
                          : '开始后不会自动回滚；请保持手表连接并等待结果。',
                      style: theme.textTheme.bodySmall?.copyWith(
                        color: theme.colorScheme.onSecondaryContainer,
                      ),
                    ),
                  ],
                ),
              ),
            ],
            const SizedBox(height: 12),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                if (active)
                  const SizedBox.shrink()
                else if (ready)
                  FilledButton(
                    key: const Key('workshop-a7-primary'),
                    onPressed: widget.enabled && configured && !_staleVersion
                        ? _startWrite
                        : null,
                    child: const Text('烧录到手表'),
                  )
                else if (attempt == null && outcome == null)
                  FilledButton(
                    key: const Key('workshop-a7-primary'),
                    onPressed: widget.enabled ? _inspect : null,
                    child: const Text('重新检查'),
                  ),
                if (_hasDetails(controller, inspection, attempt, outcome))
                  TextButton(
                    key: const Key('workshop-a7-details'),
                    onPressed: () =>
                        setState(() => _detailsOpen = !_detailsOpen),
                    child: Text(_detailsOpen ? '收起详情' : '详情'),
                  ),
              ],
            ),
            if (ready && !configured && !active) ...[
              const SizedBox(height: 6),
              const Text('这台电脑没有可用的 A7 手表登记配置，暂不能烧录。'),
            ],
            if (_detailsOpen)
              _details(
                context,
                controller,
                inspection,
                attempt,
                outcome,
                verify,
              ),
          ],
        ),
      ),
    );
  }

  bool _hasDetails(
    WorkshopA7DeploymentController controller,
    WorkshopA7Inspection? inspection,
    WorkshopA7Attempt? attempt,
    WorkshopA7WriteOutcome? outcome,
  ) =>
      inspection != null ||
      attempt != null ||
      outcome != null ||
      controller.verifyOutcome != null ||
      controller.canVerify ||
      controller.error != null;

  String? _guidance(
    WorkshopA7DeploymentController controller,
    WorkshopA7Inspection? inspection,
    WorkshopA7Attempt? attempt,
    bool active,
    bool ready,
  ) {
    if (active) return null;
    if (!widget.enabled) return '工坊正在构建、切换或关闭，写入暂时锁定。';
    final outcome = controller.writeOutcome;
    if (outcome != null) {
      return switch (outcome.status) {
        WorkshopA7WriteStatus.succeeded => '软件结果已记录。可在“详情”中运行一次可选的 verify-app；'
            '物理结果仍需你观察手表。',
        WorkshopA7WriteStatus.failed => '未发生 Flash 写入；本版本仍保留终态记录，不自动重试。',
        WorkshopA7WriteStatus.outcomeUnknown =>
          '手表可能已被写入；不要重试，保留记录并人工检查手表。全局锁会保留为阻断。',
      };
    }
    if (attempt != null) {
      return attempt.malformed
          ? '该版本已有无法核对的写入记录，按未知/阻断处理；不提供重试。'
          : '该版本已有写入记录；为安全起见不提供重试或删除。';
    }
    if (ready) return null;
    if (inspection == null) {
      return controller.inspecting
          ? '正在检查构建产物；完成后才能写入。'
          : '尚未检查构建产物；点击“重新检查”后再写入。';
    }
    if (controller.error != null) return null;
    return '请先通过构建产物检查。';
  }

  String _statusLine(
    WorkshopA7DeploymentController controller,
    WorkshopA7Inspection? inspection,
    WorkshopA7Attempt? attempt,
    WorkshopA7WriteOutcome? outcome,
    bool active,
  ) {
    if (active) {
      if (controller.verifyPreparing || controller.verifying) {
        return 'verify-app 进行中';
      }
      if (controller.writeCommitted) return '写入已提交，正在启动进程';
      if (controller.writerRunning) return '正在写入手表';
      return '写入预检中';
    }
    if (outcome != null) {
      return switch (outcome.status) {
        WorkshopA7WriteStatus.succeeded => '写入完成：CLI 已确认 written:true',
        WorkshopA7WriteStatus.failed => '未写入：CLI 在写入前可靠停止',
        WorkshopA7WriteStatus.outcomeUnknown => '写入结果未知，禁止重试',
      };
    }
    if (attempt != null) {
      return attempt.malformed ? '写入记录无效，按未知/阻断处理' : '该版本已有写入记录，不能重写';
    }
    if (inspection == null) {
      return controller.inspecting ? '正在检查构建产物…' : '尚未检查构建产物';
    }
    if (inspection.isOfflineCliPass) return '构建检查通过';
    if (inspection.source == WorkshopA7InspectionSource.archiveChecked) {
      return '构建已保存到 Docker';
    }
    return '已恢复写入记录，不能重写';
  }

  String? _identityLine(
    WorkshopA7Inspection? inspection,
    WorkshopA7Attempt? attempt,
  ) {
    final plan = inspection?.plan;
    if (plan != null && attempt == null) {
      return 'App ${plan.appId} · 快照 ${plan.label}';
    }
    if (attempt != null) {
      final serial = attempt.serial;
      return '序列号 ${serial ?? '未知'} · 记录状态 ${attempt.status}';
    }
    return null;
  }

  String _progressText(WorkshopA7DeploymentController controller) {
    if (controller.verifyPreparing) {
      return controller.verifyCommitted
          ? 'verify-app 已提交；窗口关闭请求不会再中止本次验证。'
          : 'verify-app 预检中：尚未打开 COM 端口，也未访问设备。';
    }
    if (controller.verifying) {
      return 'verify-app 运行中（无自动重试、无超时取消）。';
    }
    if (controller.writeCommitted) {
      return '写入已提交，正在启动进程；此后窗口关闭请求不会再中止本次写入，'
          '也不提供取消。';
    }
    if (controller.writerRunning) {
      return '写入进程运行中（无超时、不提供取消）。'
          '关闭窗口不会取消它，也不代表它已经停止。';
    }
    return controller.usesUpdateProtocol
        ? '写入预检中：可能查询 USB 协议，但尚未请求进入 DFU 或写入。'
        : '写入预检中：尚未启动写入进程，也未接触硬件。'
            '窗口关闭会中止尚未提交的预检。';
  }

  String _outcomeHeadline(WorkshopA7WriteOutcome outcome) {
    return switch (outcome.status) {
      WorkshopA7WriteStatus.succeeded => '已写入。这是软件结果，不是物理按键或屏幕验收。',
      WorkshopA7WriteStatus.failed => '没有发生 Flash 写入；本版本仍保留终态记录，不自动重试。',
      WorkshopA7WriteStatus.outcomeUnknown =>
        '手表可能已经被写入。请勿重试或换构建重写；保留记录并人工检查手表。',
    };
  }

  Widget _details(
    BuildContext context,
    WorkshopA7DeploymentController controller,
    WorkshopA7Inspection? inspection,
    WorkshopA7Attempt? attempt,
    WorkshopA7WriteOutcome? outcome,
    WorkshopA7VerifyOutcome? verify,
  ) {
    final theme = Theme.of(context);
    final plan = inspection?.plan;
    final inspectionLabel = switch (inspection?.source) {
      WorkshopA7InspectionSource.offlineCliPass => '离线 CLI 检查通过（不探测设备）',
      WorkshopA7InspectionSource.archiveChecked => 'Docker 构建记录已通过校验',
      WorkshopA7InspectionSource.restoredAttempt => '已恢复写入记录',
      null => '',
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SizedBox(height: 8),
        const Divider(),
        if (inspection != null && plan != null) ...[
          Text('构建产物', style: theme.textTheme.titleSmall),
          const SizedBox(height: 4),
          SelectableText(
            '$inspectionLabel\n'
            'App ${plan.appId} · build ${plan.buildId}\n'
            'ELF SHA-256 ${plan.elfSha256}\n'
            'SDK ${plan.sdkImageId}\n'
            '布局 ${inspection.layout} · ${plan.payloadBytes}/${plan.capacityBytes} bytes\n'
            'export ${plan.exportPath}\n'
            '${inspection.offlineSummary}',
          ),
          const SizedBox(height: 10),
        ],
        if (attempt != null) ...[
          Text('写入记录', style: theme.textTheme.titleSmall),
          const SizedBox(height: 4),
          SelectableText(
            '${attempt.malformed ? '记录无效（按未知/阻断处理）' : '状态'}：${attempt.status}'
            '${attempt.serial == null ? '' : ' · 序列号 ${attempt.serial}'}'
            '${attempt.message == null ? '' : '\n${attempt.message}'}\n'
            '记录 ${attempt.recordPath}\n'
            'CLI 回执 ${attempt.receiptPath}',
          ),
          const SizedBox(height: 10),
        ],
        if (outcome != null) ...[
          Text('写入结果', style: theme.textTheme.titleSmall),
          const SizedBox(height: 4),
          SelectableText(_writeOutcomeText(outcome)),
          const SizedBox(height: 10),
        ],
        if (controller.canVerify) ...[
          Text('可选：自动化运行构建证明', style: theme.textTheme.titleSmall),
          const SizedBox(height: 4),
          const Text(
            '只有写入成功后，才可单独运行一次 verify-app。'
            '它会打开你指定的 COM 端口并匹配固定序列号；'
            '本面板不会自动探测或自动重试。这不是物理按键、屏幕或人工验收。',
          ),
          TextField(
            key: const Key('workshop-a7-verify-port'),
            controller: _port,
            enabled: widget.enabled,
            onChanged: (_) => setState(() {}),
            decoration: const InputDecoration(
              labelText: '应用 CDC 端口',
              hintText: 'COM7',
            ),
          ),
          const SizedBox(height: 8),
          Align(
            alignment: Alignment.centerLeft,
            child: OutlinedButton(
              key: const Key('workshop-a7-verify'),
              onPressed: !widget.enabled || controller.operationActive
                  ? null
                  : _confirmVerify,
              child: Text(
                controller.verifyInProgress
                    ? (controller.verifyPreparing ? 'verify 预检中…' : '验证中…')
                    : '运行一次 verify-app',
              ),
            ),
          ),
          const SizedBox(height: 10),
        ],
        if (verify != null) ...[
          SelectableText(verify.message),
          const SizedBox(height: 4),
          const Text('物理验收仍由你观察手表完成；本面板不声称已完成物理验收。'),
          const SizedBox(height: 10),
        ],
        Text('故障排查', style: theme.textTheme.titleSmall),
        const SizedBox(height: 4),
        SelectableText(
          '全局锁：${_lockPath(controller)}\n'
          '若结果未知或锁文件残留：不要自动删除；请人工监督确认手表状态后，'
          '再手动删除该锁文件。没有 UI 绕过。\n'
          '${controller.usesUpdateProtocol ? '工坊会自动进入 ROM DFU；' : 'ROM DFU 需要你手动进入；'}'
          '写入时不要打开其他烧录器、串口工具或设备探测。'
          '详见 sdk/workshop/README.md。',
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            OutlinedButton(
              key: const Key('workshop-a7-inspect'),
              onPressed: !widget.enabled || controller.operationActive
                  ? null
                  : _inspect,
              child: Text(controller.inspecting ? '检查中…' : '重新检查构建产物'),
            ),
          ],
        ),
      ],
    );
  }

  String _lockPath(WorkshopA7DeploymentController controller) {
    try {
      return controller.operationLockPath;
    } catch (_) {
      return '<无法确定全局锁路径>';
    }
  }

  String _writeOutcomeText(WorkshopA7WriteOutcome outcome) {
    final status = switch (outcome.status) {
      WorkshopA7WriteStatus.succeeded => '写入结果：CLI 返回 written:true',
      WorkshopA7WriteStatus.failed => '写入结果：可靠失败（未发生 Flash 写入）',
      WorkshopA7WriteStatus.outcomeUnknown => '写入结果：未知（不能视为安全失败）',
    };
    return '$status\n${outcome.message}'
        '${outcome.exitCode == null ? '' : '\nexit ${outcome.exitCode}'}'
        '${outcome.deploymentStatus == null ? '' : '\nCDC 返回：${outcome.deploymentStatus}'}'
        '\nCLI 回执：${outcome.receiptPath}'
        '\n这不是 App 运行证明，也不是物理验收。';
  }
}

class _VerifyConfirmationDialog extends StatelessWidget {
  const _VerifyConfirmationDialog({
    required this.plan,
    required this.attempt,
    required this.port,
  });

  final WorkshopA7Plan plan;
  final WorkshopA7Attempt attempt;
  final String port;

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: const Text('只运行一次 verify-app？'),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              SelectableText(
                '目标 $a7Target\n'
                '版本快照 ${plan.label}\n'
                'App ${plan.appId}\n'
                'build ${plan.buildId}\n'
                'ELF SHA-256 ${plan.elfSha256}\n'
                '计划摘要 ${plan.digest}\n'
                '序列号 ${attempt.serial ?? 'unknown'}\n'
                'COM $port\n'
                '写入记录 ${attempt.recordPath}',
              ),
              const SizedBox(height: 12),
              const Text(
                'verify-app 会打开你指定的 COM 端口，并匹配上面的固定序列号。'
                '它是自动化运行构建证明，不是物理按键或屏幕验收；'
                '不会写入、不会自动探测、不会自动重试。',
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          FilledButton(
            key: const Key('workshop-a7-verify-confirm'),
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('运行一次'),
          ),
        ],
      );
}
