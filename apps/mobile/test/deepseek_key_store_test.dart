import 'dart:async';

import 'package:crabit_watch_app/core/scripts/deepseek_key_store.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeSecureStorage extends FlutterSecureStorage {
  final Map<String, String> values = {};

  @override
  Future<String?> read({
    required String key,
    AppleOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    AppleOptions? mOptions,
    WindowsOptions? wOptions,
  }) async =>
      values[key];

  @override
  Future<void> write({
    required String key,
    required String? value,
    AppleOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    AppleOptions? mOptions,
    WindowsOptions? wOptions,
  }) async {
    if (value == null) {
      values.remove(key);
    } else {
      values[key] = value;
    }
  }

  @override
  Future<void> delete({
    required String key,
    AppleOptions? iOptions,
    AndroidOptions? aOptions,
    LinuxOptions? lOptions,
    WebOptions? webOptions,
    AppleOptions? mOptions,
    WindowsOptions? wOptions,
  }) async {
    values.remove(key);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('uses one stable storage key for read, write and delete', () async {
    debugDefaultTargetPlatformOverride = TargetPlatform.android;
    addTearDown(() => debugDefaultTargetPlatformOverride = null);
    final storage = _FakeSecureStorage();
    final store = SecureDeepSeekKeyStore(storage: storage);

    expect(await store.read(), isNull);
    await store.write('sk-fake');
    expect(storage.values, {SecureDeepSeekKeyStore.storageKey: 'sk-fake'});
    expect(await store.read(), 'sk-fake');
    await store.delete();
    expect(storage.values, isEmpty);
    expect(await store.read(), isNull);
  });

  test(
      'Windows channel distinguishes missing from failures and handles changes',
      () async {
    debugDefaultTargetPlatformOverride = TargetPlatform.windows;
    addTearDown(() => debugDefaultTargetPlatformOverride = null);
    const channel = MethodChannel('test/deepseek_key');
    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    String? value;
    bool failRead = false;
    messenger.setMockMethodCallHandler(channel, (call) async {
      switch (call.method) {
        case 'read':
          if (failRead) throw PlatformException(code: 'credential_read_failed');
          return value;
        case 'write':
          value = call.arguments as String;
          return null;
        case 'delete':
          value = null;
          return null;
        default:
          throw MissingPluginException();
      }
    });
    addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
    final store = SecureDeepSeekKeyStore(windows: channel);
    expect(await store.read(), isNull);
    await store.write('sk-fake-first');
    expect(await store.read(), 'sk-fake-first');
    await store.write('sk-fake-second');
    expect(await store.read(), 'sk-fake-second');
    failRead = true;
    await expectLater(store.read(), throwsA(isA<PlatformException>()));
    failRead = false;
    await store.delete();
    expect(await store.read(), isNull);
  });

  test('operations from reopened pages wait for pending credential changes',
      () async {
    debugDefaultTargetPlatformOverride = TargetPlatform.windows;
    addTearDown(() => debugDefaultTargetPlatformOverride = null);
    const channel = MethodChannel('test/deepseek_serial');
    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    final gate = Completer<void>();
    final started = Completer<void>();
    String? value;
    messenger.setMockMethodCallHandler(channel, (call) async {
      if (call.method == 'write') {
        started.complete();
        await gate.future;
        value = call.arguments as String;
        return null;
      }
      return value;
    });
    addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
    final write = SecureDeepSeekKeyStore(windows: channel).write('sk-fake');
    await started.future;
    final read = SecureDeepSeekKeyStore(windows: channel).read();
    gate.complete();
    await write;
    expect(await read, 'sk-fake');
  });
}
