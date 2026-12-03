# Crabit App SDK v0.1 contract

Status: developer preview.  Version: `CRABIT_SDK_VERSION_STRING "0.1.0"`.
The manifest has an opt-in schema 2 revision (section 2.1).  It is a contract
revision, not an SDK 1.0 release: the release label still requires every item in
[RELEASE-1.0.md](RELEASE-1.0.md), including both firmware targets.

This file is normative for app authors and for the CLI/build integration.  The
SDK is intentionally small: it reuses the existing NanoUI application model
instead of defining a second runtime.

## 1. Trust and scope

- An app folder contains trusted native C++ source compiled into the firmware.
- There is no plugin loading, filesystem discovery, signature check, process
  isolation or security sandbox.
- The preview and STM32 expose UI and read-only sensor and companion views.
  An app on those targets may include `crabit/sdk.h`, `crabit/sensors.h`,
  `crabit/phone.h` and NanoUI headers. It must not depend on
  product drivers directly, wireless/radio APIs, USB/HID, flash, AXP2101,
  power/BOOT/GPIO/UART, OLED handover, STOP2 or other protected hardware paths.
  The sensor view is a snapshot read, not a driver, subscription or bus API.
- The app shares the firmware's privileges. Review source before building it.
  In the firmware and preview, only the generated App entry compiles the
  selected `app.h`. The App directory is not on their include search path.
  Use quoted relative includes for App-private headers.

## 2. Folder and manifest

Required:

```text
<app>/
  app.json
  app.h
```

`app.h` is the fixed v0.1 header name.  Additional private headers are allowed
next to it and are included relative to `app.h`.

`app.json` fields:

| Field | Type | Required | Rule |
| --- | --- | --- | --- |
| `schema_version` | integer | yes | `1` (v0.1 semantics) or `2` (opt-in declarations); boolean `true` is not accepted |
| `id` | string | yes | `^[a-z][a-z0-9_-]{0,47}$` |
| `title` | string | no | tooling metadata; not the firmware menu label |
| `description` | string | no | tooling metadata |
| `header` | string | no | if present must be exactly `app.h` |

Unknown members are ignored in both schemas. The CLI and CMake configure use the
same Python validator (`tools/crabit_sdk_manifest.py`), and the BW16 builder
imports that module. An invalid App fails before compilation or any build output
is created.

Schema 1 is unchanged from v0.1: it declares no target, SDK API or capability,
so existing folders and examples keep building for every supported command and
target.

### 2.1 Opt-in schema 2

Schema 2 adds three declarations that are checked before a build or preview
starts; a write command only accepts an artifact produced by such a validated
build. It is opt-in; nothing in schema 1 is reinterpreted.

```json
{
  "schema_version": 2,
  "id": "timer",
  "title": "Timer",
  "sdk_api": "0.1",
  "targets": {
    "stm32-watch": "1",
    "bw16-experience": "1"
  },
  "requires": ["clock", "input", "ui"]
}
```

| Field | Type | Required | Rule |
| --- | --- | --- | --- |
| `sdk_api` | string | yes | `major.minor`, for example `0.1` |
| `targets` | object | yes | at least one known target; each value is that target's firmware contract version |
| `requires` | array | no | distinct capability names; default `[]` |

**SDK API version.** The App is written for `sdk_api`. This tree provides
`0.1`, matching `CRABIT_SDK_VERSION_MAJOR.MINOR` in `crabit/sdk.h`. The major
version must match and the App's minor version may not be newer than the SDK's.
The rule is deliberately the same one a future 1.x SDK applies to 1.x Apps; it
does not promise binary compatibility.

**Target firmware contract.** Each declared target maps to the firmware
contract version this build provides:

| Target | Contract | Capabilities the target provides |
| --- | --- | --- |
| `stm32-watch` | `1` | `clock`, `input`, `phone.read`, `sensors.read`, `ui` |
| `bw16-experience` | `1` | `clock`, `input`, `ui` |

