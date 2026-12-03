import 'dart:async';
import 'dart:io';
import 'dart:math';

import 'package:flutter/services.dart';

import 'nanoui_runtime.dart';

/// A frame source and raw-key sink owned outside a preview session.
///
/// The 3D viewer still reads the same token-scoped `/frame` route. A feed
/// returns a copy of the latest accepted 128x64 MSB-first frame and receives
/// raw model key edges (key 0 up, 1 down, 2 confirm; pressed 1 down, 0 up,
/// -1 cancel).
abstract interface class WatchPreviewFeed {
  bool get interactive;
  int get generation;
  Uint8List? copyFrame();
  void button(int key, int pressed);
}

/// Owns one headless NanoUI instance and its route-local, loopback asset server.
/// No firmware, BLE, filesystem serving or externally accessible socket.
class WatchPreviewSession {
  WatchPreviewSession._(
    this._runtime,
    this._feed,
    this._server,
    this._assets,
    this._token,
  ) {
    _subscription = _server.listen(_serve);
    resume();
  }

  static Future<WatchPreviewSession> open({
    NanoUiRuntime Function()? createRuntime,
    AssetBundle? assets,
    bool simulate = true,
    WatchPreviewFeed? feed,
  }) async {
    // An external feed already owns rendering and input; never open a native
    // Launcher beside it.
    final runtime = feed == null && simulate
        ? (createRuntime ?? NativeNanoUiRuntime.open)()
        : null;
    try {
      final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
      final random = Random.secure();
      final token = List.generate(
        16,
        (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0'),
      ).join();
      return WatchPreviewSession._(
        runtime,
        feed,
        server,
        assets ?? rootBundle,
        token,
      );
    } catch (_) {
      runtime?.dispose();
      rethrow;
    }
  }

  final NanoUiRuntime? _runtime;
  final WatchPreviewFeed? _feed;
  final HttpServer _server;
  final AssetBundle _assets;
  final String _token;
  final Stopwatch _clock = Stopwatch()..start();
  late final StreamSubscription<HttpRequest> _subscription;
  Timer? _timer;
  bool _closed = false;
  bool _paused = true;
  final Set<int> _held = {};

  Uri get uri =>
      Uri.parse('http://127.0.0.1:${_server.port}/$_token/index.html');

  bool permits(Uri? target) =>
      target != null &&
      target.scheme == uri.scheme &&
      target.host == uri.host &&
      target.port == uri.port &&
      target.path == uri.path;

  bool get _interactive => _feed?.interactive ?? (_runtime != null);

  void button(int key, int pressed) {
    if (_closed ||
        !_interactive ||
        _paused ||
        key < 0 ||
        key > 2 ||
        !const [-1, 0, 1].contains(pressed)) {
      return;
    }
    if (pressed == 1) {
      if (!_held.add(key)) return;
    } else if (!_held.remove(key)) {
      return;
    }
    if (_feed case final feed?) {
      feed.button(key, pressed);
    } else {
      _runtime!.button(key, pressed, _clock.elapsedMilliseconds);
    }
  }

  void pause() {
    if (_closed || _paused) return;
    for (final key in _held.toList()) {
      if (_feed case final feed?) {
        feed.button(key, -1);
      } else {
        _runtime?.button(key, -1, _clock.elapsedMilliseconds);
      }
    }
    _held.clear();
    _paused = true;
    _timer?.cancel();
    _timer = null;
  }

  void resume() {
    if (_closed || !_paused) return;
    _paused = false;
    if (_runtime != null) {
      _timer = Timer.periodic(const Duration(milliseconds: 16), (_) {
        _runtime.step(_clock.elapsedMilliseconds);
      });
    }
  }

  static const _routes = <String, String>{
    'index.html': 'assets/watch_sim/index.html',
    'viewer.js': 'assets/watch_sim/viewer.js',
    'pose_transform.js': 'assets/watch_sim/pose_transform.js',
    'model_bindings.js': 'assets/watch_sim/model_bindings.js',
    'picking.js': 'assets/watch_sim/picking.js',
    'model.glb': 'assets/crabit_collection.glb',
    'vendor/three.module.js': 'assets/watch_sim/vendor/three.module.js',
    'vendor/three.core.js': 'assets/watch_sim/vendor/three.core.js',
    'vendor/loaders/GLTFLoader.js':
        'assets/watch_sim/vendor/loaders/GLTFLoader.js',
    'vendor/controls/OrbitControls.js':
        'assets/watch_sim/vendor/controls/OrbitControls.js',
    'vendor/utils/BufferGeometryUtils.js':
        'assets/watch_sim/vendor/utils/BufferGeometryUtils.js',
  };

  Future<void> _serve(HttpRequest request) async {
    final response = request.response;
    try {
      response.headers.set(HttpHeaders.cacheControlHeader, 'no-store');
      response.headers.set('X-Content-Type-Options', 'nosniff');
      if (_closed ||
          request.method != 'GET' ||
          !request.uri.path.startsWith('/$_token/')) {
        response.statusCode = HttpStatus.notFound;
      } else {
        final path = request.uri.path.substring(_token.length + 2);
        if (path == 'mode') {
          response.headers.contentType = ContentType.json;
          response.write('{"interactive":$_interactive}');
        } else if (path == 'frame' && _feed == null && _runtime == null) {
          response.statusCode = HttpStatus.noContent;
        } else if (path == 'frame') {
          final feed = _feed;
          final generation =
              feed != null ? feed.generation : _runtime!.generation;
          response.headers.set('X-Frame-Sequence', '$generation');
          final unchanged =
              request.uri.queryParameters['after'] == '$generation';
          final frame = unchanged
              ? null
              : (feed != null ? feed.copyFrame() : _runtime!.copyFrame());
          if (frame == null) {
            // A reset feed has a new generation but no accepted frame yet.
            response.statusCode = HttpStatus.noContent;
          } else {
            response.headers.contentType = ContentType.binary;
            response.contentLength = frame.length;
            response.add(frame);
          }
        } else if (_routes[path] case final String asset) {
          final data = await _assets.load(asset);
          if (_closed) return;
          final bytes = Uint8List.sublistView(data);
          response.headers.contentType = path.endsWith('.js')
              ? ContentType('text', 'javascript', charset: 'utf-8')
              : path.endsWith('.html')
                  ? ContentType.html
                  : ContentType.binary;
          response.contentLength = bytes.length;
          response.add(bytes);
        } else {
          response.statusCode = HttpStatus.notFound;
        }
      }
      await response.close();
    } catch (_) {
      if (!_closed) {
        try {
          response.statusCode = HttpStatus.internalServerError;
          await response.close();
        } catch (_) {
          // The WebView can disconnect while an asset is being delivered.
        }
      }
    }
  }

  Future<void> close() async {
    if (_closed) return;
    pause();
    _closed = true;
    _clock.stop();
    _runtime?.dispose();
    await _server.close(force: true);
    await _subscription.cancel();
  }
}
