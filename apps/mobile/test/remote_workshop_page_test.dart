import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_chat_pane.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_chat_proposal.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_join_payload.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_opencode_pane.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/widgets/app_shell.dart';

class _ChatAuthor extends Fake implements WorkshopAuthor, WorkshopScopedChat {
  bool _usable = true;
  bool _started = true;
  final messages = <WorkshopChatMessage>[];

  @override
  bool get usable => _usable;

  @override
  bool get chatStarted => _started;

  @override
  Uri get url => Uri.parse('http://192.168.1.20:8770/');

  @override
  Uri? get pairUrl => null;

  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  @override
  Future<Uri> pair() async => throw UnsupportedError('没有网页配对');

  @override
  Future<void> close() async {
    _usable = false;
    _started = false;
  }

  @override
  Future<bool> startChat() async {
    _started = true;
    return true;
  }

  @override
  Future<void> stopChat() async {
    _started = false;
  }

  @override
  Future<List<WorkshopChatMessage>> chatMessages() async => List.of(messages);

  @override
  Future<void> sendChat(String text) async {
    messages.add(WorkshopChatMessage(role: 'user', text: text));
  }
}

class _ConnectRuntime extends Fake
    implements WorkshopRuntime, WorkshopAuthoringCapability {
  _ConnectRuntime({this.fail = false, this.supportsRemoteAuthoring = true});

  final bool fail;
  final bool supportsRemoteAuthoring;
  int initializeCalls = 0;
  final author = _ChatAuthor();

  @override
  bool get authoringAvailable => supportsRemoteAuthoring;

  @override
  Future<void> initialize() async {
    initializeCalls++;
    if (fail) throw StateError('后端不可达');
  }

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async => const [];

  @override
  Future<WorkshopAuthor> startAuthor() async => author;
}

class _WebAuthor extends Fake
    implements
        WorkshopAuthor,
        WorkshopScopedChat,
        WorkshopChatProposals,
        WorkshopAuthorWebSession {
  @override
  bool usable = true;
  @override
  bool chatStarted = true;
  int stops = 0;
  int closes = 0;

  @override
  Uri get url => Uri.parse('http://192.168.1.20:8770/');

  @override
  Uri? get pairUrl => null;

  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  @override
  Future<Uri> pair() async => throw UnsupportedError('没有网页配对');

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
  Future<WorkshopChatProposal?> pendingChatProposal() async => null;

  @override
  Future<WorkshopChatRelease> openChatProposal(String id) async =>
      throw UnsupportedError('无需打开提案');

  @override
  Future<void> rejectChatProposal(String id) async {}

  @override
  Future<Uri> openAuthorWebPage() async =>
      Uri.parse('http://192.168.1.20:8770/author/open/ticket');

  @override
  Future<String?> authorPreviewVersion() async => null;

  @override
  Future<WorkshopPreview> previewAuthorCandidate(String versionId) async =>
      throw UnsupportedError('无需预览');
}

class _WebConnectRuntime extends Fake
    implements
        WorkshopRuntime,
        WorkshopAuthoringCapability,
        WorkshopAuthorWebCapability {
  final author = _WebAuthor();

  @override
  bool get authoringAvailable => true;

  @override
  bool get authorWebAvailable => true;

  @override
  Future<void> initialize() async {}

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async => const [];

  @override
  Future<WorkshopAuthor> startAuthor() async => author;
}

Widget _page(
  WorkshopRemoteRuntimeFactory factory, {
  WorkshopJoinScanCallback? joinScanner,
  WorkshopOpenCodeDebugWebViewBuilder? openCodeDebugWebViewBuilder,
  bool nestedInScaffold = false,
  double? textScale,
}) =>
    MaterialApp(
      builder: (context, child) {
        final content = nestedInScaffold ? Scaffold(body: child) : child!;
        if (textScale == null) return content;
        return MediaQuery(
          data: MediaQuery.of(context)
              .copyWith(textScaler: TextScaler.linear(textScale)),
          child: content,
        );
      },
      home: LocalSdkWorkshopPage(
        backendRequired: true,
        remoteRuntimeFactory: factory,
        joinScanner: joinScanner,
        openCodeDebugWebViewBuilder: openCodeDebugWebViewBuilder,
        modelBuilder: (_, __) =>
            const SizedBox.expand(key: Key('workshop-model')),
      ),
    );

