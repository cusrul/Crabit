import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:hive/hive.dart';

import 'usb_script.dart';

enum UsbScriptRemoteStatus { applied, replayed, conflict }

class UsbScriptRemoteEdit {
  const UsbScriptRemoteEdit({
    required this.taskId,
    required this.mode,
    required this.scriptId,
    required this.title,
    required this.body,
    required this.bodySha256,
    this.baseRevision,
    this.baseSha256,
  });

  final String taskId;
  final String mode;
  final String scriptId;
  final String title;
  final String body;
  final String bodySha256;
  final int? baseRevision;
  final String? baseSha256;
}

class UsbScriptRemoteResult {
  const UsbScriptRemoteResult({
    required this.status,
    required this.revision,
    required this.bodySha256,
    this.detail = '',
  });

  final UsbScriptRemoteStatus status;
  final int revision;
  final String bodySha256;
  final String detail;

  bool get saved => status != UsbScriptRemoteStatus.conflict;
}

abstract interface class UsbScriptRepository {
  Future<List<UsbScript>> load();
  Future<void> save(UsbScript script);
  Future<void> delete(String id);
  Future<UsbScriptRemoteResult> applyRemote(UsbScriptRemoteEdit edit);
}

class HiveUsbScriptRepository implements UsbScriptRepository {
  HiveUsbScriptRepository(this.settingsBox);

  static const storageKey = 'usb_scripts_v2';
  static const legacyStorageKey = 'usb_scripts_v1';
  static const maxAppliedTasks = 500;
  static final _mutationQueues = Expando<Future<void>>('usb-script-mutations');
  final Box settingsBox;

  @override
  Future<List<UsbScript>> load() async => (await _loadState()).scripts;

  @override
  Future<void> save(UsbScript script) => _serialize(() async {
        final state = await _loadState();
        final scripts = state.scripts;
        final index = scripts.indexWhere((item) => item.id == script.id);
        final now = DateTime.now().millisecondsSinceEpoch;
        if (index < 0) {
          scripts.add(UsbScript(
            id: script.id,
            title: script.title,
            body: script.body,
            revision: script.revision > 0 ? script.revision : 1,
            previousBody: script.previousBody,
            previousTitle: script.previousTitle,
            updatedAt: script.updatedAt > 0 ? script.updatedAt : now,
          ));
        } else {
          final existing = scripts[index];
          if (existing.title == script.title && existing.body == script.body) {
            return;
          }
          scripts[index] = UsbScript(
            id: existing.id,
            title: script.title,
            body: script.body,
            revision: existing.revision + 1,
            previousBody: existing.body,
            previousTitle: existing.title,
            updatedAt: script.updatedAt > 0 ? script.updatedAt : now,
          );
        }
        await _writeState(scripts, state.applied);
      });

  @override
  Future<void> delete(String id) => _serialize(() async {
        final state = await _loadState();
        final scripts = state.scripts..removeWhere((item) => item.id == id);
        await _writeState(scripts, state.applied);
      });

