import 'dart:async';

import 'package:flutter/foundation.dart';

import 'remote_workshop_runtime.dart';
import 'workshop_preview_feed.dart';
import 'workshop_runtime.dart';

typedef WorkshopAuthorRuntimeFactory = WorkshopRuntime Function(
  Uri api,
  String token,
);

@immutable
class WorkshopAuthorPreviewState {
  const WorkshopAuthorPreviewState({
    required this.status,
    required this.connecting,
    required this.previewDropped,
    required this.reconnecting,
    required this.lastVersion,
    required this.hasSession,
  });

  final String status;
  final bool connecting;
  final bool previewDropped;
  final bool reconnecting;
  final String? lastVersion;
  final bool hasSession;
}

class WorkshopAuthorPreviewController extends ChangeNotifier {
  WorkshopAuthorPreviewController({
    required this.api,
    required this.token,
    required WorkshopAuthorRuntimeFactory runtimeFactory,
  }) : _runtime = runtimeFactory(api, token) {
    feed.showBlack();
  }

  static const pollInterval = Duration(seconds: 2);

  final Uri api;
  final String token;
  final WorkshopRuntime _runtime;
  final WorkshopPreviewFeed feed = WorkshopPreviewFeed();
  final Expando<bool> _closedPreviews = Expando<bool>('closed preview');
  final Expando<bool> _closedAuthors = Expando<bool>('closed author');

  WorkshopAuthor? _author;
  WorkshopAuthorWebSession? _session;
  WorkshopPreview? _preview;
  StreamSubscription<Uint8List>? _frameSubscription;
  Timer? _poll;
  Future<void>? _starting;
  Future<void>? _closing;
  bool _started = false;
  bool _polling = false;
  bool _connecting = false;
  bool _previewDropped = false;
  bool _reconnecting = false;
  bool _sawFrame = false;
  bool _disposed = false;
  String? _lastVersion;
  String? _blockedVersion;
  String _status = '正在连接…';

  WorkshopAuthor? get author => _author;

  WorkshopAuthorPreviewState get state => WorkshopAuthorPreviewState(
        status: _status,
        connecting: _connecting,
        previewDropped: _previewDropped,
        reconnecting: _reconnecting,
        lastVersion: _lastVersion,
        hasSession: _session != null,
      );

  Future<void> start() {
    if (_disposed || _started) return Future<void>.value();
    _started = true;
    return _starting ??= _attach().whenComplete(() => _starting = null);
  }

  Future<void> _attach() async {
    try {
      await _runtime.initialize();
      if (_disposed) return;
      final runtime = _runtime;
      if (runtime is WorkshopAuthorWebCapability &&
          !(runtime as WorkshopAuthorWebCapability).authorWebAvailable) {
        _setStatus('这个后端没有开放共享创作页。');
        return;
      }
      final author = await _runtime.startAuthor();
      if (_disposed) {
        await _closeAuthor(author);
        return;
      }
      if (author is! WorkshopAuthorWebSession) {
        _setStatus('这个后端没有开放共享创作页。');
        await _closeAuthor(author);
        return;
      }
      _author = author;
      _session = author as WorkshopAuthorWebSession;
      _setStatus('在聊天中说“预览一下”，就能在这里试用。');
      if (_disposed) return;
      _poll = Timer.periodic(pollInterval, (_) => unawaited(pollPreview()));
      unawaited(pollPreview());
    } on Object catch (error) {
      _setStatus('共享创作连接失败：$error');
    }
  }

  @visibleForTesting
  Future<void> pollPreview() async {
    final session = _session;
    if (_disposed ||
        session == null ||
        _polling ||
        _connecting ||
        _previewDropped) {
      return;
    }
    _polling = true;
    try {
      final version = await session.authorPreviewVersion();
      if (_disposed || session != _session) return;
      if (version == null ||
          version == _lastVersion ||
          version == _blockedVersion) {
        return;
      }
      final attached = await _connectPreview(session, version);
      if (_disposed || session != _session) return;
      if (attached) {
        _lastVersion = version;
        _blockedVersion = null;
      } else {
        _blockedVersion = version;
      }
    } on Object {
      return;
    } finally {
      _polling = false;
    }
  }

