import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_public_firmware.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_public_firmware_page.dart';

class FakeTransport implements PublicFirmwareTransport {
  final responses = <String, Uint8List>{};
  final requests = <Uri>[];

  void put(String path, List<int> data) =>
      responses[path] = Uint8List.fromList(data);

  @override
  Future<Uint8List> get(Uri uri, int limit) async {
    requests.add(uri);
    final key =
        uri.pathSegments.isEmpty ? '/' : '/${uri.pathSegments.join('/')}';
    final data = responses[key];
    if (data == null || data.length > limit) {
      throw const FormatException('missing');
    }
    return Uint8List.fromList(data);
  }
}

List<int> jsonBytes(Object value) => utf8.encode(jsonEncode(value));

class Fixture {
  Fixture({this.tag = 'v1.0', this.manifestVersion = '1.0'}) {
    artifact = utf8.encode('firmware');
    manifest = jsonBytes({
      'schema': 1,
      'version': manifestVersion,
      'artifacts': [
        {
          'role': 'app',
          'target': 'stm32-watch-a7',
          'file': 'app.elf',
          'bytes': artifact.length,
          'sha256': sha256.convert(artifact).toString(),
        }
      ],
    });
    updateList();
    transport.put(
        '/cusrul/Crabit/releases/download/$tag/manifest.json', manifest);
    transport.put('/cusrul/Crabit/releases/download/$tag/app.elf', artifact);
  }

  final String tag;
  final String manifestVersion;
  final transport = FakeTransport();
  late List<int> artifact;
  late List<int> manifest;

  void updateList({
    bool missingAsset = false,
    String? githubDigest,
    List<int>? signature,
  }) {
    transport.put(
        '/repos/cusrul/Crabit/releases',
        jsonBytes([
          {
            'tag_name': tag,
            'name': 'Release $tag',
            'assets': [
              {'name': 'manifest.json', 'size': manifest.length},
              if (signature != null)
                {'name': 'manifest.sig', 'size': signature.length},
              if (!missingAsset)
                {
                  'name': 'app.elf',
                  'size': artifact.length,
                  'digest': githubDigest
                },
            ],
          }
        ]));
    if (signature != null) {
      transport.put(
          '/cusrul/Crabit/releases/download/$tag/manifest.sig', signature);
    }
  }
}

Map<String, Object> releaseEntry({
  required String tag,
  bool draft = false,
  bool prerelease = false,
  bool withManifest = true,
}) {
  final artifact = utf8.encode('firmware-$tag');
  final manifest = jsonBytes({
    'schema': 1,
    'version': tag.substring(1),
    'artifacts': [
      {
        'role': 'app',
        'target': 'stm32-watch-a7',
        'file': 'app.elf',
        'bytes': artifact.length,
        'sha256': sha256.convert(artifact).toString(),
      }
    ],
  });
  return {
    'tag_name': tag,
    'name': 'Release $tag',
    'draft': draft,
    'prerelease': prerelease,
    'assets': [
      if (withManifest) {'name': 'manifest.json', 'size': manifest.length},
      {'name': 'app.elf', 'size': artifact.length},
    ],
  };
}

class FakeFirmwareHttpClient implements FirmwareHttpClient {
  FakeFirmwareHttpClient(this.handlers);

  final List<Future<FirmwareHttpResponse> Function(Uri)> handlers;
  final requests = <Uri>[];
  bool closed = false;
  var _next = 0;

  @override
  Future<FirmwareHttpResponse> get(Uri uri) {
    requests.add(uri);
    if (_next >= handlers.length) throw StateError('unexpected request');
    return handlers[_next++](uri);
  }

  @override
  void close() => closed = true;
}

FirmwareHttpResponse httpResponse({
  int statusCode = 200,
  bool isRedirect = false,
  String? location,
  int contentLength = -1,
  Stream<List<int>>? body,
  Future<void> Function()? drain,
}) =>
    FirmwareHttpResponse(
      statusCode: statusCode,
      isRedirect: isRedirect,
      location: location,
      contentLength: contentLength,
      body: body ?? const Stream<List<int>>.empty(),
      drain: drain ?? () async {},
    );

