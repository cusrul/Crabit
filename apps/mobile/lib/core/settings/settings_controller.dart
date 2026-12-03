import 'dart:async';
import 'package:flutter/foundation.dart';
import '../transport/ble_transport.dart';
import 'settings_gateway.dart';
import 'settings_protocol.dart';
import 'settings_schema.dart';

class SettingsController extends ChangeNotifier {
  SettingsController(this.gateway) {
    _ready = gateway.ready;
    gateway.addListener(_linkChanged);
    _watchSub = gateway.watchChanges.listen(_onWatchSnapshot);
    if (_ready) {
      unawaited(refresh());
      unawaited(_loadSchema());
    }
  }
  final SettingsGateway gateway;
  StreamSubscription<SettingsReply>? _watchSub;
  bool _ready = false, _disposed = false;
  int _epoch = 0;
  int _schemaToken = 0;
  bool busy = false;
  WatchSettings? applied, draft;
  Map<String, int> appliedValues = const {};
  Map<String, int> draftValues = const {};
  Map<String, int>? _unsavedPatch;
  WatchSettingsSchema schema = WatchSettingsSchema.builtIn;
  String message = '连接并完成验证后读取手表设置。';
  bool get ready => _ready;
  bool get editable => ready && !busy && applied != null;
  Map<String, int> get changes => {
        for (final entry in draftValues.entries)
          if (appliedValues[entry.key] != entry.value) entry.key: entry.value,
      };
  bool get canApply =>
      editable && (changes.isNotEmpty || _unsavedPatch != null);
  void _linkChanged() {
    if (_disposed || _ready == gateway.ready) return;
    _ready = gateway.ready;
    ++_epoch;
    applied = draft = null;
    appliedValues = draftValues = const {};
    _unsavedPatch = null;
    busy = false;
    message = _ready ? '正在读取手表设置…' : '设备离线，设置不可用。';
    notifyListeners();
    if (_ready) {
      unawaited(refresh());
      unawaited(_loadSchema());
    }
  }

  Future<void> _loadSchema() async {
    final gateway = this.gateway;
    if (gateway is! SettingsSchemaSource) return;
    final source = gateway as SettingsSchemaSource;
    final token = ++_schemaToken;
    try {
      final next = await source.readSchema();
      if (_disposed || token != _schemaToken || !ready || next == null) return;
      schema = next;
      notifyListeners();
    } catch (_) {
      // Old or busy firmware keeps the built-in list; settings stay usable.
    }
  }

  void _adopt(SettingsReply reply) {
    applied = draft = reply.settings;
    appliedValues = Map.of(reply.values);
    draftValues = Map.of(reply.values);
    _unsavedPatch = null;
  }

  void edit(WatchSettings value) {
    if (!editable) return;
    draft = value;
    draftValues = {...draftValues, ...value.fields};
    message = '草稿尚未应用。';
    notifyListeners();
  }

  /// Edits any schema field, including keys this build does not know.
  void editField(String key, int value) {
    if (!editable) return;
    draftValues = {...draftValues, key: value};
    final base = draft;
    if (base != null) {
      draft = WatchSettings(
        brightness: draftValues['brightness'] ?? base.brightness,
        invert:
            (draftValues['invert'] ?? (base.invert ? 1 : 0)) == 1,
        screenOffMs: draftValues['screen_off_ms'] ?? base.screenOffMs,
        deepSleepMs: draftValues['deep_sleep_ms'] ?? base.deepSleepMs,
      );
    }
    message = '草稿尚未应用。';
    notifyListeners();
  }

  Future<void> refresh() => _run(false);
  Future<void> apply() => _run(true);

  /// The watch saved a change on its own (settings app). Values are
  /// authoritative, but an unsaved draft is never silently discarded.
  void _onWatchSnapshot(SettingsReply reply) {
    if (_disposed || busy || !ready) return;
    if (reply.result != 'saved' && reply.result != 'snapshot') return;
    if (changes.isNotEmpty || _unsavedPatch != null) {
      message = '手表端已修改；当前草稿未覆盖，刷新会丢弃草稿。';
      notifyListeners();
      return;
    }
    _adopt(reply);
    message = '已同步手表端修改。';
    notifyListeners();
  }
  Future<void> _run(bool write) async {
    if (!ready || busy || (write && !canApply)) return;
    final patch = write ? {...?_unsavedPatch, ...changes} : <String, int>{};
    final epoch = ++_epoch;
    busy = true;
    message = write ? '正在应用并保存…' : '正在读取手表设置…';
    if (!write) {
      applied = draft = null;
      appliedValues = draftValues = const {};
      _unsavedPatch = null;
    }
    notifyListeners();
    bool current() => !_disposed && ready && epoch == _epoch;
    try {
      final reply = write ? await gateway.apply(patch) : await gateway.read();
      if (!current()) return;
      switch (reply.result) {
        case 'snapshot':
          _adopt(reply);
          message = '已读取手表当前配置（不是保存操作）。';
        case 'saved':
          _adopt(reply);
          message = reply.display == 'deferred'
              ? '配置已保存到 Flash；屏幕亮度/反色将在手表下次正常应用时生效。'
              : '配置已应用并保存到 Flash。';
        case 'save_failed':
          applied = draft = reply.settings;
          appliedValues = draftValues = Map.of(reply.values);
          _unsavedPatch = patch;
          message = reply.display == 'deferred'
              ? '配置已应用到 RAM，但保存失败（${reply.error}）；屏幕效果待下次正常应用。可重试，断电可能丢失。'
              : '已应用到 RAM，但保存失败（${reply.error}）。可重试保存；断电可能丢失配置。';
        case 'busy':
          message = 'AMEBA 正在启动或退出切换，设置未应用；切换完成后重试。';
        default:
          message = '手表拒绝了设置值，未应用。请刷新后重试。';
      }
    } catch (error) {
      if (!current()) return;
      // A timed-out write may have executed; no replay and no false "saved".
      applied = draft = null;
      appliedValues = draftValues = const {};
      _unsavedPatch = null;
      final reason = error is TransportException ? error.code.name : 'protocol';
      message =
          write ? '未取得应用/保存确认（$reason）。结果未知，请刷新。' : '读取失败（$reason），请手动刷新。';
    } finally {
      if (current()) {
        busy = false;
        notifyListeners();
      }
    }
  }

  @override
  void dispose() {
    _disposed = true;
    ++_epoch;
    _watchSub?.cancel();
    gateway.removeListener(_linkChanged);
    super.dispose();
  }
}
