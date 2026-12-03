import 'dart:async';
import 'dart:convert';
import 'dart:io' show Platform;
import 'dart:ui' as ui;
import 'dart:ui' show AppExitResponse;

import 'package:flutter/foundation.dart' show kDebugMode;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'local_sdk_preview_page.dart';
import 'local_sdk_workshop_runtime.dart';
import 'remote_workshop_runtime.dart';
import 'workshop_a7_deployment.dart';
import 'workshop_a7_deployment_panel.dart';
import 'workshop_android_local_update.dart';
import 'workshop_android_release_write.dart';
import 'workshop_android_usb_probe.dart';
import 'workshop_chat_pane.dart';
import 'workshop_chat_proposal.dart';
import 'workshop_join_payload.dart';
import 'workshop_join_scanner.dart';
import 'workshop_public_firmware_page.dart';
import 'windows_docker_readiness.dart';
import 'windows_lan_workshop.dart';
import 'workshop_opencode_pane.dart';
import '../../../core/scripts/workshop_client_identity.dart';
import '../../../core/scripts/workshop_script_link.dart';
import 'workshop_shared_author_page.dart';
import 'workshop_shared_device_client.dart';
import 'workshop_shared_device_executors.dart';
import 'workshop_shared_device_panel.dart';
import 'workshop_preview_feed.dart';
import 'workshop_watch_surface.dart';

typedef WorkshopModelPreviewBuilder = Widget Function(
    BuildContext context, WorkshopPreviewFeed feed);
typedef WorkshopA7ControllerFactory = WorkshopA7DeploymentController Function(
    WorkshopVersion version);

/// Creates the LAN runtime after the connect form validates its fields.
typedef WorkshopRemoteRuntimeFactory = WorkshopRuntime Function(
    Uri baseUri, String code);
typedef WorkshopJoinScanCallback = Future<String?> Function(
    BuildContext context);
typedef WorkshopA7PanelBuilder = Widget Function(
  BuildContext context,
  WorkshopA7DeploymentController controller,
  bool enabled,
);

class LocalSdkWorkshopPage extends StatefulWidget {
  const LocalSdkWorkshopPage({
    super.key,
    this.runtime,
    this.modelBuilder,
    this.a7ControllerFactory,
    this.a7PanelBuilder,
    this.a7DeploymentSupported,
    this.backendRequired,
    this.remoteRuntimeFactory,
    this.dockerReadinessProbe,
    this.showDockerReadiness,
    this.lanWorkshopController,
    this.joinScanner,
    this.openCodeDebugWebViewBuilder,
    this.sharedAuthorPageLoader,
    this.sharedAuthorRuntimeFactory,
    this.sharedDeviceApiFactory,
    this.sharedDevicePanelApiFactory,
    this.sharedDeviceExecutor,
  });

  @visibleForTesting
  final WorkshopRuntime? runtime;

  /// Replaces the local Windows Docker probe in tests only.
  @visibleForTesting
  final DockerReadinessProbe? dockerReadinessProbe;

  /// Shows the Docker readiness card without the production Windows gate.
  @visibleForTesting
  final bool? showDockerReadiness;

  /// Replaces the Windows LAN controller in tests only.
  @visibleForTesting
  final LanWorkshopController? lanWorkshopController;

  /// Replaces the camera scanner in tests only.
  @visibleForTesting
  final WorkshopJoinScanCallback? joinScanner;

  /// Overrides the platform gate in tests. Production phones require a
  /// backend; Windows uses the local WSL/Docker runtime.
  @visibleForTesting
  final bool? backendRequired;

  /// Replaces [RemoteWorkshopRuntime] in tests only.
  @visibleForTesting
  final WorkshopRemoteRuntimeFactory? remoteRuntimeFactory;

  /// Replaces the native WebView model surface in tests only.
  @visibleForTesting
  final WorkshopModelPreviewBuilder? modelBuilder;

  /// Replaces the native OpenCode WebView in tests only.
  @visibleForTesting
  final WorkshopOpenCodeDebugWebViewBuilder? openCodeDebugWebViewBuilder;

  /// Replaces the shared-page entry request in tests only.
  @visibleForTesting
  final LanAuthorWebPageLoader? sharedAuthorPageLoader;

  /// Replaces the shared page runtime in tests only.
  @visibleForTesting
  final WorkshopSharedAuthorRuntimeFactory? sharedAuthorRuntimeFactory;

  /// Replaces the shared device API in tests only.
  @visibleForTesting
  final WorkshopSharedDeviceApi Function(Uri api, String token)?
      sharedDeviceApiFactory;

  /// Replaces the panel API in tests only.
  @visibleForTesting
  final WorkshopSharedDevicePanelApi Function(Uri api, String token)?
      sharedDevicePanelApiFactory;

  /// Replaces the shared device executor in tests only.
  @visibleForTesting
  final WorkshopSharedDeviceExecutor? sharedDeviceExecutor;

  /// Creates the deployment controller in tests only.
  @visibleForTesting
  final WorkshopA7ControllerFactory? a7ControllerFactory;

  /// Replaces the deployment panel in tests only.
  @visibleForTesting
  final WorkshopA7PanelBuilder? a7PanelBuilder;

  /// Overrides the production Windows gate in tests only.
  @visibleForTesting
  final bool? a7DeploymentSupported;

  @override
  State<LocalSdkWorkshopPage> createState() => _LocalSdkWorkshopPageState();
}