The declared value must equal the provided contract exactly. A contract change
is a firmware-side break, so it needs a new token and an explicit App update;
there is no implicit fallback.

**Capabilities.** `requires` is the set the App needs on *every* declared
target. Declaring a target means the App can be built there, so an App that
needs `sensors.read` must not declare `bw16-experience`. Published capability
names:

| Capability | Meaning |
| --- | --- |
| `ui` | NanoUI widget subset and rendering |
| `input` | NanoUI input events delivered by the target port |
| `clock` | `crabit::sdk::nowMs()` monotonic milliseconds |
| `sensors.read` | `crabit/sensors.h` read-only latest samples |
| `phone.read` | `crabit/phone.h` read-only companion and phone forecast view |

The A7 storage API is optional at runtime and is not a manifest capability
token. Raw flash, wireless, USB/HID, power, BOOT/GPIO/UART, OLED
handover and STOP2 are not published capabilities. A manifest that requires one
is rejected as an unknown capability; it is never silently accepted as
"maybe later".

**A7 App storage.** [`crabit/storage.h`](include/crabit/storage.h) provides a
synchronous `load` and `save` on the UI task only (not from paint or interrupt
context). The enrolled STM32 A7 layout supports one opaque snapshot of up to
256 bytes, including an empty snapshot. Its owner is the linked App ID, not
a security sandbox. The two pages do not provide independent storage for
multiple Apps: a different ID gets `Foreign` and cannot replace the old
snapshot. Other layouts, BW16 and preview return `NotSupported`.

`NotFound` means there is no snapshot; `Invalid` rejects invalid arguments;
`Full` reports insufficient capacity or an oversized save; `Busy` reports a
competing Flash operation. `Corrupt` and `Io` report damage or I/O failure.
`Recovered` is a read-only success returning the valid peer of a degraded
slot. If `save` reports `Io` after commit, read again to determine the visible
snapshot; there is no implicit retry. Mapped hardware reads do not promise
recovery from uncorrectable Flash ECC. An A7 update preserves pages 118–119;
using the same App ID retains visibility, and the App is responsible for
versioning its snapshot contents.

**Rejection guarantees.** All of the following fail with a single clear error,
in `validate`, the preview configure, the STM32 configure, the SDK CLI `build`
and the BW16 builder, before compilation or output creation. A write command
cannot start from an App that failed here because no artifact exists for it:

- an unknown target name, an empty `targets` object, or a target the App does
  not declare for the requested build;
- a missing/unknown/duplicate capability, or a capability a declared target
  does not provide;
- a malformed, newer-minor or different-major `sdk_api`;
- a malformed or mismatched firmware contract token;
- schema 2 without `sdk_api` or `targets`.

The Windows preview is a host runtime, not a manifest target. It provides every
published capability (`clock`, `input`, `phone.read`, `sensors.read`, `ui`), so
it runs any schema 2 App whose declarations pass the structural checks; it does
not require the App to declare a host target.

**Migration from v0.1 (schema 1).** No migration is required. To opt in, keep
`app.h` and the factory unchanged and add `sdk_api`, `targets` and `requires` to
`app.json`. Keep `schema_version` at `1` if the App must remain buildable by
older tooling. A portable App declares both targets and only `clock`, `input`
and `ui`. A sensor or phone App declares only `stm32-watch` plus
`sensors.read`/`phone.read`. Schema 1 Apps that include a header a target does
not provide are still rejected by that target's build, as before.


## 3. Factory

`app.h` must define one shared inline factory:

```cpp
inline Application* crabitSdkCreateApp();
```

- It returns a newly allocated `Application` or `nullptr` on failure.
- Ownership transfers to the SDK entry; do not delete the returned object.
- `getAppName()` must return a non-empty name whose storage and contents
  remain valid for the lifetime of the App.
- It may be called more than once (menu re-entry), so do not assume a single
  process-wide instance.
