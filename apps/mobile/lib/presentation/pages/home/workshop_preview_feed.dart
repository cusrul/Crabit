import 'dart:async';
import 'dart:typed_data';

import '../../../core/preview/watch_preview_session.dart';
import 'local_sdk_workshop_runtime.dart';

/// Translates the three physical model keys into the workshop's discrete
/// NanoUI events.
///
/// On the workshop model an UP/DOWN press emits immediately, a short OK emits
/// on release, and holding OK for more than 800 ms emits exactly one BACK with
/// no later short OK. A cancelled pointer emits nothing.
class WorkshopPreviewInput {
  WorkshopPreviewInput(
    this._send, {
    this.longPress = const Duration(milliseconds: 801),
  });

  final void Function(String event) _send;
  final Duration longPress;
  final Set<int> _held = {};
  Timer? _okTimer;
  bool _okLongSent = false;

  void button(int key, int pressed) {
    if (key < 0 || key > 2 || !const [-1, 0, 1].contains(pressed)) return;
    if (pressed == 1) {
      if (!_held.add(key)) return;
      if (key == 0) {
        _send('UP');
      } else if (key == 1) {
        _send('DOWN');
      } else {
        _okLongSent = false;
        _okTimer?.cancel();
        _okTimer = Timer(longPress, () {
          if (_okLongSent || !_held.contains(2)) return;
          _okLongSent = true;
          _send('BACK');
        });
      }
    } else if (pressed == 0) {
      if (!_held.remove(key)) return;
      if (key != 2) return;
      _okTimer?.cancel();
      _okTimer = null;
      if (!_okLongSent) _send('OK');
      _okLongSent = false;
    } else {
      if (!_held.remove(key)) return;
      if (key == 2) {
        _okTimer?.cancel();
        _okTimer = null;
        _okLongSent = false;
      }
    }
  }

  void cancelAll() {
    for (final key in _held.toList()) {
      button(key, -1);
    }
    _okTimer?.cancel();
    _okTimer = null;
    _okLongSent = false;
    _held.clear();
  }

  void dispose() => cancelAll();
}

/// Latest accepted workshop frame plus the one event sink for the current
/// preview. The page owns the WebSocket subscription; this feed only mirrors
/// frames that a successful first-frame check accepted.
class WorkshopPreviewFeed implements WatchPreviewFeed {
  late final WorkshopPreviewInput _input = WorkshopPreviewInput(_emit);

  WorkshopPreview? _preview;
  Uint8List? _frame;
  int _generation = 0;

  WorkshopPreview? get preview => _preview;
  Uint8List? get frame => _frame;

  /// A black OLED frame so the 3D watch starts dark instead of showing the
  /// bundled demo face before OpenCode pushes its own preview.
  void showBlack() {
    if (_frame != null) return;
    _frame = Uint8List(1024);
    _generation++;
  }

  // A seeded black frame must still be polled by the 3D viewer even before
  // OpenCode attaches; key input remains guarded by `_preview` below.
  @override
  bool get interactive => _frame != null;

  @override
  int get generation => _generation;

  @override
  Uint8List? copyFrame() {
    final frame = _frame;
    return frame == null ? null : Uint8List.fromList(frame);
  }

  /// Publish the first accepted frame of a newly playable version.
  void accept(WorkshopPreview preview, Uint8List frame) {
    assert(frame.length == 1024);
    _input.cancelAll();
    _preview = preview;
    _frame = frame;
    _generation++;
  }

  /// Publish a later frame from the currently accepted preview.
  void update(WorkshopPreview preview, Uint8List frame) {
    if (!identical(_preview, preview)) return;
    assert(frame.length == 1024);
    _frame = frame;
    _generation++;
  }

  /// Drop the accepted stream. The generation still advances so a viewer that
  /// cached the previous sequence cannot read a stale frame.
  void clear([WorkshopPreview? preview]) {
    if (preview != null && !identical(_preview, preview)) return;
    if (_preview == null && _frame == null) return;
    _input.cancelAll();
    _preview = null;
    _frame = null;
    _generation++;
  }

  @override
  void button(int key, int pressed) {
    if (_preview == null) return;
    _input.button(key, pressed);
  }

  void _emit(String event) {
    final preview = _preview;
    if (preview != null && _frame != null) preview.send(event);
  }

  void dispose() {
    _input.dispose();
    _preview = null;
    _frame = null;
  }
}