class _LocalSdkWorkshopPageState extends State<LocalSdkWorkshopPage>
    with WidgetsBindingObserver {
  /// Width at which the preview and the editor can sit side by side.
  static const double _splitBreakpoint = 840;
  WorkshopRuntime? _runtime;
  bool _ownsRuntime = false;
  LanWorkshopController? _lan;
  late final bool _ownsLanController;
  final _backendAddress = TextEditingController();
  final _pairCode = TextEditingController();
  final _leftScroll = ScrollController();
  Uri? _remoteBaseUri;
  bool _connecting = false;
  bool _scanning = false;
  bool _manualJoinExpanded = false;
  String? _connectError;
  WorkshopAuthor? _author;
  Uri? _authorPage;
  bool _sharedWebAuthor = false;
  Uri? _embeddedAuthorApi;
  String? _embeddedAuthorToken;
  Uri? _embeddedAuthorPage;
  bool _embeddedWebOpen = false;
  String? _sharedEntryError;
  WorkshopSharedDeviceWorker? _sharedDeviceWorker;
  WorkshopSharedDeviceWorker? _retiringDeviceWorker;
  WorkshopSharedDevicePanelApi? _sharedDevicePanelApi;
  int _runtimeOwnershipEpoch = 0;
  Completer<bool>? _sharedFlashConfirmation;
  Uri? _sharedDeviceApi;
  String? _sharedDeviceToken;
  AndroidSharedDeviceExecutor? _sharedDeviceInspector;
  Timer? _authorPreviewPoll;
  bool _authorPreviewPolling = false;
  bool _authorPreviewConnecting = false;
  String? _authorPreviewId;
  String? _lastAuthorPreviewId;
  String? _authorPreviewAttemptedId;
  bool _authorPreviewDropped = false;
  bool _authorPreviewReconnecting = false;
  WorkshopPreview? _preview;
  WorkshopPreview? _candidate;
  WorkshopVersionHandle? _playing;
  WorkshopVersionHandle? _deployable;
  WorkshopA7DeploymentController? _deployment;
  final _feed = WorkshopPreviewFeed();
  Uint8List? get _frame => _feed.frame;
  // Narrow layouts show one pane at a time instead of squeezing the preview
  // and the OpenCode page into 120dp and 240dp columns.
  int _phonePane = 0;
  bool _working = false;
  bool _startingAuthor = false;
  String _authorStatus = '无需连接模型即可试玩和构建示例。';
  bool _authorLoadFailed = false;
  String _previewStatus = '尚未试玩';
  String _buildStatus = '尚未构建';
  bool _releaseBuilding = false;
  String? _releaseStatus;
  String? _releaseManifestSha256;
  WorkshopAndroidPrebuiltRelease? _releasePrebuilt;
  bool _freezeActive = false;
  WorkshopVersionHandle? _lastBuild;
  // Persisted successful A7 builds, newest first. A failed draft build is
  // reported in _buildStatus and never becomes an entry here.
  List<WorkshopSavedBuild> _savedBuilds = const [];
  bool _historyExpanded = false;
  bool _historyLoading = false;
  String? _historyError;
  // Published firmware versions from GitHub. Loading is lazy: the page opens
  // with the local preview, and the catalogue is fetched only when expanded.
  List<WorkshopFirmwareRelease> _firmwareReleases = const [];
  bool _firmwareExpanded = false;
  bool _firmwareLoading = false;
  bool _firmwareLoaded = false;
  String? _firmwareError;
  bool _firmwareBusy = false;
  String? _firmwareStatus;
  final _firmwareLocal = TextEditingController();
  String _firmwareLocalPath = '';
  static const String _firmwareRepo = 'cusrul/Crabit';
  WorkshopSavedBuild? _selectedSavedBuild;
  // The temporary stage restored by openBuild(). It is released only after
  // its preview has closed and no A7 operation is active.
  WorkshopVersionHandle? _ownedSavedVersion;
  // A failed draft build keeps the previous playable preview, but the stale
  // A7 action must wait for an explicit 构建历史 choice.
  bool _flashBlocked = false;
  // Any manual draft/use of the catalog invalidates a delayed initial load.
  int _interactionEpoch = 0;
  late final AppLifecycleListener _lifecycle;
  Future<void>? _authorOpening;
  Future<void>? _playback;
  Future<void>? _selection;
  Future<List<Map<String, String>>>? _authorOperation;
  WorkshopVersionHandle? _authorPreviewVersion;
  Future<bool>? _closing;
  bool _shutdownGate = false;
  bool _preparationConsented = false;
  bool get _available => mounted && _closing == null && !_shutdownGate;

  /// The local runtime shells into WSL/Docker on the same machine. Other
  /// platforms talk to the one development backend over the LAN instead.
  bool get _needsBackend => widget.backendRequired ?? !Platform.isWindows;

  bool get _dockerReadinessVisible =>
      widget.showDockerReadiness ?? (!_needsBackend && widget.runtime == null);

  bool get _canScanJoin => widget.joinScanner != null || Platform.isAndroid;

  WorkshopRuntime get _activeRuntime =>
      _runtime ?? (throw StateError('尚未连接工坊后端。'));

  bool get _deploymentSupported =>
      widget.a7DeploymentSupported ??
      (Platform.isWindows &&
          const bool.fromEnvironment('CRABIT_LOCAL_SDK_WORKSHOP'));

  bool get _deploymentOperationActive => _deployment?.operationActive ?? false;

  /// The opt-in Windows candidate keeps one loopback owner and one Windows
  /// stage. Manual preview, freeze, package and history from this page would
  /// otherwise read the separate WSL draft while the shared page edits the
  /// Windows stage, so this page never offers them in that mode.
  bool get _singleOwnerWorkspace => _lan?.singleOwner ?? false;

  bool get _remoteSharedWorkspace {
    final runtime = _runtime;
    return !_singleOwnerWorkspace &&
        _remoteBaseUri != null &&
        runtime is WorkshopAuthorWebCapability &&
        (runtime as WorkshopAuthorWebCapability).authorWebAvailable;
  }

  bool get _authoringAvailable {
    final runtime = _runtime;
    if (runtime is WorkshopAuthoringCapability) {
      return (runtime as WorkshopAuthoringCapability).authoringAvailable;
    }
    return true;
  }

  /// The accepted version is only deployable when the same build succeeded and
  /// its preview was accepted. A preview-only version never gets a panel.
  WorkshopVersion? get _deploymentVersion {
    if (_flashBlocked) return null;
    final controller = _deployment;
    if (controller == null) return null;
    final playing = _playing;
    if (playing == null) {
      return controller.operationActive ? controller.version : null;
    }
    final deployable = _deployable;
    if (playing is! WorkshopVersion ||
        deployable is! WorkshopVersion ||
        deployable.runtimeKey != playing.runtimeKey ||
        controller.version.runtimeKey != deployable.runtimeKey) {
      return null;
    }
    return deployable;
  }

  bool get _deploymentPanelEnabled =>
      _available && !_working && !_startingAuthor && !_freezeActive;

  bool get _workshopShutdownBlocked =>
      !_available ||
      _shutdownGate ||
      _working ||
      _releaseBuilding ||
      _firmwareBusy ||
      (_sharedDeviceWorker?.writeActive ?? false) ||
      _startingAuthor ||
      _freezeActive ||
      _deploymentOperationActive ||
      (_lan?.busy ?? false) ||
      _authorOperation != null ||
      _playback != null ||
      _selection != null ||
      _authorOpening != null;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _feed.showBlack();
    _runtime =
        widget.runtime ?? (_needsBackend ? null : LocalSdkWorkshopRuntime());
    final injectedLan = widget.lanWorkshopController;
    _ownsLanController = injectedLan == null;
    final runtime = _runtime;
    // Only the default local runtime owns the Windows-native launcher.  An
    // injected runtime (including test fakes) must opt in with an explicit
    // controller instead of having the page call through a fake.
    final ownerLauncher = workshopSingleOwnerEnabled &&
            widget.runtime == null &&
            runtime is LocalSdkWorkshopRuntime &&
            !_needsBackend
        ? runtime.singleOwnerLauncher
        : null;
    _lan = injectedLan ??
        (widget.runtime == null &&
                runtime is LocalSdkWorkshopRuntime &&
                !_needsBackend
            ? LanWorkshopController(
                launcher: runtime.lanWorkshopLauncher,
                ownerLauncher: ownerLauncher,
              )
            : null);
    _lifecycle = AppLifecycleListener(
      onExitRequested: () async {
        if (_deploymentOperationActive) {
          // A normal window-exit request while an operation is still in
          // preflight aborts that preflight through a distinct transient signal.
          // A writer/verify that has already started ignores it and is never
          // killed; returning cancel keeps the page and its terminal record.
          _deployment?.requestPreflightAbort();
          return AppExitResponse.cancel;
        }
        final awaitingKnownWork =
            _selection != null || _authorOperation != null || _playback != null;
        if ((_working && !awaitingKnownWork) ||
            _releaseBuilding ||
            _firmwareBusy ||
            (_sharedDeviceWorker?.writeActive ?? false) ||
            (_lan?.busy ?? false)) {
          // These are not awaited by _closeChildren; closing now could kill a
          // build or writer.  Freeze, preview and saved-build selection are
          // awaited instead of being rejected.
          return AppExitResponse.cancel;
        }
        final closed = await _closeWorkshop();
        return closed ? AppExitResponse.exit : AppExitResponse.cancel;
      },
    );
    if (_singleOwnerWorkspace &&
        widget.runtime == null &&
        _lan?.localApi != null) {
      // Reattach only an owner that is already running.  Entry must never
      // start Docker, a download or a new owner before the shared consent.
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) unawaited(_attachSharedEntry(openWeb: false));
      });
    }
    if (_runtime != null && !_singleOwnerWorkspace) {
      // A reopened workshop starts from the newest persisted successful build.
      // The epoch check inside prevents this delayed load from replacing a
      // draft build the user started while it was still running.
      //
      // The single-owner candidate shares its Windows stage with the author
      // page, so the WSL build history must not appear here or auto-play as if
      // it were the same draft.
      unawaited(_loadInitialBuild());
    }
  }

  Future<void> _loadInitialBuild() async {
    final runtime = _runtime;
    if (runtime == null) return;
    final epoch = _interactionEpoch;
    _historyLoading = true;
    try {
      await runtime.initialize();
      if (!mounted) return;
      final builds = await runtime.listBuilds();
      if (!mounted) return;
      setState(() {
        _savedBuilds = builds;
        _historyLoading = false;
        _historyError = null;
      });
      if (epoch != _interactionEpoch ||
          !_available ||
          builds.isEmpty ||
          _preview != null ||
          _candidate != null ||
          _playing != null ||
          _working ||
          _startingAuthor ||
          _freezeActive) {
        return;
      }
      await _selectSavedBuild(builds.first);
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _historyLoading = false;
        _historyError = '$error';
      });
    }
  }

  Future<void> _refreshSavedBuilds() async {
    final runtime = _runtime;
    if (runtime == null) return;
    try {
      final builds = await runtime.listBuilds();
      if (!mounted) return;
      setState(() {
        _savedBuilds = builds;
        _historyError = null;
      });
    } catch (error) {
      // A catalog refresh failure must not invalidate a build that the
      // runtime already verified and published.
      if (!mounted) return;
      setState(() => _historyError = '$error');
    }
  }

  Future<void> _loadFirmwareCatalog({bool force = false}) async {
    final runtime = _runtime;
    if (runtime == null || _firmwareLoading) return;
    if (!force && _firmwareReleases.isNotEmpty) return;
    setState(() {
      _firmwareLoading = true;
      _firmwareError = null;
    });
    try {
      if (runtime is! LocalSdkWorkshopRuntime) await runtime.initialize();
      final releases = await runtime.listFirmware(
        repo: _firmwareRepo,
        limit: 20,
        localPath: _firmwareLocalPath.isEmpty ? null : _firmwareLocalPath,
      );
      if (!mounted) return;
      setState(() {
        _firmwareReleases = releases;
        _firmwareLoading = false;
        _firmwareLoaded = true;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _firmwareLoading = false;
        _firmwareError = '$error';
      });
    }
  }

  /// Switch between the GitHub catalogue and one local release bundle.
  void _useFirmwareLocal() {
    final path = _firmwareLocal.text.trim();
    setState(() {
      _firmwareLocalPath = path;
      _firmwareReleases = const [];
      _firmwareLoaded = false;
      _firmwareError = null;
    });
    unawaited(_loadFirmwareCatalog(force: true));
  }

  /// Plain-language names for the artifact roles shown in the version card.
  String _artifactLabel(String role) => switch (role) {
        'app' => '主控 App',
        'bw16-main' => '蓝牙主程序',
        'bw16-extension' => '蓝牙扩展',
        'bw16-report' => '蓝牙校验报告',
        'bw16-inputs' => '蓝牙构建记录',
        _ => role,
      };

  String _describeFirmwareDevice(Map<String, dynamic> info) {
    final serial = info['serial'] ?? '未知序列号';
    switch (info['status']) {
      case 'ok':
        final legacy = info['scheme'] != 'a7';
        final build = info['build'];
        final buildText =
            build == null || build == 'unknown' ? '未提供版本号' : '$build';
        return '已连接手表 $serial · ${info['scheme']} · '
            '固件布局 ${info['layout_id']}'
            '${legacy ? '（旧布局，只能整板烧录）' : ''}\n'
            '当前版本：$buildText';
      case 'legacy':
        return '已连接手表 $serial：不是 A7 格式，读不到版本号';
      case 'version_unknown':
        return '已连接手表 $serial：旧版 A7，读不到版本号';
      case 'unreachable':
        return '没找到 Crabit 手表，请检查 USB 连接。${info['detail'] ?? ''}';
      default:
        return '读取手表信息失败。${info['detail'] ?? info['status']}';
    }
  }

  /// True when the installed firmware cannot take an A7 incremental update.
  bool _needsFullFlash(Map<String, dynamic> info) {
    if (info['status'] == 'legacy') return true;
    return info['status'] == 'ok' && info['scheme'] != 'a7';
  }

  Future<void> _probeFirmwareDevice({bool automatic = false}) async {
    if (_firmwareBusy) return;
    setState(() {
      _firmwareBusy = true;
      _firmwareStatus = '正在读取设备…';
    });
    try {
      final info = await _activeRuntime.probeFirmwareDevice();
      if (!mounted) return;
      setState(() {
        _firmwareStatus = _describeFirmwareDevice(info);
        _firmwareBusy = false;
      });
      if (_needsFullFlash(info)) {
        WorkshopFirmwareRelease? newest;
        for (final release in _firmwareReleases) {
          if (!release.legacy) {
            newest = release;
            break;
          }
        }
        await _handleLegacyFirmware(
          info,
          release: newest,
          automatic: automatic,
        );
      }
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _firmwareBusy = false;
        _firmwareStatus = '读取设备失败：$error';
      });
    }
  }

  /// A non-A7 watch cannot take an incremental update: offer the only safe
  /// path, a manual ROM-DFU whole-chip erase and write.
  Future<void> _handleLegacyFirmware(
    Map<String, dynamic> info, {
    WorkshopFirmwareRelease? release,
    Map<String, dynamic>? preparedImage,
    bool automatic = false,
  }) async {
    if (_working ||
        _startingAuthor ||
        _freezeActive ||
        _deploymentOperationActive) {
      return;
    }
    final serial = '${info['serial'] ?? ''}'.trim();
    setState(() {
      _firmwareBusy = true;
      _firmwareStatus = '这块表不是 A7 格式，正在准备整板烧录…';
    });
    Map<String, dynamic> image;
    if (preparedImage != null) {
      image = preparedImage;
    } else {
      try {
        image = await _activeRuntime.fullFlashImage(
          repo: _firmwareRepo,
          tag: release?.tag,
          localPath: _firmwareLocalPath.isEmpty ? null : _firmwareLocalPath,
          serial: serial,
        );
      } catch (error) {
        if (!mounted) return;
        setState(() {
          _firmwareBusy = false;
          _firmwareStatus = '无法准备整板烧录：$error';
        });
        return;
      }
    }
    if (!mounted) return;
    setState(() => _firmwareBusy = false);
    final flashedAt = image['last_flashed_at'];
    if (automatic && image['available'] == true && flashedAt != null) {
      setState(() {
        _firmwareStatus = '这块表是旧布局；本机已在 $flashedAt 整板烧录过同一镜像。\n'
            '需要重刷时点「检查手表连接」。';
      });
      return;
    }
    if (image['available'] != true || serial.isEmpty) {
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('这块表需要整板烧录'),
          content: Text(
            serial.isEmpty
                ? '读取不到这块表的 USB 序列号，不能安全写入。请重新插线后再检查。'
                : '${image['detail'] ?? '当前没有可用的整机镜像。'}\n'
                    '请先在固件库加载一个带整机镜像的版本，或准备好本机整机镜像。',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.of(context).pop(),
              child: const Text('知道了'),
            ),
          ],
        ),
      );
      return;
    }
    final sha256 = '${image['sha256']}';
    final label = '${image['label'] ?? image['source']}';
    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (context) => AlertDialog(
        title: const Text('这块表需要手动进入 DFU 后整板重刷'),
        content: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              Text('手表 $serial 的固件不是 A7 格式，不能只更新应用。'),
              const SizedBox(height: 10),
              const Text(
                '整板烧录会清空手表里的设置、存储和旧固件，'
                '然后写入一份完整镜像。这一步不能撤销。',
              ),
              const SizedBox(height: 12),
              const Text('请先让手表进入 DFU（刷机模式）：'),
              const SizedBox(height: 4),
              const Text('1. 拔掉手表的 USB 线。'),
              const Text('2. 按住手表的 DFU/BOOT 键；没有按键的板子按维修说明短接 BOOT0。'),
              const Text('3. 保持按住，重新插上 USB。'),
              const Text('4. 电脑出现 STM32 DFU 设备后松手。'),
              const SizedBox(height: 12),
              const Text('然后点下面的按钮。程序会等待 DFU 出现，核对序列号；'
                  '只写这一块表，不会自动重试。'),
              const SizedBox(height: 12),
              Text('镜像：$label'),
              if (image['source'] == 'first-flash')
                const Text(
                  '注意：这是本机 first-flash 整机镜像（旧布局），'
                  '整板烧录会恢复/重置旧表，但不会把表升级成 A7。',
                )
              else if (image['source'] == 'a7-first-flash')
                const Text(
                  '注意：这是本机 A7 整机镜像。刷完这块表就是 A7 格式，'
                  '之后可以直接用工坊增量烧录。',
                ),
              SelectableText(
                'SHA-256：$sha256',
                style: Theme.of(context).textTheme.bodySmall,
              ),
              if (flashedAt != null) ...[
                const SizedBox(height: 8),
                Text('本机已在 $flashedAt 用同一镜像整板烧录过这块表。'),
              ],
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: Text(
              flashedAt == null ? '我已进入 DFU，开始整板烧录' : '仍然重新整板烧录',
            ),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    setState(() {
      _firmwareBusy = true;
      _firmwareStatus = '正在等待手表进入 DFU…（最长 3 分钟，请勿拔线）';
    });
    try {
      final result = await _activeRuntime.flashFirmwareFullDfu(
        repo: _firmwareRepo,
        serial: serial,
        sha256: sha256,
        tag: release?.tag,
        localPath: _firmwareLocalPath.isEmpty ? null : _firmwareLocalPath,
      );
      String readback;
      try {
        readback = _describeFirmwareDevice(
          await _activeRuntime.probeFirmwareDevice(),
        );
      } catch (error) {
        readback = '整板烧录已完成，但暂时读不到手表信息：$error';
      }
      if (!mounted) return;
      setState(() {
        _firmwareBusy = false;
        _firmwareStatus = '整板烧录完成：$label。\n'
            '回执：${result['receipt']}\n'
            '$readback';
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _firmwareBusy = false;
        _firmwareStatus = '整板烧录失败：$error\n'
            '手表可能停在 DFU 或半完成状态。不要反复重试；先看回执，'
            '再确认手表是否还枚举为 DFU。';
      });
    }
  }

  /// One release, one confirmation: the plan decides which writers run.
  Future<void> _flashFirmwareRelease(WorkshopFirmwareRelease release) async {
    if (_firmwareBusy ||
        _working ||
        _startingAuthor ||
        _freezeActive ||
        _deploymentOperationActive) {
      return;
    }
    setState(() {
      _firmwareBusy = true;
      _firmwareStatus = '正在检查手表连接，准备烧录步骤…';
    });
    try {
      final plan = await _activeRuntime.planFirmware(
        repo: _firmwareRepo,
        tag: release.tag,
        localPath: _firmwareLocalPath.isEmpty ? null : _firmwareLocalPath,
      );
      if (!mounted) return;
      if (plan['needs_full_flash'] == true) {
        setState(() => _firmwareBusy = false);
        final device = plan['device'] is Map
            ? Map<String, dynamic>.from(plan['device'] as Map)
            : <String, dynamic>{};
        Map<String, dynamic>? prepared;
        if (plan['full_image'] is Map) {
          prepared = Map<String, dynamic>.from(plan['full_image'] as Map);
          final receipt = plan['full_flash_receipt'];
          if (receipt is Map) {
            prepared['last_flashed_at'] = receipt['written_at'];
          }
        }
        await _handleLegacyFirmware(
          device,
          release: release,
          preparedImage: prepared,
        );
        return;
      }
      if (plan['ok'] != true) {
        setState(() {
          _firmwareBusy = false;
          _firmwareStatus = '不写入：${plan['blocked'] ?? '计划不可用'}';
        });
        return;
      }
      final allSteps = [
        for (final step in (plan['steps'] as List? ?? const []))
          if (step is Map) step,
      ];
      final steps = [
        for (final step in allSteps)
          if (step['action'] == 'write') step,
      ];
      final skippedBw16 = [
        for (final step in allSteps)
          if (step['action'] == 'skip' && step['role'] == 'bw16') step,
      ];
      if (steps.isEmpty && skippedBw16.isEmpty) {
        setState(() {
          _firmwareBusy = false;
          _firmwareStatus = plan['up_to_date'] == true
              ? '这个版本和手表上的一样：主控 App 和蓝牙芯片都不需要重写。'
              : '这个版本没有可写入的产物。';
        });
        return;
      }
      final manifestSha256 = _requireFirmwareManifestSha256(
        plan['manifest_sha256'],
      );
      final device = plan['device'] is Map ? plan['device'] as Map : const {};
      final schemeText = device['scheme'] ?? '未知';
      final layoutText = device['layout_id'] ?? '?';
      final deviceSummary = '手表：${device['serial'] ?? '未知'}'
          '（${device['status'] == 'version_unknown' ? '旧版 A7，读不到版本号' : '$schemeText · 固件布局 $layoutText'}）\n'
          '当前版本：${device['build'] ?? '未知'}';
      final warnings = [
        for (final warning in (plan['warnings'] as List? ?? const []))
          '$warning',
      ];
      // Rewriting a pair whose local receipt already matches is only useful
      // after a bad flash or a watch swap, so it stays opt-in.
      final forceFillable =
          skippedBw16.isNotEmpty && skippedBw16.first['loader_error'] == null;
      var forceBw16 = false;
      final confirmed = await showDialog<bool>(
        context: context,
        barrierDismissible: false,
        builder: (context) => StatefulBuilder(
          builder: (context, setDialogState) {
            final planned = [
              ...steps,
              if (forceBw16) ...skippedBw16,
            ];
            return AlertDialog(
              title: Text(
                planned.isEmpty
                    ? '手表已是最新 · ${release.version}'
                    : '烧录到手表 · ${release.version}',
              ),
              content: SingleChildScrollView(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(deviceSummary),
                    const SizedBox(height: 6),
                    const Text('版本清单 SHA-256（规范化）：'),
                    SelectableText(
                      manifestSha256,
                      key: const Key('workshop-firmware-manifest-sha256'),
                    ),
                    const SizedBox(height: 12),
                    if (planned.isEmpty)
                      const Text('手表上已经是这个版本，不需要写入。')
                    else ...[
                      const Text('将按顺序写入：'),
                      const SizedBox(height: 6),
                      for (var i = 0; i < planned.length; i++)
                        Padding(
                          padding: const EdgeInsets.only(bottom: 6),
                          child: Text(
                            planned[i]['role'] == 'app'
                                ? '${i + 1}. 主控 App（${planned[i]['app_id'] ?? ''}）：'
                                    '只替换 App，启动区、身份页、存储和设置都不动'
                                : '${i + 1}. 蓝牙芯片（BW16）：整套写入主程序和扩展区，'
                                    '中途不能拔 USB',
                          ),
                        ),
                    ],
                    for (final step in allSteps)
                      if (step['action'] == 'skip' &&
                          !(forceBw16 && step['role'] == 'bw16'))
                        Padding(
                          padding: const EdgeInsets.only(top: 2),
                          child: Text(
                            step['role'] == 'bw16'
                                ? '蓝牙芯片：${step['reason']}'
                                : '主控 App：${step['reason']}',
                          ),
                        ),
                    if (skippedBw16.isNotEmpty) ...[
                      const SizedBox(height: 4),
                      CheckboxListTile(
                        key: const Key('workshop-force-bw16'),
                        value: forceBw16,
                        dense: true,
                        contentPadding: EdgeInsets.zero,
                        controlAffinity: ListTileControlAffinity.leading,
                        onChanged: forceFillable
                            ? (value) => setDialogState(
                                  () => forceBw16 = value ?? false,
                                )
                            : null,
                        title: const Text('仍然重写蓝牙芯片'),
                        subtitle: const Text(
                          '只有上次写入后蓝牙异常，或换过手表时才需要。',
                        ),
                      ),
                      if (skippedBw16.first['loader_error'] case final error?)
                        Text(
                          '现在不能重写：$error',
                          style:
                              Theme.of(context).textTheme.bodySmall?.copyWith(
                                    color: Theme.of(context).colorScheme.error,
                                  ),
                        ),
                    ],
                    const SizedBox(height: 6),
                    const Text('写入过程中请不要拔线，也不要关闭这个窗口。'),
                    if (warnings.isNotEmpty) ...[
                      const SizedBox(height: 6),
                      for (final warning in warnings) Text('注意：$warning'),
                    ],
                  ],
                ),
              ),
              actions: [
                TextButton(
                  onPressed: () => Navigator.of(context).pop(false),
                  child: const Text('取消'),
                ),
                FilledButton(
                  onPressed: planned.isEmpty
                      ? null
                      : () => Navigator.of(context).pop(true),
                  child: const Text('开始烧录'),
                ),
              ],
            );
          },
        ),
      );
      if (confirmed != true || !mounted) {
        setState(() => _firmwareBusy = false);
        return;
      }
      final runSteps = [
        ...steps,
        if (forceBw16) ...skippedBw16,
      ];
      final receipts = await _writeFirmwarePlan(
        tag: release.tag,
        steps: runSteps,
        localPath: _firmwareLocalPath,
        serial: device['serial'],
        manifestSha256: manifestSha256,
      );
      final after = await _activeRuntime.probeFirmwareDevice();
      if (!mounted) return;
      final skippedNote = [
        for (final step in allSteps)
          if (step['action'] == 'skip' &&
              !(forceBw16 && step['role'] == 'bw16'))
            step['role'] == 'bw16' ? '蓝牙芯片没有重写（已是最新）。' : '主控 App 没有重写（已是最新）。',
      ];
      setState(() {
        _firmwareBusy = false;
        _firmwareStatus = '烧录完成：${release.version}。\n'
            '${skippedNote.isEmpty ? '' : '${skippedNote.join('\n')}\n'}'
            '回执：${receipts.join('；')}\n'
            '${_describeFirmwareDevice(after)}';
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _firmwareBusy = false;
        _firmwareStatus = '烧录失败：$error';
      });
    }
  }

  String _requireFirmwareManifestSha256(Object? value) {
    if (value is! String ||
        value.length != 64 ||
        !RegExp(r'^[0-9a-f]{64}$').hasMatch(value)) {
      throw StateError('写入计划中的版本清单摘要无效，不能烧录。');
    }
    return value;
  }

  /// Stage and write the selected plan steps in order; shared by the button
  /// and the OpenCode `flash` tool.
  Future<List<String>> _writeFirmwarePlan({
    required String tag,
    required List<Map<dynamic, dynamic>> steps,
    required String localPath,
    required Object? serial,
    required Object? manifestSha256,
  }) async {
    if (serial is! String ||
        serial.length != 12 ||
        !RegExp(r'^[0-9A-F]{12}$').hasMatch(serial)) {
      throw StateError('写入计划中的手表身份无效，不能烧录。');
    }
    final expectedManifestSha256 = _requireFirmwareManifestSha256(manifestSha256);
    final stages = <MapEntry<String, String>>[];
    for (final step in steps) {
      final role = step['role'];
      if (role != 'app' && role != 'bw16') continue;
      setState(() => _firmwareStatus =
          role == 'app' ? '正在准备并校验主控 App…' : '正在准备并校验蓝牙固件…');
      final staged = await _activeRuntime.stageFirmware(
        repo: _firmwareRepo,
        tag: tag,
        role: role as String,
        localPath: localPath.isEmpty ? null : localPath,
        expectedManifestSha256: expectedManifestSha256,
      );
      final stage = staged['stage'];
      if (stage is! String) throw StateError('暂存目录无效。');
      stages.add(MapEntry(role, stage));
      if (!mounted) return [];
    }
    final receipts = <String>[];
    for (final entry in stages) {
      if (entry.key == 'app') {
        setState(() => _firmwareStatus = '正在写入主控 App…');
        final result = await _activeRuntime.flashFirmwareA7(
          stage: entry.value,
          expectedSerial: serial,
        );
        receipts.add('App ${result['receipt']}');
      } else if (entry.key == 'bw16') {
        setState(
          () => _firmwareStatus = '正在写入蓝牙芯片（需要几分钟，请勿断开 USB）…',
        );
        final result = await _activeRuntime.flashFirmwareBw16(
          stage: entry.value,
          expectedSerial: serial,
        );
        receipts.add('BW16 ${result['receipt']}');
      }
      if (!mounted) return receipts;
    }
    return receipts;
  }

  /// OpenCode-facing release write: plan first, then only the steps that
  /// differ. A blocked plan writes nothing and is returned as text.
  Future<List<Map<String, String>>> _flashReleaseForTool(
    Map<String, dynamic> args,
  ) async {
    Map<String, String> text(String value) => {'type': 'text', 'text': value};
    final tag = (args['tag'] is String ? args['tag'] as String : '').trim();
    if (tag.isEmpty || tag.length > 128) {
      throw StateError('flash 需要 1–128 字符的 release tag。');
    }
    final localArg =
        (args['local_dir'] is String ? args['local_dir'] as String : '').trim();
    final loaded = _firmwareLocalPath.trim();
    final localPath = localArg.isNotEmpty
        ? localArg
        : (tag.startsWith('local-') ? loaded : '');
    if (tag.startsWith('local-') && localPath.isEmpty) {
      throw StateError('本地版本需要 local_dir，或先在固件库里加载该目录。');
    }
    setState(() {
      _firmwareExpanded = true;
      _firmwareBusy = true;
      _firmwareStatus = 'OpenCode：检查 $tag 的写入计划…';
    });
    try {
      final plan = await _activeRuntime.planFirmware(
        repo: _firmwareRepo,
        tag: tag,
        localPath: localPath.isEmpty ? null : localPath,
      );
      if (!_available) throw StateError('工坊已关闭。');
      final device = plan['device'] is Map ? plan['device'] as Map : const {};
      if (plan['needs_full_flash'] == true) {
        const note = '这块表不是 A7 格式，不能由 OpenCode 直接写入；'
            '请在 Windows 工坊点“检查手表连接”，按弹窗提示手动进入 DFU 后整板烧录。';
        setState(() => _firmwareStatus = 'OpenCode 没有写入：$note');
        return [text('没有写入：$note')];
      }
      if (plan['ok'] != true) {
        final blocked = '${plan['blocked'] ?? '计划不可用'}';
        setState(() => _firmwareStatus = 'OpenCode 没有写入：$blocked');
        return [text('没有写入：$blocked')];
      }
      final steps = [
        for (final step in (plan['steps'] as List? ?? const []))
          if (step is Map && step['action'] == 'write') step,
      ];
      if (steps.isEmpty) {
        final note =
            plan['up_to_date'] == true ? '手表已经是这个版本，不需要写入。' : '这个版本没有可写入的产物。';
        setState(() => _firmwareStatus = 'OpenCode：$note');
        return [
          text(note),
          text(_describeFirmwareDevice(Map<String, dynamic>.from(device))),
        ];
      }
      final receipts = await _writeFirmwarePlan(
        tag: tag,
        steps: steps,
        localPath: localPath,
        serial: device['serial'],
        manifestSha256: plan['manifest_sha256'],
      );
      final after = await _activeRuntime.probeFirmwareDevice();
      if (!_available) throw StateError('工坊已关闭。');
      final skipped = [
        for (final step in (plan['steps'] as List? ?? const []))
          if (step is Map && step['action'] == 'skip')
            step['role'] == 'bw16' ? '蓝牙芯片没有重写（已是最新）。' : '主控 App 没有重写（已是最新）。',
      ];
      final readback = _describeFirmwareDevice(after);
      setState(() {
        _firmwareStatus = 'OpenCode 烧录完成：$tag。\n'
            '${skipped.isEmpty ? '' : '${skipped.join('\n')}\n'}'
            '回执：${receipts.join('；')}\n'
            '$readback';
      });
      return [
        text('已写入 $tag：${steps.length} 个步骤。'),
        if (skipped.isNotEmpty) text(skipped.join('\n')),
        for (final receipt in receipts) text(receipt),
        text('回读：$readback'),
      ];
    } catch (error) {
      if (_available) {
        setState(() => _firmwareStatus = 'OpenCode 烧录失败：$error');
      }
      rethrow;
    } finally {
      if (_available) {
        setState(() => _firmwareBusy = false);
      } else {
        _firmwareBusy = false;
      }
    }
  }

  Future<void> _selectSavedBuild(WorkshopSavedBuild build) async {
    if (!_available ||
        _working ||
        _startingAuthor ||
        _deploymentOperationActive) {
      return;
    }
    if (_selectedSavedBuild?.id == build.id &&
        _preview != null &&
        _playing != null) {
      if (_flashBlocked) {
        // The user explicitly chose history after a failed draft build.
        // The immutable snapshot is already live; just re-enable its panel.
        setState(() {
          _flashBlocked = false;
          _previewStatus = '${_playing!.label}：已按预览记录重新确认';
        });
      }
      return;
    }
    final epoch = ++_interactionEpoch;
    final selection = _selection = _restoreSavedBuild(build, epoch);
    try {
      await selection;
    } finally {
      if (identical(_selection, selection)) _selection = null;
    }
  }

  Future<void> _restoreSavedBuild(
    WorkshopSavedBuild build,
    int epoch,
  ) async {
    final previousSavedVersion = _ownedSavedVersion;
    WorkshopVersionHandle? version;
    WorkshopPreview? incoming;
    Uint8List? firstFrame;
    var releaseNewVersion = false;
    setState(() {
      _working = true;
      _authorPreviewDropped = false;
      _previewStatus =
          '${build.appId} · ${_shortDigest(build.digest)}：正在恢复已保存构建…';
      _buildStatus = '已载入保存的成功版本（不会重新编译）';
    });
    try {
      final restored = await _activeRuntime.openBuild(build);
      version = restored;
      if (!_available || epoch != _interactionEpoch) {
        releaseNewVersion = true;
        return;
      }
      setState(() => _previewStatus = '${restored.label}：启动预览…');
      final preview = incoming = await _startPreview(
        restored,
        (frame) => firstFrame = frame,
      );
      if (!_available || epoch != _interactionEpoch) {
        releaseNewVersion = true;
        return;
      }
      if (preview == null || !identical(_candidate, preview)) {
        if (preview == null && _preview != null && mounted) {
          // The old preview survives, but it is not the release the user
          // selected; do not leave its flash action implicitly armed.
          setState(() => _flashBlocked = true);
        }
        releaseNewVersion = true;
        return;
      }
      final previous = _preview;
      final previousDeployment = _deployment;
      final nextDeployment = _deploymentControllerFor(restored);
      final frame = firstFrame;
      setState(() {
        _candidate = null;
        _preview = preview;
        _playing = restored;
        _deployable = restored;
        _deployment = nextDeployment;
        _ownedSavedVersion = restored;
        _selectedSavedBuild = build;
        _flashBlocked = false;
        _lastBuild = restored;
        _previewStatus = '${restored.label}：已恢复保存的成功构建';
        _buildStatus = '${build.appId} · 已保存版本 · 未重新编译';
        if (frame == null) {
          _feed.clear();
          _feed.showBlack();
        } else {
          _feed.accept(preview, frame);
        }
      });
      if (previous != null) await _settle(previous.close);
      if (previousSavedVersion != null &&
          previousSavedVersion.runtimeKey != restored.runtimeKey) {
        await _releaseSavedVersion(
          previousSavedVersion,
          deployment: previousDeployment,
        );
      }
      if (previousDeployment != null &&
          !identical(previousDeployment, nextDeployment)) {
        previousDeployment.removeListener(_deploymentChanged);
        previousDeployment.dispose();
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          // The previous preview is still live, but it is not what the user
          // just selected. Require a new explicit choice before flashing it.
          _flashBlocked = _preview != null;
          _previewStatus =
              '${build.appId} · ${_shortDigest(build.digest)}：恢复已保存构建失败：$error';
        });
      }
      releaseNewVersion = true;
    } finally {
      if (incoming != null && !identical(_preview, incoming)) {
        if (identical(_candidate, incoming)) _candidate = null;
        await _settle(incoming.close);
      }
      if (releaseNewVersion && version != null) {
        await _releaseSavedVersion(version);
      }
      if (mounted) setState(() => _working = false);
    }
  }

  /// A frozen or restored stage is temporary. Release only after
  /// its preview was closed and when no A7 operation is active.
  Future<void> _releaseSavedVersion(
    WorkshopVersionHandle version, {
    WorkshopA7DeploymentController? deployment,
  }) async {
    final controller = deployment ?? _deployment;
    if (controller != null && controller.operationActive) return;
    try {
      await _activeRuntime.releaseVersion(version);
      if (_ownedSavedVersion?.runtimeKey == version.runtimeKey) {
        _ownedSavedVersion = null;
      }
    } catch (error) {
      debugPrint('App Workshop: saved build cleanup did not complete: $error');
    }
  }

  String _shortDigest(String digest) =>
      digest.length <= 12 ? digest : digest.substring(0, 12);

  String _formatBuiltAt(DateTime builtAt) {
    final local = builtAt.toLocal();
    String two(int value) => value.toString().padLeft(2, '0');
    return '${local.year}-${two(local.month)}-${two(local.day)} '
        '${two(local.hour)}:${two(local.minute)}';
  }

  Future<void> _openAuthor() async {
    if (!_available ||
        _startingAuthor ||
        _working ||
        _author != null ||
        _deploymentOperationActive) {
      return;
    }
    final lan = _lan;
    if (lan != null && lan.singleOwner) {
      await _openSingleOwnerDesktopAuthor();
      return;
    }
    if (lan != null && lan.authorWebAvailable) {
      await _openSharedDesktopAuthor(lan);
      return;
    }
    final opening = _authorOpening = _startAuthor();
    try {
      await opening;
    } finally {
      if (identical(_authorOpening, opening)) _authorOpening = null;
    }
  }

  Future<void> _openSharedChat() async {
    if (!_available ||
        _startingAuthor ||
        _freezeActive ||
        _deploymentOperationActive) {
      return;
    }
    if (_author is WorkshopAuthorWebSession) {
      setState(() => _phonePane = 1);
      return;
    }
    await _openAuthor();
    if (mounted && _author is WorkshopAuthorWebSession) {
      setState(() => _phonePane = 1);
    }
  }

  Future<void> _openSingleOwnerDesktopAuthor() {
    return _attachSharedEntry(openWeb: true);
  }

  Future<bool> _ensureWorkshopConsent(String action) async {
    if (_preparationConsented) return true;
    if (!mounted) return false;
    final accepted = await showWorkshopPreparationConsent(context, action);
    if (accepted && mounted) _preparationConsented = true;
    return accepted;
  }

  /// Attaches the one owner and keeps the shared page mounted so its preview
  /// stays on the left even while the OpenCode WebView is closed.
  Future<void> _attachSharedEntry({required bool openWeb}) async {
    if (_startingAuthor || !_available || _deploymentOperationActive) return;
    final lan = _lan;
    if (lan == null) return;
    final attached = _embeddedAuthorApi != null && _embeddedAuthorToken != null;
    if (attached && !openWeb) return;
    setState(() {
      _startingAuthor = true;
      _sharedEntryError = null;
    });
    try {
      Uri? freshApi;
      String? freshToken;
      if (!attached) {
        if (lan.localApi == null) {
          if (!await _ensureWorkshopConsent(
            '启动本机工坊服务；首次进入创作时会按固定版本准备镜像。',
          )) {
            return;
          }
          if (!_available) return;
        }
        await lan.ensureOwner();
        if (!mounted) return;
        freshApi = lan.localApi ?? lan.api;
        freshToken = lan.localToken ?? lan.token;
        if (freshApi == null || freshToken == null) {
          throw StateError('本机工坊还没有启动完成。');
        }
        if (!_startSharedDeviceWorker(freshApi, freshToken)) return;
      }
      if (!openWeb) {
        setState(() {
          _embeddedAuthorApi = freshApi;
          _embeddedAuthorToken = freshToken;
          _embeddedAuthorPage = null;
          _embeddedWebOpen = false;
        });
        return;
      }
      // The authoring link is single-use and expires after a minute, so fetch
      // a fresh one every time the WebView is about to appear.
      final page = await requestLanWorkshopAuthorPage(
        lan,
        pageLoader: widget.sharedAuthorPageLoader,
      );
      if (!mounted) return;
      setState(() {
        if (freshApi != null) _embeddedAuthorApi = freshApi;
        if (freshToken != null) _embeddedAuthorToken = freshToken;
        _embeddedAuthorPage = page;
        _embeddedWebOpen = true;
      });
    } catch (error) {
      if (mounted) {
        setState(() {
          _sharedEntryError = '$error';
          _embeddedWebOpen = false;
          _embeddedAuthorPage = null;
        });
      }
    } finally {
      if (mounted) setState(() => _startingAuthor = false);
    }
  }

  static void _disposeRuntime(WorkshopRuntime runtime) {
    if (runtime is WorkshopRuntimeResource) {
      (runtime as WorkshopRuntimeResource).dispose();
    }
  }

  void _releaseOwnedRuntime() {
    if (!_ownsRuntime) return;
    final runtime = _runtime;
    final epoch = ++_runtimeOwnershipEpoch;
    _ownsRuntime = false;
    if (runtime == null) return;
    final worker = _sharedDeviceWorker ?? _retiringDeviceWorker;
    if (worker != null && worker.writeActive) {
      unawaited(worker.finished.then((_) {
        if (epoch == _runtimeOwnershipEpoch || !identical(runtime, _runtime)) {
          _disposeRuntime(runtime);
        }
      }));
      return;
    }
    _disposeRuntime(runtime);
  }

  WorkshopSharedDevicePanelApi _newPanelApi(Uri api, String token) =>
      widget.sharedDevicePanelApiFactory?.call(api, token) ??
      RemoteSharedDevicePanelApi(RemoteSharedDeviceApi(api, token));

  bool get _panelApiAllowed =>
      widget.sharedDevicePanelApiFactory != null ||
      widget.sharedDeviceApiFactory == null;

  void _cancelSharedFlashConfirmation() {
    final confirmation = _sharedFlashConfirmation;
    _sharedFlashConfirmation = null;
    if (confirmation != null && !confirmation.isCompleted) {
      confirmation.complete(false);
    }
  }

  void _stopSharedDeviceWorker() {
    _cancelSharedFlashConfirmation();
    final worker = _sharedDeviceWorker;
    if (worker != null) _retiringDeviceWorker = worker;
    worker?.close();
    _sharedDeviceWorker = null;
    final panel = _sharedDevicePanelApi;
    _sharedDevicePanelApi = null;
    panel?.dispose();
    _sharedDeviceApi = null;
    _sharedDeviceToken = null;
    WorkshopScriptLink.instance.clear();
  }

  bool _startSharedDeviceWorker(Uri api, String token) {
    final existing = _sharedDeviceWorker;
    if (existing != null &&
        _sharedDeviceApi == api &&
        _sharedDeviceToken == token) {
      if (_sharedDevicePanelApi == null && _panelApiAllowed) {
        setState(() {
          _sharedDevicePanelApi = _newPanelApi(api, token);
        });
      }
      unawaited(WorkshopScriptLink.instance.configure(api, token));
      if (!existing.started) {
        _startWorker(existing);
      }
      return true;
    }
    if (existing != null && existing.writeActive) {
      setState(() {
        _sharedEntryError = '共享写入进行中，暂不切换设备客户端。';
      });
      return false;
    }
    _stopSharedDeviceWorker();
    unawaited(WorkshopScriptLink.instance.configure(api, token));
    final WorkshopSharedDeviceExecutor? executor;
    if (widget.sharedDeviceExecutor != null) {
      executor = widget.sharedDeviceExecutor;
    } else if (Platform.isAndroid) {
      final android = AndroidSharedDeviceExecutor();
      executor = android;
      _sharedDeviceInspector = android;
    } else if (Platform.isWindows) {
      _sharedDeviceInspector = null;
      final runtime = _runtime;
      executor = WindowsSharedDeviceExecutor(
        runtime: runtime is LocalSdkWorkshopRuntime ? runtime : null,
      );
    } else {
      executor = null;
    }
    if (executor == null) return true;
    final clientApi = widget.sharedDeviceApiFactory?.call(api, token) ??
        RemoteSharedDeviceApi(api, token);
    final clientId = workshopProcessDeviceClientId();
    final worker = WorkshopSharedDeviceWorker(
      api: clientApi,
      executor: executor,
      clientId: clientId,
      clientName: workshopClientName(clientId, executor.platform),
      credentialNamespace: '$api|$token',
      onClientId: (value) {
        setWorkshopProcessDeviceClientId(value);
        if (mounted) setState(() {});
      },
      confirmFlash: _confirmSharedFlash,
      onChanged: () {
        if (mounted) setState(() {});
      },
    );
    setState(() {
      if (_panelApiAllowed) {
        _sharedDevicePanelApi = _newPanelApi(api, token);
      }
      _sharedDeviceApi = api;
      _sharedDeviceToken = token;
      _sharedDeviceWorker = worker;
    });
    _startWorker(worker);
    return true;
  }

  void _startWorker(WorkshopSharedDeviceWorker worker) {
    unawaited(
      worker.start().catchError((Object error) {
        if (mounted) setState(() => _sharedEntryError = '共享设备客户端未连接：$error');
      }),
    );
  }

  Future<bool> _confirmSharedFlash(WorkshopFlashPrompt prompt) async {
    if (!mounted) return false;
    final confirmation = Completer<bool>();
    _sharedFlashConfirmation = confirmation;
    try {
      final value = await Future.any<bool?>([
        showDialog<bool>(
          context: context,
          barrierDismissible: false,
          builder: (context) => AlertDialog(
            title: const Text('确认写入这块手表？'),
            content: SingleChildScrollView(
              key: const Key('workshop-shared-device-final-summary'),
              child: Text(
                '执行端：${prompt.clientName}\n'
                '目标手表：${prompt.deviceSerial}\n'
                '产物版本：${prompt.tag}\n'
                '清单 SHA-256：${prompt.manifestSha256}\n'
                '${prompt.summary}\n\n'
                '写入时请保持连接，不要退出 App。失败会停止，不会自动重试。',
              ),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(context, false),
                child: const Text('取消'),
              ),
              FilledButton(
                key: const Key('workshop-shared-device-final-confirm'),
                onPressed: () => Navigator.pop(context, true),
                child: const Text('开始写入'),
              ),
            ],
          ),
        ),
        confirmation.future,
      ]);
      return mounted && value == true;
    } finally {
      if (identical(_sharedFlashConfirmation, confirmation)) {
        _sharedFlashConfirmation = null;
      }
    }
  }

  Future<void> _openSharedDesktopAuthor(LanWorkshopController lan) async {
    if (!_available ||
        _startingAuthor ||
        _working ||
        _freezeActive ||
        _deploymentOperationActive) {
      return;
    }
    setState(() => _startingAuthor = true);
    try {
      final api = lan.localApi ?? lan.api;
      final token = lan.localToken ?? lan.token;
      if (api != null && token != null) {
        if (!_startSharedDeviceWorker(api, token)) return;
      }
      await openLanWorkshopAuthorWeb(
        context,
        lan,
        pageLoader: widget.sharedAuthorPageLoader,
        runtimeFactory: widget.sharedAuthorRuntimeFactory,
        debugWebViewBuilder: widget.openCodeDebugWebViewBuilder,
      );
    } catch (error) {
      if (mounted) {
        final message = '打开共享创作页失败：$error';
        setState(() => _authorStatus = message);
        if (_author != null) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(content: Text(message)),
          );
        }
      }
    } finally {
      if (mounted) setState(() => _startingAuthor = false);
    }
  }

  Future<void> _startAuthor() async {
    if (!_authoringAvailable) {
      if (mounted) {
        setState(() => _authorStatus = '这个局域网工坊只开放预览、冻结和打包，不开放 OpenCode 创作。');
      }
      return;
    }
    setState(() => _startingAuthor = true);
    WorkshopAuthor? opened;
    try {
      await _activeRuntime.initialize();
      if (!_available) return;
      final author = opened = await _activeRuntime.startAuthor();
      if (!_available) {
        await author.close();
        return;
      }
      author.toolHandler =
          (name, arguments) => _runAuthorTool(author, name, arguments);
      Uri? page;
      var sharedWeb = false;
      String? pageError;
      if (author is WorkshopAuthorWebSession) {
        sharedWeb = true;
        try {
          page = await (author as WorkshopAuthorWebSession).openAuthorWebPage();
        } catch (error) {
          pageError = '$error';
        }
      }
      if (!_available) {
        await author.close();
        return;
      }
      setState(() {
        _author = author;
        _sharedWebAuthor = sharedWeb;
        _authorPage = sharedWeb
            ? page
            : (author is WorkshopScopedChat
                ? null
                : (author.pairUrl ?? author.url));
        _authorPreviewId = null;
        _lastAuthorPreviewId = null;
        _authorPreviewAttemptedId = null;
        _authorPreviewDropped = false;
        _authorLoadFailed = pageError != null;
        _authorStatus =
            pageError == null ? '无需连接模型即可试玩和构建示例。' : '共享创作页没有打开：$pageError';
        _phonePane = 1;
      });
      if (sharedWeb && page != null) _startAuthorPreviewPolling();
    } catch (error) {
      if (opened != null) await _settle(opened.close);
      if (mounted) setState(() => _authorStatus = '$error');
    } finally {
      if (mounted) setState(() => _startingAuthor = false);
    }
  }

  /// The single-owner OpenCode page lives in the workshop's own right pane so
  /// the left controls, session and firmware actions stay reachable.
  Widget _embeddedAuthor(Uri api, String token, Uri? page) {
    return SafeArea(
      top: false,
      child: WorkshopSharedAuthorPage(
        api: api,
        token: token,
        page: page,
        singleOwner: true,
        onClose: _closeEmbeddedAuthor,
        showHeader: false,
        footer: _singleOwnerControls(embedded: true),
        showWeb: _embeddedWebOpen,
        onOpenWeb: () => unawaited(_attachSharedEntry(openWeb: true)),
        openWebError: _sharedEntryError,
        runtimeFactory: widget.sharedAuthorRuntimeFactory,
        // The workshop page wires its own test seams through; production is null.
        // ignore: invalid_use_of_visible_for_testing_member
        modelPreviewBuilder: widget.modelBuilder,
        // ignore: invalid_use_of_visible_for_testing_member
        debugWebViewBuilder: widget.openCodeDebugWebViewBuilder,
      ),
    );
  }

  void _closeEmbeddedAuthor() {
    if (!_embeddedWebOpen && _embeddedAuthorPage == null) return;
    setState(() {
      _embeddedWebOpen = false;
      _embeddedAuthorPage = null;
    });
  }

  Future<void> _reconnectAuthor(WorkshopAuthor author) async {
    if (!_available ||
        _startingAuthor ||
        _working ||
        _freezeActive ||
        _deploymentOperationActive ||
        _author != author) {
      return;
    }
    setState(() => _startingAuthor = true);
    try {
      final shared = author is WorkshopAuthorWebSession;
      final url = shared
          ? await (author as WorkshopAuthorWebSession).openAuthorWebPage()
          : await author.pair();
      if (_available) {
        setState(() {
          _authorPage = url;
          _authorLoadFailed = false;
          if (shared) _authorStatus = '无需连接模型即可试玩和构建示例。';
        });
        if (shared) _startAuthorPreviewPolling();
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          _authorStatus = '$error';
          _authorLoadFailed = true;
          if (!author.usable) {
            _author = null;
            _authorPage = null;
            _sharedWebAuthor = false;
          }
        });
      }
      if (!author.usable) _stopAuthorPreviewPolling();
    } finally {
      if (mounted) setState(() => _startingAuthor = false);
    }
  }

  Future<void> _stopAuthor(WorkshopAuthor author) async {
    if (!_available ||
        _startingAuthor ||
        _working ||
        _freezeActive ||
        _deploymentOperationActive ||
        _author != author) {
      return;
    }
    setState(() => _startingAuthor = true);
    final shared = author is WorkshopAuthorWebSession;
    if (shared) _stopAuthorPreviewPolling();
    try {
      await author.close();
      if (_available) {
        setState(() {
          _author = null;
          _authorPage = null;
          _sharedWebAuthor = false;
          _authorPreviewId = null;
          _lastAuthorPreviewId = null;
          _authorPreviewAttemptedId = null;
          _authorPreviewDropped = false;
          _authorStatus = shared
              ? '已关闭共享创作页面；电脑上的 OpenCode 仍可为其他设备保留。'
              : 'OpenCode 已停止，当前 App 草稿保留。';
        });
      }
    } catch (error) {
      if (mounted) {
        final message = '停止 OpenCode 失败：$error';
        setState(() => _authorStatus = message);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(message)),
        );
      }
    } finally {
      if (_available) setState(() => _startingAuthor = false);
    }
  }

  void _startAuthorPreviewPolling() {
    _authorPreviewPoll?.cancel();
    _authorPreviewPoll = Timer.periodic(
      const Duration(seconds: 2),
      (_) => unawaited(_pollAuthorPreview()),
    );
    unawaited(_pollAuthorPreview());
  }

  void _stopAuthorPreviewPolling() {
    _authorPreviewPoll?.cancel();
    _authorPreviewPoll = null;
    _authorPreviewPolling = false;
    _authorPreviewConnecting = false;
  }

  Future<void> _reconnectAuthorPreview() async {
    if (!_available ||
        _author is! WorkshopAuthorWebSession ||
        _authorPreviewReconnecting) {
      return;
    }
    setState(() {
      _authorPreviewReconnecting = true;
      _authorPreviewDropped = false;
      _lastAuthorPreviewId = null;
      _authorPreviewAttemptedId = null;
    });
    try {
      await _pollAuthorPreview();
    } finally {
      if (mounted) {
        setState(() {
          _authorPreviewReconnecting = false;
          if (_preview == null) _authorPreviewDropped = true;
        });
      }
    }
  }

  Future<void> _pollAuthorPreview() async {
    final owner = _author;
    final author = owner is WorkshopAuthorWebSession
        ? owner as WorkshopAuthorWebSession
        : null;
    if (!_available ||
        author == null ||
        _authorPreviewPolling ||
        _authorPreviewConnecting ||
        _authorPreviewDropped ||
        _working ||
        _freezeActive ||
        _startingAuthor ||
        _deploymentOperationActive) {
      return;
    }
    _authorPreviewPolling = true;
    try {
      final id = await author.authorPreviewVersion();
      if (!mounted || !identical(_author, owner)) return;
      if (id == null ||
          id == _lastAuthorPreviewId ||
          id == _authorPreviewAttemptedId) {
        return;
      }
      final attached = await _attachAuthorPreview(author, id);
      if (!mounted || !identical(_author, owner)) return;
      if (attached) {
        _lastAuthorPreviewId = id;
        _authorPreviewAttemptedId = null;
      }
    } on Object {
      // A transient poll failure must not close the shared page or its chat.
    } finally {
      _authorPreviewPolling = false;
    }
  }

  Future<bool> _attachAuthorPreview(
    WorkshopAuthorWebSession author,
    String id,
  ) async {
    if (!_available ||
        _authorPreviewConnecting ||
        _working ||
        _freezeActive ||
        _startingAuthor ||
        _deploymentOperationActive ||
        !identical(_author, author)) {
      return false;
    }
    final epoch = _interactionEpoch;
    _authorPreviewAttemptedId = id;
    setState(() => _authorPreviewConnecting = true);
    WorkshopPreview? incoming;
    final first = Completer<Uint8List>();
    try {
      // Release this page's previous preview before asking for the new
      // candidate so it never holds two previews at once.
      final closing = _preview;
      if (closing != null) {
        _preview = null;
        await _settle(closing.close);
      }
      if (!_available || !identical(_author, author)) return false;
      if (mounted) {
        setState(() {
          _previewStatus = 'OpenCode 虚拟预览 ${_shortDigest(id)}：连接…';
        });
      }
      final preview = incoming = await author.previewAuthorCandidate(id);
      if (!_available ||
          epoch != _interactionEpoch ||
          !identical(_author, author)) {
        await _settle(preview.close);
        return false;
      }
      _candidate = preview;

      void ended() {
        if (!first.isCompleted) {
          final diagnostic = preview.diagnostics.trim();
          first.completeError(
            StateError(diagnostic.isEmpty ? '没有收到首帧' : diagnostic),
          );
        } else if (mounted && identical(_preview, preview)) {
          setState(() {
            _preview = null;
            _playing = null;
            _selectedSavedBuild = null;
            _authorPreviewId = null;
            _authorPreviewDropped = true;
            _feed.clear(preview);
            _feed.showBlack();
            _previewStatus = 'OpenCode 虚拟预览已断开';
          });
          unawaited(_settle(preview.close));
        } else if (identical(_candidate, preview)) {
          _candidate = null;
          unawaited(_settle(preview.close));
        }
      }

      preview.frames.listen(
        (frame) {
          if (!mounted) return;
          if (identical(_candidate, preview)) {
            if (!first.isCompleted) first.complete(Uint8List.fromList(frame));
          } else if (identical(_preview, preview)) {
            setState(() => _feed.update(preview, frame));
          }
        },
        onError: (Object _) => ended(),
        onDone: ended,
        cancelOnError: true,
      );
      final frame = await first.future.timeout(const Duration(seconds: 155));
      if (!_available ||
          epoch != _interactionEpoch ||
          !identical(_author, author) ||
          !identical(_candidate, incoming)) {
        return false;
      }
      final previousDeployment = _deployment;
      final previousSaved = _ownedSavedVersion;
      setState(() {
        _candidate = null;
        _preview = incoming;
        _playing = null;
        _deployable = null;
        _deployment = null;
        _selectedSavedBuild = null;
        _ownedSavedVersion = null;
        _authorPreviewId = id;
        _authorPreviewDropped = false;
        _flashBlocked = false;
        _feed.accept(incoming!, frame);
        _previewStatus = 'OpenCode 虚拟预览 ${_shortDigest(id)}（非实机）';
      });
      if (previousDeployment != null) {
        previousDeployment.removeListener(_deploymentChanged);
        previousDeployment.dispose();
      }
      if (previousSaved != null) {
        await _releaseSavedVersion(
          previousSaved,
          deployment: previousDeployment,
        );
      }
      return true;
    } on Object catch (error) {
      if (mounted && identical(_author, author)) {
        setState(() => _previewStatus = 'OpenCode 虚拟预览未接受：$error');
      }
      return false;
    } finally {
      if (incoming != null && !identical(_preview, incoming)) {
        if (identical(_candidate, incoming)) _candidate = null;
        await _settle(incoming.close);
      }
      if (mounted) setState(() => _authorPreviewConnecting = false);
    }
  }

  Future<List<Map<String, String>>> _runAuthorTool(
    WorkshopAuthor author,
    String name,
    Map<String, dynamic> args,
  ) async {
    if (!_available ||
        _author != author ||
        _working ||
        _startingAuthor ||
        _firmwareBusy ||
        _deploymentOperationActive) {
      throw StateError('工坊正在处理其他操作，请稍后再试。');
    }
    const keys = {'UP', 'DOWN', 'OK', 'OK_LONG'};
    const allowed = {
      'preview': {'actions'},
      'trial_build': <String>{},
      'publish': <String>{},
      'flash': {'tag', 'local_dir'},
    };
    final arguments = allowed[name];
    final rawActions = args['actions'];
    if (arguments == null ||
        args.keys.any((key) => !arguments.contains(key)) ||
        (args.containsKey('actions') &&
            (name != 'preview' ||
                rawActions is! List ||
                rawActions.length > 16 ||
                !rawActions.every(keys.contains)))) {
      throw StateError('工坊工具参数无效。');
    }
    _interactionEpoch++;
    setState(() => _working = true);
    final operation = _authorOperation = _executeAuthorTool(author, name, args);
    try {
      return await operation;
    } finally {
      _authorOperation = null;
      if (_available) setState(() => _working = false);
    }
  }

  Future<List<Map<String, String>>> _executeAuthorTool(
    WorkshopAuthor author,
    String name,
    Map<String, dynamic> args,
  ) async {
    Map<String, String> text(String value) => {'type': 'text', 'text': value};
    final actions = [
      for (final action in (args['actions'] as List? ?? const [])) '$action',
    ];
    if (name == 'flash') {
      return _flashReleaseForTool(args);
    }
    if (name == 'preview') {
      _authorPreviewVersion = null;
      setState(() {
        _flashBlocked = true;
        _previewStatus = 'OpenCode：正在冻结并启动模拟…';
      });
      WorkshopVersionHandle? staged;
      WorkshopPreview? incoming;
      try {
        final version = staged = await _activeRuntime.freezeForTool(author);
        if (!_available) throw StateError('工坊已关闭。');
        Uint8List? firstFrame;
        final preview = incoming = await _startPreview(
          version,
          (frame) => firstFrame = frame,
        );
        final first = firstFrame;
        if (!_available ||
            preview == null ||
            first == null ||
            !identical(_candidate, preview)) {
          throw StateError('未能启动当前草稿的模拟。${preview?.diagnostics ?? ''}');
        }
        final previous = _preview;
        final previousVersion = _ownedSavedVersion;
        final previousDeployment = _deployment;
        setState(() {
          _candidate = null;
          _preview = preview;
          _playing = version;
          _ownedSavedVersion = version;
          _deployable = null;
          _deployment = null;
          _selectedSavedBuild = null;
          _flashBlocked = false;
          _feed.accept(preview, first);
          _previewStatus = '${version.label}：模拟预览（非实机）';
          _buildStatus = '当前预览尚未交付固件';
        });
        previousDeployment?.removeListener(_deploymentChanged);
        previousDeployment?.dispose();
        if (previous != null) await _settle(previous.close);
        if (previousVersion != null) {
          await _releaseSavedVersion(previousVersion);
        }
        for (final action in actions) {
          await preview.simulate(action);
        }
        final frame = _frame;
        if (frame == null || !identical(_preview, preview)) {
          throw StateError('当前模拟已断开。');
        }
        final png = await _oledPng(frame);
        if (!_available || !identical(_preview, preview)) {
          throw StateError('当前模拟已断开。');
        }
        _authorPreviewVersion = version;
        return [
          text('模拟预览（非实机），快照 ${version.digest}'),
          {
            'type': 'image',
            'mimeType': 'image/png',
            'data': png,
          },
        ];
      } catch (error) {
        if (_available) {
          final old = _playing != null && !identical(staged, _playing);
          setState(() =>
              _previewStatus = '${old ? '左侧仍为上次成功画面。' : ''}当前模拟请求失败：$error');
        }
        rethrow;
      } finally {
        if (incoming != null && !identical(_preview, incoming)) {
          if (identical(_candidate, incoming)) _candidate = null;
          await _settle(incoming.close);
        }
        if (staged != null && !identical(_ownedSavedVersion, staged)) {
          await _releaseSavedVersion(staged);
        }
      }
    }
    final version = _playing;
    if (version == null ||
        !identical(_authorPreviewVersion, version) ||
        !identical(_ownedSavedVersion, version) ||
        _preview == null ||
        version.archivedBuild != null) {
      throw StateError('先预览当前草稿，再试构建或交付。');
    }
    if (name == 'trial_build') {
      final receipt = await _activeRuntime.trialBuild(version);
      if (!identical(_playing, version) || !_available) {
        throw StateError('模拟版本已不再可用。');
      }
      return [
        text('仅离线试构建，未交付。快照 ${version.digest}，'
            'STM32 A7 ${receipt['payload_bytes'] ?? '未知'} 字节。')
      ];
    }
    await _publishVisibleTrial(version);
    return [text('已交付快照 ${version.digest} 的 STM32 A7 固件；没有烧录。')];
  }

  Future<void> _publishVisibleTrial(WorkshopVersionHandle version) async {
    await _activeRuntime.publishTrial(version);
    if (!identical(_playing, version) || !_available) {
      throw StateError('模拟已断开，未选中可烧录固件。');
    }
    final controller = _deploymentControllerFor(version);
    setState(() {
      _deployable = version;
      _lastBuild = version;
      _deployment = controller;
      _selectedSavedBuild = version.archivedBuild;
      _flashBlocked = false;
      _buildStatus = '${version.label}：已交付对应 STM32 A7 固件（未写入手表）';
    });
    unawaited(_refreshSavedBuilds());
  }

  Future<String> _oledPng(Uint8List frame) async {
    final recorder = ui.PictureRecorder();
    final canvas = Canvas(recorder);
    const size = Size(512, 256);
    LocalSdkOledPainter(frame).paint(canvas, size);
    final picture = recorder.endRecording();
    try {
      final image = await picture.toImage(512, 256);
      try {
        final data = await image.toByteData(format: ui.ImageByteFormat.png);
        if (data == null) throw StateError('无法编码 OLED 预览。');
        return base64Encode(
            data.buffer.asUint8List(data.offsetInBytes, data.lengthInBytes));
      } finally {
        image.dispose();
      }
    } finally {
      picture.dispose();
    }
  }

  Future<void> _playDraft() async {
    if (!_available ||
        _working ||
        _startingAuthor ||
        _authorPreviewConnecting ||
        _deploymentOperationActive) {
      return;
    }
    _interactionEpoch++;
    final playback = _playback = _freezeAndPlay();
    try {
      await playback;
    } finally {
      if (identical(_playback, playback)) _playback = null;
    }
  }

  Future<void> _freezeAndPlay() async {
    setState(() {
      _working = true;
      _freezeActive = true;
      _authorPreviewDropped = false;
      _previewStatus = '正在检查并冻结草稿…';
      _buildStatus = '等待快照';
    });
    Uint8List? candidateFrame;
    WorkshopPreview? incoming;
    WorkshopVersionHandle? stagedVersion;
    try {
      await _activeRuntime.initialize();
      if (!_available) return;
      final version = stagedVersion = await _activeRuntime.freeze(_author);
      if (!_available) return;
      setState(() {
        _freezeActive = false;
        _previewStatus = '${version.label}：启动预览…';
        _buildStatus = '${version.label}：正在编译主控 App…';
      });
      final (preview, built) = await (
        _startPreview(version, (frame) => candidateFrame = frame),
        _trialBuildForPreview(version),
      ).wait;
      incoming = preview;
      if (!_available || preview == null || !identical(_candidate, preview)) {
        // A successful build without a working preview is not an accepted
        // pair. Keep any old preview, but don't re-arm its write button.
        if (_available) setState(() => _flashBlocked = true);
        return;
      }
      if (!built && _preview != null) {
        setState(() {
          // Keep the old preview, but never let its A7 action look like the
          // newly failed build. Only an explicit 构建历史 choice re-enables it.
          _flashBlocked = true;
          _previewStatus = '${version.label}：预览可运行；构建失败，保留旧版试玩';
        });
        return;
      }
      final previous = _preview;
      final previousDeployment = _deployment;
      final previousSavedVersion = _ownedSavedVersion;
      final firstFrame = candidateFrame;
      setState(() {
        _candidate = null;
        _preview = preview;
        _playing = version;
        _deployable = null;
        _deployment = null;
        _selectedSavedBuild = version.archivedBuild;
        _ownedSavedVersion = version;
        _flashBlocked = !built;
        if (firstFrame == null) {
          _feed.clear();
          _feed.showBlack();
        } else {
          _feed.accept(preview, firstFrame);
        }
      });
      if (previous != null) await _settle(previous.close);
      if (previousSavedVersion != null &&
          previousSavedVersion.runtimeKey != version.runtimeKey) {
        await _releaseSavedVersion(
          previousSavedVersion,
          deployment: previousDeployment,
        );
      }
      if (previousDeployment != null) {
        previousDeployment.removeListener(_deploymentChanged);
        previousDeployment.dispose();
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          _flashBlocked = true;
          _previewStatus = '草稿未接受：$error';
          _buildStatus = '未开始构建';
          if (_author?.usable == false) {
            _author = null;
            _authorPage = null;
            _sharedWebAuthor = false;
            _authorStatus = '创作会话已断开，当前 App 草稿保留。';
          }
        });
        if (_author == null) _stopAuthorPreviewPolling();
      }
    } finally {
      if (incoming != null && !identical(_preview, incoming)) {
        if (identical(_candidate, incoming)) _candidate = null;
        await _settle(incoming.close);
      }
      if (stagedVersion != null &&
          !identical(_ownedSavedVersion, stagedVersion)) {
        await _releaseSavedVersion(stagedVersion);
      }
      if (mounted) {
        setState(() {
          _freezeActive = false;
          _working = false;
        });
      }
    }
  }

  Future<WorkshopPreview?> _startPreview(
    WorkshopVersionHandle version,
    void Function(Uint8List) onCandidateFrame,
  ) async {
    WorkshopPreview? incoming;
    final first = Completer<void>();
    try {
      final preview = incoming = await _activeRuntime.preview(version);
      if (!_available) {
        await preview.close();
        return null;
      }
      _candidate = preview;
      void ended() {
        if (!first.isCompleted) {
          final diagnostic = preview.diagnostics.trim();
          first.completeError(
            StateError(diagnostic.isEmpty ? '没有收到首帧' : diagnostic),
          );
        } else if (mounted && identical(_preview, preview)) {
          final saved = _ownedSavedVersion;
          final ownsStage =
              saved != null && saved.runtimeKey == version.runtimeKey;
          final releaseNow = ownsStage &&
              _authorOperation == null &&
              !(_deployment?.operationActive ?? false);
          setState(() {
            _preview = null;
            _playing = null;
            _selectedSavedBuild = null;
            // Clear before the async release so a new play cannot capture the
            // same stage and release it twice. Keep it when A7 is active so
            // page close can release it later.
            if (releaseNow) _ownedSavedVersion = null;
            _feed.clear(preview);
            _feed.showBlack();
            if (!_working) _previewStatus = '${version.label}：预览已断开';
          });
          unawaited(() async {
            await _settle(preview.close);
            if (releaseNow) await _releaseSavedVersion(saved);
          }());
        } else if (identical(_candidate, preview)) {
          _candidate = null;
          unawaited(preview.close());
          if (mounted) {
            setState(() => _previewStatus = '${version.label}：预览已断开');
          }
        }
      }

      preview.frames.listen(
        (frame) {
          if (!mounted) return;
          if (identical(_candidate, preview)) {
            onCandidateFrame(frame);
            if (!first.isCompleted) {
              setState(() => _previewStatus = '${version.label}：预览可运行');
              first.complete();
            }
          } else if (identical(_preview, preview)) {
            setState(() => _feed.update(preview, frame));
          }
        },
        onError: (Object _) => ended(),
        onDone: ended,
        cancelOnError: true,
      );
      await first.future.timeout(const Duration(seconds: 155));
      return preview;
    } catch (error) {
      if (identical(_candidate, incoming)) _candidate = null;
      if (incoming != null) await _settle(incoming.close);
      if (mounted) {
        setState(() => _previewStatus = '${version.label}：预览失败（$error）');
      }
      return null;
    }
  }

  /// Build the A7 App and the BW16 pair from this frozen draft, then write one
  /// local release folder and point the firmware library at it.
  Future<void> _buildLocalRelease() async {
    final version = _playing;
    if (version == null || _releaseBuilding || _authorPreviewConnecting) return;
    setState(() {
      _releaseBuilding = true;
      _releaseManifestSha256 = null;
      _releasePrebuilt = null;
      _releaseStatus = '${version.label}：正在打包主控 + 蓝牙固件…';
    });
    try {
      final bundle = await _activeRuntime.buildLocalRelease(version);
      if (!_available) return;
      final tag = bundle['tag'];
      if (tag is! String || tag.isEmpty) {
        throw StateError('本地包回执缺少版本。');
      }
      if (Platform.isAndroid) {
        final manifest = bundle['manifest_sha256'];
        final zip = bundle['zip_b64'];
        if (manifest is! String || zip is! String) {
          throw StateError('后端没有返回可写入的固件包。');
        }
        if (!mounted) return;
        final prebuilt = WorkshopAndroidPrebuiltRelease(
          tag: tag,
          manifestSha256: manifest,
          zipBase64: zip,
        );
        if (!kDebugMode) {
          setState(() {
            _releaseStatus = '$tag：已打包好主控和蓝牙固件';
            _releaseManifestSha256 = manifest;
            _releasePrebuilt = prebuilt;
          });
          return;
        }
        setState(() {
          _releaseStatus = '$tag：已打包好主控和蓝牙固件';
          _releasePrebuilt = prebuilt;
        });
        await showDialog<void>(
          context: context,
          barrierDismissible: false,
          builder: (_) => WorkshopAndroidLocalUpdate(
            prebuilt: prebuilt,
          ),
        );
        return;
      }
      final path = bundle['windows_path'];
      if (path is! String) {
        throw StateError('本地包回执缺少路径或版本。');
      }
      setState(() {
        _releaseStatus = '$tag：已打包好主控和蓝牙固件\n$path';
        _firmwareLocal.text = path;
      });
      _useFirmwareLocal();
    } catch (error) {
      if (!_available) return;
      setState(() {
        _releaseStatus = '打包失败：$error';
        _releaseManifestSha256 = null;
        _releasePrebuilt = null;
      });
    } finally {
      if (mounted) setState(() => _releaseBuilding = false);
    }
  }

  Future<bool> _trialBuildForPreview(WorkshopVersionHandle version) async {
    try {
      await _activeRuntime.trialBuild(version);
      if (!mounted) return false;
      setState(() {
        _buildStatus = '${version.label}：主控 App 试构建通过，未保存版本';
      });
      return true;
    } catch (error) {
      if (mounted) {
        setState(() => _buildStatus = '${version.label}：构建失败\n$error');
      }
      return false;
    }
  }

  bool get _canSavePreview =>
      _available &&
      !_working &&
      !_startingAuthor &&
      !_authorPreviewConnecting &&
      !_firmwareBusy &&
      !_releaseBuilding &&
      !_deploymentOperationActive &&
      !_flashBlocked &&
      _preview != null &&
      _playing != null &&
      identical(_playing, _ownedSavedVersion) &&
      !identical(_playing, _deployable) &&
      _playing!.archivedBuild == null;

  Future<void> _savePreview() async {
    if (!_canSavePreview) return;
    final version = _playing!;
    setState(() => _working = true);
    final operation = _playback = _savePreviewVersion(version);
    try {
      await operation;
    } finally {
      if (identical(_playback, operation)) _playback = null;
      if (_available) setState(() => _working = false);
    }
  }

  Future<void> _savePreviewVersion(WorkshopVersionHandle version) async {
    try {
      await _activeRuntime.trialBuild(version);
      if (!_available || !identical(_playing, version) || _preview == null) {
        return;
      }
      await _publishVisibleTrial(version);
    } catch (error) {
      if (_available) setState(() => _buildStatus = '保存候选失败：$error');
    }
  }

  WorkshopA7DeploymentController? _deploymentControllerFor(
    WorkshopVersionHandle? version,
  ) {
    if (version == null || !_deploymentSupported) return null;
    // The A7 writer is Windows-only and needs a real local stage directory.
    // A remote handle must never be treated as one.
    if (version is! WorkshopVersion) return null;
    final existing = _deployment;
    if (existing != null && existing.version.runtimeKey == version.runtimeKey) {
      return existing;
    }
    final factory =
        widget.a7ControllerFactory ?? createWorkshopA7DeploymentController;
    final controller = factory(version);
    controller.addListener(_deploymentChanged);
    return controller;
  }

  void _deploymentChanged() {
    if (mounted) setState(() {});
  }

  Widget _buildDeploymentPanel(BuildContext context) {
    final controller = _deployment;
    final version = _deploymentVersion;
    if (controller == null || version == null) return const SizedBox.shrink();
    final builder = widget.a7PanelBuilder;
    if (builder != null) {
      return builder(context, controller, _deploymentPanelEnabled);
    }
    return WorkshopA7DeploymentPanel(
      version: version,
      controller: controller,
      enabled: _deploymentPanelEnabled,
      onBusyChanged: (_) => _deploymentChanged(),
    );
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _stopAuthorPreviewPolling();
    _stopSharedDeviceWorker();
    _backendAddress.dispose();
    _pairCode.dispose();
    _firmwareLocal.dispose();
    _leftScroll.dispose();
    _lifecycle.dispose();
    _feed.dispose();
    final deployment = _deployment;
    deployment?.removeListener(_deploymentChanged);
    deployment?.dispose();
    if (_ownsLanController) _lan?.dispose();
    unawaited(_closeWorkshop());
    _releaseOwnedRuntime();
    super.dispose();
  }

  Future<bool> _closeWorkshop() {
    // Synchronously tell a preflight that the host is closing. A running
    // writer is never killed; it keeps the page blocked until it returns.
    _deployment?.requestClose();
    // Mark the page unavailable before any cleanup callbacks run.
    return _closing ??= _closeChildren();
  }

  Future<bool> _closeChildren() async {
    _shutdownGate = true;
    _interactionEpoch++;
    _stopAuthorPreviewPolling();
    _stopSharedDeviceWorker();
    try {
      await Future.wait<void>([
        _closePreviewAndReleaseSaved(),
        if (_candidate case final candidate?) _settle(candidate.close),
        if (_authorOpening case final opening?) _settle(() => opening),
        if (_selection case final selection?) _settle(() => selection),
        _finishPlaybackAndCloseAuthor(),
      ]);
      final lan = _lan;
      if (lan != null) await lan.stopOwnerForShutdown();
      _releaseOwnedRuntime();
      return true;
    } catch (error) {
      _closing = null;
      if (mounted) {
        setState(() {
          _shutdownGate = false;
          _authorStatus = '关闭工坊失败：$error';
        });
      }
      return false;
    }
  }

  /// Synchronous transaction boundary shared with the Docker card.  It is
  /// called before the first await of the whole shutdown, stays set through
  /// the second container inspection and the final Docker stop, and is only
  /// cleared by [_endWorkshopShutdown] after that transaction ends.
  Future<void> beginWorkshopShutdown() async {
    if (_shutdownGate) return;
    if (_workshopShutdownBlocked) {
      throw StateError('工坊正在构建、写入或等待确认，暂时不能关闭。');
    }
    _interactionEpoch++;
    _shutdownGate = true;
    _stopAuthorPreviewPolling();
    _stopSharedDeviceWorker();
    if (mounted) setState(() {});
  }

  Future<void> endWorkshopShutdown({required bool closed}) async {
    if (!mounted || !_shutdownGate) return;
    setState(() => _shutdownGate = false);
  }

  Future<void> _shutdownWorkshopResources() async {
    final ownsGate = !_shutdownGate;
    if (ownsGate) {
      await beginWorkshopShutdown();
    }
    var success = false;
    try {
      await _finishPlaybackAndCloseAuthor();
      await _closePreviewAndReleaseSaved();
      final candidate = _candidate;
      _candidate = null;
      if (candidate != null) await _settle(candidate.close);
      final lan = _lan;
      if (lan != null) {
        await lan.stopOwnerForShutdown();
      }
      if (!mounted) return;
      setState(() {
        _embeddedAuthorApi = null;
        _embeddedAuthorToken = null;
        _embeddedAuthorPage = null;
        _embeddedWebOpen = false;
        _sharedEntryError = null;
        _previewStatus = '尚未试玩';
        _authorStatus = '无需连接模型即可试玩和构建示例。';
      });
      success = true;
    } finally {
      if (ownsGate) {
        await endWorkshopShutdown(closed: success);
      }
    }
  }

  Future<void> _closePreviewAndReleaseSaved() async {
    final preview = _preview;
    final saved = _ownedSavedVersion;
    if (preview != null) await _settle(preview.close);
    // Release only after the preview has closed and when no A7 operation is
    // active. A running writer/verify cancels the exit earlier, not here.
    if (saved != null) await _releaseSavedVersion(saved);
  }

  Future<void> _finishPlaybackAndCloseAuthor() async {
    // Don't close the author pipe while a freeze reply is pending.
    if (_playback case final playback?) await _settle(() => playback);
    if (_authorOperation case final operation?) {
      await _settle(() async {
        await operation;
      });
    }
    if (_author case final author?) await _settle(author.close);
  }

  Future<void> _settle(Future<void> Function() operation) async {
    try {
      await operation();
    } catch (_) {
      // A failed child must not trap the user in the closing window.
      debugPrint('App Workshop: child cleanup did not complete normally.');
    }
  }

  void _sendEvent(String event) {
    final preview = _preview;
    if (preview == null || _frame == null) return;
    preview.send(event);
  }

  Widget _left({bool compact = false}) => Focus(
        onKeyEvent: (_, event) {
          if (event is! KeyDownEvent || _frame == null) {
            return KeyEventResult.ignored;
          }
          final input = switch (event.logicalKey) {
            LogicalKeyboardKey.arrowUp => 'UP',
            LogicalKeyboardKey.arrowDown => 'DOWN',
            LogicalKeyboardKey.arrowLeft => 'LEFT',
            LogicalKeyboardKey.arrowRight => 'RIGHT',
            LogicalKeyboardKey.enter || LogicalKeyboardKey.numpadEnter => 'OK',
            LogicalKeyboardKey.escape => 'BACK',
            _ => null,
          };
          if (input == null) return KeyEventResult.ignored;
          _sendEvent(input);
          return KeyEventResult.handled;
        },
        child: _previewControls(compact: compact),
      );

  Widget _previewSurface() {
    return WorkshopWatchSurface(
      feed: _feed,
      loading: const WorkshopWatchLoading(),
      onScroll: _scrollPreview,
      resetToken: _playing?.runtimeKey ?? _authorPreviewId ?? '',
      modelBuilder: switch (widget.modelBuilder) {
        final builder? => (context, _) => builder(context, _feed),
        _ => null,
      },
    );
  }

  void _scrollPreview(double delta) {
    if (!mounted || !_leftScroll.hasClients) return;
    _leftScroll.jumpTo((_leftScroll.offset + delta).clamp(
        _leftScroll.position.minScrollExtent,
        _leftScroll.position.maxScrollExtent));
  }

  /// The single-owner page has one shared session and one Windows stage.
  /// The main action comes first; phone sharing and Docker details stay
  /// secondary so the page never presents two ways to "open" the workshop.
  Widget _singleOwnerControls({bool embedded = false}) {
    final lan = _lan;
    final sharedReady = lan != null && lan.authorWebAvailable;
    final theme = Theme.of(context);
    final content = Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (!embedded) ...[
            Text('共享创作', style: theme.textTheme.labelLarge),
            const SizedBox(height: 4),
            Text(
              '电脑和手机进入同一个 OpenCode 会话；关闭创作页不会停止会话。',
              style: theme.textTheme.bodySmall,
            ),
            const SizedBox(height: 12),
            Card(
              key: const Key('workshop-single-owner-workspace'),
              margin: EdgeInsets.zero,
              child: Padding(
                padding: const EdgeInsets.all(12),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    FilledButton.icon(
                      key: const Key('workshop-single-owner-open'),
                      onPressed: !sharedReady ||
                              _startingAuthor ||
                              _deploymentOperationActive
                          ? null
                          : _openAuthor,
                      icon: const Icon(Icons.open_in_new),
                      label: Text(_startingAuthor ? '正在打开…' : '打开创作页'),
                    ),
                    if (!sharedReady) ...[
                      const SizedBox(height: 4),
                      Text(
                        '本机工坊还没有开放共享创作页。',
                        key: const Key('workshop-single-owner-unavailable'),
                        style: theme.textTheme.bodySmall
                            ?.copyWith(color: theme.colorScheme.error),
                      ),
                    ],
                    if (_sharedEntryError case final error?) ...[
                      const SizedBox(height: 4),
                      Text(
                        '打不开创作页：$error',
                        key: const Key('workshop-single-owner-error'),
                        style: theme.textTheme.bodySmall
                            ?.copyWith(color: theme.colorScheme.error),
                      ),
                    ],
                  ],
                ),
              ),
            ),
          ],
          if (_dockerReadinessVisible) ...[
            const SizedBox(height: 12),
            WindowsDockerReadinessCard(
              probe: widget.dockerReadinessProbe,
               lanController: _lan,
               sdkPreparation: switch (_runtime) {
                 LocalSdkWorkshopRuntime runtime => runtime.sdkPreparation,
                 _ => null,
               },
              busy: _workshopShutdownBlocked,
              onStartCreating: _openAuthor,
              beginShutdown: beginWorkshopShutdown,
              endShutdown: endWorkshopShutdown,
              stopWorkshop: _shutdownWorkshopResources,
            ),
          ],
          if (_sharedDevicePanelApi case final sharedApi?) ...[
            const SizedBox(height: 12),
            WorkshopSharedDevicePanel(
              api: sharedApi,
              checkLocal: _sharedDeviceInspector?.inspectExplicitly,
              localResult: _sharedDeviceWorker?.lastFlashResult,
              onRetryReport: _sharedDeviceWorker?.retryLastFlashReport,
            ),
          ],
          const SizedBox(height: 12),
          _firmwareSection(context),
        ],
      ),
    );
    return embedded
        ? content
        : SingleChildScrollView(controller: _leftScroll, child: content);
  }

  String get _sharedPreviewStatus {
    if (_preview != null) return _previewStatus;
    if (_authorPreviewConnecting) return '正在加载预览…';
    if (_authorPreviewDropped) return '预览已断开，请重新连接。';
    return '在聊天中说“预览一下”…';
  }

  Widget _sharedPreviewControls() {
    final theme = Theme.of(context);
    final reconnect = (_authorPreviewDropped || _authorPreviewReconnecting) &&
        _author is WorkshopAuthorWebSession &&
        _preview == null &&
        _playing == null;
    return SingleChildScrollView(
      controller: _leftScroll,
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            '手表预览',
            key: const Key('workshop-shared-preview-title'),
            style: theme.textTheme.labelLarge,
          ),
          const SizedBox(height: 8),
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 480),
              child: AspectRatio(
                aspectRatio: 1.6,
                child: _previewSurface(),
              ),
            ),
          ),
          const SizedBox(height: 8),
          Text(
            _sharedPreviewStatus,
            key: const Key('workshop-shared-preview-status'),
            textAlign: TextAlign.center,
            style: theme.textTheme.bodySmall,
          ),
          const SizedBox(height: 4),
          Text(
            '侧键：短按确认，长按返回。',
            key: const Key('workshop-shared-model-hint'),
            textAlign: TextAlign.center,
            style: theme.textTheme.bodySmall,
          ),
          if (reconnect) ...[
            const SizedBox(height: 4),
            Center(
              child: OutlinedButton(
                key: const Key('workshop-shared-reconnect-preview'),
                onPressed:
                    _authorPreviewReconnecting ? null : _reconnectAuthorPreview,
                child: const Text('重新连接预览'),
              ),
            ),
          ],
          const SizedBox(height: 12),
          SizedBox(
            height: 48,
            child: FilledButton.icon(
              key: const Key('workshop-shared-open-chat'),
              onPressed:
                  _startingAuthor || _freezeActive || _deploymentOperationActive
                      ? null
                      : _openSharedChat,
              icon: const Icon(Icons.chat_bubble_outline),
              label: const Text('去聊天'),
            ),
          ),
          if (_sharedDevicePanelApi case final sharedApi?) ...[
            const SizedBox(height: 12),
            WorkshopSharedDevicePanel(
              api: sharedApi,
              checkLocal: _sharedDeviceInspector?.inspectExplicitly,
              localResult: _sharedDeviceWorker?.lastFlashResult,
              onRetryReport: _sharedDeviceWorker?.retryLastFlashReport,
            ),
          ],
        ],
      ),
    );
  }

  Widget _previewControls({required bool compact}) {
    if (_singleOwnerWorkspace) {
      return _singleOwnerControls();
    }
    if (_remoteSharedWorkspace) {
      return _sharedPreviewControls();
    }
    final playing = _playing;
    return SingleChildScrollView(
      controller: _leftScroll,
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (!compact) ...[
            Text(
              _authoringAvailable
                  ? '第 1 步 · 看界面　　第 2 步 · 打包　　第 3 步 · 烧到手表'
                  : '第 1 步 · 看界面　　第 2 步 · 打包',
              style: Theme.of(context).textTheme.labelLarge,
            ),
            const SizedBox(height: 4),
            Text(
              '预览和打包都只在这台电脑上运行，不会改动手表。',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
          ],
          if (_dockerReadinessVisible) ...[
            WindowsDockerReadinessCard(
              probe: widget.dockerReadinessProbe,
               lanController: _lan,
               sdkPreparation: switch (_runtime) {
                 LocalSdkWorkshopRuntime runtime => runtime.sdkPreparation,
                 _ => null,
               },
              busy: _workshopShutdownBlocked,
              onStartCreating: _openAuthor,
              beginShutdown: beginWorkshopShutdown,
              endShutdown: endWorkshopShutdown,
              stopWorkshop: _shutdownWorkshopResources,
            ),
            const SizedBox(height: 12),
          ],
          Text(
            playing != null
                ? '正在试玩：${playing.label}'
                : _authorPreviewId != null
                    ? 'OpenCode 虚拟预览：${_shortDigest(_authorPreviewId!)}'
                    : '还没有可预览的 App',
          ),
          const SizedBox(height: 12),
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 480),
              child: AspectRatio(
                aspectRatio: 1.6,
                child: _previewSurface(),
              ),
            ),
          ),
          const SizedBox(height: 8),
          Text(
            '在手表模型上操作：上/下、短按确认、长按返回。',
            key: const Key('workshop-model-hint'),
            textAlign: TextAlign.center,
            style: Theme.of(context).textTheme.bodySmall,
          ),
          if ((_authorPreviewDropped || _authorPreviewReconnecting) &&
              _author is WorkshopAuthorWebSession &&
              _preview == null &&
              _playing == null) ...[
            const SizedBox(height: 4),
            Center(
              child: OutlinedButton(
                key: const Key('workshop-preview-reconnect'),
                onPressed:
                    _authorPreviewReconnecting ? null : _reconnectAuthorPreview,
                child: const Text('重新连接预览'),
              ),
            ),
          ],
          const SizedBox(height: 4),
          Text(
            '拖动旋转 · 电脑可用方向键、Enter 确认、Esc 返回',
            textAlign: TextAlign.center,
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 16),
          FilledButton(
            onPressed: _working ||
                    _startingAuthor ||
                    _authorPreviewConnecting ||
                    _deploymentOperationActive
                ? null
                : _playDraft,
            child: const Text('① 预览当前 App'),
          ),
          const SizedBox(height: 4),
          Text(
            '运行当前草稿并检查能否编译，不保存版本，也不会写入手表。',
            textAlign: TextAlign.center,
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 8),
          OutlinedButton(
            onPressed: _canSavePreview ? _savePreview : null,
            child: const Text('保存当前主控候选'),
          ),
          const SizedBox(height: 8),
          OutlinedButton(
            key: const Key('workshop-build-release'),
            onPressed: _releaseBuilding ||
                    _working ||
                    _startingAuthor ||
                    _authorPreviewConnecting ||
                    _playing == null ||
                    _deploymentOperationActive
                ? null
                : _buildLocalRelease,
            child: Text(
              _releaseBuilding ? '正在打包主控 + 蓝牙…' : '② 打包两块芯片的固件',
            ),
          ),
          const SizedBox(height: 4),
          Text(
            _needsBackend
                ? Platform.isAndroid
                    ? '电脑负责打包，不会写入手表。打包后可在 ③ 检查手表，'
                        '核对目标和版本后再确认写入。'
                    : '电脑负责打包，不会写入手表。完成后显示版本，校验值在详情里。'
                : '同一份 App，编成主控（STM32）和蓝牙（BW16）两套固件，'
                    '保存到本地版本文件夹。',
            textAlign: TextAlign.center,
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 12),
          SelectableText(_previewStatus),
          const SizedBox(height: 8),
          SelectableText(_buildStatus),
          if (_releaseStatus != null) ...[
            const SizedBox(height: 8),
            SelectableText(
              _releaseStatus!,
              key: const Key('workshop-release-status'),
            ),
            if (_releaseManifestSha256 case final manifest?) ...[
              const SizedBox(height: 4),
              WorkshopReleaseManifestDetails(sha256: manifest),
            ],
          ],
          if (_needsBackend && Platform.isAndroid) ...[
            const SizedBox(height: 12),
            WorkshopAndroidReleaseWriteEntry(prebuilt: _releasePrebuilt),
          ],
          if (_lastBuild case final built?) ...[
            const SizedBox(height: 8),
            Text('最近一次成功的版本：${built.label}'),
          ],
          if (_flashBlocked) ...[
            const SizedBox(height: 8),
            Text(
              '这次草稿没有编译成功：上一次的预览会保留，但烧录不会指向新草稿；'
              '请在「预览记录」里选一个成功的版本。',
              style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: Theme.of(context).colorScheme.error,
                  ),
            ),
          ],
          const SizedBox(height: 12),
          _historySection(context),
          const SizedBox(height: 12),
          if (_needsBackend) ...[
            if (Platform.isAndroid) ...[
              const WorkshopAndroidUsbProbe(),
              if (kDebugMode) ...[
                const SizedBox(height: 12),
                const WorkshopAndroidLocalUpdateEntry(),
              ],
            ],
          ] else
            _firmwareSection(context),
          if (_sharedDevicePanelApi case final sharedApi?) ...[
            const SizedBox(height: 12),
            WorkshopSharedDevicePanel(
              api: sharedApi,
              checkLocal: _sharedDeviceInspector?.inspectExplicitly,
              localResult: _sharedDeviceWorker?.lastFlashResult,
              onRetryReport: _sharedDeviceWorker?.retryLastFlashReport,
            ),
          ],
          if (_deploymentVersion != null) ...[
            const SizedBox(height: 16),
            _buildDeploymentPanel(context),
          ],
        ],
      ),
    );
  }

  Widget _historySection(BuildContext context) {
    final theme = Theme.of(context);
    final canSelect = _available &&
        !_working &&
        !_startingAuthor &&
        !_deploymentOperationActive;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        OutlinedButton.icon(
          key: const Key('workshop-history-toggle'),
          onPressed: () => setState(() => _historyExpanded = !_historyExpanded),
          icon: Icon(
            _historyExpanded ? Icons.expand_less : Icons.expand_more,
          ),
          label: Text(
            _historyExpanded ? '收起预览记录' : '预览记录（${_savedBuilds.length}）',
          ),
        ),
        if (_historyExpanded) ...[
          if (_historyLoading)
            const Padding(
              padding: EdgeInsets.only(top: 8),
              child: LinearProgressIndicator(),
            ),
          if (_historyError case final error?)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Text(
                '预览记录加载失败：$error',
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.error,
                ),
              ),
            ),
          if (!_historyLoading && _historyError == null && _savedBuilds.isEmpty)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 8),
              child: Text('还没有保存的成功版本。'),
            ),
          for (final build in _savedBuilds)
            ListTile(
              key: Key('workshop-history-${build.id}'),
              dense: true,
              contentPadding: EdgeInsets.zero,
              enabled: canSelect,
              onTap: canSelect ? () => _selectSavedBuild(build) : null,
              title: Text(build.appId),
              subtitle: Text(
                '构建 ${_shortDigest(build.buildId.isEmpty ? build.id : build.buildId)} · '
                '${_formatBuiltAt(build.builtAt)} · 成功',
              ),
              trailing: _selectedSavedBuild?.id == build.id
                  ? Text('正在试玩', style: theme.textTheme.bodySmall)
                  : const Icon(Icons.play_arrow_outlined, size: 20),
            ),
        ],
      ],
    );
  }

  Widget _firmwareSection(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(
              child: OutlinedButton.icon(
                key: const Key('workshop-firmware-toggle'),
                onPressed: () {
                  setState(() => _firmwareExpanded = !_firmwareExpanded);
                  if (_firmwareExpanded) {
                    unawaited(() async {
                      await _loadFirmwareCatalog();
                      if (mounted && _firmwareExpanded) {
                        await _probeFirmwareDevice(automatic: true);
                      }
                    }());
                  }
                },
                icon: Icon(
                  _firmwareExpanded ? Icons.expand_less : Icons.expand_more,
                ),
                label: Text(
                  _firmwareExpanded
                      ? '收起版本列表'
                      : _firmwareLoaded
                          ? '其他固件版本（${_firmwareReleases.length}）'
                          : '其他固件版本',
                ),
              ),
            ),
            if (_firmwareExpanded)
              IconButton(
                key: const Key('workshop-firmware-refresh'),
                tooltip: '刷新版本列表',
                onPressed: _firmwareLoading
                    ? null
                    : () => _loadFirmwareCatalog(force: true),
                icon: const Icon(Icons.refresh),
              ),
          ],
        ),
        if (_firmwareExpanded) ...[
          Row(
            children: [
              Expanded(
                child: TextField(
                  key: const Key('workshop-firmware-local'),
                  controller: _firmwareLocal,
                  decoration: const InputDecoration(
                    isDense: true,
                    border: OutlineInputBorder(),
                    labelText: '本地版本文件夹（可选）',
                    helperText: '留空则读取 GitHub 上的发布版本',
                  ),
                  onSubmitted: (_) => _useFirmwareLocal(),
                ),
              ),
              const SizedBox(width: 8),
              OutlinedButton(
                key: const Key('workshop-firmware-local-load'),
                onPressed: _firmwareBusy ? null : _useFirmwareLocal,
                child: const Text('加载文件夹'),
              ),
            ],
          ),
          Row(
            children: [
              OutlinedButton.icon(
                key: const Key('workshop-firmware-probe'),
                onPressed: _firmwareBusy ? null : _probeFirmwareDevice,
                icon: const Icon(Icons.usb, size: 18),
                label: Text(_firmwareBusy ? '处理中…' : '检查手表连接'),
              ),
            ],
          ),
          if (_firmwareStatus != null)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: SelectableText(
                _firmwareStatus!,
                style: theme.textTheme.bodySmall,
              ),
            ),
          if (_firmwareLoading)
            const Padding(
              padding: EdgeInsets.only(top: 8),
              child: LinearProgressIndicator(),
            ),
          if (_firmwareError != null)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Text(
                '版本列表读取失败：$_firmwareError',
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.error,
                ),
              ),
            ),
          if (!_firmwareLoading &&
              _firmwareError == null &&
              _firmwareReleases.isEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Text(
                'GitHub 上还没有可自动烧录的版本；旧 release 只能手动下载。',
                style: theme.textTheme.bodySmall,
              ),
            ),
          for (final release in _firmwareReleases)
            Padding(
              key: Key('workshop-firmware-${release.tag}'),
              padding: const EdgeInsets.only(top: 8),
              child: Container(
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  border: Border.all(color: theme.colorScheme.outlineVariant),
                  borderRadius: BorderRadius.circular(12),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            release.version,
                            style: theme.textTheme.titleSmall,
                          ),
                        ),
                        Text(
                          release.tag.startsWith('local-')
                              ? '本地 · ${release.flashScheme}'
                              : release.flashScheme,
                          style: theme.textTheme.labelSmall,
                        ),
                      ],
                    ),
                    const SizedBox(height: 2),
                    Text(
                      release.legacy
                          ? '旧版本 · 没有版本清单 · 仅可手动下载'
                          : '${release.tag} · ${release.channel} · '
                              '固件布局 ${release.layoutId}',
                      style: theme.textTheme.bodySmall,
                    ),
                    if (!release.legacy) ...[
                      const SizedBox(height: 2),
                      Text(
                        release.artifacts
                            .map((a) => _artifactLabel(a.role))
                            .join(' · '),
                        style: theme.textTheme.bodySmall?.copyWith(
                          color: theme.colorScheme.onSurfaceVariant,
                        ),
                      ),
                      const SizedBox(height: 6),
                      if (release.hasApp || release.hasBw16)
                        FilledButton.tonalIcon(
                          key: Key('workshop-firmware-flash-${release.tag}'),
                          onPressed: _firmwareBusy
                              ? null
                              : () => _flashFirmwareRelease(release),
                          icon: const Icon(Icons.system_update_alt, size: 18),
                          label: const Text('烧录这个版本'),
                        )
                      else
                        Text(
                          '此版本没有可写入的产物',
                          style: theme.textTheme.bodySmall,
                        ),
                    ],
                  ],
                ),
              ),
            ),
          const SizedBox(height: 4),
          Text(
            '只列出可以自动烧录的版本；更旧的版本需要手动下载。',
            style: theme.textTheme.bodySmall,
          ),
        ],
      ],
    );
  }

  /// Origin the embedded OpenCode page may load.
  ///
  /// The documented backend contract serves the pairing page on the configured
  /// backend origin. The current LAN backend publishes the OpenCode container
  /// on a separate port of the same advertised host, so the exact origin is
  /// accepted only when its scheme and host match the address the user typed.
  /// A page on any other host is rejected by the pane (the backend origin is
  /// passed so the policy mismatch is shown instead of silently widening).
  Uri? _openCodeOrigin(Uri page) {
    final base = _remoteBaseUri;
    if (base == null) return null;
    final sameHost = page.userInfo.isEmpty &&
        page.scheme.toLowerCase() == base.scheme.toLowerCase() &&
        page.host.toLowerCase() == base.host.toLowerCase();
    if (!sameHost) return base;
    return Uri(scheme: page.scheme, host: page.host, port: page.port);
  }

  Future<void> _openProposedWrite(WorkshopChatRelease release) async {
    if (!mounted || _freezeActive || !Platform.isAndroid) return;
    await showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (_) => WorkshopAndroidReleaseWrite(
        prebuilt: WorkshopAndroidPrebuiltRelease(
          tag: release.tag,
          manifestSha256: release.manifestSha256,
          zipBase64: release.zipBase64,
        ),
      ),
    );
  }

  Widget _right({bool compactShared = false}) {
    final author = _author;
    final page = _authorPage;
    final scoped =
        author is WorkshopScopedChat ? author as WorkshopScopedChat : null;
    if (_sharedWebAuthor && author != null) {
      final shared = author;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (!compactShared)
            Wrap(
              alignment: WrapAlignment.end,
              children: [
                TextButton(
                  onPressed: _startingAuthor ||
                          _freezeActive ||
                          _deploymentOperationActive
                      ? null
                      : () => _reconnectAuthor(shared),
                  child: const Text('刷新共享创作页'),
                ),
                TextButton(
                  onPressed: _startingAuthor ||
                          _freezeActive ||
                          _deploymentOperationActive
                      ? null
                      : () => _stopAuthor(shared),
                  child: const Text('关闭创作页面'),
                ),
              ],
            ),
          Expanded(
            child: page == null
                ? Center(
                    child: Padding(
                      padding: const EdgeInsets.all(24),
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          const Text('共享创作页暂时不可用。'),
                          if (_authorLoadFailed) ...[
                            const SizedBox(height: 6),
                            Text(
                              _authorStatus,
                              textAlign: TextAlign.center,
                            ),
                          ],
                          const SizedBox(height: 12),
                          OutlinedButton(
                            onPressed: _startingAuthor ||
                                    _freezeActive ||
                                    _deploymentOperationActive
                                ? null
                                : () => _reconnectAuthor(shared),
                            child: const Text('重新打开共享创作页'),
                          ),
                        ],
                      ),
                    ),
                  )
                : ExcludeFocus(
                    excluding: _freezeActive,
                    child: AbsorbPointer(
                      absorbing: _freezeActive,
                      child: WorkshopOpenCodePane(
                        url: page,
                        backendOrigin: _openCodeOrigin(page),
                        // ignore: invalid_use_of_visible_for_testing_member
                        debugWebViewBuilder: widget.openCodeDebugWebViewBuilder,
                        onLoadFailure: (_) {
                          if (mounted) {
                            setState(() => _authorLoadFailed = true);
                          }
                        },
                      ),
                    ),
                  ),
          ),
          if (_authorLoadFailed && page != null)
            const Padding(
              padding: EdgeInsets.fromLTRB(12, 0, 12, 8),
              child: Text('共享创作页没有加载成功，请刷新入口。当前草稿与提案仍然保留。'),
            ),
        ],
      );
    }
    if (scoped != null) {
      final authoring = author as WorkshopAuthor;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            alignment: WrapAlignment.end,
            children: [
              TextButton(
                onPressed: _startingAuthor ||
                        _freezeActive ||
                        _deploymentOperationActive
                    ? null
                    : () => _stopAuthor(authoring),
                child: const Text('停止 OpenCode 创作'),
              ),
            ],
          ),
          if (author is WorkshopChatProposals)
            WorkshopChatProposalCard(
              proposals: author as WorkshopChatProposals,
              enabled: !_freezeActive,
              onOpen: Platform.isAndroid ? _openProposedWrite : null,
            ),
          Expanded(
            child: ExcludeFocus(
              excluding: _freezeActive,
              child: AbsorbPointer(
                absorbing: _freezeActive,
                child: WorkshopChatPane(
                  chat: scoped,
                  enabled: !_freezeActive,
                ),
              ),
            ),
          ),
        ],
      );
    }
    if (author != null && page != null) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            alignment: WrapAlignment.end,
            children: [
              if (_lan case final lan?)
                ListenableBuilder(
                  listenable: lan,
                  builder: (_, __) => lan.authorWebAvailable
                      ? TextButton(
                          onPressed: _startingAuthor ||
                                  _freezeActive ||
                                  _working ||
                                  _deploymentOperationActive
                              ? null
                              : () => _openSharedDesktopAuthor(lan),
                          child: const Text('打开手机同步创作'),
                        )
                      : const SizedBox.shrink(),
                ),
              TextButton(
                onPressed: _startingAuthor ||
                        _freezeActive ||
                        _deploymentOperationActive
                    ? null
                    : () => _reconnectAuthor(author),
                child: const Text('重新连接 OpenCode 网页'),
              ),
              TextButton(
                onPressed: _startingAuthor ||
                        _freezeActive ||
                        _deploymentOperationActive
                    ? null
                    : () => _stopAuthor(author),
                child: const Text('停止 OpenCode'),
              ),
            ],
          ),
          if (_authorLoadFailed)
            const Padding(
              padding: EdgeInsets.fromLTRB(12, 0, 12, 8),
              child: Text('无法加载本机 OpenCode 页面，请重新连接。当前草稿保留。'),
            ),
          Expanded(
            child: ExcludeFocus(
              excluding: _freezeActive,
              child: AbsorbPointer(
                absorbing: _freezeActive,
                child: WorkshopOpenCodePane(
                  url: page,
                  backendOrigin: _openCodeOrigin(page),
                  // ignore: invalid_use_of_visible_for_testing_member
                  debugWebViewBuilder: widget.openCodeDebugWebViewBuilder,
                  onLoadFailure: (_) {
                    if (mounted) setState(() => _authorLoadFailed = true);
                  },
                ),
              ),
            ),
          ),
        ],
      );
    }
    final authoringAvailable = _authoringAvailable;
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(
              _singleOwnerWorkspace
                  ? '本机工坊和手机共享同一个 Windows 工程。'
                      '预览、冻结和打包都在共享创作页里完成。'
                  : authoringAvailable
                      ? _authorStatus
                      : '这个局域网工坊只开放预览、冻结和打包，不开放 OpenCode 创作。'
                          '① 预览和 ② 打包仍可正常使用。',
              textAlign: TextAlign.center,
            ),
            if (_runtime case RemoteWorkshopRuntime(authorWebAvailable: true))
              const Padding(
                padding: EdgeInsets.only(top: 8),
                child: Text(
                  '不能发送消息时，请先在电脑工坊连接 OpenCode Go；手机不用登录。',
                  textAlign: TextAlign.center,
                ),
              ),
            const SizedBox(height: 12),
            if (_singleOwnerWorkspace)
              const Text(
                '点左侧「打开创作页」，OpenCode 会在这个窗口里打开。',
                textAlign: TextAlign.center,
              )
            else if (_lan case final lan?)
              ListenableBuilder(
                listenable: lan,
                builder: (_, __) => _authorStartButton(
                  authoringAvailable,
                  shared: lan.authorWebAvailable,
                  singleOwner: lan.singleOwner,
                ),
              )
            else
              _authorStartButton(authoringAvailable),
          ],
        ),
      ),
    );
  }

  Widget _authorStartButton(
    bool authoringAvailable, {
    bool shared = false,
    bool singleOwner = false,
  }) {
    final enabled = singleOwner || shared || authoringAvailable;
    return OutlinedButton(
      onPressed:
          !enabled || _startingAuthor || _working || _deploymentOperationActive
              ? null
              : _openAuthor,
      child: Text(
        !enabled
            ? '此工坊不开放创作'
            : _startingAuthor
                ? '正在启动…'
                : singleOwner
                    ? '打开共享创作页'
                    : shared
                        ? '打开手机同步创作'
                        : '启动 OpenCode 创作',
      ),
    );
  }

  Future<String?> _openJoinScanner(BuildContext context) =>
      Navigator.of(context).push<String>(
        MaterialPageRoute(
          fullscreenDialog: true,
          builder: (_) => const WorkshopJoinScannerPage(),
        ),
      );

  Future<void> _scanJoin() async {
    if (_connecting || _scanning) return;
    setState(() => _scanning = true);
    final String? raw;
    try {
      raw = await (widget.joinScanner ?? _openJoinScanner)(context);
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _scanning = false;
        _manualJoinExpanded = true;
        _connectError = '无法打开扫码页。';
      });
      return;
    }
    if (!mounted) return;
    setState(() => _scanning = false);
    if (raw == null || raw.isEmpty) return;
    final WorkshopJoinPayload payload;
    try {
      payload = decodeWorkshopJoinPayload(raw);
    } on FormatException {
      if (!mounted) return;
      setState(() {
        _manualJoinExpanded = true;
        _connectError = '二维码无效，请扫描电脑上的工坊连接码。';
      });
      return;
    }
    _backendAddress.text = payload.api.toString();
    _pairCode.text = payload.code;
    setState(() => _connectError = null);
    await _connectBackend();
  }

  Future<void> _connectBackend() async {
    if (_connecting || (_sharedDeviceWorker?.writeActive ?? false)) return;
    FocusScope.of(context).unfocus();
    setState(() {
      _connecting = true;
      _connectError = null;
    });
    WorkshopRuntime? connected;
    var ownsConnected = false;
    var adopted = false;
    try {
      final base = parseWorkshopBackendUri(_backendAddress.text);
      final code = _pairCode.text.trim();
      if (!RegExp(r'^[\x21-\x7E]{1,64}$').hasMatch(code)) {
        throw const FormatException('配对码需要 1–64 个英文字母、数字或符号。');
      }
      final factory = widget.remoteRuntimeFactory ??
          (Uri baseUri, String pairCode) =>
              RemoteWorkshopRuntime(baseUri, pairCode);
      connected = factory(base, code);
      ownsConnected = widget.runtime == null;
      await connected.initialize();
      if (!mounted) {
        if (ownsConnected) _disposeRuntime(connected);
        return;
      }
      if (_sharedDeviceWorker?.writeActive ?? false) {
        throw StateError('共享写入进行中，暂不切换设备客户端。');
      }
      _releaseOwnedRuntime();
      _runtimeOwnershipEpoch++;
      setState(() {
        _runtime = connected;
        _ownsRuntime = ownsConnected;
        _remoteBaseUri = base;
        _resetWorkshopState();
        _connectError = null;
      });
      adopted = true;
      if (connected is WorkshopAuthorWebCapability &&
          (connected as WorkshopAuthorWebCapability).authorWebAvailable) {
        _startSharedDeviceWorker(base, code);
      }
      unawaited(_loadInitialBuild());
    } catch (error) {
      if (connected != null && ownsConnected && !adopted) {
        _disposeRuntime(connected);
      }
      if (mounted) {
        setState(() {
          _manualJoinExpanded = true;
          _connectError = '$error';
        });
      }
    } finally {
      if (mounted) setState(() => _connecting = false);
    }
  }

  /// Leaves the LAN backend and returns to the connect form. Credentials are
  /// intentionally not persisted anywhere.
  Future<void> _disconnectBackend() async {
    if (_connecting ||
        _working ||
        _startingAuthor ||
        _deploymentOperationActive ||
        (_sharedDeviceWorker?.writeActive ?? false)) {
      return;
    }
    await _closeWorkshop();
    if (!mounted) return;
    _releaseOwnedRuntime();
    setState(() {
      _runtime = null;
      _remoteBaseUri = null;
      _resetWorkshopState();
    });
  }

  void _resetWorkshopState() {
    _author = null;
    _authorPage = null;
    _sharedWebAuthor = false;
    _embeddedAuthorApi = null;
    _embeddedAuthorToken = null;
    _embeddedAuthorPage = null;
    _embeddedWebOpen = false;
    _sharedEntryError = null;
    _authorPreviewId = null;
    _lastAuthorPreviewId = null;
    _authorPreviewAttemptedId = null;
    _authorPreviewDropped = false;
    _authorPreviewReconnecting = false;
    _stopAuthorPreviewPolling();
    _stopSharedDeviceWorker();
    _preview = null;
    _candidate = null;
    _playing = null;
    _deployable = null;
    _deployment = null;
    _feed.clear();
    _feed.showBlack();
    _phonePane = 0;
    _working = false;
    _startingAuthor = false;
    _manualJoinExpanded = false;
    _scanning = false;
    _authorStatus = '无需连接模型即可试玩和构建示例。';
    _authorLoadFailed = false;
    _previewStatus = '尚未试玩';
    _buildStatus = '尚未构建';
    _releaseManifestSha256 = null;
    _releasePrebuilt = null;
    _freezeActive = false;
    _lastBuild = null;
    _savedBuilds = const [];
    _historyExpanded = false;
    _historyLoading = false;
    _historyError = null;
    _selectedSavedBuild = null;
    _ownedSavedVersion = null;
    _flashBlocked = false;
    _authorPreviewVersion = null;
    _interactionEpoch++;
    _closing = null;
  }

  Widget _connectScaffold(BuildContext context) {
    final theme = Theme.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('Crabit App 工坊')),
      body: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(24),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 460),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_needsBackend && Platform.isAndroid) ...[
                  OutlinedButton.icon(
                    key: const Key('workshop-public-firmware-open'),
                    onPressed: () => Navigator.of(context).push(
                      MaterialPageRoute<void>(
                        builder: (_) => const WorkshopPublicFirmwarePage(),
                      ),
                    ),
                    icon: const Icon(Icons.cloud_download_outlined),
                    label: const Text('公开固件库（无需连接电脑）'),
                  ),
                  const SizedBox(height: 12),
                  const WorkshopAndroidUsbProbe(),
                  if (kDebugMode) ...[
                    const SizedBox(height: 12),
                    const WorkshopAndroidLocalUpdateEntry(),
                  ],
                  const SizedBox(height: 24),
                ],
                const Icon(Icons.dns_outlined, size: 48),
                const SizedBox(height: 12),
                const Text(
                  '连接电脑上的 App 工坊后端',
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 16),
                ),
                const SizedBox(height: 8),
                Text(
                  _canScanJoin
                      ? '在电脑上开启工坊后，扫描电脑显示的二维码。'
                          '电脑和手机需要连同一个 Wi-Fi。'
                      : '在电脑上开启工坊后，填写它显示的地址和配对码。'
                          '电脑和手机需要连同一个 Wi-Fi。',
                  textAlign: TextAlign.center,
                  style: theme.textTheme.bodySmall,
                ),
                const SizedBox(height: 20),
                if (_canScanJoin) ...[
                  FilledButton.icon(
                    key: const Key('workshop-scan-join'),
                    onPressed: _connecting || _scanning ? null : _scanJoin,
                    icon: const Icon(Icons.qr_code_scanner),
                    label: Text(
                      _scanning ? '正在打开相机…' : '扫描电脑上的二维码',
                    ),
                  ),
                  if (!_manualJoinExpanded) ...[
                    const SizedBox(height: 4),
                    TextButton(
                      key: const Key('workshop-manual-join-toggle'),
                      onPressed: _connecting
                          ? null
                          : () => setState(() => _manualJoinExpanded = true),
                      child: const Text('无法扫码？手动连接'),
                    ),
                  ],
                ],
                if (!_canScanJoin || _manualJoinExpanded) ...[
                  const SizedBox(height: 12),
                  TextField(
                    key: const Key('workshop-backend-address'),
                    controller: _backendAddress,
                    enabled: !_connecting,
                    autocorrect: false,
                    keyboardType: TextInputType.url,
                    textInputAction: TextInputAction.next,
                    decoration: const InputDecoration(
                      labelText: '后端地址',
                      hintText: '192.0.2.1:8770',
                      helperText: '主机:端口，也可以填写完整 http 地址',
                      border: OutlineInputBorder(),
                    ),
                  ),
                  const SizedBox(height: 12),
                  TextField(
                    key: const Key('workshop-backend-code'),
                    controller: _pairCode,
                    enabled: !_connecting,
                    autocorrect: false,
                    enableSuggestions: false,
                    keyboardType: TextInputType.visiblePassword,
                    textInputAction: TextInputAction.done,
                    maxLength: 64,
                    inputFormatters: [
                      FilteringTextInputFormatter.deny(RegExp(r'\s')),
                    ],
                    onSubmitted: (_) => unawaited(_connectBackend()),
                    decoration: const InputDecoration(
                      labelText: '配对码 / 访问令牌',
                      hintText: '6 位数字或自定义长令牌',
                      helperText: '公网部署请设置 16 位以上的随机令牌',
                      border: OutlineInputBorder(),
                      // The 0/64 counter adds noise under this field.
                      counterText: '',
                    ),
                  ),
                ],
                if (_connectError case final error?) ...[
                  const SizedBox(height: 4),
                  Text(
                    '连接失败：$error',
                    key: const Key('workshop-connect-error'),
                    style: theme.textTheme.bodySmall
                        ?.copyWith(color: theme.colorScheme.error),
                  ),
                ],
                if (!_canScanJoin || _manualJoinExpanded) ...[
                  const SizedBox(height: 12),
                  FilledButton(
                    key: const Key('workshop-connect'),
                    onPressed: _connecting ? null : _connectBackend,
                    child: _connecting
                        ? const Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              SizedBox(
                                width: 16,
                                height: 16,
                                child:
                                    CircularProgressIndicator(strokeWidth: 2),
                              ),
                              SizedBox(width: 8),
                              Text('正在连接…'),
                            ],
                          )
                        : const Text('连接'),
                  ),
                ],
                const SizedBox(height: 8),
                Text(
                  '地址和配对码只保存在本次运行的内存中；重新打开 App 需要再次输入。',
                  textAlign: TextAlign.center,
                  style: theme.textTheme.bodySmall,
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  PreferredSizeWidget _sharedAuthorToolbar(WorkshopAuthor author) {
    final preview = _phonePane == 0;
    final enabled =
        !_startingAuthor && !_freezeActive && !_deploymentOperationActive;
    return AppBar(
      key: const Key('workshop-shared-toolbar'),
      toolbarHeight: 48,
      title: Text(preview ? '预览' : '工坊'),
      actions: [
        IconButton(
          tooltip: preview ? '返回对话' : '打开预览',
          icon:
              Icon(preview ? Icons.chat_bubble_outline : Icons.watch_outlined),
          onPressed: () => setState(() => _phonePane = preview ? 1 : 0),
        ),
        PopupMenuButton<String>(
          tooltip: '更多',
          onSelected: (action) {
            switch (action) {
              case 'refresh':
                unawaited(_reconnectAuthor(author));
              case 'close':
                unawaited(_stopAuthor(author));
              case 'disconnect':
                unawaited(_disconnectBackend());
            }
          },
          itemBuilder: (_) => [
            PopupMenuItem(
              value: 'refresh',
              enabled: enabled,
              child: const Text('刷新共享创作页'),
            ),
            PopupMenuItem(
              value: 'close',
              enabled: enabled,
              child: const Text('关闭创作页面'),
            ),
            PopupMenuItem(
              value: 'disconnect',
              enabled: enabled && !_connecting && !_working,
              child: const Text('断开/更换后端'),
            ),
          ],
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    if (_runtime == null) return _connectScaffold(context);
    final author = _author;
    final compactShared =
        _remoteBaseUri != null && _sharedWebAuthor && author != null;
    final embeddedApi = _embeddedAuthorApi;
    final embeddedToken = _embeddedAuthorToken;
    final embeddedPage = _embeddedAuthorPage;
    final embeddedView = embeddedApi != null && embeddedToken != null
        ? _embeddedAuthor(embeddedApi, embeddedToken, embeddedPage)
        : null;
    return PopScope(
      canPop: !_deploymentOperationActive,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && _deploymentOperationActive) {
          // Back is the same normal-close intent as the window X: abort a
          // still-preflighting operation, never a running writer/verify.
          _deployment?.requestPreflightAbort();
          ScaffoldMessenger.maybeOf(context)?.showSnackBar(
            const SnackBar(
              content: Text(
                '窗口关闭会中止尚未启动的预检；已启动的 A7 写入/验证不会被取消，'
                '也不会被结束。请等它返回后再离开。',
              ),
            ),
          );
        }
      },
      child: Scaffold(
        appBar: embeddedView != null
            ? null
            : compactShared
                ? _sharedAuthorToolbar(author)
                : AppBar(
                    title: const Text('Crabit App 工坊'),
                    actions: [
                      if (_remoteBaseUri != null)
                        IconButton(
                          key: const Key('workshop-disconnect'),
                          tooltip: '断开/更换后端',
                          onPressed: _connecting ||
                                  _working ||
                                  _startingAuthor ||
                                  _deploymentOperationActive
                              ? null
                              : () => unawaited(_disconnectBackend()),
                          icon: const Icon(Icons.link_off),
                        ),
                    ],
                  ),
        body: embeddedView ??
            LayoutBuilder(builder: (context, bounds) {
              if (compactShared) {
                return SafeArea(
                  top: false,
                  bottom: false,
                  child: IndexedStack(
                    index: _phonePane,
                    children: [
                      TickerMode(
                        enabled: _phonePane == 0,
                        child: _left(compact: true),
                      ),
                      TickerMode(
                        enabled: _phonePane == 1,
                        child: _right(compactShared: true),
                      ),
                    ],
                  ),
                );
              }
              // Two columns need width for the preview and height for the watch.
              // A phone in landscape is wide but short, so it keeps the single
              // pane instead of squeezing both.
              final wide = bounds.maxWidth >= _splitBreakpoint &&
                  bounds.maxHeight >= 560;
              if (!_authoringAvailable) {
                if (!wide) return _left(compact: true);
                return Center(
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 560),
                    child: _left(),
                  ),
                );
              }
              if (wide) {
                return Row(
                  children: [
                    Expanded(child: _left()),
                    const VerticalDivider(width: 1),
                    Expanded(flex: 2, child: _right()),
                  ],
                );
              }
              return Column(
                children: [
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
                    // A landscape phone is wide; a full-width switch looks like a
                    // toolbar, so keep it at thumb scale and centred.
                    child: Center(
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(maxWidth: 420),
                        child: SegmentedButton<int>(
                          key: const Key('workshop-pane-switch'),
                          expandedInsets: EdgeInsets.zero,
                          segments: const [
                            ButtonSegment(
                              value: 0,
                              icon: Icon(Icons.smart_display_outlined),
                              label: Text('预览'),
                            ),
                            ButtonSegment(
                              value: 1,
                              icon: Icon(Icons.chat_bubble_outline),
                              label: Text('创作'),
                            ),
                          ],
                          selected: {_phonePane},
                          onSelectionChanged: (selection) =>
                              setState(() => _phonePane = selection.first),
                        ),
                      ),
                    ),
                  ),
                  Expanded(
                    child: IndexedStack(
                      index: _phonePane,
                      children: [
                        TickerMode(
                            enabled: _phonePane == 0,
                            child: _left(compact: true)),
                        TickerMode(enabled: _phonePane == 1, child: _right()),
                      ],
                    ),
                  ),
                ],
              );
            }),
      ),
    );
  }
}

/// Shows a packed release version while keeping the full manifest digest
/// behind one explicit expansion.
class WorkshopReleaseManifestDetails extends StatelessWidget {
  const WorkshopReleaseManifestDetails({
    super.key,
    required this.sha256,
  });

  final String sha256;

  @override
  Widget build(BuildContext context) => ExpansionTile(
        key: const Key('workshop-release-manifest-details'),
        tilePadding: EdgeInsets.zero,
        childrenPadding: const EdgeInsets.only(bottom: 8),
        title: Text(
          '查看清单校验值（详情）',
          style: Theme.of(context).textTheme.bodySmall,
        ),
        children: [
          SelectableText(
            sha256,
            key: const Key('workshop-release-manifest'),
          ),
        ],
      );
}