Widget _shellPage(
  WorkshopRemoteRuntimeFactory factory, {
  WorkshopOpenCodeDebugWebViewBuilder? openCodeDebugWebViewBuilder,
  double? textScale,
}) =>
    MaterialApp(
      builder: (context, child) {
        if (textScale == null) return child!;
        return MediaQuery(
          data: MediaQuery.of(context)
              .copyWith(textScaler: TextScaler.linear(textScale)),
          child: child!,
        );
      },
      home: AppShell(
        selectedIndex: 1,
        onDestinationSelected: (_) {},
        pages: [
          const SizedBox.shrink(),
          LocalSdkWorkshopPage(
            backendRequired: true,
            remoteRuntimeFactory: factory,
            openCodeDebugWebViewBuilder: openCodeDebugWebViewBuilder,
            modelBuilder: (_, __) =>
                const SizedBox.expand(key: Key('workshop-model')),
          ),
          const SizedBox.shrink(),
          const SizedBox.shrink(),
        ],
      ),
    );

Future<void> _fill(WidgetTester tester, String code) async {
  final toggle = find.byKey(const Key('workshop-manual-join-toggle'));
  if (toggle.evaluate().isNotEmpty) {
    await tester.ensureVisible(toggle);
    await tester.pump();
    await tester.tap(toggle);
    await tester.pumpAndSettle();
  }
  await tester.enterText(
    find.byKey(const Key('workshop-backend-address')),
    '192.168.1.20:8770',
  );
  await tester.enterText(
    find.byKey(const Key('workshop-backend-code')),
    code,
  );
}

