import 'dart:async';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/remote_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_author_preview_controller.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';

const _versionA = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const _versionB = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';

class _FakePreview implements WorkshopPreview {
  final _frames = StreamController<Uint8List>.broadcast();
  Completer<void>? closeGate;
  int closes = 0;
  final events = <String>[];

  bool get closed => closes > 0;

  @override
  String get diagnostics => '';

  @override
  Stream<Uint8List> get frames => _frames.stream;

  void emit([int value = 1]) =>
      _frames.add(Uint8List.fromList(List<int>.filled(1024, value)));

  Future<void> end() => _frames.close();

  void fail(Object error) => _frames.addError(error);

  @override
  Future<void> close() async {
    closes++;
    final gate = closeGate;
    if (gate != null) await gate.future;
    if (!_frames.isClosed) await _frames.close();
  }

  @override
  void send(String event) => events.add(event);

  @override
  Future<void> simulate(String event) async {}
}

class _ListenThrowsPreview extends _FakePreview {
  @override
  Stream<Uint8List> get frames => throw StateError('frames unavailable');
}

class _ThrowingCancel extends Fake implements StreamSubscription<Uint8List> {
  int cancels = 0;

  @override
  Future<void> cancel() {
    cancels++;
    return Future<void>.error(StateError('cancel failed'));
  }
}

class _ManualFrames extends Stream<Uint8List> {
  _ManualFrames(this.subscription, {this.captureDone});

  final StreamSubscription<Uint8List> subscription;
  final void Function(void Function()?)? captureDone;

  @override
  StreamSubscription<Uint8List> listen(
    void Function(Uint8List)? onData, {
    Function? onError,
    void Function()? onDone,
    bool? cancelOnError,
  }) {
    captureDone?.call(onDone);
    return subscription;
  }
}

class _CancelThrowsPreview implements WorkshopPreview {
  final subscription = _ThrowingCancel();
  int closes = 0;
  void Function()? onDone;

  @override
  String get diagnostics => '';

  @override
  Stream<Uint8List> get frames =>
      _ManualFrames(subscription, captureDone: (callback) => onDone = callback);

  @override
  Future<void> close() async => closes++;

  @override
  void send(String event) {}

  @override
  Future<void> simulate(String event) async {}
}

class _FakeAuthor implements WorkshopAuthor, WorkshopAuthorWebSession {
  _FakeAuthor(this.version);

  String? version;
  Completer<String?>? versionGate;
  Completer<WorkshopPreview>? previewGate;
  WorkshopPreview? nextPreview;
  bool failNext = false;
  bool requirePreviousClosed = false;
  _FakePreview? activePreview;
  final requests = <String>[];
  int versionPolls = 0;
  int closes = 0;

  @override
  bool usable = true;

  @override
  Future<List<Map<String, String>>> Function(String, Map<String, dynamic>)?
      toolHandler;

  @override
  Uri get url => Uri.parse('http://127.0.0.1:8770/');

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
  Future<Uri> openAuthorWebPage() async =>
      Uri.parse('http://127.0.0.1:8770/author/open/ticket');

  @override
  Future<String?> authorPreviewVersion() async {
    versionPolls++;
    final gate = versionGate;
    if (gate != null) return gate.future;
    return version;
  }

  @override
  Future<WorkshopPreview> previewAuthorCandidate(String versionId) async {
    requests.add(versionId);
    if (requirePreviousClosed && activePreview != null) {
      expect(activePreview!.closed, isTrue,
          reason: 'the previous preview must close before a new request');
    }
    final gate = previewGate;
    if (gate != null) {
      final preview = await gate.future;
      activePreview = preview is _FakePreview ? preview : null;
      return preview;
    }
    if (failNext) {
      failNext = false;
      throw StateError('preview is not ready');
    }
    final preview = nextPreview;
    if (preview == null) throw StateError('no preview');
    activePreview = preview is _FakePreview ? preview : null;
    return preview;
  }
}

