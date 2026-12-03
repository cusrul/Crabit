# Workshop firmware releases

Status: schema 1. The validator is `firmware_release.py`; run
`python sdk/workshop/firmware_release.py manifest.json --summary`
before publishing.

The workshop reads firmware from GitHub Releases. A release body is prose and
is never parsed; one asset named exactly `manifest.json` describes the version.
Every other asset is addressed by the name recorded in that manifest, and the
workshop verifies its size and SHA-256 before it is handed to the existing
guarded CLI.

The older releases (`v0.2.0-preview.1` and `.2`) predate this contract. They
remain downloadable by hand, but the workshop must show them as
"legacy / not auto-flashable" instead of guessing from asset names.

## Release rules

For each major version, use the same verified `dev` commit for both deliverables:

- The Workshop Docker image ships that commit's STM32, BW16 and shared source
  as the starting point for OpenCode authoring, preview and builds.
- The prebuilt release ships STM32 and the matched BW16 image pair, so the
  firmware library can install the version without starting OpenCode or
  rebuilding it. Device-specific write plans may still skip unchanged cores.

Record the source commit and image digest in the release provenance. This
does not change the default build profile or require every profile to select
Arduboy30.

That record is a **declaration**, not proof: the validator can require a
complete, well-formed `source` block, but it cannot show that the uploaded
bytes were built from that commit or image. `source.commit` is 40 lowercase
hex, `source.sdk_image` is the local `sha256:…` image ID, and `source.tag` is
optional until the tag is decided.

The Workshop image builds SDK App firmware for `stm32-watch-a7` and
`bw16-experience`. It is not the product watch pair: the product STM32 image
and the product BW16 sketch have their own build entries and profiles. A
release must state which kind it is; do not substitute one for the other.

- One GitHub Release is one product version. The tag is the immutable locator
  (`v0.3.0`); the manifest's `version` is what the UI shows.
- Every release contains exactly one `manifest.json`.
- File names are stable and carry no version: `stm32-app.elf`,
  `stm32-full.elf`, `bw16-main.bin`, `bw16-extension.bin`,
  `bw16-report.json`. The version only exists in the manifest and the tag.
- Firmware tags are immutable. Do not replace an uploaded asset; publish a new
  tag instead. The workshop records the tag and the asset digest it used.
- Do not hand-write hashes. Generate them from the build receipts; the
  validator only proves the manifest is consistent, not that the bytes are
  the intended build.

## Strict validation before publishing

`python sdk/workshop/firmware_release.py manifest.json --summary`
still accepts legacy and development manifests with no `source`, so older
bundles stay readable. Before publishing, add `--require-source`: the
`source` object must then be non-empty, `source.commit` must be exactly 40
lowercase hex, `source.sdk_image` must be a `sha256:` image ID, and
`published_at` must be a valid timestamp with an explicit offset. `source.tag`
is not required.

This flag checks declaration completeness only. It is not build-identity
proof and not a release approval.

## Android public firmware writing

To enable OTG writing for a GitHub release, publish `manifest.sig` alongside
`manifest.json`, not inside its `artifacts` list. It is a binary DER ECDSA
P-256/SHA-256 signature over the exact published bytes of `manifest.json`.
After validating the final bundle, sign it in the approved release signing
environment (for example,
`openssl dgst -sha256 -sign publisher-private.pem -out manifest.sig manifest.json`).
Do not upload or bundle the private key.

Set `CRABIT_PUBLIC_FIRMWARE_KEY` to the approved publisher's X.509
SubjectPublicKeyInfo DER **public** key file when building the Android APK.
The APK pins that key and never trusts a key downloaded from the release.
Changing the trusted key requires a new APK. An APK without the key, a release
without a signature, or any signature mismatch cannot enter the write plan.
Existing unsigned releases remain browseable and downloadable.

