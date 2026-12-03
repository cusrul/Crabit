import 'dart:io';

import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';

import 'workshop_public_firmware.dart';
import 'workshop_public_firmware_write.dart';

const _operationTimeout = Duration(minutes: 10);

String _basename(String path) => path.split(Platform.pathSeparator).last;

Future<Directory> savePublicFirmwarePackage(
    PublicFirmwarePackage package, Directory base) async {
  final root =
      Directory('${base.path}${Platform.pathSeparator}public-firmware-cache');
  await root.create(recursive: true);
  for (final entry in root.listSync()) {
    if (_basename(entry.path).startsWith('.partial-')) {
      await entry.delete(recursive: true);
    }
  }
  final staging = await root.createTemp('.partial-');
  try {
    for (final file in package.files.entries) {
      await File('${staging.path}${Platform.pathSeparator}${file.key}')
          .writeAsBytes(file.value, flush: true);
    }
    final stagingName = _basename(staging.path);
    for (final entry in root.listSync()) {
      final name = _basename(entry.path);
      if (name == stagingName) continue;
      if (name == 'latest' ||
          name.startsWith('verified-') ||
          name.startsWith('.partial-')) {
        await entry.delete(recursive: true);
      }
    }
    return await staging.rename('${root.path}${Platform.pathSeparator}latest');
  } catch (_) {
    try {
      await staging.delete(recursive: true);
    } on FileSystemException catch (_) {}
    rethrow;
  }
}

class WorkshopPublicFirmwarePage extends StatefulWidget {
  const WorkshopPublicFirmwarePage({
    super.key,
    this.library,
    this.cacheDirectory,
    this.savePackage,
  });

  final PublicFirmwareLibrary? library;
  final Future<Directory> Function()? cacheDirectory;
  final Future<Directory> Function(PublicFirmwarePackage, Directory)?
      savePackage;

  @override
  State<WorkshopPublicFirmwarePage> createState() =>
      _WorkshopPublicFirmwarePageState();
}

