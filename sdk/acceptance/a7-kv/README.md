# A7 KV acceptance App

An offline-only, non-deployable acceptance App for the public SDK storage
interface in [`sdk/include/crabit/storage.h`](../../include/crabit/storage.h).
It is intentionally not under `sdk/examples`, is not a release/default target,
and is not a template for product data.  It must be built only by the A7
offline profile that defines `CRABIT_SDK_KV_ADAPTER_PROBE` and reserves KV pages
118–119. The internal architecture record is not part of the public snapshot.

```text
a7-kv/
  app.json          schema 1, id a7_kv, header app.h
  app.h             NanoUI App + required crabitSdkCreateApp factory
  kv_probe_model.h  UI-independent, host-testable load/save model
  README.md         controls, expected screens, host-test interface
```

The App includes only `crabit/sdk.h`, `crabit/storage.h` and this folder's
private header.  It does not include `flash_store.h`, `app_kv_snapshot.h`, a
driver, or any raw Flash/hardware path.  Text is ASCII and uses the built-in
5x7 font.

## Offline build

From `firmware/stm32`, configure the `A7OfflineUpdate` preset in a new build
directory. Set `CRABIT_SDK_APP_DIR` to the absolute fixture path and set
`CRABIT_A7_OFFLINE_BUILD_ID` and `CRABIT_SDK_VERIFY_BUILD_ID` to the same new
32-digit lowercase hexadecimal ID. Build target `crabit_st`, then run
`tools/inspect_stm32_a7_offline.py` on the emitted `crabit_st_a7_update.elf`
with `--role update --build-id <id>` from the repository root. The audit
must report a fit and rejection by the existing deployment paths.

## Screen

```text
A7 KV                              VALID A
LOAD VALID A
SZ 256 A SUM A35D
[  SAVE B  ] [ TRY 257 ]
SAVED A OK                    BACK
```

- The upper-right box is the compact load state: `MISSING`, `EMPTY`,
  `VALID x`, `STALE x`, `UNKNOWN` or `ERROR`.
- `LOAD ...` is the full startup/reload status.  A failed load shows the public
  `storage::Result`: for example `LOAD ERR IO`, `LOAD ERR BUSY`,
  `LOAD ERR NOTSUP`.
- `SZ ...` shows the loaded size, recognized pattern and a 16-bit folded
  FNV-1a checksum (32-bit FNV-1a XOR-folded).  With this revision's pattern
  bytes, pattern A is `A35D` and pattern B is `C015`.  `SZ 0 EMPTY` and `SZ --`
  distinguish an empty committed snapshot from a failed read.
- The left button always names the next explicit save pattern (`SAVE A` or
  `SAVE B`).  The right button is the fixed over-quota probe.
- `BACK` is not a widget.  The existing `AppManager` handles BACK, calls
  `onDestroy()` and restores the launcher.  There is no custom exit path.

Use the existing NanoUI focus behaviour: UP/DOWN/LEFT/RIGHT move between the
two buttons, OK activates the focused button, and BACK exits.  The host preview
focuses the first button on entry; on the watch, use the directional keys.

## Controls and expected behaviour

| Action | Public calls | Expected screen |
| --- | --- | --- |
| Create/open | one `storage::load` | `IDLE - NO WRITE`; `LOAD MISSING` when no snapshot exists |
| Press `SAVE A` / `SAVE B` | one `storage::save(..., 256)` then one `load` | `LOAD VALID x`, `SZ 256 x SUM ...`, `SAVED x OK` |
| Press `TRY 257` after a verified save | one `storage::save(..., 257)` then one `load` | `257 FULL KEPT x`; size, pattern and checksum unchanged |
| BACK | none | normal launcher; App destroyed |
| Open again | one `storage::load` | previously saved `LOAD VALID x` with the same checksum |

`SAVED x OK` requires both a successful save and a non-degraded readback
matching all 256 bytes. If the public save reports `Io` but the
readback matches, the App shows `SAVE IO RB x` (the documented ambiguous commit
resolved by reading again).  A missing/mismatched readback shows
`SAVE x NO RB` or `SAVE ERR <result>` and does not claim success.

The over-quota button always calls the real public `save` with `257`, not a
local size check. `257 FULL KEPT x` requires a known baseline, `Full` from
the adapter and byte-identical, non-degraded readback. `257 FULL CHANGED`,
`257 ACCEPTED` and `257 FULL NO RB` do not pass this check. Other save
failures are reported as `257 ERR <result>`, not as an accepted write.

Startup performs exactly one load.  There is no `onTick()` and no write in any
constructor, `onCreate()`, `buildUI()` or `onDestroy()`.  Writes happen only in
the two button handlers.