- It must not depend on initialization from `main()` or a preview-only symbol.
- It must be safe under the embedded flags: C++17, no exceptions, no RTTI,
  `-fno-threadsafe-statics`, `-fno-use-cxa-atexit`.

The firmware launcher and the host preview both use this exact declaration.

## 4. Application mode and lifetime

Only `APP_MODE_COOPERATIVE` is supported in v0.1.  Do not return
`APP_MODE_FRAME`, `APP_MODE_EXCLUSIVE` or `APP_MODE_BACKGROUND`; both hosts
reject these modes before launch.

Callback order, for both firmware and preview:

1. `crabitSdkCreateApp()` allocates the app.
2. The shared SDK entry checks the factory result and asks `AppManager` to
   launch a cooperative foreground page. `AppManager` calls `onCreate()`.
3. `buildUI()` is called and the returned widget tree is pushed.
4. `onTick()` runs while the app is the top cooperative app.
5. BACK invokes the existing `AppManager` hook: `onDestroy()`, then the app is
   deleted.
6. Firmware/preview shutdown calls `AppManager::shutdown()`, which invokes
   `onDestroy()` for any remaining app before deleting it.

If the initial `buildUI()` returns `nullptr`, startup fails, `onDestroy()`
runs, and the launcher stays active. Do not navigate from startup callbacks
or their failure cleanup.

`buildUI()` may be called again when returning from a child page; keep durable
state in the `Application` object, not only in widgets.  `onSuspend()` and
`onResume()` are FRAME-app hooks and are not part of this contract.
`onMount()`, `onEvent()`, `onUpdate()` and `onRender()` are not used by a
cooperative SDK app.

Do not block inside `buildUI()`, `onTick()` or `onDestroy()`.  The UI loop calls
`onTick()` approximately every 16 ms on STM32 and every preview frame.

## 5. Time

Use:

```cpp
uint32_t now = crabit::sdk::nowMs();
```

`nowMs()` delegates to the existing NanoUI `hal_get_ticks()`.

- STM32: the existing HAL tick.
- Preview: Windows monotonic ticks in the window, or the deterministic test
  clock (`--clock-ms`, `--step-ms`) in headless mode.
- The value is a wrapping `uint32_t`; compute intervals with unsigned
  subtraction.
- Do not call a platform delay or sleep in UI callbacks.

## 6. Events and navigation

Use ordinary NanoUI widgets and `WindowManager` focus behavior.