class _FakeRuntime extends Fake
    implements WorkshopRuntime, WorkshopRuntimeResource {
  _FakeRuntime(this.author);

  final _FakeAuthor author;
  Completer<void>? initializeGate;
  Completer<WorkshopAuthor>? startGate;
  int startCalls = 0;
  int disposes = 0;
  bool disposed = false;
  Object? disposeError;

  @override
  Future<void> initialize() async {
    await initializeGate?.future;
  }

  @override
  Future<WorkshopAuthor> startAuthor() async {
    startCalls++;
    final gate = startGate;
    if (gate != null) return gate.future;
    return author;
  }

  @override
  void dispose() {
    disposes++;
    disposed = true;
    if (disposeError case final error?) throw error;
  }
}

Future<void> _flush() async {
  for (var index = 0; index < 20; index++) {
    await Future<void>.microtask(() {});
  }
}

WorkshopAuthorPreviewController _controller(
  _FakeRuntime runtime,
) =>
    WorkshopAuthorPreviewController(
      api: Uri.parse('http://127.0.0.1:8770/'),
      token: 'test-token-0123456789',
      runtimeFactory: (_, __) => runtime,
    );

void main() {
  test('preview polling is single-flight', () async {
    final author = _FakeAuthor(_versionA);
    final versionGate = Completer<String?>();
    author.versionGate = versionGate;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    expect(author.versionPolls, 1);
    final second = controller.pollPreview();
    final third = controller.pollPreview();
    versionGate.complete(null);
    await Future.wait([second, third]);
    expect(author.versionPolls, 1);
  });

  test('a failed candidate is not retried until the version changes', () async {
    final author = _FakeAuthor(_versionA)..failNext = true;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    await _flush();
    expect(author.requests, [_versionA]);
    expect(controller.state.status, contains('预览未能打开'));

    await controller.pollPreview();
    expect(author.requests, [_versionA]);

    author.version = _versionB;
    final second = _FakePreview();
    author.nextPreview = second;
    await controller.pollPreview();
    expect(author.requests, [_versionA, _versionB]);
    second.emit();
    await _flush();
    expect(controller.state.status, '正在预览 · 不会改动手表');
  });

  test('disposing during initialize never starts an author session', () async {
    final author = _FakeAuthor(_versionA);
    final runtime = _FakeRuntime(author)..initializeGate = Completer<void>();
    final controller = _controller(runtime);

    final starting = controller.start();
    await _flush();
    controller.dispose();
    runtime.initializeGate!.complete();
    await starting;
    await controller.close();

    expect(runtime.startCalls, 0);
    expect(author.closes, 0);
    expect(runtime.disposed, isTrue);
  });

  test('an author returned after dispose is closed without notifying', () async {
    final author = _FakeAuthor(_versionA);
    final runtime = _FakeRuntime(author)..startGate = Completer<WorkshopAuthor>();
    final controller = _controller(runtime);
    var notifications = 0;

    final starting = controller.start();
    await _flush();
    controller.addListener(() => notifications++);
    controller.dispose();
    runtime.startGate!.complete(author);
    await starting;
    await controller.close();

    expect(author.closes, 1);
    expect(runtime.disposed, isTrue);
    expect(notifications, 0);
  });

  test('a preview returned after dispose is closed without touching the feed',
      () async {
    final author = _FakeAuthor(_versionA);
    final preview = _FakePreview();
    final previewGate = Completer<WorkshopPreview>();
    author.previewGate = previewGate;
    final controller = _controller(_FakeRuntime(author));
    var notifications = 0;

    await controller.start();
    await _flush();
    expect(author.requests, [_versionA]);
    controller.addListener(() => notifications++);
    controller.dispose();
    previewGate.complete(preview);
    await _flush();
    await controller.close();

    expect(preview.closes, 1);
    expect(controller.feed.copyFrame(), isNull);
    expect(notifications, 0);
  });

  test('a dropped preview requires an explicit reconnect of the same version',
      () async {
    final author = _FakeAuthor(_versionA);
    final first = _FakePreview();
    author.nextPreview = first;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    await _flush();
    first.emit();
    await _flush();
    expect(controller.state.previewDropped, isFalse);

    first.fail(StateError('frame stream failed'));
    await _flush();
    expect(controller.state.previewDropped, isTrue);
    expect(controller.state.status, '预览已断开，请重新连接。');
    expect(first.closes, 1);

    await controller.pollPreview();
    expect(author.requests, [_versionA],
        reason: 'a dropped preview waits for the reconnect action');

    final second = _FakePreview();
    author.nextPreview = second;
    await controller.reconnectPreview();
    expect(author.requests, [_versionA, _versionA]);
    expect(controller.state.previewDropped, isFalse);
    second.emit(2);
    await _flush();
    expect(controller.state.status, '正在预览 · 不会改动手表');
    expect(controller.state.lastVersion, _versionA);
  });

  test('a close before the first frame blocks only that version', () async {
    final author = _FakeAuthor(_versionA);
    final first = _FakePreview();
    author.nextPreview = first;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    await _flush();
    await first.end();
    await _flush();
    expect(controller.state.previewDropped, isFalse);
    expect(controller.state.status, '请在聊天中重新预览。');
    expect(controller.state.lastVersion, isNull);

    await controller.pollPreview();
    expect(author.requests, [_versionA]);

    author.version = _versionB;
    final second = _FakePreview();
    author.nextPreview = second;
    await controller.pollPreview();
    expect(author.requests, [_versionA, _versionB]);
  });

  test('a new candidate closes the previous preview before the request',
      () async {
    final author = _FakeAuthor(_versionA)..requirePreviousClosed = true;
    final first = _FakePreview();
    author.nextPreview = first;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    await _flush();
    first.emit();
    await _flush();
    expect(first.closed, isFalse);

    final second = _FakePreview();
    author
      ..version = _versionB
      ..nextPreview = second;
    await controller.pollPreview();
    expect(first.closed, isTrue);
    expect(author.requests, [_versionA, _versionB]);
    second.emit(2);
    await _flush();
    expect(controller.state.status, '正在预览 · 不会改动手表');
  });

  test('a version found during a slow attach waits for the next poll',
      () async {
    final author = _FakeAuthor(_versionA);
    final first = _FakePreview();
    final gate = Completer<WorkshopPreview>();
    author
      ..previewGate = gate
      ..nextPreview = first;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    final starting = controller.start();
    await _flush();
    expect(author.requests, [_versionA]);

    author.version = _versionB;
    await controller.pollPreview();
    expect(author.versionPolls, 1,
        reason: 'the slow attach still owns the poll');

    gate.complete(first);
    await starting;
    await _flush();
    expect(controller.state.lastVersion, _versionA);

    final second = _FakePreview();
    author
      ..previewGate = null
      ..nextPreview = second;
    await controller.pollPreview();
    expect(author.requests, [_versionA, _versionB]);
    expect(first.closed, isTrue);
    second.emit(2);
    await _flush();
    expect(controller.state.lastVersion, _versionB);
    expect(controller.state.status, '正在预览 · 不会改动手表');
  });

  test('a synchronous frame listener error closes only that preview',
      () async {
    final author = _FakeAuthor(_versionA);
    final first = _ListenThrowsPreview();
    author.nextPreview = first;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    await _flush();
    expect(author.requests, [_versionA]);
    expect(first.closes, 1);
    expect(controller.state.status, contains('预览未能打开'));
    expect(controller.state.lastVersion, isNull);
    expect(controller.state.previewDropped, isFalse);

    author.version = _versionB;
    final second = _FakePreview();
    author.nextPreview = second;
    await controller.pollPreview();
    expect(author.requests, [_versionA, _versionB]);
    expect(first.closes, 1);
    second.emit(2);
    await _flush();
    expect(controller.state.status, '正在预览 · 不会改动手表');
    expect(second.closed, isFalse);
  });

  test('a runtime dispose error still releases the session', () async {
    final author = _FakeAuthor(_versionA);
    final preview = _FakePreview();
    author.nextPreview = preview;
    final runtime = _FakeRuntime(author)
      ..disposeError = StateError('runtime stop failed');
    final controller = _controller(runtime);

    await controller.start();
    await _flush();
    preview.emit();
    await _flush();

    controller.dispose();
    await controller.close();

    expect(runtime.disposes, 1);
    expect(preview.closes, 1);
    expect(author.closes, 1);
    expect(controller.feed.copyFrame(), isNull);
  });

  test('a subscription cancel error still completes close', () async {
    final author = _FakeAuthor(_versionA);
    final preview = _CancelThrowsPreview();
    author.nextPreview = preview;
    final runtime = _FakeRuntime(author);
    final controller = _controller(runtime);

    await controller.start();
    await _flush();

    await controller.close();

    expect(preview.subscription.cancels, 1);
    expect(preview.closes, 1);
    expect(author.closes, 1);
    expect(runtime.disposes, 1);
  });

  test('a subscription cancel error does not block switching candidates',
      () async {
    final author = _FakeAuthor(_versionA);
    final first = _CancelThrowsPreview();
    final second = _FakePreview();
    author.nextPreview = first;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    await _flush();
    author
      ..version = _versionB
      ..nextPreview = second;
    await controller.pollPreview();
    await _flush();

    expect(first.subscription.cancels, 1);
    expect(first.closes, 1);
    expect(author.requests, [_versionA, _versionB]);
    expect(second.closed, isFalse);
  });

  test('a dropped preview settles a subscription cancel error', () async {
    final author = _FakeAuthor(_versionA);
    final preview = _CancelThrowsPreview();
    author.nextPreview = preview;
    final controller = _controller(_FakeRuntime(author));
    addTearDown(controller.close);

    await controller.start();
    await _flush();
    expect(preview.onDone, isNotNull);
    preview.onDone!();
    await _flush();

    expect(preview.subscription.cancels, 1);
    expect(preview.closes, 1);
    expect(controller.state.status, '请在聊天中重新预览。');
    await controller.close();
    expect(preview.subscription.cancels, 1);
    expect(preview.closes, 1);
  });

  test('dispose during a pending previous close releases it once', () async {
    final author = _FakeAuthor(_versionA);
    final first = _FakePreview()..closeGate = Completer<void>();
    final second = _FakePreview();
    author.nextPreview = first;
    final runtime = _FakeRuntime(author);
    final controller = _controller(runtime);

    await controller.start();
    await _flush();
    first.emit();
    await _flush();

    author
      ..version = _versionB
      ..nextPreview = second;
    final switching = controller.pollPreview();
    await _flush();
    expect(first.closes, 1);

    await controller.close();
    expect(first.closes, 1);

    first.closeGate!.complete();
    await switching;
    await controller.close();

    expect(first.closes, 1);
    expect(author.requests, [_versionA]);
    expect(second.closed, isFalse);
    expect(author.closes, 1);
    expect(runtime.disposes, 1);
  });

  testWidgets('disposing stops the preview timer', (tester) async {
    final author = _FakeAuthor(null);
    final controller = _controller(_FakeRuntime(author));

    await controller.start();
    await tester.pump();
    expect(author.versionPolls, 1);

    await tester.pump(const Duration(seconds: 2));
    expect(author.versionPolls, 2);

    controller.dispose();
    await tester.pump();
    final afterDispose = author.versionPolls;
    await tester.pump(const Duration(seconds: 10));
    expect(author.versionPolls, afterDispose);
  });

  test('duplicate close releases each owned resource once', () async {
    final author = _FakeAuthor(_versionA);
    final runtime = _FakeRuntime(author);
    final preview = _FakePreview();
    author.nextPreview = preview;
    final controller = _controller(runtime);

    await controller.start();
    await _flush();
    preview.emit();
    await _flush();

    final first = controller.close();
    final second = controller.close();
    await Future.wait([first, second]);
    controller.dispose();
    await controller.close();

    expect(preview.closes, 1);
    expect(author.closes, 1);
    expect(runtime.disposed, isTrue);
  });
}
