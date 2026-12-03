import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

abstract interface class DeepSeekKeyStore {
  Future<String?> read();
  Future<void> write(String key);
  Future<void> delete();
}

class SecureDeepSeekKeyStore implements DeepSeekKeyStore {
  SecureDeepSeekKeyStore(
      {FlutterSecureStorage? storage, MethodChannel? windows})
      : _storage = storage ??
            const FlutterSecureStorage(
              aOptions: AndroidOptions(resetOnError: false),
            ),
        _windows = windows ?? const MethodChannel('crabit/deepseek_key');

  static const storageKey = 'crabit.usb_ai.deepseek_api_key';

  final FlutterSecureStorage _storage;
  final MethodChannel _windows;
  static Future<void> _pending = Future.value();

  Future<T> _serialize<T>(Future<T> Function() operation) {
    final result = _pending.then((_) => operation());
    _pending = result.then<void>((_) {}, onError: (Object _, StackTrace __) {});
    return result;
  }

  bool get _isWindows =>
      !kIsWeb && defaultTargetPlatform == TargetPlatform.windows;

  void _checkPlatform() {
    if (kIsWeb) throw UnsupportedError('Secure key storage is unavailable.');
  }

  @override
  Future<String?> read() {
    _checkPlatform();
    return _serialize(() => _isWindows
        ? _windows.invokeMethod<String>('read')
        : _storage.read(key: storageKey));
  }

  @override
  Future<void> write(String key) {
    _checkPlatform();
    return _serialize(() => _isWindows
        ? _windows.invokeMethod<void>('write', key)
        : _storage.write(key: storageKey, value: key));
  }

  @override
  Future<void> delete() {
    _checkPlatform();
    return _serialize(() => _isWindows
        ? _windows.invokeMethod<void>('delete')
        : _storage.delete(key: storageKey));
  }
}
