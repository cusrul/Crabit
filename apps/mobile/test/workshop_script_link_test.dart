import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/scripts/usb_script.dart';
import 'package:crabit_watch_app/core/scripts/usb_script_repository.dart';
import 'package:crabit_watch_app/core/scripts/workshop_script_link.dart';

class MemoryRepository implements UsbScriptRepository {
  MemoryRepository([List<UsbScript> initial = const []])
      : scripts = [...initial];

  final List<UsbScript> scripts;
  final Map<String, Map<String, Object?>> applied = {};

  @override
  Future<List<UsbScript>> load() async => [...scripts];

  @override
  Future<void> save(UsbScript script) async {
    final index = scripts.indexWhere((item) => item.id == script.id);
    final now = DateTime.now().millisecondsSinceEpoch;
    if (index < 0) {
      scripts.add(UsbScript(
        id: script.id,
        title: script.title,
        body: script.body,
        updatedAt: now,
      ));
      return;
    }
    final existing = scripts[index];
    if (existing.title == script.title && existing.body == script.body) return;
    scripts[index] = UsbScript(
      id: existing.id,
      title: script.title,
      body: script.body,
      revision: existing.revision + 1,
      previousTitle: existing.title,
      previousBody: existing.body,
      updatedAt: now,
    );
  }

  @override
  Future<void> delete(String id) async {
    scripts.removeWhere((item) => item.id == id);
  }

  @override
  Future<UsbScriptRemoteResult> applyRemote(UsbScriptRemoteEdit edit) async {
    final prior = applied[edit.taskId];
    if (prior != null) {
      final same = prior['script_id'] == edit.scriptId &&
          prior['body_sha256'] == edit.bodySha256;
      return UsbScriptRemoteResult(
        status: same
            ? UsbScriptRemoteStatus.replayed
            : UsbScriptRemoteStatus.conflict,
        revision: prior['revision'] as int? ?? 0,
        bodySha256: prior['body_sha256'] as String? ?? '',
        detail: same ? '' : '任务编号冲突',
      );
    }
    final index = scripts.indexWhere((item) => item.id == edit.scriptId);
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
          detail: '本地脚本已经变过。',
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
      );
    } else {
      if (index >= 0) {
        return const UsbScriptRemoteResult(
          status: UsbScriptRemoteStatus.conflict,
          revision: 0,
          bodySha256: '',
          detail: '本地库已经有这个脚本 ID。',
        );
      }
      revision = 1;
      scripts.add(UsbScript(
        id: edit.scriptId,
        title: edit.title,
        body: edit.body,
      ));
    }
    applied[edit.taskId] = {
      'script_id': edit.scriptId,
      'revision': revision,
      'body_sha256': edit.bodySha256,
    };
    return UsbScriptRemoteResult(
      status: UsbScriptRemoteStatus.applied,
      revision: revision,
      bodySha256: edit.bodySha256,
    );
  }
}

class FakeApi implements WorkshopScriptApi {
  FakeApi(this.tasks);

  List<Map<String, dynamic>> tasks;
  int registers = 0;
  int conflicts = 0;
  int syncs = 0;
  bool repeatTasks = false;
  List<Map<String, Object?>> lastScripts = const [];
  final List<(String, String, int?)> reports = [];

  @override
  void close() {}

  @override
  Future<Map<String, dynamic>> register({
    required String clientId,
    required String name,
    required String platform,
    required String appVersion,
    String? currentSecret,
  }) async {
    registers++;
    if (conflicts > 0) {
      conflicts--;
      throw const WorkshopScriptHttpException(409, 'client already registered');
    }
    return {'client_secret': 's' * 32};
  }

  @override
  Future<List<Map<String, dynamic>>> sync({
    required String clientId,
    required String secret,
    required List<Map<String, Object?>> scripts,
  }) async {
    syncs++;
    lastScripts = scripts;
    final queued = tasks;
    if (!repeatTasks) tasks = [];
    return queued;
  }

  @override
  Future<void> report({
    required String clientId,
    required String secret,
    required String taskId,
    required String status,
    required String detail,
    int? revision,
    required String bodySha256,
  }) async {
    reports.add((taskId, status, revision));
  }
}