  Future<bool> _connectPreview(
    WorkshopAuthorWebSession session,
    String version,
  ) async {
    if (_disposed || _connecting) return false;
    _connecting = true;
    WorkshopPreview? incoming;
    try {
      final previous = _preview;
      _preview = null;
      final frameSubscription = _frameSubscription;
      _frameSubscription = null;
      if (frameSubscription != null) {
        unawaited(_settle(frameSubscription.cancel));
      }
      if (previous != null) await _closePreview(previous);
      if (_disposed) return false;
      if (session != _session) return false;

      _setStatus('正在加载预览…');
      if (_disposed) return false;
      final preview = incoming = await session.previewAuthorCandidate(version);
      if (_disposed || session != _session) return false;
      _preview = preview;
      _sawFrame = false;
      try {
        _frameSubscription = preview.frames.listen(
          (frame) => _onFrame(preview, frame),
          onError: (Object _) => _dropPreview(preview),
          onDone: () => _dropPreview(preview),
          cancelOnError: true,
        );
      } on Object {
        if (identical(_preview, preview)) {
          _preview = null;
          _sawFrame = false;
        }
        rethrow;
      }
      return true;
    } on Object catch (error) {
      _setStatus('预览未能打开，请在聊天中重试：$error');
      return false;
    } finally {
      if (incoming != null && !identical(_preview, incoming)) {
        await _closePreview(incoming);
      }
      _connecting = false;
    }
  }

  void _onFrame(WorkshopPreview preview, Uint8List frame) {
    if (_disposed || !identical(_preview, preview)) return;
    final copy = Uint8List.fromList(frame);
    if (identical(feed.preview, preview)) {
      feed.update(preview, copy);
    } else {
      feed.accept(preview, copy);
    }
    _sawFrame = true;
    _previewDropped = false;
    _status = '正在预览 · 不会改动手表';
    notifyListeners();
  }

  void _dropPreview(WorkshopPreview preview) {
    if (_disposed || !identical(_preview, preview)) return;
    final sawFrame = _sawFrame;
    final version = _lastVersion;
    _preview = null;
    _sawFrame = false;
    final frameSubscription = _frameSubscription;
    _frameSubscription = null;
    if (frameSubscription != null) {
      unawaited(_settle(frameSubscription.cancel));
    }
    feed.clear(preview);
    feed.showBlack();
    unawaited(_closePreview(preview));
    if (sawFrame) {
      _previewDropped = true;
      _status = '预览已断开，请重新连接。';
    } else {
      _previewDropped = false;
      _lastVersion = null;
      if (version != null) _blockedVersion = version;
      _status = '请在聊天中重新预览。';
    }
    notifyListeners();
  }

  Future<void> reconnectPreview() async {
    final session = _session;
    if (_disposed || session == null || _reconnecting) return;
    _reconnecting = true;
    _previewDropped = false;
    _lastVersion = null;
    _blockedVersion = null;
    notifyListeners();
    try {
      await pollPreview();
    } finally {
      if (!_disposed) {
        _reconnecting = false;
        if (_preview == null) _previewDropped = true;
        notifyListeners();
      }
    }
  }

  Future<void> _closePreview(WorkshopPreview preview) async {
    if (_closedPreviews[preview] ?? false) return;
    _closedPreviews[preview] = true;
    await _settle(preview.close);
  }

  Future<void> _closeAuthor(WorkshopAuthor author) async {
    if (_closedAuthors[author] ?? false) return;
    _closedAuthors[author] = true;
    await _settle(author.close);
  }

  Future<void> _settle(Future<void> Function() action) async {
    try {
      await action();
    } on Object {
      return;
    }
  }

  void _settleSync(void Function() action) {
    try {
      action();
    } on Object {
      return;
    }
  }

  void _setStatus(String value) {
    if (_disposed) return;
    _status = value;
    notifyListeners();
  }

  Future<void> close() => _closing ??= _close();

  Future<void> _close() async {
    _disposed = true;
    _poll?.cancel();
    _poll = null;
    final frameSubscription = _frameSubscription;
    _frameSubscription = null;
    final preview = _preview;
    final author = _author;
    _preview = null;
    _author = null;
    _session = null;
    feed.dispose();
    final previewClose = preview == null ? null : _closePreview(preview);
    final authorClose = author == null ? null : _closeAuthor(author);
    _settleSync(() {
      final runtime = _runtime;
      if (runtime is WorkshopRuntimeResource) {
        (runtime as WorkshopRuntimeResource).dispose();
      }
    });
    if (frameSubscription != null) {
      await _settle(frameSubscription.cancel);
    }
    if (previewClose != null) await previewClose;
    if (authorClose != null) await authorClose;
  }

  @override
  void dispose() {
    unawaited(close());
    super.dispose();
  }
}