void main() {
  setUp(() {
    final view = TestWidgetsFlutterBinding.ensureInitialized()
        .platformDispatcher
        .views
        .first;
    view.physicalSize = const Size(360, 640);
    view.devicePixelRatio = 1;
  });

  testWidgets('phone form connects and shows the workshop body',
      (tester) async {
    final runtime = _ConnectRuntime();
    Uri? seenBase;
    var seenCode = '';

    await tester.pumpWidget(_page((base, code) {
      seenBase = base;
      seenCode = code;
      return runtime;
    }));

    expect(find.text('连接电脑上的 App 工坊后端'), findsOneWidget);
    expect(find.byKey(const Key('workshop-pane-switch')), findsNothing);

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(seenBase, Uri.parse('http://192.168.1.20:8770/'));
    expect(seenCode, '123456');
    // Connect performs the handshake, then the normal initial build load
    // reuses the runtime's cached initialization.
    expect(runtime.initializeCalls, 2);
    expect(find.byKey(const Key('workshop-backend-address')), findsNothing);
    expect(find.byKey(const Key('workshop-pane-switch')), findsOneWidget);
    expect(find.text('等待画面'), findsNothing);
    expect(find.byKey(const Key('workshop-model-hint')), findsOneWidget);
    expect(find.byKey(const Key('workshop-disconnect')), findsOneWidget);
  });

  testWidgets('the phone pack step does not promise writing to the watch',
      (tester) async {
    await tester.pumpWidget(_page((base, code) => _ConnectRuntime()));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(
      find.textContaining('电脑负责打包，不会写入手表'),
      findsOneWidget,
    );
    expect(find.textContaining('③'), findsNothing);
  });

  testWidgets('a LAN backend on a phone exposes only preview and pack',
      (tester) async {
    await tester.pumpWidget(
        _page((base, code) => _ConnectRuntime(supportsRemoteAuthoring: false)));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-pane-switch')), findsNothing);
    expect(find.text('创作'), findsNothing);
    expect(find.text('启动 OpenCode 创作'), findsNothing);
    expect(find.text('此工坊不开放创作'), findsNothing);
    expect(find.textContaining('第 3 步'), findsNothing);
    expect(find.text('① 预览当前 App'), findsOneWidget);
    expect(find.byKey(const Key('workshop-build-release')), findsOneWidget);
  });

  testWidgets('a LAN backend on a wide window keeps the preview panel only',
      (tester) async {
    tester.view.physicalSize = const Size(1200, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
        _page((base, code) => _ConnectRuntime(supportsRemoteAuthoring: false)));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-pane-switch')), findsNothing);
    expect(find.text('创作'), findsNothing);
    expect(find.text('启动 OpenCode 创作'), findsNothing);
    expect(find.text('此工坊不开放创作'), findsNothing);
    expect(find.textContaining('第 3 步'), findsNothing);
    expect(find.text('① 预览当前 App'), findsOneWidget);
    expect(find.byKey(const Key('workshop-build-release')), findsOneWidget);
  });

  testWidgets(
      'switching from an authoring backend to LAN drops the author pane',
      (tester) async {
    final runtimes = [
      _ConnectRuntime(),
      _ConnectRuntime(supportsRemoteAuthoring: false),
    ];
    await tester.pumpWidget(_page((base, code) => runtimes.removeAt(0)));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('创作'));
    await tester.pumpAndSettle();
    expect(find.text('启动 OpenCode 创作'), findsOneWidget);

    await tester.tap(find.byKey(const Key('workshop-disconnect')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-pane-switch')), findsNothing);
    expect(find.text('启动 OpenCode 创作'), findsNothing);
    expect(find.text('此工坊不开放创作'), findsNothing);
    expect(find.text('① 预览当前 App'), findsOneWidget);
    expect(find.byKey(const Key('workshop-build-release')), findsOneWidget);
  });

  testWidgets('a rejected code stays on the form without creating a runtime',
      (tester) async {
    var attempts = 0;
    await tester.pumpWidget(_page((base, code) {
      attempts++;
      return _ConnectRuntime();
    }));

    await _fill(tester, '');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(attempts, 0);
    expect(find.textContaining('配对码需要 1–64 个英文字母'), findsOneWidget);
    expect(find.byKey(const Key('workshop-connect')), findsOneWidget);
  });

  testWidgets('a long access token is accepted and passed through',
      (tester) async {
    String? seenCode;
    await tester.pumpWidget(_page((base, code) {
      seenCode = code;
      return _ConnectRuntime();
    }));

    final token = 'a1b2c3d4e5f60718293a4b5c6d7e8f90';
    await _fill(tester, token);
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(seenCode, token);
    expect(find.byKey(const Key('workshop-connect-error')), findsNothing);
  });

  testWidgets('scanning a PC QR fills the form and connects', (tester) async {
    final runtime = _ConnectRuntime();
    Uri? seenBase;
    String? seenCode;
    const token = 'scan-join-token-0123456789';
    final raw = encodeWorkshopJoinPayload(
      api: Uri.parse('http://192.168.1.20:8770/'),
      code: token,
    );
    await tester.pumpWidget(_page(
      (base, code) {
        seenBase = base;
        seenCode = code;
        return runtime;
      },
      joinScanner: (_) async => raw,
    ));

    final scan = find.byKey(const Key('workshop-scan-join'));
    expect(scan, findsOneWidget);
    expect(find.byKey(const Key('workshop-backend-address')), findsNothing);
    expect(find.byKey(const Key('workshop-backend-code')), findsNothing);
    await tester.ensureVisible(scan);
    await tester.tap(scan);
    await tester.pumpAndSettle();

    expect(seenBase == Uri.parse('http://192.168.1.20:8770/'), isTrue);
    expect(seenCode == token, isTrue);
    expect(runtime.initializeCalls, 2);
    expect(find.byKey(const Key('workshop-backend-address')), findsNothing);
    expect(find.byKey(const Key('workshop-connect')), findsNothing);
  });

  testWidgets('a rapid double tap opens only one scanner', (tester) async {
    final pending = Completer<String?>();
    var opens = 0;
    await tester.pumpWidget(_page(
      (base, code) => _ConnectRuntime(),
      joinScanner: (_) {
        opens++;
        return pending.future;
      },
    ));

    final scan = find.byKey(const Key('workshop-scan-join'));
    await tester.ensureVisible(scan);
    await tester.tap(scan);
    await tester.pump();
    await tester.tap(scan);
    await tester.pump();

    expect(opens, 1);

    pending.complete(null);
    await tester.pumpAndSettle();
  });

  testWidgets('manual entry stays folded until the user asks for it',
      (tester) async {
    String? seenCode;
    await tester.pumpWidget(_page(
      (base, code) {
        seenCode = code;
        return _ConnectRuntime();
      },
      joinScanner: (_) async => null,
    ));

    expect(find.byKey(const Key('workshop-backend-address')), findsNothing);
    expect(find.byKey(const Key('workshop-backend-code')), findsNothing);
    expect(
        find.byKey(const Key('workshop-manual-join-toggle')), findsOneWidget);

    await tester.tap(find.byKey(const Key('workshop-manual-join-toggle')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-backend-address')), findsOneWidget);
    expect(find.byKey(const Key('workshop-backend-code')), findsOneWidget);

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(seenCode, '123456');
    expect(find.byKey(const Key('workshop-pane-switch')), findsOneWidget);
  });

  testWidgets('a packed release keeps version text and folds the manifest',
      (tester) async {
    const manifest =
        '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef';
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: Column(
          children: [
            const SelectableText('v1.2.3：已打包好主控和蓝牙固件'),
            WorkshopReleaseManifestDetails(sha256: manifest),
          ],
        ),
      ),
    ));

    expect(find.textContaining('v1.2.3'), findsOneWidget);
    expect(find.byKey(const Key('workshop-release-manifest')), findsNothing);

    await tester
        .tap(find.byKey(const Key('workshop-release-manifest-details')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-release-manifest')), findsOneWidget);
  });

  testWidgets('an invalid QR stays on the form without connecting',
      (tester) async {
    var attempts = 0;
    await tester.pumpWidget(_page(
      (base, code) {
        attempts++;
        return _ConnectRuntime();
      },
      joinScanner: (_) async => 'https://example.com/not-a-join',
    ));

    final scan = find.byKey(const Key('workshop-scan-join'));
    await tester.ensureVisible(scan);
    await tester.tap(scan);
    await tester.pumpAndSettle();

    expect(attempts, 0);
    expect(find.textContaining('二维码无效'), findsOneWidget);
    expect(find.byKey(const Key('workshop-backend-address')), findsOneWidget);
    expect(find.byKey(const Key('workshop-connect')), findsOneWidget);
  });

  testWidgets('the scan entry stays hidden without Android or a test scanner',
      (tester) async {
    await tester.pumpWidget(_page((base, code) => _ConnectRuntime()));

    expect(find.byKey(const Key('workshop-scan-join')), findsNothing);
    expect(find.byKey(const Key('workshop-backend-address')), findsOneWidget);
  });

  testWidgets('a failed connect is shown inline and a retry still works',
      (tester) async {
    final healthy = _ConnectRuntime();
    var attempts = 0;
    await tester.pumpWidget(_page((base, code) {
      attempts++;
      return attempts == 1 ? _ConnectRuntime(fail: true) : healthy;
    }));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(attempts, 1);
    expect(find.byKey(const Key('workshop-connect-error')), findsOneWidget);
    expect(find.textContaining('后端不可达'), findsOneWidget);
    expect(find.byKey(const Key('workshop-connect')), findsOneWidget);

    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(attempts, 2);
    expect(find.byKey(const Key('workshop-connect-error')), findsNothing);
    expect(find.byKey(const Key('workshop-pane-switch')), findsOneWidget);
    expect(find.text('等待画面'), findsNothing);
    expect(find.byKey(const Key('workshop-model-hint')), findsOneWidget);
  });

  testWidgets('a remote author opens text chat and never a stock web pane',
      (tester) async {
    final runtime = _ConnectRuntime();
    await tester.pumpWidget(_page((base, code) => runtime));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('创作'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();

    expect(find.text('OpenCode 文字创作'), findsOneWidget);
    expect(find.byKey(const Key('workshop-chat-input')), findsOneWidget);
    expect(find.byType(WorkshopOpenCodePane), findsNothing);
    expect(find.text('重新连接 OpenCode 网页'), findsNothing);
  });

  testWidgets('author-web renders the shared page without an unbound proposal',
      (tester) async {
    final runtime = _WebConnectRuntime();
    await tester.pumpWidget(_page(
      (base, code) => runtime,
      nestedInScaffold: true,
      openCodeDebugWebViewBuilder: (context, url, policy, onBlocked) => Center(
        child: Text(
          'debug-web:${policy.originLabel}',
          key: const Key('workshop-debug-web'),
        ),
      ),
    ));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('创作'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('启动 OpenCode 创作'));
    await tester.pumpAndSettle();

    expect(find.byType(WorkshopOpenCodePane), findsOneWidget);
    expect(find.byType(WorkshopChatPane), findsNothing);
    expect(find.byType(WorkshopChatProposalCard), findsNothing);
    expect(find.byKey(const Key('workshop-debug-web')), findsOneWidget);
    expect(find.text('debug-web:http://192.168.1.20:8770'), findsOneWidget);
    final pane = find.byType(WorkshopOpenCodePane);
    final element = tester.element(pane);
    final originalHeight = tester.getSize(pane).height;
    expect(find.byKey(const Key('workshop-pane-switch')), findsNothing);
    expect(find.text('刷新共享创作页'), findsNothing);
    expect(
        find.byKey(const Key('workshop-author-web-single-view')), findsNothing);

    tester.view.viewInsets = const FakeViewPadding(bottom: 200);
    addTearDown(tester.view.resetViewInsets);
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-shared-toolbar')), findsOneWidget);
    expect(tester.element(pane), same(element));
    expect(
      tester.getSize(pane).height,
      closeTo(originalHeight - 200 / tester.view.devicePixelRatio, 1),
    );
    tester.view.resetViewInsets();
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('打开预览'));
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('返回对话'));
    await tester.pumpAndSettle();
    expect(tester.element(pane), same(element));

    await tester.tap(find.byTooltip('更多'));
    await tester.pumpAndSettle();
    expect(find.text('关闭创作页面'), findsOneWidget);
    expect(find.text('刷新共享创作页'), findsOneWidget);

    await tester.tap(find.text('关闭创作页面'));
    await tester.pumpAndSettle();

    expect(runtime.author.closes, 1);
    expect(runtime.author.stops, 0);
    expect(find.text('启动 OpenCode 创作'), findsOneWidget);
  });

  testWidgets('phone chat keeps the host toolbar and one web view while typing',
      (tester) async {
    final view = tester.view;
    view.physicalSize = const Size(360, 640);
    view.devicePixelRatio = 1;
    view.padding = const FakeViewPadding(top: 24);
    addTearDown(view.resetPhysicalSize);
    addTearDown(view.resetDevicePixelRatio);
    addTearDown(view.resetPadding);
    final runtime = _WebConnectRuntime();
    await tester.pumpWidget(_shellPage(
      (base, code) => runtime,
      openCodeDebugWebViewBuilder: (context, url, policy, onBlocked) =>
          const SizedBox.expand(key: Key('workshop-debug-web')),
    ));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('去聊天'));
    await tester.pumpAndSettle();

    final web = find.byKey(const Key('workshop-debug-web'));
    final pane = find.byType(WorkshopOpenCodePane);
    final element = tester.element(pane);
    expect(find.byType(WorkshopChatPane), findsNothing);
    expect(find.byType(WorkshopOpenCodePane), findsOneWidget);
    expect(
      tester.getRect(find.byKey(const Key('workshop-shared-toolbar'))),
      const Rect.fromLTRB(0, 0, 360, 72),
    );
    expect(tester.getRect(web), const Rect.fromLTRB(0, 72, 360, 560));

    view.viewInsets = const FakeViewPadding(bottom: 200);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('mobile-navigation')), findsNothing);
    expect(find.byKey(const Key('workshop-shared-toolbar')), findsOneWidget);
    expect(tester.getRect(web), const Rect.fromLTRB(0, 72, 360, 440));
    expect(tester.getSize(pane).height, 368);
    expect(tester.element(pane), same(element));
    expect(find.byType(WorkshopChatPane), findsNothing);
    expect(find.byKey(const Key('workshop-chat-input')), findsNothing);
    expect(tester.takeException(), isNull);

    await tester.tap(find.byTooltip('更多'));
    await tester.pumpAndSettle();
    expect(find.text('刷新共享创作页'), findsOneWidget);
    expect(find.text('关闭创作页面'), findsOneWidget);
    expect(find.text('断开/更换后端'), findsOneWidget);
    await tester.tapAt(const Offset(8, 200));
    await tester.pumpAndSettle();

    await tester.tap(find.byTooltip('打开预览'));
    await tester.pumpAndSettle();
    expect(
        find.byKey(const Key('workshop-shared-preview-title')), findsOneWidget);
    await tester.tap(find.byTooltip('返回对话'));
    await tester.pumpAndSettle();
    expect(tester.element(pane), same(element));
    expect(tester.getRect(web), const Rect.fromLTRB(0, 72, 360, 440));

    view.resetViewInsets();
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('mobile-navigation')), findsOneWidget);
    expect(tester.getRect(web), const Rect.fromLTRB(0, 72, 360, 560));
    expect(tester.element(pane), same(element));
  });

  testWidgets('phone chat follows narrow, tall and short viewports',
      (tester) async {
    final view = tester.view;
    addTearDown(view.resetPhysicalSize);
    addTearDown(view.resetDevicePixelRatio);
    addTearDown(view.resetPadding);
    addTearDown(view.resetViewInsets);

    Future<void> check({
      required Size size,
      required double topPadding,
      required double keyboard,
      required double textScale,
      double leftPadding = 0,
      double rightPadding = 0,
    }) async {
      view.physicalSize = size;
      view.devicePixelRatio = 1;
      view.padding = FakeViewPadding(
        top: topPadding,
        left: leftPadding,
        right: rightPadding,
      );
      view.resetViewInsets();
      final runtime = _WebConnectRuntime();
      await tester.pumpWidget(_shellPage(
        (base, code) => runtime,
        textScale: textScale,
        openCodeDebugWebViewBuilder: (context, url, policy, onBlocked) =>
            const SizedBox.expand(key: Key('workshop-debug-web')),
      ));

      await _fill(tester, '123456');
      final connect = find.byKey(const Key('workshop-connect'));
      await tester.ensureVisible(connect);
      await tester.pumpAndSettle();
      await tester.tap(connect);
      await tester.pumpAndSettle();
      final chat = find.byKey(const Key('workshop-shared-open-chat'));
      await tester.ensureVisible(chat);
      await tester.pumpAndSettle();
      await tester.tap(chat);
      await tester.pumpAndSettle();

      view.viewInsets = FakeViewPadding(bottom: keyboard);
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('workshop-shared-toolbar')), findsOneWidget);
      expect(find.byKey(const Key('mobile-navigation')), findsNothing);
      expect(find.byType(WorkshopChatPane), findsNothing);
      expect(find.byType(WorkshopOpenCodePane), findsOneWidget);
      expect(
        tester.getRect(find.byKey(const Key('workshop-debug-web'))),
        Rect.fromLTRB(
          leftPadding,
          topPadding + 48,
          size.width - rightPadding,
          size.height - keyboard,
        ),
      );
      expect(tester.takeException(), isNull);

      await tester.pumpWidget(const SizedBox.shrink());
      await tester.pump();
    }

    await check(
      size: const Size(390, 844),
      topPadding: 24,
      keyboard: 300,
      textScale: 1,
    );
    await check(
      size: const Size(640, 360),
      topPadding: 0,
      keyboard: 160,
      textScale: 1.3,
    );
    await check(
      size: const Size(360, 640),
      topPadding: 24,
      keyboard: 220,
      textScale: 1.3,
    );
    await check(
      size: const Size(640, 360),
      topPadding: 0,
      keyboard: 160,
      textScale: 1.3,
      leftPadding: 48,
      rightPadding: 48,
    );
  });

  testWidgets('a wide remote author keeps one full shared web pane',
      (tester) async {
    final view = tester.view;
    view.physicalSize = const Size(1200, 800);
    view.devicePixelRatio = 1;
    addTearDown(view.resetPhysicalSize);
    addTearDown(view.resetDevicePixelRatio);
    final runtime = _WebConnectRuntime();
    await tester.pumpWidget(_page(
      (base, code) => runtime,
      openCodeDebugWebViewBuilder: (context, url, policy, onBlocked) =>
          const SizedBox.expand(key: Key('workshop-debug-web')),
    ));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('去聊天'));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-shared-toolbar')), findsOneWidget);
    expect(find.byKey(const Key('workshop-pane-switch')), findsNothing);
    expect(
      tester.getRect(find.byKey(const Key('workshop-debug-web'))),
      const Rect.fromLTRB(0, 48, 1200, 800),
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'phone author-web shows the shared preview and device card, not draft controls',
      (tester) async {
    final runtime = _WebConnectRuntime();
    await tester.pumpWidget(_page(
      (base, code) => runtime,
      textScale: 1.3,
      openCodeDebugWebViewBuilder: (context, url, policy, onBlocked) => Center(
        child: Text(
          'debug-web:${policy.originLabel}',
          key: const Key('workshop-debug-web'),
        ),
      ),
    ));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(
        find.byKey(const Key('workshop-shared-preview-title')), findsOneWidget);
    expect(find.text('手表预览'), findsOneWidget);
    expect(
      find.byKey(const Key('workshop-shared-preview-status')),
      findsOneWidget,
    );
    expect(find.text('在聊天中说“预览一下”…'), findsOneWidget);
    expect(
      find.byKey(const Key('workshop-shared-model-hint')),
      findsOneWidget,
    );
    expect(find.text('侧键：短按确认，长按返回。'), findsOneWidget);
    expect(find.byKey(const Key('workshop-model')), findsOneWidget);
    expect(find.textContaining('电脑可用方向键'), findsNothing);
    expect(find.textContaining('Esc'), findsNothing);
    final openChat = find.byKey(const Key('workshop-shared-open-chat'));
    expect(openChat, findsOneWidget);
    expect(find.text('去聊天'), findsOneWidget);
    expect(tester.getSize(openChat).height, 48);
    final modelSize = tester.getSize(find.byKey(const Key('workshop-model')));
    expect(modelSize.width, closeTo(328, 0.5));
    expect(modelSize.height, closeTo(205, 0.5));
    expect(tester.getRect(openChat).bottom, lessThanOrEqualTo(640));
    expect(
      find.byKey(const Key('workshop-shared-device-panel')),
      findsOneWidget,
    );
    expect(find.textContaining('选择版本写入'), findsOneWidget);
    expect(find.text('① 预览当前 App'), findsNothing);
    expect(find.text('保存当前主控候选'), findsNothing);
    expect(find.text('② 打包两块芯片的固件'), findsNothing);
    expect(find.text('尚未试玩'), findsNothing);
    expect(find.textContaining('主控候选'), findsNothing);
    expect(find.textContaining('③'), findsNothing);
    expect(tester.takeException(), isNull);

    final model = find.byKey(const Key('workshop-model'));
    expect(model, findsOneWidget);
    await tester.ensureVisible(openChat);
    await tester.tap(openChat);
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-debug-web')), findsOneWidget);
    expect(find.byKey(const Key('workshop-shared-toolbar')), findsOneWidget);
    expect(find.text('① 预览当前 App'), findsNothing);
    expect(runtime.author.closes, 0);

    await tester.tap(find.byTooltip('打开预览'));
    await tester.pumpAndSettle();
    expect(model, findsOneWidget);
    expect(runtime.author.closes, 0);
    expect(find.text('① 预览当前 App'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'remote backends without author-web keep the local draft controls',
      (tester) async {
    await tester.pumpWidget(_page((base, code) => _ConnectRuntime()));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();

    expect(find.text('① 预览当前 App'), findsOneWidget);
    expect(find.text('保存当前主控候选'), findsOneWidget);
    expect(find.byKey(const Key('workshop-build-release')), findsOneWidget);
    expect(
        find.byKey(const Key('workshop-shared-preview-title')), findsNothing);
    expect(find.byKey(const Key('workshop-shared-open-chat')), findsNothing);
    expect(find.byKey(const Key('workshop-shared-device-panel')), findsNothing);
  });

  testWidgets('disconnect returns to the form and clears the session',
      (tester) async {
    final runtime = _ConnectRuntime();
    await tester.pumpWidget(_page((base, code) => runtime));

    await _fill(tester, '123456');
    await tester.tap(find.byKey(const Key('workshop-connect')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('workshop-disconnect')), findsOneWidget);

    await tester.tap(find.byKey(const Key('workshop-disconnect')));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('workshop-backend-address')), findsOneWidget);
    expect(find.byKey(const Key('workshop-pane-switch')), findsNothing);
    expect(find.byKey(const Key('workshop-disconnect')), findsNothing);
  });
}