- UP/DOWN/LEFT/RIGHT move focus.
- OK activates the focused `Button` (or the focused widget's event handler).
- BACK is handled by `AppManager`: it removes the top app and restores the
  previous page.  The root app cannot be removed with BACK.
- To leave from an app action, call `AppManager::exitCurrentApp()`; do not
  call `delete` on the app yourself.
- A cooperative app cannot use `requestExit()` as a self-removal mechanism in
  v0.1; `AppManager::tick()` only observes it for FRAME apps.

Delivered NanoUI events use the same dispatch on both targets. The preview
does not simulate the watch's physical button gestures or timing.

## 7. Rendering

- Display geometry is fixed at 128x64.
- Return a normal NanoUI widget tree from `buildUI()`.
- If `onTick()` changes text buffers or other borrowed data, call
  `crabit::sdk::requestRedraw()` only when the displayed value changes.
- Use `crabit::sdk::requestLayout()` only when measured widget sizes change.
  Rebuilding the widget tree is an app responsibility; v0.1 does not expose an
  automatic rebuild helper.
- Widgets may borrow app-owned `char` buffers.  Keep those buffers alive for the
  life of the app and do not mutate them from another thread.
- `Canvas` is supplied by the port; do not retain it beyond a callback.

## 8. Memory

- Allocations use the existing NanoUI pool on STM32 (`Widget`/`RenderObject`)
  and the FreeRTOS heap for the `Application` itself.
- Prefer fixed-size buffers and bounded structures.
- Both builds use the fixed-capacity NanoUI backend. Keep `EmbeddedVector`
  lists (including `Row`/`Column` children) within 16 entries. The host
  allocator does not reproduce the STM32 pool's byte budget.
- Avoid unbounded `std::vector`/`std::string` growth in UI callbacks.
- Do not spawn threads, timers or ISR work.
- A target OOM is fatal in the current product; host tests do not prove target
  memory safety.

## 9. Resources and fonts

v0.1 has one deterministic resource rule:

1. ASCII text uses NanoUI's built-in 5x7 font on both targets.
2. Images are compiled-in `const uint8_t[]` bitmaps passed to NanoUI `Image`.
3. There is no runtime file/resource loading, no app manifest asset list and no
   dynamic asset directory.
4. The preview links the same generated product font subset as the STM32
   firmware.

The product font pool is generated from strings visible in the existing
firmware and from an explicit `extra_text` list.  An arbitrary new Chinese
string may not be present in the pool even if a desktop font renders it.  Use
ASCII in v0.1; adding Chinese requires regenerating the product assets, which is
outside the SDK change scope.

## 10. Build integration

Preview:

```text
cmake -S sdk/preview -B <build> -G Ninja -DCMAKE_BUILD_TYPE=Release \
      -DCRABIT_SDK_APP_DIR=<absolute-app-dir>
cmake --build <build> --target crabit_sdk_preview
```

`CRABIT_SDK_APP_DIR` must be absolute.  Invalid/missing `app.json`, invalid
`schema_version`, invalid `id`, missing `app.h` or a non-`app.h` header causes a
configure error.  The executable is `crabit_sdk_preview` in the build root for
Ninja or the per-configuration directory for a multi-config generator.

Firmware:

```text
cd firmware/stm32
cmake --preset MinSizeRel -B <build> -DCRABIT_SDK_APP_DIR=<absolute-app-dir>
cmake --build <build> --target crabit_st
```

When the option is empty, neither `sdk/include` nor `CRABIT_SDK_APP` is added;
the default firmware tree and menu are unchanged.  When set, the launcher adds
one entry under `开发工具` labeled `SDK APP` and launches the factory.

Both configure paths run the same validator with their own selector: the
preview passes `PREVIEW` and the STM32 firmware passes `TARGET stm32-watch`.
A schema 2 App that declares a different target, an unavailable capability or
an incompatible version therefore fails at configure time, before any target is
compiled. `python tools/crabit_sdk.py validate <app> --target <name>` performs
the same target check without configuring a build.

## 11. Preview CLI contract

```text
crabit_sdk_preview [--headless <bmp-path>] \
  [--frames <n>] [--step-ms <n>] [--clock-ms <n>] \
  [--action <EVENT[@MS]> ...] [--expect-app-id <id>]
```

- `--headless <path>`: run the real app lifecycle for `--frames` frames, write
  a 128x64 24-bit BMP, print a summary, and exit.
- Defaults: 12 frames, 100 ms step, clock 0.
- Events: `UP DOWN LEFT RIGHT OK BACK OK_LONG` (`OK_LONG` is raw; ordinary
  buttons do not act on it).
- A comma list is accepted in one `--action`: `OK@100,DOWN@200`.
- Actions without `@MS` are due at the current headless clock start.
- An action scheduled after the last frame makes the run fail.
- `--expect-app-id <id>` requires the compiled in App ID to match exactly.
  A mismatch exits `2` before opening a window or writing a BMP.
- Exit codes: `0` success, `1` app/render/write failure, `2` invalid arguments.
- Summary line:

```text
crabit_sdk_preview app="TIMER" id="timer" frames=12 displayed=1 lit=1347 actions=0/0 page=app bmp="..."
```

The SDK CLI always passes the validated manifest ID for `preview` and `test`.
Direct preview use may omit the flag.

### SDK scenario file

`tools/crabit_sdk.py test <app-folder> <scenario.json>` accepts a UTF-8 JSON
object with integer `schema_version: 1`, integer `frames` (1–10000), and
`expected_bmp_sha256` (64 hexadecimal digits). Optional fields are integer
`step_ms` (1–3600000, default 100), integer `clock_ms` (unsigned 32-bit,
default 0), and `actions` (default `[]`). Each action has an `event` from
the preview event list and an unsigned 32-bit `at_ms`. Actions sort by
timestamp, retaining their listed order at the same timestamp. No action
may be later than `clock_ms + (frames - 1) * step_ms`, which itself must
fit in 32 bits. Duplicate JSON keys and invalid types are rejected; unknown
members are ignored. The command fails on an exact BMP digest mismatch.
The [dashboard example](examples/dashboard/scenario.json) is a runnable fixture.

`tools/crabit_sdk.py new <new-folder> --template <blank|dashboard>` creates
starter sources and refuses any existing destination. Optional `--id` and
`--title` are validated by the App manifest rules.

## 12. Versioning

Three version numbers are deliberately separate:

| Version | Current value | Meaning |
| --- | --- | --- |
| SDK API | `0.1` | source-level App API; schema 2 `sdk_api` must be compatible with it |
| manifest schema | `1` (default), `2` (opt-in) | which `app.json` fields and declarations are interpreted |
| target firmware contract | `stm32-watch`: `1`, `bw16-experience`: `1` | firmware-side contract for a declared target; exact match |

- `CRABIT_SDK_VERSION_MAJOR/MINOR/PATCH` and `CRABIT_SDK_VERSION_STRING` are
  available to apps. Schema 2's `sdk_api` uses that major and minor.
- A schema 2 App may target an older minor or the same minor. A newer minor or
  a different major is rejected, not downgraded.
- Adding fields to `app.json` is compatible when unknown fields are ignored.
  That is why schema 1 folders stay valid and why schema 1 remains the default
  written by `new`.
- Removing or reinterpreting a schema 2 field, changing the `app.h` name, factory
  name, cooperative lifetime or resource rule requires a new SDK major/minor
  contract and matching CLI changes.
- Schema 2 does not change the SDK version macros and does not by itself satisfy
  the [RELEASE-1.0.md](RELEASE-1.0.md) criteria.

## 13. Read-only sensor view

`crabit/sensors.h` is the first sensor slice.  It exposes only the latest
published sample for acceleration, pressure and temperature:

```cpp
crabit::sdk::sensors::AccelerationSample acceleration;
if (crabit::sdk::sensors::latest(&acceleration) ==
    crabit::sdk::sensors::Status::Valid) {
    // acceleration.x/y/z are in m/s^2.
}
```

- Acceleration is m/s² using the existing QMI8658 driver axes and signs;
  physical axis orientation has not been verified for the SDK. Pressure is
  Pa; temperature is °C.
- Each typed result carries its own `Valid`, `Stale`, `Fault`, `NoSample` or
  `NotSupported` status.  `sampled_at_ms` and `age_ms` describe that source.
  `published_at_ms` is the enclosing snapshot's tick, which can be captured at
  cycle start; do not use it for source freshness. Tick zero is a valid sample
  time, not a missing-data marker; use status and sequence instead.
- STM32 provides these sources in the product profile but cannot distinguish
  absent hardware from initial read failure through this API. Both remain
  `NoSample` until a sample is observed. A contended copy may reuse the last
  complete snapshot; its age still advances.
- Stale values may be retained and shown with an explicit stale state; they
  must not be presented as current.  Fault/no-sample/unsupported samples may
  not be filled with plausible values.
- There is no gyro/angular-rate API in v0.1.  The product QMI8658 driver samples
  acceleration only and leaves gyro fields at zero.
- The call is synchronous, non-blocking and best-effort.  It never starts I2C,
  changes sampling or a power path, and holds no subscription.  Apps must not
  block or poll faster than the UI loop requires.
- STM32 copies the existing sensor snapshot.  The Windows preview supplies the
  deterministic fixture in `sdk/preview/sensor_fixture.h`.  Host results do not
  prove on-watch sensor timing or availability.
