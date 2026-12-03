# Independent SDK candidate validation

Use this checklist on a pinned candidate from a clean Windows environment.
It does not authorize device writes, release publication or changes to board
timing. [RELEASE-1.0.md](RELEASE-1.0.md) defines pass criteria;
[RESOURCE-BUDGETS.md](RESOURCE-BUDGETS.md) lists the current pre-RC limits.

The public snapshot does not include internal bench automation or review
export tools. The logical-key sessions, No-App BLE and interrupt-stack checks,
and review export below describe prior validation and are not runnable from
this checkout. Use [the container workflow](container/README.md) and the
portable checks in §2 to verify public builds.

## 1. Record what is being tested

Record the source commit and checkout status, Windows version, Python, CMake,
Ninja, host C++ and ARM compiler versions, Arduino CLI/core/profile versions,
and board revision if hardware will be used. Keep output outside the checkout
for the test App; evidence goes in a fresh local directory. Do not publish
local machine paths, physical device serials or build logs wholesale.

The local development checks used Windows 11 build 26200, Python 3.13.5,
CMake 3.30.2, Ninja 1.12.1, desktop GCC 14.2.0, GNU Arm Embedded 10.3.1,
and Arduino CLI 1.4.0 with AmebaD 3.1.9. This is a tested toolchain set,
not a 1.0 support matrix or an independent clean-machine result.

## 2. Build from an external App directory without hardware

Set `$repo` to a short absolute checkout path without spaces for the current
BW16 tooling, and use an empty external working directory. For a local export,
copy only the files listed in `included.json` from `source` to a short path
and verify each hash before building; do not package a previously used build
workspace. The generated preview and
artifacts belong to the build workspace, not the App folder.

```powershell
$sdk = Join-Path $repo tools/crabit_sdk.py
python $sdk new ./hello --template blank
python $sdk validate ./hello
Copy-Item -Recurse (Join-Path $repo sdk/examples/reflex) ./reflex
python $sdk validate ./reflex
python $sdk test ./reflex ./reflex/scenario.json
python $sdk test ./reflex ./reflex/scenario-exit.json
python $sdk build ./reflex --target stm32-watch
python $sdk build ./reflex --target bw16-experience
```

Run the builds serially. Save each JSON result and associated logs; stop on
the first failure rather than changing source or a machine path mid-run.
Repeat `new ./hello` and check that it fails without modifying the App.
On a copy using a [versioned manifest](CONTRACT.md), check that an
undeclared target, unknown required capability and incompatible firmware
contract each fail before invoking a compiler. The two Reflex scenarios must
verify the final in-game and restored-root frames, not only process exit.

Recompute full SHA-256 for the STM32 ELF and both BW16 images; for BW16 also
check the report and staged-source manifest hashes. Check the reported
target, App ID, load range and static margins. Keep BW16 main/extension files
from the same receipt together even if another pair has the same sizes.
Run `python $sdk flash <artifact.json>` without `--execute` on each receipt.
For BW16, the SDK checks the paired images and layout offline without a
device or flashloader. An offline receipt is not a write or a runtime receipt.

## 3. Separate hardware results

For the authorized, already-migrated STM32 bench, follow the
[development deployment guide](../docs/guide/build-and-flash.md). Report
write and readback, return of the system, and SDK App lifecycle separately.
Use Timer and Dashboard for the development probe; the probe is not a
physical-input test and is not designed for Reflex. Physical menu/input,
cold boot, no-App system regression, and STOP2 need their own evidence.

### STM32 menu session without button presses

On an `AppOffsetBench` image built with `CRABIT_SDK_CDC_INPUT=ON` and the
owner-tagged menu trace, first check the pinned Timer image and device. The
normal boot root is the clock, not the launcher. From the clock use:

```powershell
python tools/crabit_debug.py verify-menu --serial <serial> --output <new-directory> `
  --seconds 25 --prove-normal-mode --execute --timer --app-key-index 8 --key-interval-ms 900 `
  --keys DOWN OK DOWN DOWN DOWN OK DOWN DOWN OK OK OK BACK BACK BACK
```

The entry index is zero-based. The route is Clock → Launcher → Developer Tools
→ Timer; the last BACK returns to Clock. Only the normal root can wake under
the existing admission rules. The menu session is
exclusive with the BW16 and legacy UI diagnostics, lasts at most 30 seconds,
and has one pending key slot. A live BW16 panel owner cancels it before keys
can reach the hidden STM32 menu. An acknowledged key expires after 250 ms if
not consumed. Timer mode checks the owner and depth of each key before sending
another, increasing frame diversity while running, a stable paused frame, and
a new clock-owned frame after the last key. The clock's pixels need not match
its earlier frame. Require no history gaps and `end_reply=ENDED`. Stop on
failure; do not substitute a reset or retry.

