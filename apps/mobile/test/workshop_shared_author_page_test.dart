import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_shared_author_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_watch_surface.dart';

const _versionA = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const _versionB = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';

class _FakePreview implements WorkshopPreview {
  final controller = StreamController<Uint8List>.broadcast();
  final events = <String>[];
  bool closed = false;

  @override
  String get diagnostics => '';

  @override
  Stream<Uint8List> get frames => controller.stream;

  void emit() => controller.add(Uint8List.fromList(List<int>.filled(1024, 1)));

  void end() {
    closed = true;
    unawaited(controller.close());
  }

  @override
  Future<void> close() async {
    if (closed) return;
    closed = true;
    await controller.close();
  }

  @override
  void send(String event) => events.add(event);

  @override
  Future<void> simulate(String event) async {}
}

class _FakeAuthor
    implements
        WorkshopAuthor,
        WorkshopScopedChat,
        WorkshopChatProposals,
        WorkshopAuthorWebSession {
  _FakeAuthor(this._version);

  String? _version;
  _FakePreview? nextPreview;
  bool failNext = false;
  bool requirePreviousClosed = false;
  _FakePreview? activePreview;
  final requests = <String>[];
  int closes = 0;
  int stops = 0;
  int proposalPolls = 0;

  @override
  bool usable = true;
  @override
  bool chatStarted = true;
  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  void setVersion(String? version) => _version = version;

  @override
  Uri get url => Uri.parse('http://192.168.1.20:8770/');

  @override
  Uri? get pairUrl => null;

  @override
  Future<Uri> pair() async => throw UnsupportedError('no pairing');

  @override
  Future<void> close() async {
    closes++;
    usable = false;
  }

  @override
  Future<bool> startChat() async {
    chatStarted = true;
    return true;
  }

  @override
  Future<void> stopChat() async {
    stops++;
    chatStarted = false;
  }

  @override
  Future<List<WorkshopChatMessage>> chatMessages() async => const [];

  @override
  Future<void> sendChat(String text) async {}

  @override
  Future<WorkshopChatProposal?> pendingChatProposal() async {
    proposalPolls++;
    return null;
  }

  @override
  Future<WorkshopChatRelease> openChatProposal(String id) async =>
      throw UnsupportedError('no proposal');

  @override
  Future<void> rejectChatProposal(String id) async {}

  @override
  Future<Uri> openAuthorWebPage() async =>
      Uri.parse('http://192.168.1.20:8770/author/open/ticket');

  @override
  Future<String?> authorPreviewVersion() async => _version;

  @override
  Future<WorkshopPreview> previewAuthorCandidate(String versionId) async {
    requests.add(versionId);
    if (requirePreviousClosed && activePreview != null) {
      expect(activePreview!.closed, isTrue,
          reason: 'the previous preview must close before a new request');
    }
    if (failNext) {
      failNext = false;
      throw StateError('another preview already owns this backend');
    }
    final preview = nextPreview;
    if (preview == null) throw StateError('no preview');
    activePreview = preview;
    return preview;
  }
}

class _FakeRuntime extends Fake implements WorkshopRuntime {
  _FakeRuntime(this.author);

  final _FakeAuthor author;

  @override
  Future<void> initialize() async {}

  @override
  Future<WorkshopAuthor> startAuthor() async => author;
}