Android rechecks the five writable bundle inputs against the signed manifest
before planning. Signed manifests are limited to 64 KiB. The plan binds the
chosen release, watch and component scope; it requires explicit confirmation.
It does not use a previous session's BW16 receipt to skip writing the pair.
A public release cannot use ROM recovery or write the optional full image.
Selecting a release for writing does not establish whether it is newer than
the firmware on the watch.

## Wrapper build receipts

A container build writes `build-receipt.json` beside its export. It names the
action, target, `app_sha256`, `sdk_image_id`, an optional `sources_sha256` for a
mounted project snapshot, and the SHA-256 of every exported member.
`firmware_bundle.py` validates a receipt whenever it finds one: a bundle with
both halves must carry both receipts or neither, both must name the same image,
app digest and source digest, and every member hash is recomputed against the
files. `--require-build-receipts` rejects exports without one, and a declared
`--sdk-image-id` must match the receipt. Legacy exports with no receipt still
bundle unless that flag is given.

The receipt is written by the same wrapper that ran the build, so it is a
wrapper declaration, not independent provenance: it does not prove which commit
or image produced the bytes. `--full` has no receipt and is never treated as
verified. The receipt is not one of the six upload files and never enters the
phone ZIP.

## Manifest

```json
{
  "schema": 1,
  "version": "0.3.0",
  "channel": "preview",
  "published_at": "2026-11-24T00:00:00Z",
  "source": {
    "commit": "0123456789abcdef0123456789abcdef01234567",
    "tag": "v0.3.0",
    "sdk_image": "sha256:2e1d1afc..."
  },
  "flash_scheme": "a7",
  "layout": "stm32-a7-three-page-v3",
  "layout_id": 3,
  "bw16": {"flashloader_sha256": "<64 hex>"},
  "artifacts": [
    {
      "role": "app",
      "target": "stm32-watch-a7",
      "file": "stm32-app.elf",
      "sha256": "...",
      "bytes": 221184,
      "app": {"id": "timer", "title": "Timer"},
      "build_id": "0123456789abcdef0123456789abcdef",
      "write": {
        "scheme": "a7",
        "writes": ["app", "commit"],
        "preserves": ["boot", "identity", "kv", "store", "settings"]
      },
      "compat": {"sdk_api": 2, "layout_id": 3}
    },
    {
      "role": "full",
      "target": "stm32l432cb-swd",
      "file": "stm32-full.elf",
      "sha256": "...",
      "bytes": 466336,
      "write": {"scheme": "swd", "address": "0x08000000"},
      "compat": {"layout_id": 3}
    },
    {
      "role": "bw16-main",
      "target": "bw16-experience",
      "file": "bw16-main.bin",
      "sha256": "...",
      "bytes": 958464,
      "pair": "bw16-1",
      "write": {"scheme": "bw16-pair", "address": "0x08006000", "length": 998400}
    },
    {
      "role": "bw16-extension",
      "target": "bw16-experience",
      "file": "bw16-extension.bin",
      "sha256": "...",
      "bytes": 381392,
      "pair": "bw16-1",
      "write": {"scheme": "bw16-pair", "address": "0x08107000", "length": 987136}
    },
    {
      "role": "bw16-report",
      "target": "bw16-experience",
      "file": "bw16-report.json",
      "sha256": "...",
      "bytes": 481,
      "pair": "bw16-1"
    },
    {
      "role": "bw16-inputs",
      "target": "bw16-experience",
      "file": "bw16-inputs.json",
      "sha256": "...",
      "bytes": 1204,
      "pair": "bw16-1"
    }
  ]
}
```

## Fields

