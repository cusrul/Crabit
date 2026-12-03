import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart' show ScrollDirection;
import 'package:hive_flutter/hive_flutter.dart';

import '../../../core/usb/usb_device_client.dart';
import '../../../core/usb/usb_device_gateway.dart';
import '../../../core/usb/usb_script_protocol.dart';
import '../../../core/scripts/deepseek_key_store.dart';
import '../../../core/scripts/deepseek_script_client.dart';
import '../../../core/scripts/usb_script.dart';
import '../../../core/scripts/usb_script_composer.dart';
import '../../../core/scripts/usb_script_repository.dart';
import '../../../core/scripts/workshop_script_link.dart';
import '../../../core/managers/storage_manager.dart';
import '../../../core/managers/ble_manager.dart' show bleTimingEnabled;

const _examples = <UsbScript>[
  UsbScript(
      id: 'example-text', title: '输入字符', body: 'STRING Hello from Crabit'),
  UsbScript(id: 'example-delay', title: '等待 100ms', body: 'DELAY 100'),
  UsbScript(id: 'example-enter', title: '回车', body: 'ENTER'),
];
const _runNoticeSeenKey = 'usb_run_notice_seen';

class BadUsbPage extends StatefulWidget {
  const BadUsbPage({
    super.key,
    this.repository,
    this.gateway,
    this.aiClient,
    this.aiKeyStore,
    this.settings,
  });

  /// Injected for deterministic tests; production uses the initialized settings box.
  final UsbScriptRepository? repository;
  final UsbDeviceGateway? gateway;
  final ScriptWritingClient? aiClient;
  final DeepSeekKeyStore? aiKeyStore;
  final Box<dynamic>? settings;

  @override
  State<BadUsbPage> createState() => _BadUsbPageState();
}

