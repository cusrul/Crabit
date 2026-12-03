import 'app_update_backend.dart';
import 'app_update_models.dart';

/// Used by web (and any platform without `dart:io`).
AppUpdateBackend createAppUpdateBackend() => const _UnsupportedBackend();

class _UnsupportedBackend implements AppUpdateBackend {
  const _UnsupportedBackend();

  @override
  String get platform => 'other';

  @override
  bool get supported => false;

  @override
  Future<AppVersion> version() async => const AppVersion(code: 0, name: '');

  @override
  Future<Map<String, dynamic>> fetchJson(Uri uri) {
    throw const AppUpdateException('当前平台不支持应用内更新。');
  }

  @override
  Future<String> download(
    Uri uri, {
    required String sha256,
    required String kind,
    int? size,
    void Function(int received, int total)? onProgress,
  }) {
    throw const AppUpdateException('当前平台不支持应用内更新。');
  }

  @override
  Future<void> install(String path, {required String kind}) {
    throw const AppUpdateException('当前平台不支持应用内更新。');
  }

  @override
  Future<void> openInstallSettings() async {}
}