| Field | Meaning |
| --- | --- |
| `schema` | `1` for this contract. A new value needs a new parser. |
| `version` | Human version shown in the list. |
| `channel` | `preview`, `stable`, `dev`, ... |
| `published_at` | Optional UTC/offset ISO 8601 timestamp. A present value must be a real calendar date with an explicit zone; strict validation requires it. |
| `source` | Optional declared provenance: `commit`, `sdk_image`, optional `tag`. Strict validation requires `commit` and `sdk_image`; the declaration is not build proof. |
| `layout` / `layout_id` | Flash layout name and its numeric id. The device reports the same id in `CRABIT:INFO`. |
| `flash_scheme` | Default write scheme of this release (`a7` today). An artifact may still declare its own scheme. |
| `artifacts[].role` | `app`, `full`, `bw16-main`, `bw16-extension`, `bw16-report`, `bw16-inputs`, `preview`. Unknown roles are rejected. |
| `artifacts[].target` | One of `stm32-watch-a7`, `stm32-watch`, `stm32l432cb-swd`, `bw16-experience`. |
| `artifacts[].file` | Bare asset name, no path, no version. |
| `artifacts[].sha256` / `bytes` | The exact uploaded asset. Checked after download. |
| `artifacts[].app` | Required for `app`: SDK App id and title. |
| `artifacts[].pair` | Required for all four BW16 artifacts; exactly one main, one extension, one report and one inputs per pair. |
| `bw16.flashloader_sha256` | Required when the release ships a BW16 pair: the pinned Realtek RAM loader used for write compatibility. The workshop refuses to write with a different local loader. The loader is not part of the release and is never distributed with it. |
| `artifacts[].write` | What the artifact writes: scheme, address/range, and for A7 the pages it writes and preserves. |
| `artifacts[].compat` | Optional build compatibility; its `layout_id` must match the release. |

## Write schemes

| Scheme | Artifact | Writes | Preserves |
| --- | --- | --- | --- |
| `a7` | `app` | App window `[0x08004800, 0x0803A800)` and the 2 KiB commit page | boot, identity page 117, KV 118-119, Store, Settings |
| `swd` | `full` | `crabit_st.elf` from `0x08000000` | identity/KV pages are outside the supported write range |
| `bw16-pair` | main + extension + report | main `0x08006000` length `0xF4000`, extension `0x08107000` length `0xF1000` | bootloader, `[0x080FA000, 0x08106000)` gap |

`bw16-inputs.json` is not written to the device. It is the build's
`sketch-inputs.json`, kept so the guarded CLI can re-derive its BW16 receipt
from the release instead of trusting a hand-written descriptor.

A8/A9 are future schemes. They need a new role/write contract and a new
validation branch; the workshop refuses an unknown scheme rather than trying
the closest one.

## Device readback

The new firmware answers one read-only line in normal CDC mode:

```text
CRABIT:INFO <8-hex nonce>
CRABIT:INFO <nonce> 1 scheme=a7 layout=3 build=<32-hex>
```

The host parser accepts unknown `key=value` fields and ignores them, so later
firmware can add `app`, `kv` or a new scheme without breaking older workshop
versions. The `DFU:PROTOCOL` reply stays at version 1 for the existing handoff;
`INFO` is a separate command.

## Planner states

| Readback | Meaning | Action |
| --- | --- | --- |
| answers with `scheme` and `layout` | known firmware | compare with the release; incremental if the scheme/layout match |
| answers `DFU:PROTOCOL 1` but no `INFO` | A7-era firmware without version fields | mark "version unknown"; incremental allowed |
| opens and answers other commands, but not A7/INFO | legacy layout | guide a full flash |
| no response at all | unknown state | stop; do not write; check port, cable and recovery entry |

A full flash is only chosen for the legacy/unknown-layout case or an explicit
rollback. It is a separate confirmation because it replaces the App. After it
finishes, the workshop reads `INFO` again before reporting success.

## What the workshop does with a release

1. List releases, keep only those with a valid `manifest.json`; mark the rest
   legacy.
2. Download `manifest.json`, validate it, and show version, scheme, layout,
   artifacts and sizes.
3. Filter artifacts by the device's scheme/layout and the target the user
   selected.
4. Download each selected asset to a new staging directory; verify `bytes` and
   `sha256`.
