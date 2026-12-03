import 'dart:ffi';
import 'dart:io';
import 'dart:typed_data';

/// Host port boundary. Every method is called on the owning Dart isolate.
abstract interface class NanoUiRuntime {
  void step(int milliseconds);
  void button(int key, int pressed, int milliseconds);
  int get generation;
  Uint8List copyFrame();
  void dispose();
}

class NativeNanoUiRuntime implements NanoUiRuntime {
  NativeNanoUiRuntime._(DynamicLibrary library) {
    _start = library
        .lookupFunction<Int32 Function(), int Function()>('crabit_sim_start');
    _stop = library
        .lookupFunction<Void Function(), void Function()>('crabit_sim_stop');
    _step = library.lookupFunction<Void Function(Uint32), void Function(int)>(
        'crabit_sim_step');
    _button = library.lookupFunction<Void Function(Int32, Int32, Uint32),
        void Function(int, int, int)>('crabit_sim_button');
    _frame = library.lookupFunction<Pointer<Uint8> Function(),
        Pointer<Uint8> Function()>('crabit_sim_frame');
    _generation = library.lookupFunction<Uint32 Function(), int Function()>(
        'crabit_sim_generation');
    if (_start() != 0) throw StateError('NanoUI 初始化失败');
    _active = true;
  }

  factory NativeNanoUiRuntime.open() {
    if (Platform.isAndroid) {
      // Packaged by the app's CMake module from apps/mobile/native/nanoui_sim.
      if (_active) throw StateError('NanoUI 预览已经打开');
      return NativeNanoUiRuntime._(
          DynamicLibrary.open('libcrabit_nanoui_sim.so'));
    }
    if (!Platform.isWindows) {
      throw UnsupportedError('这版 NanoUI 试用先支持 Windows 和 Android');
    }
    if (_active) throw StateError('NanoUI 预览已经打开');
    final directory = File(Platform.resolvedExecutable).parent.path;
    return NativeNanoUiRuntime._(
        DynamicLibrary.open('$directory/crabit_nanoui_sim.dll'));
  }

  static bool _active = false;
  bool _disposed = false;
  late final int Function() _start;
  late final void Function() _stop;
  late final void Function(int) _step;
  late final void Function(int, int, int) _button;
  late final Pointer<Uint8> Function() _frame;
  late final int Function() _generation;

  @override
  void step(int milliseconds) {
    if (!_disposed) _step(milliseconds);
  }

  @override
  void button(int key, int pressed, int milliseconds) {
    if (!_disposed) _button(key, pressed, milliseconds);
  }

  @override
  int get generation => _disposed ? 0 : _generation();

  @override
  Uint8List copyFrame() {
    if (_disposed) throw StateError('NanoUI 预览已关闭');
    final pointer = _frame();
    if (pointer == nullptr) throw StateError('NanoUI 没有可用画面');
    // HTTP must never retain a view onto native memory after the next tick.
    return Uint8List.fromList(pointer.asTypedList(1024));
  }

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _stop();
    _active = false;
  }
}
