import 'dart:async';

import 'package:crabit_watch_app/core/scripts/deepseek_key_store.dart';

class MemoryDeepSeekKeyStore implements DeepSeekKeyStore {
  MemoryDeepSeekKeyStore([this.value]);

  String? value;
  bool failRead = false;
  bool failWrite = false;
  bool failDelete = false;
  Completer<void>? readGate;
  Completer<void>? writeGate;
  Completer<void>? deleteGate;
  int reads = 0;
  int writes = 0;
  int deletes = 0;

  @override
  Future<String?> read() async {
    reads++;
    if (readGate != null) await readGate!.future;
    if (failRead) throw StateError('read failed');
    return value;
  }

  @override
  Future<void> write(String key) async {
    writes++;
    if (writeGate != null) await writeGate!.future;
    if (failWrite) throw StateError('write failed');
    value = key;
  }

  @override
  Future<void> delete() async {
    deletes++;
    if (deleteGate != null) await deleteGate!.future;
    if (failDelete) throw StateError('delete failed');
    value = null;
  }
}