## Host-test interface

`kv_probe_model.h` is the testable split.  It depends only on the public
`storage::Result` type and standard headers, not on NanoUI or the adapter.

```cpp
using crabit::sdk::acceptance::KvProbeModel;

KvProbeModel model;
model.bind(&fake_load, &fake_save); // same signatures as storage::load/save
model.start();                      // exactly one load, zero saves

model.saveNext();      // one save of 256 then one load; returns Action
model.tryOverQuota();  // one save of 257 then one load; returns Action

model.loadState();     // NotStarted/Missing/Empty/Valid/Recovered/Unknown/Failed
model.pattern();       // None/A/B of the visible snapshot
model.snapshot();      // const uint8_t*, valid for snapshotSize() bytes
model.snapshotSize();
model.lastLoadResult();
model.lastSaveResult();
model.lastAction();
model.loadCalls();
model.saveCalls();
```

Deterministic helpers are public for host tests: `fillPattern`, `patternByte`,
`detect`, `checksum`, `resultToken`, `patternLetter`, and the `format*` display
helpers.  Pattern bytes are fixed by
`kv_probe_model.h`; a host test can compare the whole 256-byte buffer or assert
the checksums `A35D`/`C015`.

Recommended fake checks:

1. Fresh start: `Missing`, `loadCalls()==1`, `saveCalls()==0`.
2. `saveNext()`: save receives size 256; `SaveVerified`; pattern A;
   `loadCalls()==2`, `saveCalls()==1`.
3. `tryOverQuota()`: save receives size 257; fake returns `Full` without
   mutation; `OverQuotaHeld`; readback is byte-identical to step 2;
   `loadCalls()==3`, `saveCalls()==2`.
4. Construct a new model against the same fake and `start()`: `Valid` pattern A,
   one load, zero saves (App restart readback).
5. `saveNext()` then verifies pattern B and the toggling label.
6. Fake variants: `Full` but mutating -> `OverQuotaChanged`; 257 accepted ->
   `OverQuotaAccepted`; `Ok` save with bad readback -> `SaveMismatch`; `Io`
   save with committed data -> `SaveIoVerified`; 256 unknown bytes -> `Unknown`;
   `Recovered` -> `Recovered`; null functions -> `Failed` with zero calls.

The App's button handlers run one model action, refresh the text buffers and
request layout. The headless CTest `crabit_a7_kv_app_tests` drives the actual App
through save, capacity refusal, BACK and reopen using in-memory storage linked
only into that test.

## Second owner (Foreign)

Retention tests require empty or `a7_kv`-owned KV. If another owner already
has a snapshot, expect `LOAD ERR FORGN` and `SAVE ERR FORGN`. The fixture does
not clear or overwrite that snapshot. For update and fallback retention, save
with `a7_kv`, use the same owner in the replacement update, and recheck after
returning from the no-App fallback. A different owner is used only for the
isolation check; it must not get or replace the original data.

The public adapter binds one App ID at compile time through
`CRABIT_SDK_APP_ID`; manifests cannot declare storage and one SDK App is
compiled per firmware build. No second App folder is shipped here. A future
second-owner build can use a separately validated copy with a different ID
and a distinct artifact build ID; a second folder without a second build
would not change the owner.

The host can still model a second owner through the public API with two test
binaries that share the same fake Flash bytes:

1. Compile the existing adapter with `CRABIT_SDK_APP_ID="a7_kv"` and a fake
   `FlashStore` backed by a file; save pattern A and exit.
2. Compile the same adapter with `CRABIT_SDK_APP_ID="a7_kv_other"` and the same
   fake file; `load` must return `Foreign`, and `save` of 256 bytes must return
   `Foreign`.
3. Re-run the first owner; `load` must still return pattern A.

The checked-in host suite exercises the App model with the actual adapter on
fake Flash and checks second-owner isolation directly at the snapshot core.
Run it with `python -B -m unittest tools.tests.test_sdk_storage_adapter`.
Neither test claims physical Flash behaviour.

## Limits

- This App is evidence only.  Preview and host results do not prove device
  Flash, ECC, power-loss or layout behaviour.
- The public interface remains `NotSupported` unless the offline probe build
  links the adapter; a normal preview intentionally shows
  `LOAD ERR NOTSUP` and no button write can change that.
- The App does not inject torn writes, corruption or power loss and cannot
  attest which KV slot was used. Those need the adapter/core host model and
  separately qualified device tests.
- No writer, migration, reset, DFU, COM port or device operation is performed
  or authorized by this folder.
