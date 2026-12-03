# Crabit NanoUI headless Windows host

`crabit_nanoui_sim` is a CMake shared library for the Flutter 3D prototype. It
reuses the shared NanoUI core, the existing desktop `LauncherApp` and its font
gallery, plus the checked-in generated desktop fonts. Its in-memory Canvas
renders the framework's 128x64 pixels directly into 1024 row-major bytes with
MSB-first pixels. It has no SDL dependency and does not imitate watch firmware.

The C ABI is declared in `simulator.h`. Calls must be serialized on one thread.
`crabit_sim_start()` returns 0 on success (and on an already-active host), -1
on initialization failure. `crabit_sim_frame()` returns a borrowed pointer
valid until `crabit_sim_stop()`; it is null while stopped. Generation advances
when NanoUI presents a new frame and reports 0 while stopped.

For buttons, keys 0/1 navigate up/down when pressed. OK key 2 accepts on normal
release (`pressed=0`); cancel (`pressed=-1`) clears the pending hold without
accepting. A held OK queues one BACK after more than 550 ms, and its later
release does not also accept. Pass the same injected millisecond clock to button
and step calls; wraparound-safe elapsed-time arithmetic is used.

Build and run the standalone native tests from any working directory:

```powershell
cmake -S C:/path/to/crabit/apps/mobile/native/nanoui_sim -B C:/path/to/native-build -G Ninja -DBUILD_TESTING=ON
cmake --build C:/path/to/native-build
ctest --test-dir C:/path/to/native-build --output-on-failure
```
