# Reflex example

A portable Crabit SDK v0.1 reaction mini-game.  It uses only the published
`crabit/sdk.h` and ordinary NanoUI widgets (`Container`, `Column`, `Row`,
`Text`, `Button`, `Spacer`, `SizedBox`).

```text
reflex/
  app.json            manifest: schema_version 1, id reflex, header app.h
  app.h               factory, cooperative Application, NanoUI widget UI
  reflex_model.h      UI-independent deterministic game state machine
  scenario.json       pinned headless run: start + hit
  scenario-exit.json  pinned headless run: start + hit + BACK
```

## Game

- OK on the action button starts a round (`READY` -> `WAIT`).
- After the target delay the status changes to `NOW!`; press OK as quickly as
  possible (`HIT!`).
- Pressing before `NOW!` shows `EARLY`; a later OK starts another round.
- On a hit the status shows the reaction in milliseconds and the lower row keeps
  `LAST` and `BEST`.
- BACK is handled by the existing `AppManager` hook: it destroys the App and
  restores the launcher/root page.

The target becomes visible on the first `onTick()` at or after the scheduled
instant, and the reaction is measured from that displayed tick.  Tick latency is
therefore not counted as reaction time.

## Determinism

Round delays come from a fixed sequence (600, 900, 450, 1200, 750, 1050 ms),
not a random source.  State lives in the `Application` object and is rebuilt
into the widget tree by `buildUI()`, so the headless clock and input replay
produce the same bitmap on every run.

## Preview and regression

```powershell
python tools/crabit_sdk.py preview sdk/examples/reflex --headless build/reflex.bmp
python tools/crabit_sdk.py test sdk/examples/reflex sdk/examples/reflex/scenario.json
python tools/crabit_sdk.py test sdk/examples/reflex sdk/examples/reflex/scenario-exit.json
```

Direct preview build with a distinct directory:

```powershell
cmake -S sdk/preview -B build/sdk-reflex -G Ninja -DCMAKE_BUILD_TYPE=Release `
  -DCRABIT_SDK_APP_DIR="$PWD/sdk/examples/reflex"
cmake --build build/sdk-reflex
build/sdk-reflex/crabit_sdk_preview.exe --headless build/reflex.bmp `
  --expect-app-id reflex --frames 9 --step-ms 100 --clock-ms 0 `
  --action "OK@100,OK@800"
```

`scenario.json` pins the final `RESULT` frame after OK starts round one and OK
scores the 600 ms target.  `scenario-exit.json` presses BACK after the result
and pins the restored launcher page.  `sdk/tests/reflex_model_tests.cpp`
additionally covers the state machine, wrapping clock, text formatting, and the
real `AppManager`/`WindowManager` lifecycle (App as page two, a visible OK state
change, and BACK restoring the root page).

## STM32

```powershell
python tools/crabit_sdk.py build sdk/examples/reflex --target stm32-watch
```

The STM32 menu entry is `开发工具 > SDK APP`. This command does not open a
device. The Timer-specific `verify-app` probe is not a Reflex test: it expects
repeated autonomous updates, while Reflex waits for a player's next action.

## BW16 offline build

```powershell
python tools/crabit_sdk.py build sdk/examples/reflex --target bw16-experience
```

The CLI creates a fresh output directory under `build/crabit-sdk/`; the build
path must not contain spaces. Run BW16/Arduino builds serially. The builder
stages the same App headers as the preview in a copy of the sketch. This profile adds an
`SDK APP` entry to the existing BW16 launcher. Build reports do not authorize
writing the image or prove that the game ran on the watch. Keep the main and
extension images from the same report together; equal sizes do not make
extensions interchangeable.

The CLI prints the path to `artifact.json`, which pins both image hashes and
the hashes of `report.json` and `sketch-inputs.json`. File paths in the receipt
are relative to its directory. Use [SDK `flash`](../../README.md#bw16-offline-experience-build)
for offline inspection or a separate authorized development write.
A verified write does not establish that Reflex started or handled input.

## Limits

- Preview runs on Windows. Preview and build results are not watch acceptance.
- ASCII-only text, using NanoUI's built-in 5x7 font on both targets.
- One SDK App per firmware build; no persistence, sensors, hardware or wireless
  access, and no separately compiled `.cpp` files in the app folder.
- The fixed delay sequence is a demo choice, not a claim of randomness or
  product game balance.