Future<FirmwareHttpResponse> Function(Uri) redirectTo(
  String location, {
  Future<void> Function()? drain,
}) =>
    (_) async => httpResponse(
          statusCode: 302,
          isRedirect: true,
          location: location,
          contentLength: 0,
          drain: drain,
        );

Future<FirmwareHttpResponse> Function(Uri) bodyOf(
  List<int> bytes, {
  int? contentLength,
}) =>
    (_) async => httpResponse(
          contentLength: contentLength ?? bytes.length,
          body: Stream<List<int>>.value(bytes),
        );

void main() {
  test('tag lookup is independent of list and uses the same release checks',
      () async {
    const tag = 'v0.3.0-otg-test.1+test';
    final transport = FakeTransport()
      ..put('/repos/cusrul/Crabit/releases', jsonBytes([]))
      ..put('/repos/cusrul/Crabit/releases/tags/$tag',
          jsonBytes(releaseEntry(tag: tag, prerelease: true)));
    final library = PublicFirmwareLibrary(transport: transport);
    expect(await library.list(), isEmpty);
    final release = await library.byTag(tag);
    expect(release.tag, tag);
    expect(release.prerelease, isTrue);
    expect(transport.requests.last.host, 'api.github.com');
    expect(transport.requests.last.pathSegments,
        ['repos', 'cusrul', 'Crabit', 'releases', 'tags', tag]);
    expect(transport.requests.last.toString(), isNot(contains('%252B')));
    for (final bad in [
      releaseEntry(tag: 'v0.3.0-other'),
      releaseEntry(tag: tag, draft: true),
      releaseEntry(tag: tag, withManifest: false),
      {
        ...releaseEntry(tag: tag),
        'assets': [
          {'name': 'manifest.json', 'size': 1},
          {'name': 'manifest.json', 'size': 1},
        ],
      },
    ]) {
      transport.put('/repos/cusrul/Crabit/releases/tags/$tag', jsonBytes(bad));
      await expectLater(library.byTag(tag), throwsFormatException);
    }
    final count = transport.requests.length;
    await expectLater(library.byTag('../bad'), throwsFormatException);
    expect(transport.requests, hasLength(count));
  });

  testWidgets('tag lookup shows an unlisted prerelease without downloading',
      (tester) async {
    const tag = 'v0.3.0-otg-test.1';
    final transport = FakeTransport()
      ..put('/repos/cusrul/Crabit/releases', jsonBytes([]))
      ..put('/repos/cusrul/Crabit/releases/tags/$tag',
          jsonBytes(releaseEntry(tag: tag, prerelease: true)));
    await tester.pumpWidget(MaterialApp(
      home: WorkshopPublicFirmwarePage(
        library: PublicFirmwareLibrary(transport: transport),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('public-firmware-tag')), tag);
    await tester.tap(find.byKey(const Key('public-firmware-open-tag')));
    await tester.pumpAndSettle();
    expect(find.text('Release $tag'), findsOneWidget);
    expect(find.text('下载并校验'), findsOneWidget);
    expect(transport.requests, hasLength(2));
    expect(transport.requests.every((uri) => uri.host == 'api.github.com'),
        isTrue);
  });

  test('list keeps only non-draft releases that ship a firmware manifest',
      () async {
    final transport = FakeTransport()
      ..put(
          '/repos/cusrul/Crabit/releases',
          jsonBytes([
            releaseEntry(tag: 'v1.0'),
            releaseEntry(tag: 'v1.1-rc.1', prerelease: true),
            releaseEntry(tag: 'v2.0', draft: true),
            releaseEntry(tag: 'v3.0', withManifest: false),
          ]));
    final library = PublicFirmwareLibrary(transport: transport);
    final releases = await library.list();
    expect(releases.map((release) => release.tag), ['v1.0', 'v1.1-rc.1']);
    expect(releases.map((release) => release.prerelease), [false, true]);
  });

  test('malformed legacy, candidate or duplicate entries never hide good ones',
      () async {
    final transport = FakeTransport()
      ..put(
          '/repos/cusrul/Crabit/releases',
          jsonBytes([
            releaseEntry(tag: 'v1.0'),
            releaseEntry(tag: 'v1.1-rc.1', prerelease: true),
            {
              'tag_name': 'v0.1-legacy',
              'assets': [
                {'name': 'not a firmware.zip', 'size': 1}
              ],
            },
            {
              'tag_name': 'v0.2-candidate',
              'assets': [
                {'name': 'manifest.json', 'size': 2},
                {'name': 'bad name.bin', 'size': 1},
              ],
            },
            releaseEntry(tag: 'v2.0'),
            releaseEntry(tag: 'v2.0'),
            {
              'tag_name': '../v3',
              'assets': [
                {'name': 'manifest.json', 'size': 2}
              ],
            },
            'not-a-release',
          ]));
    final releases = await PublicFirmwareLibrary(transport: transport).list();
    expect(releases.map((release) => release.tag), ['v1.0', 'v1.1-rc.1']);
  });

  test('copies only a bounded detached signature from the selected release',
      () async {
    final fixture = Fixture();
    final signature = List<int>.filled(72, 7);
    fixture.updateList(signature: signature);
    final library = PublicFirmwareLibrary(transport: fixture.transport);
    final valid = (await library.list()).single;
    expect((await library.download(valid)).files['manifest.sig'], signature);

    fixture.updateList(signature: [...signature, 7]);
    final oversized = (await library.list()).single;
    await expectLater(library.download(oversized), throwsFormatException);
  });

  test('signed downloads enforce the native manifest limit', () async {
    final fixture = Fixture();
    final library = PublicFirmwareLibrary(transport: fixture.transport);
    final manifestPath =
        '/cusrul/Crabit/releases/download/${fixture.tag}/manifest.json';
    fixture.manifest = [
      ...fixture.manifest,
      ...List.filled(64 * 1024 - fixture.manifest.length, 32),
    ];
    fixture.transport.put(manifestPath, fixture.manifest);
    fixture.updateList(signature: List.filled(72, 7));
    final accepted = await library.download((await library.list()).single);
    expect(accepted.files['manifest.json']!.length, 64 * 1024);

    fixture.manifest.add(32);
    fixture.transport.put(manifestPath, fixture.manifest);
    fixture.updateList(signature: List.filled(72, 7));
    await expectLater(
      library.download((await library.list()).single),
      throwsFormatException,
    );
    fixture.updateList();
    final unsigned = await library.download((await library.list()).single);
    expect(unsigned.files['manifest.json']!.length, 64 * 1024 + 1);
  });

  test('selected tag must match manifest version', () async {
    final f = Fixture(tag: 'v2');
    final library = PublicFirmwareLibrary(transport: f.transport);
    await expectLater(
        library.download((await library.list()).single), throwsFormatException);
    expect(f.transport.requests.length, 2);
  });

  test('offline incremental manifest and optional roles verify together',
      () async {
    const tag = 'v0.3.0-rc.1';
    final transport = FakeTransport();
    final artifacts = <Map<String, Object>>[];
    final assets = <Map<String, Object>>[];
    final files = <String, List<int>>{};
    for (final entry in <(String, String, String)>[
      ('app', 'stm32-watch-a7', 'stm32-app.elf'),
      ('bw16-main', 'bw16-experience', 'bw16-main.bin'),
      ('bw16-extension', 'bw16-experience', 'bw16-extension.bin'),
      ('bw16-report', 'bw16-experience', 'bw16-report.json'),
      ('bw16-inputs', 'bw16-experience', 'bw16-inputs.json'),
      ('full', 'stm32l432cb-swd', 'stm32-full.elf'),
      ('preview', 'stm32-watch', 'preview.png'),
    ]) {
      final (role, target, name) = entry;
      final bytes = utf8.encode('synthetic-$role');
      files[name] = bytes;
      artifacts.add({
        'role': role,
        'target': target,
        'file': name,
        'bytes': bytes.length,
        'sha256': sha256.convert(bytes).toString(),
      });
      assets.add({'name': name, 'size': bytes.length});
      transport.put('/cusrul/Crabit/releases/download/$tag/$name', bytes);
    }
    final manifest = jsonBytes({
      'schema': 1,
      'version': '0.3.0-rc.1',
      'flash_scheme': 'a7',
      'layout': 'stm32-a7-three-page-v3',
      'layout_id': 3,
      'artifacts': artifacts,
    });
    assets.add({'name': 'manifest.json', 'size': manifest.length});
    transport.put(
        '/cusrul/Crabit/releases/download/$tag/manifest.json', manifest);
    transport.put(
        '/repos/cusrul/Crabit/releases',
        jsonBytes([
          {'tag_name': tag, 'assets': assets}
        ]));
    final library = PublicFirmwareLibrary(transport: transport);
    final release = (await library.list()).single;
    final package = await library.download(release);
    expect(package.release.tag, tag);
    expect(package.manifestSha256, sha256.convert(manifest).toString());
    expect(package.files.keys.toSet(), {'manifest.json', ...files.keys});
    for (final entry in files.entries) {
      transport.put('/cusrul/Crabit/releases/download/$tag/${entry.key}',
          List.filled(entry.value.length, 0));
      await expectLater(library.download(release), throwsFormatException,
          reason: '${entry.key} must be verified');
      transport.put(
          '/cusrul/Crabit/releases/download/$tag/${entry.key}', entry.value);
    }
  });

  test('optional full and preview bytes are both validated', () async {
    final f = Fixture();
    final manifest =
        jsonDecode(utf8.decode(f.manifest)) as Map<String, dynamic>;
    final artifacts = manifest['artifacts'] as List;
    for (final role in ['full', 'preview']) {
      final name = '$role.bin';
      artifacts.add({
        'role': role,
        'target': 'stm32-watch',
        'file': name,
        'bytes': f.artifact.length,
        'sha256': sha256.convert(f.artifact).toString(),
      });
      f.transport
          .put('/cusrul/Crabit/releases/download/v1.0/$name', f.artifact);
    }
    f.manifest = jsonBytes(manifest);
    f.transport
        .put('/cusrul/Crabit/releases/download/v1.0/manifest.json', f.manifest);
    f.transport.put(
        '/repos/cusrul/Crabit/releases',
        jsonBytes([
          {
            'tag_name': f.tag,
            'assets': [
              {'name': 'manifest.json', 'size': f.manifest.length},
              for (final name in ['app.elf', 'full.bin', 'preview.bin'])
                {'name': name, 'size': f.artifact.length}
            ]
          }
        ]));
    final library = PublicFirmwareLibrary(transport: f.transport);
    final release = (await library.list()).single;
    expect((await library.download(release)).files.keys,
        containsAll(['full.bin', 'preview.bin']));
    f.transport.put('/cusrul/Crabit/releases/download/v1.0/preview.bin',
        utf8.encode('badbytes'));
    await expectLater(library.download(release), throwsFormatException);
  });

  test('downloads all assets from the selected tag and verifies bytes',
      () async {
    final f = Fixture();
    final library = PublicFirmwareLibrary(transport: f.transport);
    final release = (await library.list()).single;
    final package = await library.download(release);
    expect(package.release.tag, f.tag);
    expect(package.manifestSha256, sha256.convert(f.manifest).toString());
    expect(package.files['app.elf'], f.artifact);
    expect(f.transport.requests.map((e) => e.host),
        ['api.github.com', 'github.com', 'github.com']);
    expect(f.transport.requests.last.path,
        '/cusrul/Crabit/releases/download/v1.0/app.elf');
  });

  test('release tags with plus are encoded once in asset URLs', () async {
    final f = Fixture(tag: 'v1.0+rc', manifestVersion: '1.0+rc');
    final library = PublicFirmwareLibrary(transport: f.transport);
    final package = await library.download((await library.list()).single);
    expect(package.files['app.elf'], f.artifact);
    final assetUri = f.transport.requests.last;
    expect(assetUri.pathSegments, [
      'cusrul',
      'Crabit',
      'releases',
      'download',
      'v1.0+rc',
      'app.elf',
    ]);
    expect(assetUri.toString(), isNot(contains('%252B')));
  });

  test('tampered asset, missing asset and GitHub digest mismatch all fail',
      () async {
    for (final failure in ['tamper', 'missing', 'github']) {
      final f = Fixture();
      if (failure == 'tamper') {
        f.transport.put('/cusrul/Crabit/releases/download/v1.0/app.elf',
            utf8.encode('badbytes'));
      } else if (failure == 'missing') {
        f.updateList(missingAsset: true);
      } else {
        f.updateList(githubDigest: 'sha256:${'0' * 64}');
      }
      final library = PublicFirmwareLibrary(transport: f.transport);
      final release = (await library.list()).single;
      await expectLater(library.download(release), throwsFormatException);
    }
  });

  test('unsupported roles and duplicate file names reject the entire package',
      () async {
    for (final artifacts in [
      [
        {
          'role': 'future',
          'target': 'stm32-watch-a7',
          'file': 'app.elf',
          'bytes': 1,
          'sha256': 'a' * 64
        }
      ],
      [
        {
          'role': 'app',
          'target': 'stm32-watch-a7',
          'file': 'app.elf',
          'bytes': 1,
          'sha256': 'a' * 64
        },
        {
          'role': 'preview',
          'target': 'stm32-watch',
          'file': 'app.elf',
          'bytes': 1,
          'sha256': 'a' * 64
        },
      ],
    ]) {
      final f = Fixture();
      f.manifest =
          jsonBytes({'schema': 1, 'version': '1.0', 'artifacts': artifacts});
      f.updateList();
      f.transport.put(
          '/cusrul/Crabit/releases/download/v1.0/manifest.json', f.manifest);
      final library = PublicFirmwareLibrary(transport: f.transport);
      await expectLater(library.download((await library.list()).single),
          throwsFormatException);
      expect(f.transport.requests.length, 2);
    }
  });

  test('release identities cannot be swapped by asset URL metadata', () async {
    final f = Fixture();
    f.transport.put(
        '/repos/cusrul/Crabit/releases',
        jsonBytes([
          {
            'tag_name': 'v1.0',
            'assets': [
              {
                'name': 'manifest.json',
                'size': f.manifest.length,
                'browser_download_url': 'https://evil.example/manifest'
              },
              {
                'name': 'app.elf',
                'size': f.artifact.length,
                'browser_download_url': 'https://evil.example/app'
              },
            ]
          }
        ]));
    final library = PublicFirmwareLibrary(transport: f.transport);
    await library.download((await library.list()).single);
    expect(
        f.transport.requests
            .skip(1)
            .every((u) => u.host == 'github.com' && u.path.contains('/v1.0/')),
        isTrue);
  });

  test('a late missing asset never returns a partially verified package',
      () async {
    final f = Fixture();
    final sha = sha256.convert(f.artifact).toString();
    f.manifest = jsonBytes({
      'schema': 1,
      'version': '1.0',
      'artifacts': [
        {
          'role': 'app',
          'target': 'stm32-watch-a7',
          'file': 'app.elf',
          'bytes': f.artifact.length,
          'sha256': sha
        },
        {
          'role': 'preview',
          'target': 'stm32-watch',
          'file': 'preview.bin',
          'bytes': f.artifact.length,
          'sha256': sha
        },
      ],
    });
    f.transport
        .put('/cusrul/Crabit/releases/download/v1.0/manifest.json', f.manifest);
    f.transport.put(
        '/repos/cusrul/Crabit/releases',
        jsonBytes([
          {
            'tag_name': 'v1.0',
            'assets': [
              {'name': 'manifest.json', 'size': f.manifest.length},
              {'name': 'app.elf', 'size': f.artifact.length},
              {'name': 'preview.bin', 'size': f.artifact.length},
            ]
          }
        ]));
    final library = PublicFirmwareLibrary(transport: f.transport);
    await expectLater(
        library.download((await library.list()).single), throwsFormatException);
    expect(f.transport.requests.last.path, endsWith('/preview.bin'));
  });

  test('transport rejects untrusted redirect targets and closes the client',
      () async {
    for (final location in [
      'http://github.com/file',
      'https://evil.example/file',
      'https://user:pass@github.com/file',
      'https://github.com:444/file',
    ]) {
      final client = FakeFirmwareHttpClient([redirectTo(location)]);
      final transport = GithubFirmwareTransport(clientFactory: () => client);
      await expectLater(
          transport.get(Uri.parse('https://api.github.com/releases'), 10),
          throwsFormatException);
      expect(client.requests, hasLength(1));
      expect(client.closed, isTrue);
    }
  });

  test('transport caps redirects and closes the client', () async {
    final client = FakeFirmwareHttpClient(
        List<Future<FirmwareHttpResponse> Function(Uri)>.generate(
            6, (_) => redirectTo('https://github.com/next')));
    final transport = GithubFirmwareTransport(clientFactory: () => client);
    await expectLater(
        transport.get(Uri.parse('https://api.github.com/releases'), 10),
        throwsA(isA<FormatException>()));
    expect(client.requests, hasLength(6));
    expect(client.closed, isTrue);
  });

  test('transport rejects declared and streamed bodies over the limit',
      () async {
    final declared =
        FakeFirmwareHttpClient([(_) async => httpResponse(contentLength: 11)]);
    await expectLater(
        GithubFirmwareTransport(clientFactory: () => declared)
            .get(Uri.parse('https://api.github.com/releases'), 10),
        throwsFormatException);
    expect(declared.closed, isTrue);

    final streamed = FakeFirmwareHttpClient([
      (_) async => httpResponse(
            contentLength: -1,
            body: Stream<List<int>>.fromIterable([
              [1, 2, 3, 4, 5, 6],
              [1, 2, 3, 4, 5, 6],
            ]),
          )
    ]);
    await expectLater(
        GithubFirmwareTransport(clientFactory: () => streamed)
            .get(Uri.parse('https://api.github.com/releases'), 10),
        throwsFormatException);
    expect(streamed.closed, isTrue);
  });

  test('transport follows trusted redirects and closes on success', () async {
    final client = FakeFirmwareHttpClient([
      redirectTo('https://objects.githubusercontent.com/asset'),
      bodyOf([1, 2, 3]),
    ]);
    final transport = GithubFirmwareTransport(clientFactory: () => client);
    final bytes =
        await transport.get(Uri.parse('https://api.github.com/releases'), 4);
    expect(bytes, [1, 2, 3]);
    expect(client.requests.map((uri) => uri.host),
        ['api.github.com', 'objects.githubusercontent.com']);
    expect(client.closed, isTrue);
  });

  test('transport bounds response, body and drain waits and always closes',
      () async {
    final pending = Completer<FirmwareHttpResponse>();
    final response = FakeFirmwareHttpClient([(_) => pending.future]);
    await expectLater(
        GithubFirmwareTransport(
          clientFactory: () => response,
          responseTimeout: const Duration(milliseconds: 20),
        ).get(Uri.parse('https://api.github.com/releases'), 10),
        throwsA(isA<TimeoutException>()));
    expect(response.closed, isTrue);

    final drain = Completer<void>();
    final redirect = FakeFirmwareHttpClient([
      redirectTo('https://github.com/next', drain: () => drain.future),
    ]);
    await expectLater(
        GithubFirmwareTransport(
          clientFactory: () => redirect,
          drainTimeout: const Duration(milliseconds: 20),
        ).get(Uri.parse('https://api.github.com/releases'), 10),
        throwsA(isA<TimeoutException>()));
    expect(redirect.closed, isTrue);

    final controller = StreamController<List<int>>();
    addTearDown(controller.close);
    final body = FakeFirmwareHttpClient([
      (_) async => httpResponse(
            contentLength: -1,
            body: controller.stream,
          )
    ]);
    await expectLater(
        GithubFirmwareTransport(
          clientFactory: () => body,
          bodyTimeout: const Duration(milliseconds: 20),
        ).get(Uri.parse('https://api.github.com/releases'), 10),
        throwsA(isA<TimeoutException>()));
    expect(body.closed, isTrue);
  });

  test('cache keeps only the latest checked package and clears stale staging',
      () async {
    final f = Fixture();
    final library = PublicFirmwareLibrary(transport: f.transport);
    final package = await library.download((await library.list()).single);
    final base =
        await Directory.systemTemp.createTemp('crabit-public-fw-save-');
    try {
      final root = Directory(
          '${base.path}${Platform.pathSeparator}public-firmware-cache');
      final first = await savePublicFirmwarePackage(package, base);
      expect(first.path, '${root.path}${Platform.pathSeparator}latest');
      expect(root.listSync(), hasLength(1));

      await Directory('${root.path}${Platform.pathSeparator}.partial-stale')
          .create(recursive: true);
      await Directory('${root.path}${Platform.pathSeparator}verified-old')
          .create(recursive: true);

      final saved = await savePublicFirmwarePackage(package, base);
      expect(saved.path, '${root.path}${Platform.pathSeparator}latest');
      expect(
          root
              .listSync()
              .map((entry) => entry.path.split(Platform.pathSeparator).last)
              .toSet(),
          {'latest'});
      expect(
          saved
              .listSync()
              .whereType<File>()
              .map((file) => file.path.split(Platform.pathSeparator).last)
              .toSet(),
          {'manifest.json', 'app.elf'});
      expect(
          File('${saved.path}${Platform.pathSeparator}manifest.json')
              .readAsBytesSync(),
          f.manifest);
      expect(
          File('${saved.path}${Platform.pathSeparator}app.elf')
              .readAsBytesSync(),
          f.artifact);
    } finally {
      await base.delete(recursive: true);
    }
  });

  testWidgets('stable is default, prereleases are optional and no write entry',
      (tester) async {
    final transport = FakeTransport()
      ..put(
          '/repos/cusrul/Crabit/releases',
          jsonBytes([
            releaseEntry(tag: 'v1.0'),
            releaseEntry(tag: 'v1.1-rc.1', prerelease: true),
          ]));
    await tester.pumpWidget(MaterialApp(
        home: WorkshopPublicFirmwarePage(
      library: PublicFirmwareLibrary(transport: transport),
    )));
    await tester.pumpAndSettle();

    expect(find.text('Release v1.0'), findsOneWidget);
    expect(find.text('Release v1.1-rc.1'), findsNothing);
    expect(find.textContaining('正式版'), findsWidgets);
    expect(find.textContaining('有更新'), findsNothing);
    expect(find.textContaining('发现新版本'), findsNothing);
    expect(find.byKey(const Key('public-firmware-write-open')), findsNothing);
    expect(find.text('刷新版本'), findsOneWidget);

    await tester.tap(find.text('含预发布'));
    await tester.pumpAndSettle();
    expect(find.text('Release v1.1-rc.1'), findsOneWidget);
    expect(find.text('Release v1.0'), findsOneWidget);
  });

  testWidgets('download caches the checked package without offering a write',
      (tester) async {
    final f = Fixture();
    final root = Directory('app-cache');
    late PublicFirmwarePackage savedPackage;
    late Directory savedBase;

    await tester.pumpWidget(MaterialApp(
        home: WorkshopPublicFirmwarePage(
      library: PublicFirmwareLibrary(transport: f.transport),
      cacheDirectory: () async => root,
      savePackage: (package, base) async {
        savedPackage = package;
        savedBase = base;
        return base;
      },
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.text('下载并校验'));
    await tester.pumpAndSettle();

    expect(find.textContaining('已保存到应用缓存'), findsOneWidget);
    expect(find.textContaining('不代表可写'), findsOneWidget);
    expect(find.textContaining('此版本没有发布签名，不能写入'), findsOneWidget);
    expect(find.text('准备 OTG 写入'), findsNothing);
    expect(find.byKey(const Key('public-firmware-write-open')), findsNothing);
    expect(savedBase, same(root));
    expect(savedPackage.release.tag, f.tag);
    expect(savedPackage.manifestSha256, sha256.convert(f.manifest).toString());
    expect(savedPackage.files['app.elf'], f.artifact);
  });

  testWidgets('a failed download does not show verified status',
      (tester) async {
    final f = Fixture()..updateList(missingAsset: true);
    await tester.pumpWidget(MaterialApp(
        home: WorkshopPublicFirmwarePage(
      library: PublicFirmwareLibrary(transport: f.transport),
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.text('下载并校验'));
    await tester.pumpAndSettle();
    expect(find.textContaining('未完成一致性校验或保存'), findsOneWidget);
    expect(find.textContaining('全部清单产物长度及 SHA-256 已核对'), findsNothing);
  });
}
