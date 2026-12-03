import 'app_update_backend.dart';
import 'app_update_backend_factory.dart';
import 'app_update_models.dart';

/// Compile-time update source. An empty value means this build cannot check.
const defaultAppUpdateManifestUrl =
    String.fromEnvironment('CRABIT_APP_UPDATE_URL');
const _allowHttpByDefault =
    bool.fromEnvironment('CRABIT_APP_UPDATE_ALLOW_HTTP');

const _maxArtifactBytes = 512 * 1024 * 1024;
const _sha256Pattern = r'^[0-9a-f]{64}$';

abstract interface class AppUpdateController {
  Future<AppVersion> currentVersion();

  Future<AppUpdateCheck> check();

  Future<void> downloadAndInstall(
    AppRelease release, {
    void Function(int received, int total)? onProgress,
  });

  Future<void> openInstallSettings();
}

class AppUpdateService implements AppUpdateController {
  AppUpdateService({
    AppUpdateBackend? backend,
    String? manifestUrl = defaultAppUpdateManifestUrl,
    AppVersion? currentVersion,
    bool? allowHttp,
  })  : _backend = backend ?? createAppUpdateBackend(),
        _manifestUri = _parseManifestUri(manifestUrl),
        _currentVersion = currentVersion,
        _allowHttp = allowHttp ?? _allowHttpByDefault;

  final AppUpdateBackend _backend;
  final Uri? _manifestUri;
  final bool _allowHttp;
  AppVersion? _currentVersion;

  bool get configured => _manifestUri != null;

  @override
  Future<AppVersion> currentVersion() async {
    return _currentVersion ??= await _backend.version();
  }

  @override
  Future<AppUpdateCheck> check() async {
    if (!_backend.supported) {
      return const AppUpdateCheck(
        status: AppUpdateStatus.unsupported,
        message: '当前平台不支持应用内更新。',
      );
    }
    final manifest = _manifestUri;
    if (manifest == null) {
      return const AppUpdateCheck(
        status: AppUpdateStatus.unconfigured,
        message: '当前构建没有配置更新地址。',
      );
    }
    try {
      _requireAllowed(manifest);
      final current = await currentVersion();
      final json = await _backend.fetchJson(manifest);
      final release = _parseRelease(json, manifest, _backend.platform);
      if (release.versionCode > current.code) {
        return AppUpdateCheck(
          status: AppUpdateStatus.available,
          release: release,
        );
      }
      return AppUpdateCheck(
        status: AppUpdateStatus.upToDate,
        message: '已是最新版本 ${current.name}。',
      );
    } on AppUpdateException catch (error) {
      return AppUpdateCheck(
        status: AppUpdateStatus.error,
        message: error.message,
      );
    } on Object catch (error) {
      return AppUpdateCheck(
        status: AppUpdateStatus.error,
        message: '检查更新失败：$error',
      );
    }
  }

  @override
  Future<void> downloadAndInstall(
    AppRelease release, {
    void Function(int received, int total)? onProgress,
  }) async {
    final artifact = release.artifact;
    _requireAllowed(artifact.url);
    final path = await _backend.download(
      artifact.url,
      sha256: artifact.sha256,
      kind: artifact.kind,
      size: artifact.size,
      onProgress: onProgress,
    );
    await _backend.install(path, kind: artifact.kind);
  }

  @override
  Future<void> openInstallSettings() => _backend.openInstallSettings();

  void _requireAllowed(Uri uri) {
    if (uri.scheme == 'https' && uri.host.isNotEmpty) return;
    if (_allowHttp && uri.scheme == 'http' && uri.host.isNotEmpty) return;
    throw const AppUpdateException('更新地址必须使用 HTTPS。');
  }

  AppRelease _parseRelease(
    Map<String, dynamic> json,
    Uri manifest,
    String platform,
  ) {
    final schema = json['schema'];
    if (schema != 1) {
      throw const AppUpdateException('不支持的更新清单版本。');
    }
    final versionCode = json['versionCode'];
    final versionName = json['versionName'];
    if (versionCode is! int || versionCode <= 0) {
      throw const AppUpdateException('更新清单缺少有效的版本号。');
    }
    if (versionName is! String ||
        versionName.trim().isEmpty ||
        versionName.length > 64) {
      throw const AppUpdateException('更新清单缺少版本名称。');
    }
    final notesValue = json['notes'];
    if (notesValue != null && notesValue is! String) {
      throw const AppUpdateException('更新说明格式不正确。');
    }
    final notes = notesValue is String ? notesValue.trim() : '';
    if (notes.length > 4000) {
      throw const AppUpdateException('更新说明过长。');
    }

    final section = json[platform];
    if (section is! Map<String, dynamic>) {
      throw AppUpdateException('这个版本没有 ${_platformLabel(platform)} 安装包。');
    }
    final rawUrl = section['url'];
    final rawSha = section['sha256'];
    if (rawUrl is! String || rawUrl.trim().isEmpty) {
      throw const AppUpdateException('更新清单缺少下载地址。');
    }
    if (rawSha is! String ||
        !RegExp(_sha256Pattern).hasMatch(rawSha.trim().toLowerCase())) {
      throw const AppUpdateException('更新清单缺少有效的 SHA-256。');
    }
    final parsed = Uri.tryParse(rawUrl.trim());
    if (parsed == null) {
      throw const AppUpdateException('更新清单的下载地址无效。');
    }
    final url = manifest.resolveUri(parsed);
    if (url.host.isEmpty) {
      throw const AppUpdateException('更新清单的下载地址无效。');
    }
    _requireAllowed(url);

    final sizeValue = section['size'];
    int? size;
    if (sizeValue != null) {
      if (sizeValue is! int ||
          sizeValue <= 0 ||
          sizeValue > _maxArtifactBytes) {
        throw const AppUpdateException('更新清单的安装包大小无效。');
      }
      size = sizeValue;
    }

    final kind = _artifactKind(section['kind'], platform);
    return AppRelease(
      versionCode: versionCode,
      versionName: versionName.trim(),
      notes: notes,
      artifact: AppArtifact(
        url: url,
        sha256: rawSha.trim().toLowerCase(),
        kind: kind,
        size: size,
      ),
    );
  }

  String _artifactKind(Object? value, String platform) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    if (platform == 'android') {
      if (raw.isEmpty || raw == 'apk') return 'apk';
      throw const AppUpdateException('Android 更新类型必须是 APK。');
    }
    if (platform == 'windows') {
      if (raw.isEmpty || raw == 'zip') return 'zip';
      if (raw == 'installer' || raw == 'exe') return 'installer';
      throw const AppUpdateException('Windows 更新类型必须是 ZIP 或安装器。');
    }
    throw const AppUpdateException('当前平台不支持应用内更新。');
  }

  String _platformLabel(String platform) {
    if (platform == 'android') return 'Android';
    if (platform == 'windows') return 'Windows';
    return '当前平台';
  }

  static Uri? _parseManifestUri(String? text) {
    final value = text?.trim() ?? '';
    if (value.isEmpty) return null;
    final uri = Uri.tryParse(value);
    if (uri == null || !uri.hasScheme || uri.host.isEmpty) return null;
    return uri;
  }
}