  @override
  Future<UsbScriptRemoteResult> applyRemote(UsbScriptRemoteEdit edit) =>
      _serialize(() async {
        final state = await _loadState();
        final prior = state.applied[edit.taskId];
        if (prior != null) {
          final same = prior['script_id'] == edit.scriptId &&
              prior['body_sha256'] == edit.bodySha256;
          return UsbScriptRemoteResult(
            status: same
                ? UsbScriptRemoteStatus.replayed
                : UsbScriptRemoteStatus.conflict,
            revision: prior['revision'] is int ? prior['revision'] as int : 0,
            bodySha256: prior['body_sha256'] is String
                ? prior['body_sha256'] as String
                : '',
            detail: same ? '' : '这个任务编号已经用于另一个脚本版本。',
          );
        }
        final scripts = state.scripts;
        final index = scripts.indexWhere((item) => item.id == edit.scriptId);
        final now = DateTime.now().millisecondsSinceEpoch;
        final int revision;
        if (edit.mode == 'modify') {
          if (index < 0) {
            return const UsbScriptRemoteResult(
              status: UsbScriptRemoteStatus.conflict,
              revision: 0,
              bodySha256: '',
              detail: '本地库没有这个脚本 ID。',
            );
          }
          final current = scripts[index];
          if (edit.baseRevision == null ||
              edit.baseSha256 == null ||
              current.revision != edit.baseRevision ||
              sha256.convert(utf8.encode(current.body)).toString() !=
                  edit.baseSha256) {
            return const UsbScriptRemoteResult(
              status: UsbScriptRemoteStatus.conflict,
              revision: 0,
              bodySha256: '',
              detail: '本地脚本在准备修改之后已经变过，未覆盖；请重新读取。',
            );
          }
          revision = current.revision + 1;
          scripts[index] = UsbScript(
            id: current.id,
            title: edit.title,
            body: edit.body,
            revision: revision,
            previousBody: current.body,
            previousTitle: current.title,
            updatedAt: now,
          );
        } else if (edit.mode == 'add') {
          if (index >= 0) {
            return const UsbScriptRemoteResult(
              status: UsbScriptRemoteStatus.conflict,
              revision: 0,
              bodySha256: '',
              detail: '本地库已经有这个脚本 ID，未覆盖。',
            );
          }
          revision = 1;
          scripts.add(UsbScript(
            id: edit.scriptId,
            title: edit.title,
            body: edit.body,
            revision: revision,
            updatedAt: now,
          ));
        } else {
          return const UsbScriptRemoteResult(
            status: UsbScriptRemoteStatus.conflict,
            revision: 0,
            bodySha256: '',
            detail: '不支持的脚本任务模式。',
          );
        }
        state.applied[edit.taskId] = {
          'script_id': edit.scriptId,
          'revision': revision,
          'body_sha256': edit.bodySha256,
          'applied_at': now,
        };
        _pruneApplied(state.applied);
        await _writeState(scripts, state.applied);
        return UsbScriptRemoteResult(
          status: UsbScriptRemoteStatus.applied,
          revision: revision,
          bodySha256: edit.bodySha256,
        );
      });

  Future<_RepositoryState> _loadState() async {
    final raw = settingsBox.get(storageKey);
    if (raw is Map) {
      final scripts = <UsbScript>[];
      final records = raw['scripts'];
      if (records is List) {
        for (final record in records.whereType<Map>()) {
          final script = UsbScript.fromMap(record);
          if (script != null) scripts.add(script);
        }
      }
      final applied = <String, Map<String, Object?>>{};
      final tasks = raw['applied_tasks'];
      if (tasks is Map) {
        for (final entry in tasks.entries) {
          final key = entry.key;
          final value = entry.value;
          if (key is String && value is Map) {
            applied[key] = Map<String, Object?>.from(value);
          }
        }
      }
      return _RepositoryState(scripts, applied);
    }
    final legacy = settingsBox.get(legacyStorageKey);
    if (legacy is List) {
      final scripts = <UsbScript>[];
      for (final record in legacy.whereType<Map>()) {
        final script = UsbScript.fromMap(record);
        if (script != null) scripts.add(script);
      }
      return _RepositoryState(scripts, {});
    }
    return _RepositoryState([], {});
  }

  Future<void> _writeState(
    List<UsbScript> scripts,
    Map<String, Map<String, Object?>> applied,
  ) =>
      settingsBox.put(storageKey, {
        'version': 2,
        'scripts': scripts.map((item) => item.toMap()).toList(),
        'applied_tasks': applied,
      });

  static void _pruneApplied(Map<String, Map<String, Object?>> applied) {
    if (applied.length <= maxAppliedTasks) return;
    final ordered = applied.entries.toList()
      ..sort((left, right) {
        final a = left.value['applied_at'];
        final b = right.value['applied_at'];
        return (a is int ? a : 0).compareTo(b is int ? b : 0);
      });
    for (final entry in ordered.take(applied.length - maxAppliedTasks)) {
      applied.remove(entry.key);
    }
  }

  Future<T> _serialize<T>(Future<T> Function() operation) {
    final previous = _mutationQueues[settingsBox] ?? Future<void>.value();
    final current = previous.then(
      (_) => operation(),
      onError: (Object _, StackTrace __) => operation(),
    );
    _mutationQueues[settingsBox] = current.then<void>(
      (_) {},
      onError: (Object _, StackTrace __) {},
    );
    return current;
  }
}

class _RepositoryState {
  _RepositoryState(this.scripts, this.applied);

  final List<UsbScript> scripts;
  final Map<String, Map<String, Object?>> applied;
}