Record `input_source=usb_cdc_logical_keys`, `menu_path_verified` and
`frame_proof=timer_frames_and_clock_owner`, with the device serial and pinned
deployment receipt. A generic, depth-only menu result or a trace from older
firmware is not Timer evidence. This does not prove a physical key press or
replace the Dashboard sensor check.

For the Reflex bench image with the `REFLEX` owner tag, use the same keys
and timing with `--reflex` instead of `--timer`. Pin the Reflex deployment
receipt instead of Timer's. The verifier requires the Reflex owner at entry
and on both in-App OK presses, newly rendered Reflex frame digests after each
press, and a clock-owned frame after the last BACK. Record
`frame_proof=reflex_frames_and_clock_owner`. This proves a visual response to
USB logical input, not a particular score or a physical button press.

### BW16 sessions

Do not use a previous Hopper or system UI result for the BW16 SDK App.
One development run verified a guarded Reflex write and a separate
system UI handover; this is not App runtime acceptance. An accepted run
must pin the actual pair, use the [BW16 deployment procedure](README.md#bw16-offline-experience-build)
and prove the selected SDK App's identity, an input-driven frame change, exit
and ownership return in the same session. The development route below uses
USB CDC logical keys; the physical route is a separate hardware regression.
Startup
failure recovery needs its own safe exercise. A8 accepts the same-source
Dashboard desktop replay of update, disconnect and expiry. Label the report
desktop-only; it does not prove sync from a phone.

### BW16 physical session

Use an external Reflex copy with a unique short ASCII label on the App
screen for that build. Record the source hash, label and paired build receipt;
check the label is present in the packed image. A known label links visual
evidence to a build; it does not prove the App was interactive.

1. Record the exact USB identity, pair/loader pins, layout and compatible
   rollback pair before any write. Retain the guarded writer receipt.
2. From the STM32 system menu, open `BW16 应用`, wait for the native launcher,
   then open `SDK APP`. Record the on-screen label and whether the normal UI
   handover completed. Existing read-only CDC history can corroborate handover;
   `verify-ui` is a separate short session and does not enter Reflex.
3. Film a physical OK press starting a round and another changing its result.
   Record BACK returning to the BW16 launcher, then use the existing UP+DOWN
   escape to return to STM32. Record display and input working again and
   distinguish any directly measured power state from an inferred power-off.
4. Record any missing/rejected/failed stage explicitly. Stop on failure. Do not
   force a failed start by damaging Flash, editing timing or disconnecting power.

### BW16 development session without button presses

An STM32 `AppOffsetBench` build can opt in to `CRABIT_SDK_CDC_INPUT`; it is off
by default. From the authorized watch in proven normal mode,
`tools/crabit_debug.py exercise-bw16 --serial <serial> --output <new-directory>
--prove-normal-mode --execute --keys <key> [<key> ...]` queues up to 16
`UP`, `DOWN`, `OK`, or `BACK` logical presses after a fresh, correlated UI claim.
Use the actual launcher order for the pinned BW16 image. The bench uses the
existing input frames and returns ownership automatically. It does not
simulate a GPIO hold, use USB HID, or provide a UART passthrough.
The session expires 30 seconds after the UI task takes the request, and the
display is held for at most 20 seconds after the confirmed claim.
For Reflex, `--key-interval-ms 900` gives the first round's target time to
appear before the second in-App OK. This changes host pacing only.

The command reports CDC queue acceptance and STM32 UI restoration, not UART
delivery, App input or exit. An unconsumed key expires after 250 ms. Record
the build's OLED marker, the changed App display, and the
return to the BW16 launcher separately if those frames can be observed.
Label this as software input, not as physical button, physical escape, or
board-side failure recovery evidence.

#### Frame evidence (opt-in, SDK App images only)

A `--sdk-app` BW16 build also defines `CRABIT_BW16_UI_FRAME_TRACE`. After each
flushed OLED frame it reports a 32-bit FNV-1a digest of the 1024-byte panel
buffer as `UI_FRAME <8 hex>` on the existing diagnostic topic, at most once per
200 ms and only when the frame changed. Ordinary product images do not compile
this path. The STM32 records it as `UI_FRAME` with the digest in `b`, and the
text is never logged.

For A9 development measurements, add `--sdk-memory-probe` to the split
builder's `--sdk-app` invocation and enable `CRABIT_DIAG_HISTORY` on STM32.
The probe reports the shared FreeRTOS heap and the BW16 main and UART task
stack watermarks in bytes. These are cumulative since BW16 boot, not
per-App allocations or STM32 interrupt-stack measurements. The reports show
unavailable readings as `null`, not zero. Samples do not carry a request ID;
retain each capture and its frame/restore history separately rather than
attributing the probe's session `0` values to a specific App.
The host continues draining STM32 history between logical key presses.
A sequence gap still stops the run; preserve the last read and first
available sequence numbers rather than counting the partial run as evidence.

`exercise-bw16 ... --require-frame-change` then fails closed unless the session
produced at least three distinct digests **and** the last digest matches a frame
already rendered earlier in the same session. That is what an App exit looks
like from outside: the panel returns to a screen it showed before (the
launcher), rather than staying on the App's last picture or going blank. It
proves rendered output changed after injected keys; it does not prove which
widget drew, that a physical button was pressed, or that the App's internal
state matches the pixels.

### No-App BLE and STM32 interrupt-stack checks

The development-only STM32 `AppOffsetBench` variant uses
`CRABIT_SDK_CDC_INPUT=ON`, `CRABIT_MSP_PROBE=ON` and
`CRABIT_DEBUG_STAY_AWAKE=ON`, with no SDK App and bench IWDG off.
It keeps the screen awake for this test; use a separate STOP2 run for
deep-sleep evidence. Keep the installed BW16 main/extension pair pinned.

1. Use `tools/crabit_ble_menu.py start` with the registered USB serial and a
   fresh evidence directory. It navigates the ordinary BLE Link menu, not a
   replacement for BLE admission. It uses USB CDC logical keys, not physical keys.
2. Run `tools/bw16_ble_probe.py --no-write` for advertisement, connection,
   GATT discovery and subscription. Run `--app-smoke` separately if the
   operator has the configured credential and a secure interactive terminal.
   Its authenticated echo proves the local BW16 BLE path, not phone sync.
3. Use `tools/crabit_ble_menu.py stop` to verify off and return to Clock;
   then run `tools/bw16_ble_probe.py --expect-absent`. An absent scan is
   evidence for that scan window only.
4. Use `tools/crabit_msp_probe.py --prove-normal-mode` with the registered
   serial and a fresh output directory. The watermark reflects overwrites
   since paint; it does not measure earlier startup or an exact peak.
   Zero untouched bytes means the probe reached its measurement floor.

Capture each phase separately and stop on failure; do not automatically
retry, reset or power-cycle. See each tool's `--help` for arguments.

## Known blockers for SDK 1.0

- **A6:** The BW16 logical-key success path and the host-side failure rehearsal
  are distinct results. No safe board-side startup-failure or readiness-timeout
  rehearsal has been verified. Do not force either by damaging an image,
  bypassing admission, or changing power/BOOT/UART/OLED timing.
- **A7:** This preview has no persistent App settings. The isolated
  three-page STM32 layout limits the App to 221,184 B (pages 9–116).
  The audited offline update leaves 7,240 B free (6,144 B after erase-page
  rounding); rollback leaves 16,944 B (16,384 B after rounding). The 12 KiB
  Flash floor is waived only for A7, not for ordinary v1 STM32 builds;
  BW16 and all RAM/stack limits are unchanged. The pair is not deployable.
  ECC behavior after interrupted writes, readback after reset, upgrade/rollback
  retention and Store/Settings isolation remain unverified on hardware.
- **A9/A10:** Compare the pinned device evidence against the
  [resource baseline](RESOURCE-BUDGETS.md). A fresh checkout on the same PC or
  a local copy of CI steps is not independent clean-machine reproduction
  or a remote CI result.

## 4. Hand off a reviewable candidate

For each A1–A10 item record `pass`, `fail`, `not tested`, or `partial`,
with a reference to a raw receipt and the tested source/artifact identity.
Attach build/toolchain manifests, test counts, known limitations and the
verified rollback route. Confirm licensing and release readiness and
[third-party notices](../THIRD_PARTY_NOTICES.md). Review export is local
only; include SDK files by the explicit allowlist, not by a broad Git add.
From a clean checkout of the integrated candidate commit, run
`python tools/prepare_public_candidate.py build/<new-review-dir> --source-sha <full-commit-sha> --require-sdk`.
This refuses dirty checkouts, a SHA that is not the current HEAD, history
replacement objects and missing known SDK inputs. Rebuild the resulting review
copy and resolve audit findings separately. The review copy is auxiliary and is
not interchangeable with a packaging candidate.
No files, images or version tags are published as part of this checklist.