class _WorkshopPublicFirmwarePageState
    extends State<WorkshopPublicFirmwarePage> {
  late final PublicFirmwareLibrary _library =
      widget.library ?? PublicFirmwareLibrary();
  List<PublicFirmwareRelease>? _releases;
  final _tagController = TextEditingController();
  PublicFirmwareRelease? _tagRelease;
  bool _busy = false;
  bool _showPrereleases = false;
  ({String tag, String manifestSha256})? _writeCandidate;
  String _status = '从 GitHub 读取 cusrul/Crabit 的公开固件版本，无需连接电脑。';

  List<PublicFirmwareRelease> get _visibleReleases =>
      (_releases ?? const <PublicFirmwareRelease>[])
          .where((release) => _showPrereleases || !release.prerelease)
          .toList(growable: false);

  String _catalogStatus(List<PublicFirmwareRelease> releases) {
    if (releases.isEmpty) return '没有带固件清单的公开发布。';
    if (_visibleReleases.isEmpty) {
      return _showPrereleases ? '没有可浏览的固件发布。' : '没有正式版；可切换到“含预发布”查看。';
    }
    return '选择版本下载并核对清单产物；仅校验一致性，不证明作者真实性。';
  }

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _tagController.dispose();
    super.dispose();
  }

  Future<void> _openTag() async {
    final tag = _tagController.text;
    setState(() {
      _busy = true;
      _tagRelease = null;
      _writeCandidate = null;
      _status = '正在查找标签 $tag…';
    });
    try {
      final release = await _library.byTag(tag);
      if (mounted) {
        setState(() {
          _tagRelease = release;
          _status = '已找到标签；请手动选择下载并校验。';
        });
      }
    } catch (error) {
      if (mounted) setState(() => _status = '查找标签失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _load() async {
    setState(() {
      _busy = true;
      _releases = null;
      _status = '正在读取 cusrul/Crabit 的公开发布…';
    });
    try {
      final releases = await _library.list();
      if (mounted) {
        setState(() {
          _releases = releases;
          _status = _catalogStatus(releases);
        });
      }
    } catch (error) {
      if (mounted) setState(() => _status = '读取失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _selectChannel(bool showPrereleases) {
    setState(() {
      _showPrereleases = showPrereleases;
      _status = _catalogStatus(_releases ?? const <PublicFirmwareRelease>[]);
    });
  }

  Future<void> _download(PublicFirmwareRelease release) async {
    setState(() {
      _busy = true;
      _writeCandidate = null;
      _status = '正在下载并核对 ${release.tag}…';
    });
    try {
      final package =
          await _library.download(release).timeout(_operationTimeout);
      final base =
          await (widget.cacheDirectory ?? getApplicationCacheDirectory)()
              .timeout(_operationTimeout);
      await (widget.savePackage ?? savePublicFirmwarePackage)(package, base)
          .timeout(_operationTimeout);
      if (mounted) {
        setState(() {
          final signed = package.files.containsKey('manifest.sig');
          if (signed && Platform.isAndroid) {
            _writeCandidate = (
              tag: release.tag,
              manifestSha256: package.manifestSha256,
            );
          }
          _status = '${release.tag}（${package.version}）的清单产物'
              '字节长度及 SHA-256 与清单一致，已保存到应用缓存。\n'
              '内容 SHA-256：${package.manifestSha256}\n'
              '这只说明下载字节与清单一致，不代表可写、兼容或作者身份验证。'
              '${signed ? '准备写入时会重新验签。' : '此版本没有发布签名，不能写入。'}';
        });
      }
    } catch (error) {
      if (mounted) {
        setState(() => _status = '${release.tag} 未完成一致性校验或保存：$error');
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
        canPop: !_busy,
        child: Scaffold(
          appBar: AppBar(title: const Text('公开固件库')),
          body: ListView(
            padding: const EdgeInsets.all(16),
            children: [
              const Text('cusrul/Crabit · 公开 GitHub Releases'),
              const Text('正式版与预发布按 GitHub 发布标记筛选；'
                  '下载不会写入手表。写入前须验签、检查手表并确认。'),
              const SizedBox(height: 12),
              TextField(
                key: const Key('public-firmware-tag'),
                controller: _tagController,
                enabled: !_busy,
                decoration: const InputDecoration(labelText: '发布标签'),
              ),
              OutlinedButton(
                key: const Key('public-firmware-open-tag'),
                onPressed: _busy ? null : _openTag,
                child: const Text('按标签查找'),
              ),
              if (_tagRelease case final release?)
                ListTile(
                  title: Text(release.name),
                  subtitle: Text(
                      '${release.tag}${release.prerelease ? ' · 预发布' : ' · 正式版'}'),
                  trailing: TextButton(
                    onPressed: _busy ? null : () => _download(release),
                    child: const Text('下载并校验'),
                  ),
                ),
              const SizedBox(height: 12),
              SegmentedButton<bool>(
                key: const Key('public-firmware-channel'),
                showSelectedIcon: false,
                segments: const [
                  ButtonSegment(value: false, label: Text('正式版')),
                  ButtonSegment(value: true, label: Text('含预发布')),
                ],
                selected: {_showPrereleases},
                onSelectionChanged: _busy || _releases == null
                    ? null
                    : (selection) => _selectChannel(selection.single),
              ),
              const SizedBox(height: 12),
              SelectableText(_status, key: const Key('public-firmware-status')),
              if (_busy) const LinearProgressIndicator(minHeight: 2),
              if (_writeCandidate case final candidate?)
                OutlinedButton(
                  onPressed: _busy
                      ? null
                      : () => showDialog<void>(
                            context: context,
                            barrierDismissible: false,
                            builder: (_) => WorkshopPublicFirmwareWrite(
                              tag: candidate.tag,
                              manifestSha256: candidate.manifestSha256,
                            ),
                          ),
                   child: Text('准备 OTG 写入 · ${candidate.tag}'),
                ),
              const SizedBox(height: 4),
              OutlinedButton(
                key: const Key('public-firmware-refresh'),
                onPressed: _busy ? null : _load,
                child: const Text('刷新版本'),
              ),
              for (final release in _visibleReleases)
                ListTile(
                  title: Text(release.name),
                  subtitle: Text(
                      '${release.tag}${release.prerelease ? ' · 预发布' : ' · 正式版'}'),
                  trailing: TextButton(
                    onPressed: _busy ? null : () => _download(release),
                    child: const Text('下载并校验'),
                  ),
                ),
            ],
          ),
        ),
      );
}
