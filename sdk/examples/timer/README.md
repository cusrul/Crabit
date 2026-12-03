# Timer example

The reference app folder for Crabit SDK v0.1.

```text
timer/
  app.json       manifest: schema_version 1, id timer, header app.h
  app.h          factory, cooperative Application, NanoUI widget UI
  timer_model.h  UI-independent timer state machine
```

## Controls

- `RUN/PAUSE` button (or OK while focused): start/resume or pause.
- `RESET` button (DOWN then OK): stop and clear to `00:00.0`.
- BACK: return to the launcher through the existing `AppManager` hook.

The elapsed display updates in tenths through `crabit::sdk::nowMs()` and
`crabit::sdk::requestRedraw()`.  State lives in the `Application` object, so a
future child-page return can rebuild the widget tree without losing the timer.

## Preview

```powershell
python tools/crabit_sdk.py preview sdk/examples/timer --headless build/timer.bmp
```

Direct deterministic run with actions:

```powershell
cmake -S sdk/preview -B build/sdk-preview -G Ninja -DCMAKE_BUILD_TYPE=Release `
  -DCRABIT_SDK_APP_DIR="$PWD/sdk/examples/timer"
cmake --build build/sdk-preview
build/sdk-preview/crabit_sdk_preview.exe --headless build/timer-actions.bmp `
  --clock-ms 5000 --frames 8 --step-ms 250 `
  --action "OK@5250,OK@5500" --action "DOWN@5750" --action "OK@6000"
```

`OK@5250` starts the timer, `OK@5500` pauses, `DOWN@5750` moves focus to RESET,
and `OK@6000` resets.  The BMP is a normal 128x64 24-bit image.

## STM32

```powershell
cd firmware/stm32
cmake --preset MinSizeRel -B build/sdk-stm32 `
  -DCRABIT_SDK_APP_DIR="$PWD/../../sdk/examples/timer"
cmake --build build/sdk-stm32 --target crabit_st
```

The app appears at `开发工具 > SDK APP` in the launcher.  Only the user flashes
and validates the watch; host preview success is not hardware acceptance.

## Why ASCII

`TIMER`, `IDLE`, `RUN`, `PAUSE`, `RUN/PAUSE` and `RESET` use NanoUI's built-in
ASCII font.  The product font pool is generated from existing firmware strings;
arbitrary new Chinese text would need that pool regenerated and verified on both
targets.  That is intentionally outside SDK v0.1.