5. Hand the verified files to the existing CLI (A7, SWD or `flash_bw16.py`).
   The CLI enforces the checks for the selected path. Incremental A7 uses the
   live protocol-1 handoff as resident/layout proof and still validates the
   payload, write geometry and readback. A release manifest does not bypass
   checks or grant hardware access.
6. Keep the tag, asset digest, receipt and attempt number with the entry.

OpenCode's `flash` tool uses the same catalog and write-plan pipeline as the
firmware library. It may request a write only when the user explicitly asks
in chat to write a specific release tag to the connected watch. The host does
not show a second confirmation for the tool call; it validates the plan,
stages and executes only planned write steps, and returns the receipts and
device readback. Blocked plans and plans requiring whole-chip recovery do not
write through this tool. The manual firmware-library path confirms in Flutter.

## Staging and CLI mapping

`sdk/workshop/firmware_update.py` is the only host that turns a release into a
write. Each unit gets a fresh directory under
`%LOCALAPPDATA%/Crabit/SdkWorkshop/firmware/<tag>/<role>/` and never reuses a
previous one:

| Role | Staged files | Handed to |
| --- | --- | --- |
| `app` | `crabit_st_a7_update.elf`, `artifact.json`, `release.json` | `crabit_sdk.py flash --execute --a7-protocol --serial <live> --sha256 <elf> --output <new receipt>` |
| `bw16` | `stock-pack/km0_km4_image2.bin`, `games-extension.bin`, `sketch-inputs.json`, `report.json`, `artifact.json`, `release.json` | `crabit_sdk.py flash --execute --serial <live> --bw16-flashloader <pinned> --expect-main-sha256 … --expect-extension-sha256 … --expect-loader-sha256 … --retire-ota2 --receipt <new>` |
| `full` | `crabit_st.elf`, `artifact.json`, `release.json` | `crabit_sdk.py flash --execute --probe <ST-LINK> --installed-layout-sha256 <trusted baseline>` |

The BW16 staging is laid out exactly as the SDK build writes it, so
`bw16_build_receipt` re-checks the report and the file hashes and produces the
same `artifact.json` the build would have produced. The workshop then
re-validates the local Realtek loader against `bw16.flashloader_sha256` before
it starts a write.

`plan` runs before any write and prints the device state plus one step per
artifact group. It never downloads or writes. A step is `blocked` when the
device cannot be read, when scheme/layout do not match the release, or when the
local BW16 loader differs from the pin; the workshop then writes nothing.

A step is `skip` when the evidence says it is already there, so a normal App
change does not rewrite the BW16 pair:

- `app` is skipped when the watch's `CRABIT:INFO` build id equals the release's
  `build_id` (a direct readback, not a local guess).
- `bw16` is skipped only when a finished, checksum-verified receipt in the local
  `SdkWorkshop/firmware/receipts` folder records the same serial, main hash and
  extension hash. That is this machine's write history, not a readback, so the
  dialog still offers an explicit “rewrite the BW16 pair” override (disabled
  when the pinned loader is missing or different). A receipt for another watch,
  a failed write, or a different pair never skips.

When every step is `skip`, the plan returns `up_to_date: true` with
`ok: true` and no `write` step, and the workshop reports that the release
already matches the watch instead of writing the same bytes again.

The whole-image SWD entry stays operator-pinned: it needs the ST-LINK serial
and an independently approved `--installed-layout-sha256`. The workshop does
not derive that digest from the current readback.

## Local bundles (before the first publish)

A release can be rehearsed before it exists on GitHub.
`firmware_bundle.py` turns verified build outputs into the same flat folder a
release would carry:

```powershell
python sdk/workshop/firmware_bundle.py `
  --app build/crabit-sdk/timer-…/stm32-watch-a7/<hex> `
  --bw16 <sdk bw16 build dir> --full <crabit_st.elf> `
  --source-commit <40 hex> --sdk-image-id sha256:<64 hex> `
  --published-at 2026-11-24T00:00:00Z `
  --version 0.3.0-local.1 --channel dev --out build/releases/0.3.0-local.1
