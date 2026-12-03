import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

const _repo = 'cusrul/Crabit';
const _manifestName = 'manifest.json';
const _maxAsset = 64 * 1024 * 1024;
final _name = RegExp(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}$');
final _tag = RegExp(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$');
final _sha = RegExp(r'^[0-9a-f]{64}$');
const _roles = {
  'app',
  'full',
  'bw16-main',
  'bw16-extension',
  'bw16-report',
  'bw16-inputs',
  'preview',
};
const _targets = {
  'stm32-watch-a7',
  'stm32-watch',
  'stm32l432cb-swd',
  'bw16-experience',
};
const _trustedHosts = {
  'api.github.com',
  'github.com',
  'release-assets.githubusercontent.com',
  'objects.githubusercontent.com',
};

abstract interface class PublicFirmwareTransport {
  Future<Uint8List> get(Uri uri, int limit);
}

class FirmwareHttpResponse {
  const FirmwareHttpResponse({
    required this.statusCode,
    required this.isRedirect,
    required this.location,
    required this.contentLength,
    required this.body,
    required this.drain,
  });

  final int statusCode;
  final bool isRedirect;
  final String? location;
  final int contentLength;
  final Stream<List<int>> body;
  final Future<void> Function() drain;
}

abstract interface class FirmwareHttpClient {
  Future<FirmwareHttpResponse> get(Uri uri);

  void close();
}

class _HttpClientAdapter implements FirmwareHttpClient {
  _HttpClientAdapter()
      : _client = HttpClient()..connectionTimeout = const Duration(seconds: 20);

  final HttpClient _client;

  @override
  Future<FirmwareHttpResponse> get(Uri uri) async {
    final request = await _client.getUrl(uri);
    request.followRedirects = false;
    request.headers.set(HttpHeaders.userAgentHeader, 'crabit-firmware-library');
    request.headers
        .set(HttpHeaders.acceptHeader, 'application/vnd.github+json');
    final response = await request.close();
    return FirmwareHttpResponse(
      statusCode: response.statusCode,
      isRedirect: response.isRedirect,
      location: response.headers.value(HttpHeaders.locationHeader),
      contentLength: response.contentLength,
      body: response,
      drain: () => response.drain<void>(),
    );
  }

  @override
  void close() => _client.close(force: true);
}

class GithubFirmwareTransport implements PublicFirmwareTransport {
  GithubFirmwareTransport({
    FirmwareHttpClient Function()? clientFactory,
    this.responseTimeout = const Duration(seconds: 30),
    this.bodyTimeout = const Duration(seconds: 30),
    this.drainTimeout = const Duration(seconds: 5),
  }) : _clientFactory = clientFactory ?? _HttpClientAdapter.new;

  final FirmwareHttpClient Function() _clientFactory;
  final Duration responseTimeout;
  final Duration bodyTimeout;
  final Duration drainTimeout;

  void _checkTrusted(Uri uri) {
    if (uri.scheme != 'https' ||
        uri.userInfo.isNotEmpty ||
        uri.hasPort ||
        !_trustedHosts.contains(uri.host)) {
      throw const FormatException('下载重定向地址不受信任');
    }
  }

  Future<void> _drain(FirmwareHttpResponse response) =>
      response.drain().timeout(drainTimeout);

  @override
  Future<Uint8List> get(Uri uri, int limit) async {
    final client = _clientFactory();
    try {
      var current = uri;
      for (var redirects = 0; redirects <= 5; redirects++) {
        _checkTrusted(current);
        final response = await client.get(current).timeout(responseTimeout);
        if (response.isRedirect) {
          final location = response.location;
          if (location == null) throw const FormatException('缺少重定向地址');
          await _drain(response);
          current = current.resolve(location);
          continue;
        }
        if (response.statusCode != 200) {
          try {
            await _drain(response);
          } catch (_) {}
          throw HttpException('GitHub HTTP ${response.statusCode}');
        }
        if (response.contentLength > limit) {
          throw const FormatException('下载超过大小限制');
        }
        final bytes = BytesBuilder(copy: false);
        await for (final chunk in response.body.timeout(bodyTimeout)) {
          if (bytes.length + chunk.length > limit) {
            throw const FormatException('下载超过大小限制');
          }
          bytes.add(chunk);
        }
        return bytes.takeBytes();
      }
      throw const FormatException('重定向次数过多');
    } finally {
      client.close();
    }
  }
}

class PublicFirmwareRelease {
  PublicFirmwareRelease._(this.tag, this.name, this.prerelease, this._assets);
  final String tag;
  final String name;
  final bool prerelease;
  final Map<String, Map<String, dynamic>> _assets;
}

class PublicFirmwarePackage {
  PublicFirmwarePackage._(
      this.release, this.version, this.manifestSha256, this.files);
  final PublicFirmwareRelease release;
  final String version;
  final String manifestSha256;
  final Map<String, Uint8List> files;
}

class PublicFirmwareLibrary {
  PublicFirmwareLibrary({PublicFirmwareTransport? transport})
      : _transport = transport ?? GithubFirmwareTransport();
  final PublicFirmwareTransport _transport;

  PublicFirmwareRelease? _parseRelease(Object? item) {
    if (item is! Map<String, dynamic> || item['draft'] == true) return null;
    final tag = item['tag_name'];
    if (tag is! String || !_tag.hasMatch(tag)) return null;
    final rawAssets = item['assets'];
    if (rawAssets is! List ||
        !rawAssets.any((asset) =>
            asset is Map<String, dynamic> && asset['name'] == _manifestName)) {
      return null;
    }
    final assets = <String, Map<String, dynamic>>{};
    for (final asset in rawAssets) {
      if (asset is! Map<String, dynamic> ||
          asset['name'] is! String ||
          !_name.hasMatch(asset['name'] as String) ||
          assets.containsKey(asset['name'])) {
        return null;
      }
      assets[asset['name'] as String] = Map.unmodifiable(asset);
    }
    return PublicFirmwareRelease._(
        tag,
        item['name'] is String && (item['name'] as String).isNotEmpty
            ? item['name'] as String
            : tag,
        item['prerelease'] == true,
        Map.unmodifiable(assets));
  }

  Future<PublicFirmwareRelease> byTag(String tag) async {
    if (!_tag.hasMatch(tag)) throw const FormatException('标签格式无效');
    final raw = await _transport.get(
        Uri(scheme: 'https', host: 'api.github.com', pathSegments: [
          'repos',
          ..._repo.split('/'),
          'releases',
          'tags',
          tag,
        ]),
        2 * 1024 * 1024);
    final release = _parseRelease(jsonDecode(utf8.decode(raw)));
    if (release == null || release.tag != tag) {
      throw const FormatException('发布标签不匹配或发布不可用');
    }
    return release;
  }

  Future<List<PublicFirmwareRelease>> list() async {
    final raw = await _transport.get(
        Uri.parse('https://api.github.com/repos/$_repo/releases?per_page=100'),
        2 * 1024 * 1024);
    final payload = jsonDecode(utf8.decode(raw));
    if (payload is! List) throw const FormatException('GitHub 列表格式无效');
    final parsed = <PublicFirmwareRelease>[];
    final tagCounts = <String, int>{};
    for (final item in payload) {
      final release = _parseRelease(item);
      if (release == null) continue;
      tagCounts.update(release.tag, (count) => count + 1, ifAbsent: () => 1);
      parsed.add(release);
    }
    return List.unmodifiable(parsed
        .where((release) => tagCounts[release.tag] == 1)
        .toList(growable: false));
  }

  Uri _assetUri(PublicFirmwareRelease release, String name) =>
      Uri(scheme: 'https', host: 'github.com', pathSegments: [
        ..._repo.split('/'),
        'releases',
        'download',
        release.tag,
        name,
      ]);

  Future<Uint8List> _download(
      PublicFirmwareRelease release, String name, int limit,
      {int? length, String? digest}) async {
    final asset = release._assets[name];
    if (asset == null ||
        asset['size'] is! int ||
        (asset['size'] as int) < 1 ||
        (asset['size'] as int) > limit ||
        (length != null && asset['size'] != length)) {
      throw FormatException('$name 缺失或资源长度不一致');
    }
    final githubDigest = asset['digest'];
    if (githubDigest != null &&
        (githubDigest is! String ||
            !RegExp(r'^sha256:[0-9a-f]{64}$').hasMatch(githubDigest))) {
      throw FormatException('$name 的 GitHub 摘要无效');
    }
    final bytes = await _transport.get(_assetUri(release, name), limit);
    final actual = sha256.convert(bytes).toString();
    if (bytes.length != asset['size'] ||
        (digest != null && actual != digest) ||
        (githubDigest != null && githubDigest != 'sha256:$actual')) {
      throw FormatException('$name 长度或 SHA-256 不一致');
    }
    return bytes;
  }

  Future<PublicFirmwarePackage> download(PublicFirmwareRelease release) async {
    final hasSignature = release._assets.containsKey('manifest.sig');
    final manifestBytes = await _download(
      release,
      _manifestName,
      (hasSignature ? 64 : 256) * 1024,
    );
    final decoded = jsonDecode(utf8.decode(manifestBytes));
    if (decoded is! Map<String, dynamic> ||
        decoded['schema'] != 1 ||
        decoded['version'] is! String ||
        !RegExp(r'^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$')
            .hasMatch(decoded['version'] as String) ||
        release.tag != 'v${decoded['version']}' ||
        decoded['artifacts'] is! List ||
        (decoded['artifacts'] as List).isEmpty) {
      throw const FormatException('不支持的固件清单');
    }
    final files = <String, Uint8List>{_manifestName: manifestBytes};
    if (hasSignature) {
      files['manifest.sig'] = await _download(release, 'manifest.sig', 72);
    }
    final artifacts = <Map<String, dynamic>>[];
    final names = <String>{_manifestName, 'manifest.sig'};
    for (final raw in decoded['artifacts'] as List) {
      if (raw is! Map<String, dynamic> ||
          !_roles.contains(raw['role']) ||
          !_targets.contains(raw['target']) ||
          raw['file'] is! String ||
          !_name.hasMatch(raw['file'] as String) ||
          !names.add(raw['file'] as String) ||
          raw['bytes'] is! int ||
          (raw['bytes'] as int) < 1 ||
          (raw['bytes'] as int) > _maxAsset ||
          raw['sha256'] is! String ||
          !_sha.hasMatch(raw['sha256'] as String)) {
        throw const FormatException('清单包含无效或不支持的产物');
      }
      artifacts.add(raw);
    }
    var total = manifestBytes.length;
    for (final artifact in artifacts) {
      total += artifact['bytes'] as int;
      if (total > 128 * 1024 * 1024) {
        throw const FormatException('固件包超过大小限制');
      }
    }
    for (final artifact in artifacts) {
      final name = artifact['file'] as String;
      files[name] = await _download(release, name, _maxAsset,
          length: artifact['bytes'] as int,
          digest: artifact['sha256'] as String);
    }
    return PublicFirmwarePackage._(release, decoded['version'] as String,
        sha256.convert(manifestBytes).toString(), Map.unmodifiable(files));
  }
}
