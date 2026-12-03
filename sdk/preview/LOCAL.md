# Local interactive SDK preview

This is a single-developer prototype for **trusted** App source. It does not
run the firmware ELF or use a real watch. Build the same SDK App source against
NanoUI's native host port, then relay its OLED frames and input to Flutter.
The existing desktop and 3D previews are unchanged.

From the repository root on Linux (add an absolute `CRABIT_SDK_APP_DIR` to
the CMake command to select a different SDK App folder):

```sh
cmake -S sdk/preview -B build/sdk-preview-linux -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build/sdk-preview-linux --target crabit_sdk_preview
python3 sdk/tests/preview_stream_test.py build/sdk-preview-linux/crabit_sdk_preview
```

On Linux with Dart installed:

```sh
dart sdk/preview/local_bridge.dart "$(pwd)/build/sdk-preview-linux/crabit_sdk_preview"
```

For a Windows Flutter client and a Linux preview executable built in WSL,
run the bridge on Windows. Replace the distribution and path as needed:

```powershell
dart sdk/preview/local_bridge.dart wsl.exe -d Ubuntu-22.04 -- /path/in/wsl/crabit_sdk_preview
```

In a second terminal start the Windows app with the prototype enabled:

```powershell
cd apps/mobile
flutter run -d windows --dart-define=CRABIT_LOCAL_SDK_PREVIEW=true
```

Open **设备 → SDK 试玩**, then press **OK** and **BACK**. This prototype
uses its own simple OLED panel and virtual buttons; it does not alter the
existing 3D watch viewport. Stop the bridge with Ctrl+C. The bridge binds
only `127.0.0.1` and accepts one connection at a time. Do not expose it on a
public or shared interface. Use `sdk/tests/local_bridge_smoke.dart` with the
same preview command to test the bridge without Flutter (stop an existing
bridge first).

## Bridge contract

- The host `--stream` mode emits one 1 KiB frame at startup. Every
  newline-terminated event or `TICK` produces one frame; stdin EOF ends the
  process. Time advances using a monotonic clock.
- A frame is 128×64, top-to-bottom, row-major, with the left pixel in the
  high bit of each byte. Stdout is reserved for frames.
- The bridge requests updates up to about 60 Hz, with at most one request
  in flight. `/preview` sends only changed binary frames. It accepts
  the text messages `UP`, `DOWN`, `LEFT`, `RIGHT`, `OK`, `BACK`, `OK_LONG`.
  These are logical NanoUI events, not physical press/release pairs.
  If eight events are already waiting, further presses are dropped without
  disconnecting the preview.