```

The bundler never invents hashes: the A7 record must match its ELF, the BW16
report must pass `bw16_build_receipt`, and the finished manifest must pass the
same validator as a published release. The output directory must be new.

`--source-commit`, `--source-tag` and `--sdk-image-id` are all-or-nothing: omit
them for the old local format, or supply a 40-hex commit plus a `sha256:`
image ID (and an optional safe tag). `--published-at` accepts an ISO 8601
timestamp with an offset and stores it as UTC `Z`. With the same inputs and the
same fixed time, two bundles have byte-identical manifests and hashes; that is
how a digest is compared. A published tag is never edited to absorb a different
time or input — publish a new tag.

For the Android Workshop ③ step (`本地固件更新`), build the same local release
**without** `--full` on the desktop workshop. Create a ZIP with exactly these six
files at its root (no enclosing directory): `manifest.json`, `stm32-app.elf`,
`bw16-main.bin`, `bw16-extension.bin`, `bw16-report.json`, and
`bw16-inputs.json`. Provide the trusted SHA-256 of the exact `manifest.json`
bytes and the `local-<version>` tag separately. The approved RAM loader is
selected separately, never included in the ZIP. This path does not accept
whole-image recovery or preview assets. The phone verifies, plans and writes
after the user confirms the target watch and release, but never rebuilds the
release. When connected to the LAN backend, ② asks it to run the same two
container builds and bundler, then ③ reuses that ZIP on Android Release.
Packing does not start a write; the LAN backend does not access the watch.
The Debug tools also accept a ZIP copied to the phone and retain separate
diagnostic and recovery entry points. The product APK does not bundle the
Realtek loader.

### Debug A7 OTG diagnostics

The Workshop OTG panel has one Debug-only diagnostic build for the baseline,
timing comparison and report. **Do not use the daily watch `208F398D4834` for
erase experiments.** No erase fixture is shipped. To enable a run on a
separately authorized, disposable test watch, put
`a7-otg-lab-fixture-v1.txt` in the Debug app's private files directory. Its
one-line format is `<ROM serial> <page> <full Flash SHA-256>`; use a nonblank
expendable page in 10–116 and a digest independently obtained from the desktop
before the run. Native code refuses the daily watch, pages 0–9 and 117–127,
and mismatched fixture or readback.

1. Start with the test watch already in ROM `dfuIDLE`. In the app, read the
   256 KiB baseline. Select `rom` (ROM-reported busy dwell) or `guard50`
   (at least 50 ms while erase is busy), enter the fixture values and confirm
   once. The app rechecks the full digest before issuing the one page erase.
2. Copy the report before closing/restarting the app. It includes the APK
   hash, elapsed USB events, requested and actual dwell, and the raw Linux
   `errno` for `GETSTATUS` if the Debug native helper is available. The
   Java fallback can only report the Android return value. The experiment's
   critical time window is retained separately from the rolling timeline.
3. If the status read failed, stop; there is no automatic cleanup, retry,
   leave, or BW16 step. Only after the ROM has been separately and explicitly
   returned to idle, run the read-only comparison in the same app session or
   use a desktop readback. The app report records changed page hashes. For
   a valid A/B comparison, first use the approved desktop workflow to
   re-establish the *same* test fixture, then explicitly run the other profile.
   Use the same phone, cable and page. A single successful guarded run does
   not establish root cause.

`firmware_catalog.py list --local <dir>`, `firmware_update.py plan --local
<dir>` and `stage --local <dir>` read that folder. The tag becomes
`local-<version>` and everything after staging is identical to the GitHub path,
so a bundle write proves the release format before it is published.

The A7 folder and the BW16 folder can both come from the pinned container
(`sdk/container/local_app.py build-a7` / `build-bw16`). Use one builder for a
whole release: the Linux and Windows BW16 builds produced the same main image
but different extension bytes on the same source.
