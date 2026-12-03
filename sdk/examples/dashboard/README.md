# Dashboard example

A same-source Crabit SDK app that shows the latest:

- acceleration in m/s² using the existing QMI8658 driver axes and signs,
  whose physical orientation is not yet verified for the SDK,
- pressure in hPa,
- temperature in °C,
- each sensor's status and age,
- the managed phone link status and the first day of the last accepted
  phone forecast, when fresh.

It intentionally has no gyro.  The product QMI8658 driver samples acceleration
only and leaves its gyro fields at zero, so this SDK slice does not expose an
angular-rate API or invent a value.

## Data path

```text
STM32 sensor task ── existing snapshot ── SDK adapter ── app
Windows preview   ── deterministic fixture ──────────── app
```

- `crabit::sdk::sensors::latest(...)` only reads the last published source
  sample.  It never starts I2C, changes sampling, wakes a power rail or holds a
  subscription.
- Each typed result carries `Valid`, `Stale`, `Fault`, `NoSample` or
  `NotSupported`.  `sampled_at_ms` is the driver's per-source timestamp;
  `published_at_ms` is the enclosing snapshot's tick, not its source freshness.
  Tick zero can be a valid sample time.
- Stale values remain visible with the `STALE` label.  Fault/no-sample/
  unsupported values show `--` rather than a plausible fake reading.
- `crabit::sdk::phone::latest()` is a UI-thread read of the existing
  companion link and committed **phone** weather cache. `BLE LINK` means
  transport connected, not authenticated; `BLE AUTH` means the current
  companion session reports authentication. Neither implies a forecast.
- Weather freshness is independent of the link: disconnecting can leave
  `BLE OFF` with a cached high/low. A forecast aged 24 hours or more, or
  whose freshness cannot be established, becomes `WX STALE` and its
  temperatures are hidden. No cache is `NO WX`. The API does not request
  a connection, pairing, location, or refresh.
- On STM32 the age is measured with the existing RTC and the most recent
  known network time offset, not the application tick. RTC drift and manual
  clock edits can affect age; a detected rollback does not revive a forecast.
  The cache is RAM-only and is empty after reset.

## Commands

```powershell
python tools/crabit_sdk.py preview sdk/examples/dashboard --headless build/dashboard.bmp
python tools/crabit_sdk.py build sdk/examples/dashboard --target stm32-watch
```

Direct preview build:

```powershell
cmake -S sdk/preview -B build/sdk-dashboard -G Ninja `
  -DCMAKE_BUILD_TYPE=Release `
  -DCRABIT_SDK_APP_DIR=C:/absolute/path/to/crabit/sdk/examples/dashboard
cmake --build build/sdk-dashboard
build/sdk-dashboard/crabit_sdk_preview.exe
```

The preview fixture advances acceleration every 100 ms and barometer data every
1000 ms from the deterministic preview clock.  Host tests can also inject
valid, stale, fault and unsupported states through `sdk/preview/sensor_fixture.h`.

The Windows scenario starts with the phone offline and no cached forecast.
The Dashboard host test runs four states in one App session: authenticated
before sync, authenticated with a new forecast, offline with fresh cache, and
offline at expiry. It checks that the header changes while the four sensor
readings stay visible and unchanged. To save the four 128×64 BMP frames, run
`crabit_dashboard_app_tests.exe --evidence-dir <existing-directory>` from an
SDK host test build. This injects snapshots; it does not test the BLE link
or the watch RTC.

## Optional real-phone integration check

The A8 release check uses the desktop replay above. This optional check is
separate and is needed only to claim real-phone integration.

Use the approved STM32 development update on the test watch and retain the
device serial, build ID and write/readback receipt. Start the normal companion
mode, connect and verify in the phone app, enter `开发工具 > SDK APP` on the
watch, and record the Dashboard before and after the phone's **同步到手表**
action. Require the Dashboard to show the newly accepted forecast, not simply
an existing cache. Disconnect the phone normally and record `BLE OFF` with
the cached forecast still visible and the sensor rows still operating. After
expiry, record `WX STALE` with no forecast temperatures. Do not change the
radio owner or clock just to make the test pass. The synthetic `verify-app`
probe requires normal ownership with the radio off and cannot attest this
phone path.