void main() {
  testWidgets('shared page closes its own preview before switching candidate',
      (tester) async {
    final author = _FakeAuthor(_versionA);
    final runtime = _FakeRuntime(author);
    final first = _FakePreview();
    author.nextPreview = first;
    author.requirePreviousClosed = true;

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 900,
          height: 700,
          child: WorkshopSharedAuthorPage(
            api: Uri.parse('http://192.168.1.20:8770/'),
            token: 'test-token-0123456789',
            page: Uri.parse(
              'http://192.168.1.20:8770/author/open/ticket',
            ),
            runtimeFactory: (_, __) => runtime,
            modelPreviewBuilder: (context, feed) =>
                const ColoredBox(color: Colors.black),
            debugWebViewBuilder: (context, url, policy, onBlocked) =>
                const Center(child: Text('debug-web')),
          ),
        ),
      ),
    ));
    await tester.pump();
    await tester.pump();

    expect(author.requests, [_versionA]);
    await tester.pump();
    expect(find.text('切换 2D 画面'), findsNothing);
    final feed = tester
        .widget<WorkshopWatchSurface>(find.byType(WorkshopWatchSurface))
        .feed;
    expect(feed.copyFrame(), everyElement(0));
    feed.button(0, 1);
    expect(first.events, isEmpty);
    first.emit();
    await tester.pump();
    await tester.pump();
    expect(find.text('正在预览 · 不会改动手表'), findsOneWidget);
    expect(find.byKey(const Key('workshop-shared-author-single-view')),
        findsNothing);
    expect(first.closed, isFalse);
    for (final key in [0, 1, 2]) {
      feed.button(key, 1);
      feed.button(key, 0);
    }
    feed.button(2, 1);
    await tester.pump(const Duration(milliseconds: 801));
    feed.button(2, 0);
    expect(first.events, ['UP', 'DOWN', 'OK', 'BACK']);
    expect(find.byKey(const Key('workshop-pad-UP')), findsNothing);

    final second = _FakePreview();
    author.setVersion(_versionB);
    author.nextPreview = second;
    await tester.pump(const Duration(seconds: 2));
    await tester.pump();

    expect(first.closed, isTrue);
    expect(author.requests, [_versionA, _versionB]);
    second.emit();
    await tester.pump();
    await tester.pump();
    expect(find.text('正在预览 · 不会改动手表'), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
    expect(second.closed, isTrue);
    expect(author.closes, 1);
    expect(author.stops, 0);
  });

  testWidgets(
      'a failed preview attach is not retried until the version changes',
      (tester) async {
    final author = _FakeAuthor(_versionA);
    final runtime = _FakeRuntime(author);
    author.failNext = true;

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 900,
          height: 700,
          child: WorkshopSharedAuthorPage(
            api: Uri.parse('http://192.168.1.20:8770/'),
            token: 'test-token-0123456789',
            page: Uri.parse(
              'http://192.168.1.20:8770/author/open/ticket',
            ),
            runtimeFactory: (_, __) => runtime,
            modelPreviewBuilder: (context, feed) =>
                const ColoredBox(color: Colors.black),
            debugWebViewBuilder: (context, url, policy, onBlocked) =>
                const Center(child: Text('debug-web')),
          ),
        ),
      ),
    ));
    await tester.pump();
    await tester.pump();

    expect(author.requests, [_versionA]);
    final status = tester.widget<SelectableText>(
      find.byKey(const Key('workshop-shared-author-status')),
    );
    expect(status.data, contains('预览未能打开'));
    expect(status.data, isNot(contains('只允许一个虚拟手表预览连接')));

    await tester.pump(const Duration(seconds: 2));
    await tester.pump();
    expect(author.requests, [_versionA],
        reason: 'the same failed version must not be retried every poll');

    final second = _FakePreview();
    author.setVersion(_versionB);
    author.nextPreview = second;
    await tester.pump(const Duration(seconds: 2));
    await tester.pump();

    expect(author.requests, [_versionA, _versionB]);
    second.emit();
    await tester.pump();
    await tester.pump();
    expect(find.text('正在预览 · 不会改动手表'), findsOneWidget);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets(
      'shared author web never mounts or polls the legacy proposal card',
      (tester) async {
    final author = _FakeAuthor(null);
    final runtime = _FakeRuntime(author);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 900,
          height: 700,
          child: WorkshopSharedAuthorPage(
            api: Uri.parse('http://192.168.1.20:8770/'),
            token: 'test-token-0123456789',
            page: Uri.parse(
              'http://192.168.1.20:8770/author/open/ticket',
            ),
            runtimeFactory: (_, __) => runtime,
            modelPreviewBuilder: (context, feed) =>
                const ColoredBox(color: Colors.black),
            debugWebViewBuilder: (context, url, policy, onBlocked) =>
                const Center(child: Text('debug-web')),
          ),
        ),
      ),
    ));
    await tester.pump();
    await tester.pump(const Duration(seconds: 3));

    expect(find.byKey(const Key('workshop-chat-proposal')), findsNothing);
    expect(author.proposalPolls, 0);
    expect(find.textContaining('404'), findsNothing);
    expect(find.textContaining('提案'), findsNothing);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('a dropped preview reconnects the same candidate from a button',
      (tester) async {
    final author = _FakeAuthor(_versionA);
    final runtime = _FakeRuntime(author);
    final first = _FakePreview();
    author.nextPreview = first;

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 900,
          height: 700,
          child: WorkshopSharedAuthorPage(
            api: Uri.parse('http://192.168.1.20:8770/'),
            token: 'test-token-0123456789',
            page: Uri.parse(
              'http://192.168.1.20:8770/author/open/ticket',
            ),
            runtimeFactory: (_, __) => runtime,
            modelPreviewBuilder: (context, feed) =>
                const ColoredBox(color: Colors.black),
            debugWebViewBuilder: (context, url, policy, onBlocked) =>
                const Center(child: Text('debug-web')),
          ),
        ),
      ),
    ));
    await tester.pump();
    await tester.pump();
    first.emit();
    await tester.pump();
    await tester.pump();
    expect(author.requests, [_versionA]);
    expect(
      find.byKey(const Key('workshop-shared-reconnect-preview')),
      findsNothing,
    );

    first.end();
    await tester.pump();
    await tester.pump();
    expect(find.text('预览已断开，请重新连接。'), findsOneWidget);
    expect(
      find.byKey(const Key('workshop-shared-reconnect-preview')),
      findsOneWidget,
    );
    await tester.pump(const Duration(seconds: 2));
    await tester.pump();
    expect(author.requests, [_versionA],
        reason: 'a dropped preview waits for the explicit reconnect action');

    final second = _FakePreview();
    author
      ..nextPreview = second
      ..failNext = true;
    await tester.tap(
      find.byKey(const Key('workshop-shared-reconnect-preview')),
    );
    await tester.pump();
    await tester.pump();
    expect(author.requests, [_versionA, _versionA]);
    expect(
      find.byKey(const Key('workshop-shared-reconnect-preview')),
      findsOneWidget,
    );
    expect(
      tester
          .widget<OutlinedButton>(
              find.byKey(const Key('workshop-shared-reconnect-preview')))
          .onPressed,
      isNotNull,
    );
    await tester.pump(const Duration(seconds: 2));
    await tester.pump();
    expect(author.requests, [_versionA, _versionA],
        reason: 'a failed manual reconnect must not retry every poll');

    await tester.tap(
      find.byKey(const Key('workshop-shared-reconnect-preview')),
    );
    await tester.pump();
    await tester.pump();
    expect(author.requests, [_versionA, _versionA, _versionA]);
    expect(
      find.byKey(const Key('workshop-shared-reconnect-preview')),
      findsNothing,
    );

    second.emit();
    await tester.pump();
    await tester.pump();
    final feed = tester
        .widget<WorkshopWatchSurface>(find.byType(WorkshopWatchSurface))
        .feed;
    feed.button(0, 1);
    feed.button(0, 0);
    await tester.pump();
    expect(second.events, ['UP']);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('footer layout stays usable in a small scaled window',
      (tester) async {
    tester.view.physicalSize = const Size(320, 240);
    tester.view.devicePixelRatio = 1;
    tester.platformDispatcher.textScaleFactorTestValue = 1.3;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    final author = _FakeAuthor(null);
    final runtime = _FakeRuntime(author);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: WorkshopSharedAuthorPage(
          api: Uri.parse('http://192.168.1.20:8770/'),
          token: 'test-token-0123456789',
          runtimeFactory: (_, __) => runtime,
          modelPreviewBuilder: (context, feed) => const SizedBox.expand(),
          footer: const SizedBox(height: 600, child: Text('底部设置')),
        ),
      ),
    ));
    await tester.pump();
    await tester.pump();

    expect(tester.takeException(), isNull);
    expect(find.text('手表预览'), findsOneWidget);
    expect(find.byType(WorkshopWatchSurface), findsOneWidget);
    expect(find.byKey(const Key('workshop-pad-UP')), findsNothing);
    expect(find.text('底部设置'), findsOneWidget);
    expect(find.byType(SingleChildScrollView), findsOneWidget);
    await tester.drag(
      find.byType(SingleChildScrollView),
      const Offset(0, -1000),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
  });
}