Map<String, dynamic> task({
  String id = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
  String mode = 'add',
  String scriptId = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
  String title = 'AI 脚本',
  String body = 'STRING hello',
  int baseRevision = 1,
  String? baseBody,
}) =>
    {
      'id': id,
      'mode': mode,
      'script_id': scriptId,
      'title': title,
      'body': body,
      'body_sha256': sha256.convert(utf8.encode(body)).toString(),
      if (mode == 'modify') ...{
        'base_revision': baseRevision,
        'base_sha256':
            sha256.convert(utf8.encode(baseBody ?? 'STRING before')).toString(),
      },
    };

WorkshopScriptLibraryClient client(
  FakeApi api,
  MemoryRepository repository,
) =>
    WorkshopScriptLibraryClient(
      api: api,
      repository: repository,
      clientId: 'cccccccccccccccccccccccccccccccc',
      name: '测试脚本库',
      platform: 'android',
      interval: const Duration(hours: 1),
    );

void main() {
  test('applies an add to the shared local library and reports the revision',
      () async {
    final repository = MemoryRepository();
    final api = FakeApi([task()]);
    final worker = client(api, repository);
    addTearDown(worker.close);
    await worker.start();

    expect(api.registers, 1);
    expect(repository.scripts.single.id, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa');
    expect(repository.scripts.single.revision, 1);
    expect(api.reports.single.$2, 'applied');
    expect(api.reports.single.$3, 1);
    expect(worker.status, contains('未上传或执行'));
  });

  test('modifies the same stable id and keeps the previous body', () async {
    final repository = MemoryRepository([
      UsbScript(
          id: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
          title: '旧标题',
          body: 'STRING old'),
    ]);
    final api = FakeApi([
      task(
          mode: 'modify',
          title: '新标题',
          body: 'STRING new',
          baseBody: 'STRING old'),
    ]);
    final worker = client(api, repository);
    addTearDown(worker.close);
    await worker.start();

    final saved = repository.scripts.single;
    expect(saved.id, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa');
    expect(saved.title, '新标题');
    expect(saved.body, 'STRING new');
    expect(saved.revision, 2);
    expect(saved.previousBody, 'STRING old');
    expect(api.reports.single.$3, 2);
  });

  test('does not overwrite an existing id for an add task', () async {
    final repository = MemoryRepository([
      UsbScript(
          id: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', title: '保留', body: 'UP'),
    ]);
    final api = FakeApi([task(body: 'STRING replace')]);
    final worker = client(api, repository);
    addTearDown(worker.close);
    await worker.start();

    expect(repository.scripts.single.body, 'UP');
    expect(api.reports.single.$2, 'failed');
  });

  test('rejects an invalid script body without changing the library', () async {
    final repository = MemoryRepository();
    final api = FakeApi([task(body: 'STRING 你好')]);
    final worker = client(api, repository);
    addTearDown(worker.close);
    await worker.start();

    expect(repository.scripts, isEmpty);
    expect(api.reports.single.$2, 'failed');
    expect(worker.status, contains('未应用'));
  });

  test('a duplicate public id is rotated instead of replacing the owner',
      () async {
    final repository = MemoryRepository();
    final api = FakeApi([task()])..conflicts = 1;
    final worker = client(api, repository);
    addTearDown(worker.close);
    await worker.start();

    expect(api.registers, 2);
    expect(repository.scripts.single.id, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa');
    expect(api.reports.single.$2, 'applied');
  });

  test('a replayed task reports applied without another local revision',
      () async {
    final repository = MemoryRepository();
    final api = FakeApi([task()])..repeatTasks = true;
    final worker = WorkshopScriptLibraryClient(
      api: api,
      repository: repository,
      clientId: 'cccccccccccccccccccccccccccccccc',
      name: '测试脚本库',
      platform: 'android',
      interval: const Duration(milliseconds: 10),
    );
    addTearDown(worker.close);
    await worker.start();
    await Future<void>.delayed(const Duration(milliseconds: 80));
    expect(repository.scripts.single.revision, 1);
    expect(api.reports.length, greaterThanOrEqualTo(2));
    expect(api.reports.every((item) => item.$2 == 'applied'), isTrue);
  });

  test('a modify task for an unknown id is reported failed', () async {
    final repository = MemoryRepository();
    final api = FakeApi([task(mode: 'modify')]);
    final worker = client(api, repository);
    addTearDown(worker.close);
    await worker.start();

    expect(repository.scripts, isEmpty);
    expect(api.reports.single.$2, 'failed');
  });
}
