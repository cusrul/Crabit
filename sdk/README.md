# Crabit App SDK v0.1

A small, trusted, source-level app SDK with Windows preview, a STM32 development
target and a BW16 development target. An app is one folder containing
`app.json`, `app.h` and any private headers; it is compiled into the firmware and shares the existing
NanoUI `AppManager`, `WindowManager`, input and clock.

> SDK v0.1 is a developer preview for UI apps, with read-only sensor and
> phone-data views on STM32. It is not a plugin loader, sandbox, store, wireless API, HID API or
> hardware-control layer.  App source is trusted native code with the same
> privileges as the firmware.
> App settings are not persistent in this preview. Experimental storage
> layouts are not part of this SDK and must not be installed using its tools.

## Quick start

From the repository root on Windows:

```powershell
python tools/crabit_sdk.py new build/my_app --template blank
python tools/crabit_sdk.py validate build/my_app
python tools/crabit_sdk.py preview build/my_app
python tools/crabit_sdk.py test sdk/examples/dashboard sdk/examples/dashboard/scenario.json
python tools/crabit_sdk.py build build/my_app --target stm32-watch
```

Create the parent directory first if needed. `new` creates a new folder and
never replaces an existing one. Use `--template dashboard` for the sensor
example, `--id` if the folder name is not a valid App ID, and `--title` to
set the display name. `test` validates the scene, builds the actual App's
preview, and fails unless the rendered BMP matches its pinned SHA-256. See
[the scenario contract](CONTRACT.md#11-preview-cli-contract).

Building does not open hardware. [Development deployment](../docs/guide/build-and-flash.md)
is a separate, explicitly requested operation; its BW16 UI check is not a
hardware test of the newly built SDK App.

For the opt-in, single-developer Linux host preview with a Flutter display, see
[Local interactive SDK preview](preview/LOCAL.md).
For the Windows Flutter prototype with local OpenCode and same-snapshot A7
builds, see [Local App Workshop](workshop/README.md).

### STM32 single-USB development bench

Use `build <app> --target stm32-watch` for the test watch already migrated to
the resident recovery layout. The `artifact.json` identifies the exact ELF,
App ID and embedded build ID. `flash <artifact>` checks it offline by default;
execution also requires the full ELF and resident BIN hashes, an independently
approved `--installed-layout-sha256` for pages 0–119 of the existing v1 image,
an exact device serial, an explicit CDC port or existing ROM DFU, and a new
evidence directory.
This path never migrates the device. See `flash --help` and the deployment
guide for hardware prerequisites.

#### Already-enrolled A7 watches

Use `build <app> --target stm32-watch-a7` for the A7 three-page layout.
The App manifest still declares `stm32-watch`. `flash <artifact>` validates
the A7 ELF offline. The older STM32 writers cannot install this artifact.

On Windows, an authorized write uses a watch **already in ROM DFU** and a
separately obtained enrollment pinned by its full SHA-256. The enrollment
binds the serial, ROM USB location, resident region, layout identity page and
CubeProgrammer executable. Do not generate it from the same read you are
trying to verify.

From normal CDC mode on compatible development firmware, use
`python tools/enter_stm32_dfu.py --enter --port COMx --serial <USB serial>`
before the A7 write. It asks the firmware to stop companion BLE normally and
requires a matching `OFF` reply before requesting ROM DFU. No reply or a
refusal stops the operation. For an already-installed older development image
that does not support this request, turn BLE off on the watch first and
explicitly pass `--legacy-unmanaged-ble` to the entry tool, or use the manual
ROM DFU entry. The write command below still requires the enrolled ROM device.

```powershell
python tools/crabit_sdk.py flash $artifact --execute --from-rom-dfu `
  --serial $serial --sha256 $elfHash --a7-enrollment $enrollment `
  --a7-enrollment-sha256 $enrollmentHash --output $newReceiptJsonl
```

The update erases commit page 8 and only the App pages occupied by the new
image (within pages 9–116). It leaves resident, identity, KV, Store and
Settings out of the write plan. There is no migration, automatic rollback,
reset, or retry. Keep a compatible, independently pinned recovery artifact.
If the run stops, keep its receipt; do not rerun it as a recovery procedure.
CDC return is not App or frame acceptance.

After deployment, `verify-app <artifact> --port COMx --serial <serial>` is a
separate Timer-style development probe. It checks the running build ID and a
fresh session, launches through the same entry as the menu item, sends fixed
NanoUI OK/BACK events, and requires visible updates and root restoration. It
does not test a physical button or navigating the menu, and is not a generic
test for static Apps. It does not flash or retry. The normal/product build
does not expose this probe.

A clean A7 whole-chip install (`build/a7-first-flash`) leaves page 117 blank
and has no enrollment record. It is still updatable: the workshop enters DFU
from the live app, and `crabit_sdk.py flash <artifact> --execute --a7-protocol
--serial <serial> --sha256 <hash> --output <new JSONL>` writes the App
partition without re-proving a pinned resident or identity page. That is
legitimate only because protocol 1 is compiled into the A7 application
itself; the write still checks the payload hash, the byte-exact App and commit
readbacks, and that Store/Settings did not change. Cold ROM-DFU writes and the
enrollment path keep the pinned resident and identity checks.

Root restoration checks the original root owner, single-page depth, and a
settled framebuffer. The separate `root_frame_matches_entry` flag (wire
`root.match`) compares pixels only; a clock or status update can change those
pixels without changing the root owner. Neither flag is a physical OLED readback.

See [pre-RC resource budgets](RESOURCE-BUDGETS.md) for static build limits,
development memory measurements and what remains untested.

### BW16 offline experience build

Run `python tools/crabit_sdk.py build <app> --target bw16-experience` with
the AmebaD/Arduino toolchain installed. The command also accepts App folders
outside the repository. See [Reflex](examples/reflex/README.md) for an App
that builds for both targets. Run BW16 builds serially from a short checkout
path without spaces. The Windows AmebaD tools can report an existing header
as missing when the staged sketch is nested under a long path.
For a non-default AmebaD installation, pass `--sdk <root>` and, if needed,
`--tools <ameba_d_tools-directory>` to the BW16 build. Use
`validate <app> --target bw16-experience` to precheck its public include subset
before running the toolchain.

The command produces a fresh `artifact.json` under `build/crabit-sdk/`.
Keep the main and extension images together: the receipt records their
relative paths and SHA-256 hashes, along with the split-build report and
staged-source manifest. `python tools/crabit_sdk.py flash <artifact.json>`
checks all four hashes, the image pair and its layout without opening a
device or requiring a flashloader. A build or offline inspection pass is not
hardware acceptance.

On an authorized development watch only, the SDK can delegate an explicit
write to the existing single-USB bridge. Obtain the approved hashes out of
band, check the target layout and have a compatible pinned rollback pair
before attempting it. `--retire-ota2` acknowledges that the operation erases
the OTA2 signature sector (no A/B fallback), then erases and replaces the
main and extension image sectors. The bridge writes neither boot nor the
protected storage region; a rollback is a separate guarded paired write.
The bridge also requires a matching managed BLE `OFF` reply before entry.
On an older development STM32 image, after turning BLE off on the watch,
use the explicit `--legacy-unmanaged-ble` option for the BW16 write. This is
never selected automatically, and does not bypass the bridge's admission
checks.

```powershell
python tools/crabit_sdk.py flash $artifact --execute --serial $usbSerial `
  --bw16-flashloader $loader --expect-loader-sha256 $loaderHash `
  --expect-main-sha256 $mainHash --expect-extension-sha256 $extensionHash `
  --retire-ota2 --receipt $newWriteReceipt
```

The SDK adapter has written and checksum-verified a Reflex pair on a
development watch; a separate short check confirmed system UI handover
and OLED restoration, not Reflex input or exit. The writer uses the
existing guarded 115200 path; it does not retry
or establish normal boot. Stop on failure and keep the receipt, even when
it contains only a start record. A successful write has `written: true`,
`normal_boot: "not_checked"` and `app_verified: false`; the original build
metadata still describes the offline build, not the write outcome.

## Layout

```text
sdk/
  include/crabit/sdk.h          public lifecycle/clock/redraw include
  include/crabit/sensors.h      read-only latest acceleration/pressure/temperature
  include/crabit/phone.h        read-only companion link and phone forecast (STM32/preview)
  app.schema.json               machine-readable app.json schema
  cmake/CrabitSdkApp.cmake      build-time manifest validation integration
  internal/                     shared firmware/preview App entry
  examples/timer/               portable UI example and app-folder reference
  examples/dashboard/           same-source sensor dashboard example
  preview/CMakeLists.txt        host project, target crabit_sdk_preview
  preview/host.h                deterministic Win32/BMP host port
  preview/sensor_fixture.h      deterministic host sensor fixture
  tests/                        host lifecycle and model tests
  CONTRACT.md                   normative v0.1 contract
  VALIDATION.md                 independent candidate validation checklist
```

## App folder

Required files:

```text
my_app/
  app.json
  app.h          # fixed v0.1 header name
```

`app.json`:

```json
{
  "schema_version": 1,
  "id": "my_app",
  "title": "My App",
  "header": "app.h"
}
```

- `schema_version` must be the integer `1` or `2`. Use
  [schema 2](CONTRACT.md) to declare API, target contracts, and capabilities.
- `id` must match `[a-z][a-z0-9_-]{0,47}`.
- `title` is optional tooling metadata.
- `header` is optional and, if present, must be `app.h` in v0.1.
- Schema 1 ignores extra members; schema 2 checks its declarations.

`app.h` must provide the shared inline factory:

```cpp
inline Application* crabitSdkCreateApp() {
    return new MyApp();
}
```

`MyApp` is a normal NanoUI `Application` in `APP_MODE_COOPERATIVE`.  The whole
app is header-only in v0.1: a dedicated entry compiles `app.h` on both
targets. Use quoted relative includes for private headers; extra `.cpp`
files are not compiled separately in v0.1.

Minimal app:

```cpp
#include "crabit/sdk.h"

class MyApp : public Application {
   public:
    const char* getAppName() override { return "MY_APP"; }
    Widget* buildUI() override {
        return new Container(new Text("HELLO", 8), 128, 64, 0, false, 0);
    }
};

inline Application* crabitSdkCreateApp() { return new MyApp(); }
```

## CLI

The local CLI provides preview, build, and offline firmware verification:

```powershell
python tools/crabit_sdk.py validate sdk/examples/timer
python tools/crabit_sdk.py preview sdk/examples/timer --headless build/timer.bmp
python tools/crabit_sdk.py build sdk/examples/timer --target stm32l432cb-swd
```

`validate` checks the manifest and entry file without invoking a compiler.
Direct SDK CMake builds use the same validator and require Python 3.8 or newer
(`-DPython3_EXECUTABLE=<path>` to select an interpreter). STM32 builds without
an SDK App do not need Python for manifest validation.
`preview` configures `sdk/preview` with Ninja/Release, builds target
`crabit_sdk_preview`, and opens a window unless `--headless <bmp>` is supplied.
With `--headless`, pass `--frames`, `--step-ms`, `--clock-ms` and repeatable
`--action EVENT[@MS]` to reproduce the same clock and input sequence.

`build` requires an explicit `--target`. Scripts that used the old implicit
SWD target should now pass `--target stm32l432cb-swd`; use `stm32-watch` for
the already-migrated single-USB bench.
The SWD build returns paths to the STM32 ELF and its `artifact.json` receipt.
Run `python tools/crabit_sdk.py flash <artifact.json>` to verify the ELF and its
hash offline. The JSON includes any overlaps with known fixed write regions.
For an ELF without a receipt, `python tools/crabit_sdk.py check-layout <file.elf>`
reports the same ranges and exits with status 2 when a known overlap is found.
An overlap blocks SDK writes before opening the programmer. An ELF that spans
both sides of the fixed Flash hole is also blocked for writing, even if its
audit is clean (`split_flash_offline_only: true`): programmer erase behavior
has not been verified for split images. A clean audit does not establish an
App storage area or prove that firmware upgrades preserve data.
Only the user may run a write: `--execute` together with `--probe <ST-LINK serial>`
uses STM32CubeProgrammer; use `--programmer <path>` if its CLI is not on PATH.
This programs the STM32 firmware, not a standalone App or BW16 image.

### Offline split-Flash trial

From the repository root, use a separate build directory. Omit the App
argument for the bare firmware, or use `sdk/examples/timer` in a different
build directory for the Timer variant. Keep the other hardware-profile flags
the same as the reference image you are comparing against.

```powershell
cmake -S firmware/stm32 -B build/layout-trial-dashboard -G Ninja -DCMAKE_BUILD_TYPE=MinSizeRel -DCRABIT_FLASH_LAYOUT_TRIAL=ON "-DCRABIT_SDK_APP_DIR=$PWD/sdk/examples/dashboard"
cmake --build build/layout-trial-dashboard --target crabit_st
python tools/crabit_sdk.py check-layout build/layout-trial-dashboard/crabit_st_layout_trial.elf
```

Do not program this trial or convert it into a flat BIN: a flat file would
fill the gap reserved for existing writes. The trial emits no SDK flash receipt.

### Evidence required before a split image can be written

[ST's STM32CubeProgrammer CLI documentation][cubeprog-cli] describes erase
before programming and verification of the downloaded data. It does not
establish that the exact programmer version and SWD options used here will
preserve the gap in this sparse ELF. `-v` alone is not that check.

For a future, explicitly approved test on a spare or recoverable board, keep
the original recovery image and a complete pre-test Flash dump. Record the
programmer version, connection and programming options, and test ELF SHA256.
Collect both dumps from the same board as raw 256 KiB files starting at
`0x08000000`; collect the post-write dump before booting the firmware, so
runtime writes cannot be mistaken for programmer changes. Dumps may contain
private data: keep them local and out of Git and release attachments. Do not
use a daily-use watch or populate its reserved pages to manufacture evidence.

```powershell
python tools/crabit_sdk.py check-readback build/layout-trial-dashboard/crabit_st_layout_trial.elf before.bin after.bin
```

The command reads files only. It compares all file-backed ELF bytes using
their physical addresses and checks every whole page not touched by those
bytes. It emits JSON, not the contents of the dumps:

| Exit | Result | What it means |
| --- | --- | --- |
| `0` | `pass` | The payload matches, untouched pages are unchanged, every reserved page was nonblank before, and every file-backed segment needed an update. |
| `1` | Input error | The files could not be read or are unsuitable for this comparison (for example, a short dump or an ELF overlapping reserved Flash). |
| `2` | `fail` | Payload mismatch or an unexpected change outside the touched pages. Stop the trial and keep the dumps and programmer log for diagnosis. |
| `3` | `inconclusive` | No mismatch was found, but a reserved page started blank or a segment already matched. Do not treat this as a pass. |

Use `verdict` for the overall result. `post_state` describes only the pages
touched by the ELF payload. Keep the report local too: it includes file paths
and hashes derived from the dumps. Even a pass describes
only the observed contents for that run, not which erase operations were
issued, power-loss behavior, or preservation across other upgrade paths. It
does not unlock SDK flashing or allocate App storage.

[cubeprog-cli]: https://dev.st.com/stm32cube-docs/prog/2.23.0/en/docs/markup/CubeProg_Command_Lines.html

Direct preview build:

```powershell
cmake -S sdk/preview -B build/sdk-preview -G Ninja `
  -DCMAKE_BUILD_TYPE=Release `
  -DCRABIT_SDK_APP_DIR=C:/absolute/path/to/my_app
cmake --build build/sdk-preview
build/sdk-preview/crabit_sdk_preview.exe
```

`CRABIT_SDK_APP_DIR` must be an absolute app folder and is validated before any
target is configured.  Without it, the preview uses `sdk/examples/timer`.

## Preview

```text
crabit_sdk_preview [--headless <bmp-path>] [options]

--frames <n>          frames to render (default 12)
--step-ms <n>         clock advance per frame (default 100)
--clock-ms <n>        initial deterministic clock (default 0)
--action <EVENT[@MS]> queue an input event; repeatable, comma lists allowed
                      events: UP DOWN LEFT RIGHT OK BACK OK_LONG
--expect-app-id <id>  refuse to run if the compiled App ID differs
```

The SDK CLI supplies the ID from the validated manifest, including for
headless tests:

```text
crabit_sdk_preview.exe --headless C:/absolute/path/preview.bmp --expect-app-id my_app
```

It launches the real factory, runs the real `AppManager`/`WindowManager`
lifecycle, writes a 128x64 24-bit BMP and prints one summary line.  Exit status
is `0` on success, `1` when the app cannot be created/rendered/saved, and `2`
for invalid arguments.

Headless actions are deterministic: the clock is set to `clock-ms + frame *
step-ms` before each tick, and actions whose timestamp is due are dispatched
before the frame is drawn.  An action scheduled after the last frame is an
error.  Window mode uses real Win32 keyboard input: arrows, Enter = OK,
Escape = BACK. The app starts automatically; BACK returns to the preview
launcher, and Enter on `OPEN SDK APP` starts a fresh instance. Headless output
captures the final page (`page=app` or `page=launcher`). `OK_LONG` injects the
raw NanoUI event for custom widget testing, not a default button action.

## Read-only sensors

`crabit/sensors.h` provides the first sensor slice:

- `latest(AccelerationSample*)` in m/s², with the existing driver axes and
  signs (physical orientation not yet verified for the SDK),
- `latest(PressureSample*)` in Pa,
- `latest(TemperatureSample*)` in °C.

Every result has its own `Valid`, `Stale`, `Fault`, `NoSample` or
`NotSupported` status.  `sampled_at_ms` is the driver's last successful source
timestamp; `age_ms` is its age at the call. `published_at_ms` is the enclosing
snapshot's tick, not its source freshness. Tick zero can be a valid sample;
use status and sequence to identify missing data. A stale value may stay
visible with an explicit `STALE` label, but it is never presented as fresh.

The API does not expose a gyro.  The product QMI8658 driver samples acceleration
only and leaves gyro fields at zero; do not synthesize angular rate.

On STM32 the SDK adapter copies the existing `StmSensorSnapshot`.  It never
starts I2C, changes sampling, changes a power path or subscribes.  The Windows
preview uses `sdk/preview/sensor_fixture.h` with the deterministic preview
clock.  See `sdk/examples/dashboard` for a same-source app and
`sdk/tests/sensor_model_tests.cpp` for valid/stale/fault/unsupported coverage.

## STM32 integration

The default STM32 build is unchanged unless the public cache option is set:

```powershell
cd firmware/stm32
cmake --preset MinSizeRel -B build/sdk-stm32 `
  -DCRABIT_SDK_APP_DIR=C:/absolute/path/to/my_app
cmake --build build/sdk-stm32 --target crabit_st
```

The validated app folder and `sdk/include` are added to the firmware target and
`CRABIT_SDK_APP=1` is defined.  `sdk/examples/timer` then appears as:

```text
Launcher > 开发工具 > SDK APP
```

No product menu entry, hardware path or default firmware byte is changed when
the option is empty.

## Resources and fonts

v0.1 uses one deterministic resource rule:

- Text is ASCII-only.  It uses NanoUI's built-in 5x7 font in both targets.
- Bitmaps are compiled-in `const uint8_t[]` data used with NanoUI `Image`.
- There is no runtime asset file loading and no app resource manifest.
- The preview links the same generated product font subset as STM32.

New Chinese strings would require regenerating the product font pool from the
firmware resource configuration, which is outside SDK v0.1.  Do not assume an
arbitrary Chinese character exists just because it renders in another editor.

## Limits

- Trusted native source; there is no security sandbox.
- No direct hardware access: sensors are read-only latest samples; there is no
  subscription, raw bus access, wireless, BLE, HID, flash, power, BOOT/GPIO/UART,
  OLED handover, STOP2 or other protected hardware service.
- One SDK app per firmware build; the launcher entry is fixed as `SDK APP`.
- Header-only registration; extra `.cpp` files in the app folder are not built.
- No product font regeneration, dynamic library, store or per-app persistence.
- Both targets use fixed-capacity NanoUI storage (`EmbeddedVector` has 16
  entries). The preview uses the host heap and does not validate the watch's
  byte-level RAM budget or hardware behavior.

See [CONTRACT.md](CONTRACT.md) for the normative details and
[VALIDATION.md](VALIDATION.md) for the independent validation checklist.
