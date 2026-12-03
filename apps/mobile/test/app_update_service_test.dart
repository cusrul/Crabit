import 'package:crabit_watch_app/core/update/app_update_backend.dart';
import 'package:crabit_watch_app/core/update/app_update_models.dart';
import 'package:crabit_watch_app/core/update/app_update_service.dart';
import 'package:flutter_test/flutter_test.dart';

const _sha = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';

class _FakeBackend implements AppUpdateBackend {
  _FakeBackend({
    this.supported = true,
    this.platformName = 'android',
    this.current = const AppVersion(code: 1, name: '1.0.0'),
    this.manifest,
  });

  @override
  final bool supported;

  final String platformName;

  final AppVersion current;
  Map<String, dynamic>? manifest;

  Uri? fetched;
  Uri? downloaded;
  String? downloadedSha;
  String? downloadedKind;
  int? downloadedSize;
  String? installedPath;
  String? installedKind;
  bool openedSettings = false;

  @override
  String get platform => platformName;

  @override
  Future<AppVersion> version() async => current;

  @override
  Future<Map<String, dynamic>> fetchJson(Uri uri) async {
    fetched = uri;
    final value = manifest;
    if (value == null) throw const AppUpdateException('no manifest');
    return value;
  }

  @override
  Future<String> download(
    Uri uri, {
    required String sha256,
    required String kind,
    int? size,
    void Function(int received, int total)? onProgress,
  }) async {
    downloaded = uri;
    downloadedSha = sha256;
    downloadedKind = kind;
    downloadedSize = size;
    onProgress?.call(10, 10);
    return '/tmp/crabit-update.apk';
  }

  @override
  Future<void> install(String path, {required String kind}) async {
    installedPath = path;
    installedKind = kind;
  }

  @override
  Future<void> openInstallSettings() async {
    openedSettings = true;
  }
}

Map<String, dynamic> _manifest({
  int versionCode = 2,
  String versionName = '1.1.0',
  String url = 'https://example.com/crabit.apk',
  String sha = _sha,
  int? size = 123,
  String? kind,
  String notes = '修复了一些问题',
}) =>
    {
      'schema': 1,
      'versionCode': versionCode,
      'versionName': versionName,
      'notes': notes,
      'android': {
        'url': url,
        'sha256': sha,
        if (size != null) 'size': size,
        if (kind != null) 'kind': kind,
      },
    };

AppUpdateService _service(
  _FakeBackend backend, {
  String manifestUrl = 'https://example.com/app-update.json',
  bool allowHttp = false,
}) =>
    AppUpdateService(
      backend: backend,
      manifestUrl: manifestUrl,
      allowHttp: allowHttp,
    );

void main() {
  test('an empty manifest url is unconfigured', () async {
    final result = await _service(_FakeBackend(), manifestUrl: '').check();
    expect(result.status, AppUpdateStatus.unconfigured);
  });

  test('an unsupported platform is reported before any request', () async {
    final backend = _FakeBackend(supported: false, platformName: 'other');
    final result = await _service(backend).check();
    expect(result.status, AppUpdateStatus.unsupported);
    expect(backend.fetched, isNull);
  });

  test('a newer release is available and its artifact is parsed', () async {
    final backend = _FakeBackend(manifest: _manifest());
    final result = await _service(backend).check();

    expect(result.status, AppUpdateStatus.available);
    expect(result.release?.versionCode, 2);
    expect(result.release?.artifact.url,
        Uri.parse('https://example.com/crabit.apk'));
    expect(result.release?.artifact.sha256, _sha);
    expect(result.release?.artifact.size, 123);
    expect(result.release?.artifact.kind, 'apk');
  });

  test('a relative artifact url resolves against the manifest', () async {
    final backend = _FakeBackend(
      manifest: _manifest(url: 'crabit-1.1.0.apk'),
    );
    final result = await _service(
      backend,
      manifestUrl: 'https://example.com/releases/latest/app-update.json',
    ).check();

    expect(
      result.release?.artifact.url,
      Uri.parse('https://example.com/releases/latest/crabit-1.1.0.apk'),
    );
  });

  test('the same version is up to date', () async {
    final result = await _service(
      _FakeBackend(
        current: const AppVersion(code: 2, name: '1.1.0'),
        manifest: _manifest(versionCode: 2),
      ),
    ).check();

    expect(result.status, AppUpdateStatus.upToDate);
    expect(result.message, contains('已是最新版本'));
  });

  test('http is rejected unless the build explicitly allows it', () async {
    final backend = _FakeBackend(
      manifest: _manifest(url: 'http://example.com/crabit.apk'),
    );
    final refused = await _service(backend).check();
    expect(refused.status, AppUpdateStatus.error);
    expect(refused.message, contains('HTTPS'));

    final allowed = await _service(backend, allowHttp: true).check();
    expect(allowed.status, AppUpdateStatus.available);
  });

  test('invalid manifests are rejected', () async {
    final cases = <Map<String, dynamic>>[
      {..._manifest(), 'schema': 2},
      {..._manifest(), 'versionCode': 0},
      {..._manifest(), 'versionName': ''},
      _manifest(sha: 'abc'),
      _manifest(size: 0),
      _manifest(kind: 'exe'),
      {
        'schema': 1,
        'versionCode': 2,
        'versionName': '1.1.0',
      },
    ];
    for (final manifest in cases) {
      final result = await _service(
        _FakeBackend(manifest: manifest),
      ).check();
      expect(result.status, AppUpdateStatus.error);
    }
  });

  test('download and install use the verified artifact fields', () async {
    final backend = _FakeBackend(manifest: _manifest());
    final service = _service(backend);
    final checked = await service.check();
    final release = checked.release!;
    var progress = 0;

    await service.downloadAndInstall(release,
        onProgress: (_, __) => progress++);

    expect(backend.downloaded, release.artifact.url);
    expect(backend.downloadedSha, _sha);
    expect(backend.downloadedKind, 'apk');
    expect(backend.downloadedSize, 123);
    expect(backend.installedPath, '/tmp/crabit-update.apk');
    expect(backend.installedKind, 'apk');
    expect(progress, 1);
  });

  test('an http manifest itself is rejected in release mode', () async {
    final backend = _FakeBackend(manifest: _manifest());
    final result = await _service(
      backend,
      manifestUrl: 'http://example.com/app-update.json',
    ).check();

    expect(result.status, AppUpdateStatus.error);
    expect(result.message, contains('HTTPS'));
    expect(backend.fetched, isNull);
  });
}