class _BadUsbPageState extends State<BadUsbPage>
    with SingleTickerProviderStateMixin, WidgetsBindingObserver {
  late final TabController _tabController;
  final _scriptController = TextEditingController();
  final _aiSandboxController = TextEditingController();
  final _aiSandboxFocus = FocusNode();
  final _nameController = TextEditingController();
  final _aiModelController = TextEditingController(text: 'deepseek-flash');
  final _aiKeyController = TextEditingController();
  final _aiPromptController = TextEditingController();
  final _aiPromptFocus = FocusNode();
  final _aiChatScroll = ScrollController();
  final _aiChatEnd = GlobalKey();
  int _aiScrollInteraction = 0;
  final _aiChatPointers = <int>{};
  final _aiMessages = <DeepSeekMessage>[];
  late final UsbScriptRepository _repository;
  late final UsbDeviceGateway _gateway;
  late final UsbDeviceClient _deviceClient;
  late final ScriptWritingClient _aiClient;
  late final DeepSeekKeyStore _aiKeyStore;
  Box<dynamic>? _settings;
  bool _runNoticeSeen = false;
  bool _runNoticeDismissed = false;
  List<UsbScript> _scripts = [];
  bool _loading = true;
  bool _saving = false;
  bool _aiBusy = false;
  bool _aiKeyBusy = false;
  bool _aiKeyLoaded = false;
  bool _aiKeyVisible = false;
  bool _aiKeyReplacing = false;
  bool _aiSettingsOpen = false;
  bool _aiShowDraft = false;
  String? _aiSavedKey;
  String? _aiKeyError;
  String? _aiError;
  String? _aiDraftNotice;
  String _sandboxText = '';
  DeepSeekCancelToken? _aiCancel;
  String? _error;
  String? _editingScriptId;
  UsbDeviceReply? _deviceReply;
  String? _deviceError;
  String? _deviceProgress;
  bool _deviceBusy = false;
  bool _appVisible = true;
  bool _pageVisible = true;
  Timer? _statusPoll;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _tabController = TabController(length: 3, vsync: this)
      ..addListener(_syncStatusPolling);
    _scriptController.addListener(_onDraftChanged);
    _aiSandboxController.addListener(_onSandboxChanged);
    _aiSandboxFocus.addListener(_onDraftChanged);
    _aiPromptFocus.addListener(_onDraftChanged);
    _settings = widget.settings ??
        (Hive.isBoxOpen(StorageManager.boxSettings)
            ? Hive.box(StorageManager.boxSettings)
            : null);
    _runNoticeSeen = _settings?.get(_runNoticeSeenKey) == true;
    _repository = widget.repository ?? HiveUsbScriptRepository(_settings!);
    _gateway = widget.gateway ?? BleUsbDeviceGateway();
    _deviceClient = UsbDeviceClient(gateway: _gateway);
    _aiClient = widget.aiClient ?? DeepSeekScriptClient();
    _aiKeyStore = widget.aiKeyStore ?? SecureDeepSeekKeyStore();
    WorkshopScriptLink.instance.changes.addListener(_onSharedScriptsChanged);
    _loadAiKey();
    _loadScripts();
    if (_gateway is SessionUsbDeviceGateway && _gateway.isProductReady) {
      unawaited(_discoverKeyboard());
    }
  }

  Future<void> _discoverKeyboard() async {
    try {
      await (_gateway as SessionUsbDeviceGateway).discoverKeyboardCapability();
    } on Object {
      return;
    }
    if (mounted) setState(() {});
  }

  Future<void> _loadAiKey() async {
    try {
      final stored = (await _aiKeyStore.read())?.trim();
      if (!mounted) return;
      setState(() {
        _aiSavedKey = stored == null || stored.isEmpty ? null : stored;
        _aiKeyLoaded = true;
      });
    } on Object {
      if (!mounted) return;
      setState(() {
        _aiKeyLoaded = true;
        _aiKeyError = '无法读取已保存的 API Key；本次可手动输入。';
      });
    }
  }

  String? get _aiKeyForGeneration {
    final typed = _aiKeyController.text.trim();
    if (typed.isNotEmpty) return typed;
    if (_aiKeyReplacing) return null;
    return _aiSavedKey;
  }

  Future<void> _rememberAiKey() async {
    if (_aiKeyBusy) return;
    final String key;
    try {
      key = normalizeDeepSeekApiKey(_aiKeyController.text);
    } on FormatException catch (error) {
      setState(() => _aiKeyError = error.message);
      return;
    }
    setState(() {
      _aiKeyBusy = true;
      _aiKeyError = null;
    });
    try {
      await _aiKeyStore.write(key);
      if (!mounted) return;
      setState(() {
        _aiSavedKey = key;
        _aiKeyController.clear();
        _aiKeyVisible = false;
        _aiKeyReplacing = false;
        _aiKeyError = null;
      });
    } on Object {
      if (!mounted) return;
      setState(() {
        _aiKeyError = '无法确认 API Key 是否已保存；可继续使用或稍后重试。';
      });
    } finally {
      if (mounted) setState(() => _aiKeyBusy = false);
    }
  }

  Future<void> _clearAiKey() async {
    if (_aiKeyBusy) return;
    setState(() {
      _aiKeyBusy = true;
      _aiKeyError = null;
    });
    try {
      await _aiKeyStore.delete();
      if (!mounted) return;
      setState(() {
        _aiSavedKey = null;
        _aiKeyController.clear();
        _aiKeyVisible = false;
        _aiKeyReplacing = false;
        _aiKeyError = null;
      });
    } on Object {
      if (!mounted) return;
      setState(() {
        _aiKeyError = '无法确认 API Key 是否已清除；请重试。';
      });
    } finally {
      if (mounted) setState(() => _aiKeyBusy = false);
    }
  }

  void _startReplaceAiKey() {
    setState(() {
      _aiKeyReplacing = true;
      _aiKeyController.clear();
      _aiKeyVisible = false;
      _aiKeyError = null;
    });
  }

  void _cancelReplaceAiKey() {
    setState(() {
      _aiKeyReplacing = false;
      _aiKeyController.clear();
      _aiKeyVisible = false;
      _aiKeyError = null;
    });
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _pageVisible = TickerMode.valuesOf(context).enabled;
    _syncStatusPolling();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _appVisible = state == AppLifecycleState.resumed;
    _syncStatusPolling();
  }

  void _onDraftChanged() {
    if (mounted) setState(() {});
  }

  void _onSandboxChanged() {
    final text = _aiSandboxController.text;
    if (text == _sandboxText) return;
    _sandboxText = text;
    if (mounted) setState(() {});
  }

  Future<void> _loadScripts() async {
    try {
      final scripts = await _repository.load();
      if (!mounted) return;
      setState(() {
        _scripts = scripts;
        _loading = false;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = '无法读取本地脚本：$error';
      });
    }
  }

  @override
  void dispose() {
    WorkshopScriptLink.instance.changes.removeListener(_onSharedScriptsChanged);
    _scriptController.removeListener(_onDraftChanged);
    _scriptController.dispose();
    _aiSandboxController.removeListener(_onSandboxChanged);
    _aiSandboxController.dispose();
    _aiSandboxFocus.removeListener(_onDraftChanged);
    _aiSandboxFocus.dispose();
    _nameController.dispose();
    _aiCancel?.cancel();
    _aiSavedKey = null;
    _aiModelController.dispose();
    _aiKeyController.dispose();
    _aiPromptController.dispose();
    _aiPromptFocus.removeListener(_onDraftChanged);
    _aiPromptFocus.dispose();
    _aiChatScroll.dispose();
    _statusPoll?.cancel();
    _tabController.removeListener(_syncStatusPolling);
    _tabController.dispose();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  void _onSharedScriptsChanged() {
    if (!mounted) return;
    unawaited(_loadScripts());
  }

  void _syncStatusPolling() {
    final activeState = _deviceReply?.state == UsbRamState.running ||
        _deviceReply?.state == UsbRamState.stopping;
    final shouldPoll = mounted && _appVisible && _pageVisible && activeState;
    if (shouldPoll && _statusPoll == null) {
      _statusPoll = Timer.periodic(const Duration(seconds: 2), (_) {
        final routeVisible = ModalRoute.of(context)?.isCurrent ?? true;
        if (routeVisible && !_deviceBusy) {
          unawaited(_refreshDeviceStatus(showError: false));
        }
      });
    } else if (!shouldPoll) {
      _statusPoll?.cancel();
      _statusPoll = null;
    }
  }

  Future<void> _performDeviceAction(
    Future<UsbDeviceReply> Function() operation, {
    bool showError = true,
  }) async {
    if (_deviceBusy) return;
    setState(() {
      _deviceBusy = true;
      _deviceError = null;
    });
    try {
      final reply = await operation();
      if (!mounted) return;
      setState(() => _deviceReply = reply);
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _deviceReply = _deviceClient.lastReply ?? _deviceReply;
        if (showError) _deviceError = 'USB 设备操作未完成：$error';
      });
    } finally {
      if (mounted) {
        setState(() {
          _deviceBusy = false;
          _deviceReply = _deviceClient.lastReply ?? _deviceReply;
        });
        _syncStatusPolling();
      }
    }
  }

  Future<void> _refreshDeviceStatus({bool showError = true}) =>
      _performDeviceAction(_deviceClient.status, showError: showError);

  Future<void> _uploadDraft() =>
      _performDeviceAction(() => _deviceClient.upload(_scriptController.text));

  Future<void> _runLocalScript(String source) async {
    if (_deviceBusy || !_gateway.isProductReady) return;
    final epoch = _deviceClient.readyEpoch;
    try {
      if (_gateway is SessionUsbDeviceGateway) {
        await (_gateway as SessionUsbDeviceGateway).discoverKeyboardCapability();
      }
      if (epoch == null || epoch != _deviceClient.readyEpoch) {
        throw StateError('设备连接已改变，请重新操作。');
      }
      validateUsbScript(source, capability: _deviceClient.keyboardCapability);
    } catch (error) {
      setState(() => _deviceError = '脚本无法运行：$error');
      return;
    }
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('运行到 Crabit？'),
        content: const Text(
            '将自动上传并校验，然后通过手表 USB 键盘执行一次。请确认连接的是自己的主机，并准备好目标窗口。建议脚本开头加入 DELAY 3000，留出切换窗口的时间。'),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消')),
          FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('运行一次')),
        ],
      ),
    );
    if (confirmed != true || !mounted || _deviceBusy ||
        epoch != _deviceClient.readyEpoch) return;
    var executionRequested = false;
    final operationWatch = bleTimingEnabled ? (Stopwatch()..start()) : null;
    await _performDeviceAction(() async {
      setState(() => _deviceProgress = '检查设备连接…');
      final status = await _deviceClient.status();
      if (epoch != _deviceClient.readyEpoch) throw StateError('设备连接已改变。');
      if (!status.usbConnected) throw StateError('手表 USB 尚未连接主机。');
      if ({UsbRamState.running, UsbRamState.stopping}.contains(status.state)) {
        throw StateError('设备仍在运行或停止上一个脚本。');
      }
      if (!mounted) throw StateError('页面已关闭，未执行。');
      setState(() => _deviceProgress = '上传并校验脚本…');
      final uploaded = await _deviceClient.upload(source);
      if (!mounted) throw StateError('页面已关闭，未执行。');
      setState(() => _deviceProgress = '请求执行…');
      executionRequested = true;
      try {
        final reply = await _deviceClient.run(uploaded.id);
        if (mounted) setState(() => _deviceProgress = '脚本运行中');
        return reply;
      } catch (_) {
        if (mounted) setState(() => _deviceProgress = '执行结果未知，请查询状态；不会自动重试');
        throw StateError('执行结果未知，请查询状态；不会自动重试。');
      }
    });
    if (mounted && !executionRequested) setState(() => _deviceProgress = null);
    if (operationWatch != null) {
      debugPrint(
          '[USB_TIMING] workflow us=${operationWatch.elapsedMicroseconds} runRequested=$executionRequested');
    }
  }

  Future<void> _runDeviceScript() async {
    final reply = _deviceReply;
    if (reply == null ||
        reply.state != UsbRamState.ready ||
        !_deviceClient.canRun(reply.id)) {
      return;
    }
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('确认运行键盘脚本'),
        content: const Text(
          '脚本将通过 USB 键盘向连接的主机发送按键。请先将输入焦点放到目标窗口，并确认主机已准备好接收输入。此功能只发送键盘按键，不控制鼠标。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('运行一次'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    await _performDeviceAction(() => _deviceClient.run(reply.id));
  }

  Future<void> _stopDeviceScript() async {
    final id = _deviceReply?.id;
    if (id == null || id == '00000000') return;
    await _performDeviceAction(() => _deviceClient.stop(id));
  }

  Future<void> _clearDeviceScript() async {
    final id = _deviceReply?.id;
    if (id == null || id == '00000000') return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('清除设备 RAM 脚本？'),
        content: const Text('这只会清除手表 RAM 中当前脚本，不会擦写 Flash。'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('清除 RAM'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    await _performDeviceAction(() => _deviceClient.clear(id));
  }

  Future<void> _saveScript() => _saveDraftBody(_scriptController.text);

  Future<void> _saveDraftBody(String body, {bool copy = false}) async {
    if (body.trim().isEmpty || _saving) return;
    final current =
        _scripts.where((script) => !copy && script.id == _editingScriptId);
    _nameController.text = current.isEmpty ? '' : current.first.title;
    final name = await showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('保存到本地脚本库'),
        content: TextField(
          controller: _nameController,
          autofocus: true,
          maxLength: 60,
          decoration: const InputDecoration(labelText: '脚本名称'),
          onSubmitted: (value) => Navigator.pop(context, value),
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(context), child: const Text('取消')),
          FilledButton(
              onPressed: () => Navigator.pop(context, _nameController.text),
              child: const Text('保存')),
        ],
      ),
    );
    if (name == null || name.trim().isEmpty || !mounted) return;
    final id =
        copy ? createUsbScriptId() : _editingScriptId ?? createUsbScriptId();
    final saved = await _persist(() => _repository.save(UsbScript(
          id: id,
          title: name.trim(),
          body: body,
        )));
    if (saved && mounted && !copy) setState(() => _editingScriptId = id);
  }

  Future<void> _importAiDraft() async {
    final body = _aiSandboxController.text;
    if (body.trim().isEmpty) return;
    if (_scriptController.text.isNotEmpty) {
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('替换工作台草稿？'),
          content: const Text('工作台当前文本将被替换，请先保存需要保留的内容。'),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(context, false),
                child: const Text('取消')),
            FilledButton(
                onPressed: () => Navigator.pop(context, true),
                child: const Text('确认替换')),
          ],
        ),
      );
      if (confirmed != true || !mounted) return;
    }
    _loadDraft(UsbScript(id: '', title: '', body: body));
  }

  Future<void> _deleteScript(UsbScript script) async {
    await _persist(() => _repository.delete(script.id));
  }

  Future<bool> _persist(Future<void> Function() operation) async {
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      await operation();
      final scripts = await _repository.load();
      if (mounted) {
        setState(() {
          _scripts = scripts;
          _error = null;
        });
        ScaffoldMessenger.of(context).showSnackBar(const SnackBar(
          content: Text('已保存到手机本地脚本库；未发送或执行。'),
        ));
      }
      return true;
    } catch (error) {
      if (mounted) setState(() => _error = '本地保存失败：$error');
      return false;
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  void _loadDraft(UsbScript script, {bool editExisting = false}) {
    setState(() {
      _editingScriptId = editExisting ? script.id : null;
      _scriptController.value = TextEditingValue(
        text: script.body,
        selection: TextSelection.collapsed(offset: script.body.length),
      );
    });
    _tabController.animateTo(0);
  }

  void _insert(String text) {
    final value = _scriptController.value;
    final selection = value.selection;
    final insertion = insertUsbScriptFragment(value.text, text,
        start: selection.start, end: selection.end);
    _editingScriptId =
        null; // A composition is a new script, not a source overwrite.
    _scriptController.value = TextEditingValue(
      text: insertion.text,
      selection: TextSelection.collapsed(offset: insertion.cursor),
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(
          title: const Text('USB 工具'),
          bottom: TabBar(controller: _tabController, tabs: const [
            Tab(icon: Icon(Icons.edit_note), text: '脚本工作台'),
            Tab(
                key: ValueKey('usb-device-tab'),
                icon: Icon(Icons.usb),
                text: '设备 RAM'),
            Tab(
                key: ValueKey('usb-ai-tab'),
                icon: Icon(Icons.auto_awesome),
                text: 'AI 编写'),
          ]),
        ),
        body: LayoutBuilder(builder: (context, bounds) {
          // With the keyboard up a phone body keeps ~400dp; the notice and
          // the library would leave the editor two lines.
          final tight = bounds.maxHeight < 460;
          final platform = Theme.of(context).platform;
          final mobile = platform == TargetPlatform.android ||
              platform == TargetPlatform.iOS;
          final showNotice =
              !tight && !_runNoticeSeen && !_runNoticeDismissed;
          if (showNotice && mobile && _settings != null) {
            WidgetsBinding.instance.addPostFrameCallback((_) {
              if (mounted) unawaited(_rememberRunNotice());
            });
          }
          return Column(children: [
            // Keep the child slot so the TabBarView below is not rebuilt into a
            // new element (that would drop the editor's focus and its keyboard).
            showNotice ? _notice() : const SizedBox.shrink(),
            if (_deviceProgress != null || _deviceError != null)
              Padding(
                padding: const EdgeInsets.all(12),
                child: Row(children: [
                  Expanded(
                      child: Text(_deviceError ??
                          (_deviceReply?.state == UsbRamState.done
                              ? '脚本执行完成'
                              : _deviceProgress!))),
                  TextButton(
                      onPressed: _deviceBusy ? null : _refreshDeviceStatus,
                      child: const Text('查询状态')),
                  OutlinedButton.icon(
                      onPressed: !_deviceBusy &&
                              {
                                UsbRamState.ready,
                                UsbRamState.running,
                                UsbRamState.stopping
                              }.contains(_deviceReply?.state)
                          ? _stopDeviceScript
                          : null,
                      icon: const Icon(Icons.stop),
                      label: const Text('停止')),
                ]),
              ),
            if (_error != null) _errorBanner(),
            Expanded(
              child: TabBarView(
                  controller: _tabController,
                  physics: const NeverScrollableScrollPhysics(),
                  children: [
                    _workbench(tight: tight),
                    _deviceControls(),
                    _aiPanel(),
                  ]),
            ),
          ]);
        }),
      );

  Future<void> _rememberRunNotice() async {
    final settings = _settings;
    if (settings == null || settings.get(_runNoticeSeenKey) == true) return;
    try {
      await settings.put(_runNoticeSeenKey, true);
    } on Exception catch (error) {
      debugPrint('Unable to persist USB run notice: ${error.runtimeType}');
    }
  }

  Widget _notice() => Container(
        width: double.infinity,
        margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: Theme.of(context).colorScheme.secondaryContainer,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Row(children: [
          const Expanded(
            child: Text(
              '本地脚本可直接运行到 Crabit：确认后上传、校验并执行一次。脚本只放设备 RAM，不写 Flash。',
            ),
          ),
          IconButton(
            tooltip: '关闭运行提示',
            onPressed: () {
              setState(() => _runNoticeDismissed = true);
              unawaited(_rememberRunNotice());
            },
            icon: const Icon(Icons.close),
          ),
        ]),
      );

  Widget _errorBanner() => MaterialBanner(
        content: Text(_error!),
        leading: const Icon(Icons.error_outline),
        actions: [
          TextButton(
              onPressed: () => setState(() => _error = null),
              child: const Text('关闭'))
        ],
      );

  Widget _workbench({required bool tight}) =>
      LayoutBuilder(builder: (context, constraints) {
        if (constraints.maxWidth >= 900) {
          return Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Expanded(flex: 3, child: _editor()),
            const VerticalDivider(width: 1),
            SizedBox(width: 340, child: _library()),
          ]);
        }
        // The editor stays the first child either way so typing keeps focus
        // when the keyboard resizes the body.
        return Column(children: [
          Expanded(flex: tight ? 1 : 3, child: _editor()),
          if (!tight) const Divider(height: 1),
          if (!tight) Expanded(flex: 2, child: _library()),
        ]);
      });

  Widget _editor() => Padding(
        padding: const EdgeInsets.all(16),
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text('脚本草稿', style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: 8),
          Wrap(spacing: 8, runSpacing: 8, children: [
            FilledButton.tonalIcon(
              onPressed: _saving ? null : _saveScript,
              icon: const Icon(Icons.save_outlined),
              label: Text(_saving
                  ? '保存中…'
                  : _editingScriptId == null
                      ? '保存到本地'
                      : '更新本地脚本'),
            ),
            FilledButton.icon(
                onPressed: _deviceBusy || !_gateway.isProductReady
                    ? null
                    : () => _runLocalScript(_scriptController.text),
                icon: const Icon(Icons.play_arrow),
                label: const Text('运行到 Crabit')),
          ]),
          const SizedBox(height: 12),
          Expanded(
            child: TextField(
              key: const ValueKey('usb-script-editor'),
              controller: _scriptController,
              expands: true,
              maxLines: null,
              textAlignVertical: TextAlignVertical.top,
              style: const TextStyle(fontFamily: 'monospace'),
              decoration: const InputDecoration(
                hintText: '在此编辑脚本草稿…',
                alignLabelWithHint: true,
                border: OutlineInputBorder(),
              ),
            ),
          ),
        ]),
      );

  Widget _deviceControls() {
    final draft = _scriptController.text;
    ValidatedUsbScript? validation;
    String? validationError;
    try {
      validation = validateUsbScript(draft,
          capability: _deviceClient.keyboardCapability);
    } on UsbScriptValidationException catch (error) {
      validationError = error.message;
    }
    final reply = _deviceReply;
    final runEnabled = reply != null &&
        reply.state == UsbRamState.ready &&
        _deviceClient.canRun(reply.id);
    final stopEnabled = reply != null &&
        reply.state == UsbRamState.running &&
        reply.hasScript &&
        reply.id == _deviceClient.scriptId &&
        !_deviceBusy &&
        _gateway.isProductReady;
    final clearEnabled = reply != null &&
        reply.hasScript &&
        reply.id == _deviceClient.scriptId &&
        reply.state != UsbRamState.running &&
        reply.state != UsbRamState.stopping &&
        !_deviceBusy &&
        _gateway.isProductReady;

    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Text('设备 RAM 控制', style: Theme.of(context).textTheme.titleLarge),
        const SizedBox(height: 8),
        const Text(
          '仅键盘输入；采用 US 键盘布局映射。上传上限 512 字节、128 个动作、总延时 30 秒。请检查内容，并将主机输入焦点放在目标窗口。',
        ),
        const SizedBox(height: 12),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text('设备状态：${reply?.state.name ?? '未知'}'),
                Text('键盘能力：${_deviceClient.keyboardCapability == UsbKeyboardCapability.standardV1 ? 'standard-v1' : 'legacy'}'),
                if (reply != null) ...[
                  Text('脚本 ID：${reply.id}'),
                  Text('RAM：${reply.received}/${reply.length} 字节'),
                  Text('USB 主机：${reply.usbConnected ? '已连接' : '未连接'}'),
                  if (reply.error != 'none') Text('设备错误：${reply.error}'),
                ],
                if (_deviceBusy) const LinearProgressIndicator(),
              ],
            ),
          ),
        ),
        if (!_gateway.isProductReady)
          const Padding(
            padding: EdgeInsets.only(bottom: 8),
            child: Text('设备控制需要已验证的产品连接。'),
          ),
        if (_deviceError != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Text(
              _deviceError!,
              style: TextStyle(color: Theme.of(context).colorScheme.error),
            ),
          ),
        if (validationError != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Text(validationError),
          )
        else if (validation != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Text(
                '当前草稿：${validation.bytes.length}/512 字节，${validation.actions}/128 个动作，预计总时长 ${validation.totalDurationMs} ms。'),
          ),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            OutlinedButton.icon(
              key: const ValueKey('usb-status-button'),
              onPressed: _deviceBusy || !_gateway.isProductReady
                  ? null
                  : _refreshDeviceStatus,
              icon: const Icon(Icons.refresh),
              label: const Text('查询状态'),
            ),
            FilledButton.tonalIcon(
              key: const ValueKey('usb-upload-button'),
              onPressed:
                  _deviceBusy || !_gateway.isProductReady || validation == null
                      ? null
                      : _uploadDraft,
              icon: const Icon(Icons.upload),
              label: const Text('上传到设备 RAM'),
            ),
            FilledButton.icon(
              key: const ValueKey('usb-run-button'),
              onPressed: runEnabled ? _runDeviceScript : null,
              icon: const Icon(Icons.play_arrow),
              label: const Text('运行一次'),
            ),
            OutlinedButton.icon(
              onPressed: stopEnabled ? _stopDeviceScript : null,
              icon: const Icon(Icons.stop),
              label: const Text('停止'),
            ),
            TextButton.icon(
              onPressed: clearEnabled ? _clearDeviceScript : null,
              icon: const Icon(Icons.delete_outline),
              label: const Text('清除 RAM'),
            ),
          ],
        ),
      ],
    );
  }

  Future<void> _generateScript() async {
    if (_aiBusy || _aiKeyBusy || !_aiKeyLoaded) return;
    final prompt = _aiPromptController.text.trim();
    final key = _aiKeyForGeneration;
    if (prompt.isEmpty) {
      setState(() => _aiError = '请输入要让 AI 编写或修改的内容。');
      return;
    }
    if (key == null || key.isEmpty) {
      setState(() => _aiError = _aiKeyReplacing
          ? '请输入新的 DeepSeek API Key，或取消更换。'
          : '请输入 DeepSeek API Key。');
      return;
    }
    final cancel = DeepSeekCancelToken();
    final draft = _aiSandboxController.text;
    setState(() {
      _aiBusy = true;
      _aiError = null;
      _aiCancel = cancel;
    });
    try {
      if (_gateway is SessionUsbDeviceGateway && _gateway.isProductReady) {
        await (_gateway as SessionUsbDeviceGateway).discoverKeyboardCapability();
      }
      if (!mounted || cancel.cancelled) return;
      final epoch = _deviceClient.readyEpoch;
      final revision = _deviceClient.sessionRevision;
      final capability = _deviceClient.keyboardCapability;
      final messages = <DeepSeekMessage>[
        DeepSeekMessage(
          role: 'system',
          content: buildScriptSystemPrompt(
            currentScript: draft,
            capability: capability,
          ),
        ),
        ..._aiMessages
            .skip(_aiMessages.length > 12 ? _aiMessages.length - 12 : 0),
        DeepSeekMessage(role: 'user', content: prompt),
      ];
      final reply = await _aiClient.write(
        model: _aiModelController.text,
        apiKey: key,
        messages: messages,
        cancelToken: cancel,
      );
      final script = extractScriptProposal(reply);
      if (!mounted || cancel.cancelled) return;
      String? draftNotice;
      var apply = false;
      if (script != null) {
        try {
          validateUsbScript(script, capability: capability);
          if (_aiSandboxController.text != draft ||
              epoch != _deviceClient.readyEpoch ||
              revision != _deviceClient.sessionRevision ||
              capability != _deviceClient.keyboardCapability) {
            draftNotice = '请求期间草稿已改变，建议未更新草稿；请重新请求。';
          } else {
            apply = true;
          }
        } on UsbScriptValidationException catch (error) {
          final standaloneGui =
              RegExp(r'(^|[\r\n])[\t ]*GUI[\t ]*(?=[\r\n]|$)')
                  .hasMatch(script);
          draftNotice = standaloneGui
              ? '建议未更新草稿：不支持单独的 GUI（Win）键；Windows 开始菜单可使用 CTRL ESC，'
                  '若必须按物理 Win 键则无法实现。已保留之前的 AI 草稿。'
              : '建议未更新草稿：${error.message}已保留之前的 AI 草稿。';
        }
      }
      final follow = _aiChatPointers.isEmpty &&
          (!_aiChatScroll.hasClients ||
              _aiChatScroll.position.maxScrollExtent - _aiChatScroll.offset <=
                  80);
      final previousOffset =
          _aiChatScroll.hasClients ? _aiChatScroll.offset : 0.0;
      final interaction = _aiScrollInteraction;
      setState(() {
        _aiDraftNotice = draftNotice;
        if (apply) {
          _aiSandboxController.value = TextEditingValue(
            text: script!,
            selection: TextSelection.collapsed(offset: script.length),
          );
        }
        _aiMessages.add(DeepSeekMessage(role: 'user', content: prompt));
        _aiMessages.add(DeepSeekMessage(role: 'assistant', content: reply));
        if (_aiPromptController.text.trim() == prompt) {
          _aiPromptController.clear();
        }
      });
      if (follow) {
        _followAiChatTail(interaction, previousOffset);
      }
    } on Object catch (error) {
      if (mounted) setState(() => _aiError = '$error');
    } finally {
      if (mounted) {
        setState(() {
          if (identical(_aiCancel, cancel)) _aiCancel = null;
          _aiBusy = false;
        });
      }
    }
  }

  void _followAiChatTail(int interaction, double expectedOffset) {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted ||
          !_aiChatScroll.hasClients ||
          _aiChatPointers.isNotEmpty ||
          interaction != _aiScrollInteraction) {
        return;
      }
      final position = _aiChatScroll.position;
      if ((position.pixels - expectedOffset).abs() > 1 ||
          position.viewportDimension <= 0 ||
          position.isScrollingNotifier.value) {
        return;
      }
      if (_aiChatEnd.currentContext != null && position.extentAfter <= 1) {
        return;
      }
      final target = position.maxScrollExtent;
      _aiChatScroll.jumpTo(target);
      _followAiChatTail(interaction, target);
      WidgetsBinding.instance.scheduleFrame();
    });
  }

  void _cancelAi() {
    _aiCancel?.cancel();
    if (mounted) setState(() => _aiError = '正在停止生成…');
  }

  void _resetAiConversation() {
    _aiScrollInteraction++;
    setState(() {
      _aiMessages.clear();
      _aiDraftNotice = null;
      _aiError = null;
      _aiPromptController.clear();
    });
  }

  Widget _aiKeySection() {
    if (!_aiKeyLoaded) {
      return const ListTile(
        key: ValueKey('usb-ai-key-loading'),
        dense: true,
        contentPadding: EdgeInsets.zero,
        leading: SizedBox(
          width: 18,
          height: 18,
          child: CircularProgressIndicator(strokeWidth: 2),
        ),
        title: Text('读取已保存的 API Key…'),
      );
    }
    if (_aiSavedKey != null && !_aiKeyReplacing) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          ListTile(
            key: const ValueKey('usb-ai-key-saved'),
            dense: true,
            contentPadding: EdgeInsets.zero,
            leading: const Icon(Icons.lock_outline),
            title: const Text('DeepSeek API Key 已保存'),
            subtitle: const Text('来自系统安全存储；不会显示在输入框或写入脚本库。'),
          ),
          Align(
            alignment: Alignment.centerRight,
            child: Wrap(
              spacing: 8,
              children: [
                TextButton(
                  key: const ValueKey('usb-ai-key-replace'),
                  onPressed: _aiKeyBusy ? null : _startReplaceAiKey,
                  child: const Text('更换'),
                ),
                TextButton(
                  key: const ValueKey('usb-ai-key-clear'),
                  onPressed: _aiKeyBusy ? null : _clearAiKey,
                  child: const Text('清除'),
                ),
              ],
            ),
          ),
          if (_aiKeyError != null) _aiKeyErrorText(),
        ],
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        TextField(
          key: const ValueKey('usb-ai-key'),
          controller: _aiKeyController,
          enabled: !_aiKeyBusy,
          obscureText: !_aiKeyVisible,
          enableSuggestions: false,
          autocorrect: false,
          decoration: InputDecoration(
            labelText: 'DeepSeek API Key',
            helperText: '点击“记住”后保存在系统安全存储；不写入脚本库。',
            border: const OutlineInputBorder(),
            suffixIcon: IconButton(
              tooltip: _aiKeyVisible ? '隐藏密钥' : '显示密钥',
              onPressed: () => setState(() => _aiKeyVisible = !_aiKeyVisible),
              icon: Icon(
                _aiKeyVisible ? Icons.visibility_off : Icons.visibility,
              ),
            ),
          ),
        ),
        const SizedBox(height: 8),
        Align(
          alignment: Alignment.centerLeft,
          child: Wrap(
            spacing: 8,
            children: [
              OutlinedButton.icon(
                key: const ValueKey('usb-ai-key-remember'),
                onPressed: _aiKeyBusy ? null : _rememberAiKey,
                icon: const Icon(Icons.lock_outline),
                label: Text(_aiKeyBusy ? '保存中…' : '记住'),
              ),
              if (_aiKeyReplacing)
                TextButton(
                  key: const ValueKey('usb-ai-key-cancel-replace'),
                  onPressed: _aiKeyBusy ? null : _cancelReplaceAiKey,
                  child: const Text('取消'),
                ),
            ],
          ),
        ),
        if (_aiKeyError != null) _aiKeyErrorText(),
      ],
    );
  }

  Widget _aiKeyErrorText() => Padding(
        padding: const EdgeInsets.only(top: 8),
        child: Text(
          _aiKeyError!,
          key: const ValueKey('usb-ai-key-error'),
          style: TextStyle(color: Theme.of(context).colorScheme.error),
        ),
      );

  Widget _aiPanel() => LayoutBuilder(builder: (context, bounds) {
        final wide = bounds.maxWidth >= 850;
        final compactDraft = bounds.maxHeight < 400 &&
            (wide ? _aiSandboxFocus.hasFocus : _aiShowDraft);
        return Column(children: [
          if (!compactDraft)
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
              child: Row(children: [
                Text('AI 编写', style: Theme.of(context).textTheme.titleMedium),
                const Spacer(),
                TextButton.icon(
                  key: const ValueKey('usb-ai-settings-toggle'),
                  onPressed: () =>
                      setState(() => _aiSettingsOpen = !_aiSettingsOpen),
                  icon: const Icon(Icons.tune),
                  label: Text(_aiSettingsOpen ? '收起设置' : '模型与密钥'),
                ),
                IconButton(
                  tooltip: '清空对话',
                  onPressed: _aiBusy ? null : _resetAiConversation,
                  icon: const Icon(Icons.refresh),
                ),
              ]),
            ),
          if (!compactDraft && !_aiSettingsOpen && _aiKeyError != null)
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12),
              child: _aiKeyErrorText(),
            ),
          if (!compactDraft && _aiSettingsOpen)
            SizedBox(
              height: (bounds.maxHeight - (wide ? 150 : 200))
                  .clamp(0.0, bounds.maxHeight * 0.35),
              child: ListView(
                key: const ValueKey('usb-ai-settings'),
                padding: const EdgeInsets.symmetric(horizontal: 16),
                children: [
                  TextField(
                    key: const ValueKey('usb-ai-model'),
                    controller: _aiModelController,
                    maxLength: 64,
                    decoration: InputDecoration(
                      labelText: '模型',
                      helperText: '可选 ${deepSeekModels.join(" / ")}。',
                    ),
                  ),
                  _aiKeySection(),
                  const Text('停止生成只取消本机等待，不撤销服务端已经处理的请求。'),
                ],
              ),
            ),
          if (!wide)
            SegmentedButton<bool>(
              segments: const [
                ButtonSegment(value: false, label: Text('对话')),
                ButtonSegment(value: true, label: Text('草稿')),
              ],
              selected: {_aiShowDraft},
              onSelectionChanged: (value) =>
                  setState(() => _aiShowDraft = value.single),
            ),
          Expanded(
            child: wide
                ? Row(children: [
                    Expanded(child: _aiConversation()),
                    const VerticalDivider(width: 1),
                    Expanded(child: _aiSandbox(compact: compactDraft)),
                  ])
                : IndexedStack(index: _aiShowDraft ? 1 : 0, children: [
                    _aiConversation(),
                    _aiSandbox(compact: compactDraft),
                  ]),
          ),
          if (!compactDraft || _aiPromptFocus.hasFocus) _aiComposer(),
        ]);
      });

  Widget _aiConversation() => Listener(
        onPointerDown: (event) {
          _aiChatPointers.add(event.pointer);
          _aiScrollInteraction++;
        },
        onPointerUp: (event) => _aiChatPointers.remove(event.pointer),
        onPointerCancel: (event) => _aiChatPointers.remove(event.pointer),
        onPointerSignal: (_) => _aiScrollInteraction++,
        child: NotificationListener<UserScrollNotification>(
          onNotification: (notification) {
            if (notification.direction != ScrollDirection.idle) {
              _aiScrollInteraction++;
            }
            return false;
          },
          child: ListView.builder(
            key: const ValueKey('usb-ai-history'),
            controller: _aiChatScroll,
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            itemCount: _aiMessages.length + 1,
            itemBuilder: (context, index) {
              if (index == _aiMessages.length) {
                return SizedBox(
                  key: _aiChatEnd,
                  height: 1,
                  child: const SizedBox(key: ValueKey('usb-ai-history-end')),
                );
              }
              final message = _aiMessages[index];
              final proposal = message.role == 'assistant'
                  ? findScriptProposal(message.content)
                  : null;
              final explanation = proposal == null
                  ? message.content
                  : scriptProposalExplanation(message.content, proposal);
              return Padding(
                padding: const EdgeInsets.only(bottom: 16),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(message.role == 'user' ? '你' : 'AI',
                        style: Theme.of(context).textTheme.labelLarge),
                    const SizedBox(height: 4),
                    if (explanation.isNotEmpty) SelectableText(explanation),
                    if (index == _aiMessages.length - 1 &&
                        _aiDraftNotice != null)
                      Text(_aiDraftNotice!),
                  ],
                ),
              );
            },
          ),
        ),
      );

  Widget _aiComposer() => Container(
        key: const ValueKey('usb-ai-composer'),
        padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
        decoration: BoxDecoration(
          border:
              Border(top: BorderSide(color: Theme.of(context).dividerColor)),
        ),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          if (_aiError != null)
            Text(_aiError!,
                key: const ValueKey('usb-ai-error'),
                style: TextStyle(color: Theme.of(context).colorScheme.error)),
          Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            Expanded(
              child: TextField(
                key: const ValueKey('usb-ai-prompt'),
                controller: _aiPromptController,
                focusNode: _aiPromptFocus,
                minLines: 1,
                maxLines: 3,
                maxLength: 2000,
                decoration: const InputDecoration(
                  hintText: '输入问题或草稿修改建议…',
                  counterText: '',
                ),
              ),
            ),
            const SizedBox(width: 8),
            FilledButton.icon(
              key: const ValueKey('usb-ai-generate'),
              onPressed: _aiBusy || _aiKeyBusy || !_aiKeyLoaded
                  ? null
                  : _generateScript,
              icon: const Icon(Icons.send),
              label: Text(_aiBusy ? '生成中…' : '发送'),
            ),
            if (_aiBusy)
              IconButton(
                key: const ValueKey('usb-ai-cancel'),
                tooltip: '停止生成',
                onPressed: _cancelAi,
                icon: const Icon(Icons.stop),
              ),
          ]),
        ]),
      );

  Widget _aiSandbox({required bool compact}) => Padding(
        key: const ValueKey('usb-ai-sandbox-pane'),
        padding: EdgeInsets.all(compact ? 4 : 12),
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Expanded(
            child: TextField(
              key: const ValueKey('usb-ai-sandbox'),
              controller: _aiSandboxController,
              focusNode: _aiSandboxFocus,
              expands: true,
              maxLines: null,
              textAlignVertical: TextAlignVertical.top,
              style: const TextStyle(fontFamily: 'monospace'),
              decoration: const InputDecoration(
                hintText: '在此编辑 AI 草稿…',
                border: OutlineInputBorder(),
              ),
            ),
          ),
          SizedBox(height: compact ? 2 : 8),
          Wrap(
              alignment: WrapAlignment.end,
              spacing: 8,
              runSpacing: 4,
              children: [
                OutlinedButton(
                  key: const ValueKey('usb-ai-save-copy'),
                  onPressed: _saving || _aiSandboxController.text.trim().isEmpty
                      ? null
                      : () =>
                          _saveDraftBody(_aiSandboxController.text, copy: true),
                  child: const Text('保存'),
                ),
                FilledButton(
                  key: const ValueKey('usb-ai-import'),
                  onPressed: _aiSandboxController.text.trim().isEmpty
                      ? null
                      : _importAiDraft,
                  child: const Text('应用到工作台'),
                ),
              ]),
        ]),
      );

  Widget _library() {
    if (_loading) return const Center(child: CircularProgressIndicator());
    final items = [..._examples, ..._scripts];
    return ListView(
      key: const ValueKey('usb-script-library'),
      padding: const EdgeInsets.all(16),
      children: [
        Text('本地脚本', style: Theme.of(context).textTheme.titleMedium),
        const SizedBox(height: 8),
        const Text('载入会插入编辑器并自动换行，可重复组合。保存草稿即可创建自己的动作片段或完整脚本。'),
        const SizedBox(height: 12),
        if (items.isEmpty)
          const Padding(
            padding: EdgeInsets.all(24),
            child: Center(child: Text('还没有本地脚本。可在编辑器中创建并保存草稿。')),
          ),
        for (final script in items)
          Card(
            child: Column(
              key: ValueKey('script-${script.id}'),
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                ListTile(
                  leading: Icon(_examples.any((item) => item.id == script.id)
                      ? Icons.info_outline
                      : Icons.description_outlined),
                  title: Text(script.title),
                  subtitle: Text(script.body.replaceAll('\n', '  ·  '),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(fontFamily: 'monospace')),
                ),
                Padding(
                    padding: const EdgeInsets.fromLTRB(12, 0, 12, 12),
                    child: Wrap(spacing: 8, runSpacing: 8, children: [
                      FilledButton.tonalIcon(
                          key: ValueKey('insert-local-${script.id}'),
                          onPressed: () => _insert(script.body),
                          icon: const Icon(Icons.add),
                          label: const Text('载入编辑器')),
                      IconButton.filledTonal(
                          key: ValueKey('run-local-${script.id}'),
                          onPressed: _deviceBusy || !_gateway.isProductReady
                              ? null
                              : () => _runLocalScript(script.body),
                          icon: const Icon(Icons.play_arrow),
                          tooltip: '运行到 Crabit'),
                      if (!_examples.any((item) => item.id == script.id))
                        TextButton.icon(
                          onPressed: () => _loadDraft(script,
                              editExisting: !_examples
                                  .any((item) => item.id == script.id)),
                          icon: const Icon(Icons.edit_outlined),
                          label: const Text('编辑原脚本'),
                        ),
                      if (!_examples.any((item) => item.id == script.id))
                        IconButton(
                            tooltip: '删除本地脚本',
                            onPressed:
                                _saving ? null : () => _deleteScript(script),
                            icon: const Icon(Icons.delete_outline)),
                    ])),
              ],
            ),
          ),
      ],
    );
  }
}
