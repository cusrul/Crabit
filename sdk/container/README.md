# Local Docker App preview, A7 build and BW16 pair build (prototype)

This is a local prototype for previewing one trusted Crabit App and building
the same source for both watch cores. It is deliberately narrow:

- one App folder, mounted read-only at `/src/app`;
- one fixed SDK/firmware closure baked into the image at `/opt/crabit`;
- the official ARM GNU Arm Embedded **10.3-2021.10** Linux toolchain for the
  STM32 A7 side, pinned by URL and SHA-256;
- Arduino CLI **1.6.0** plus the Realtek **AmebaD 3.1.9** platform, Linux ASDK
  toolchain **1.0.1** and `ameba_d_tools` **1.1.3** for the BW16 side, all
  installed from the vendor Arduino package index;
- one ephemeral work directory under `/work` (a tmpfs in the smoke command);
- only checked build outputs are exported, into an initially empty `/export`;
- runtime networking is disabled with `--network none`, the image root is
  read-only, and no broad host directory is mounted.

It does **not** implement orchestration, flashing, USB access, migration, or AI.
It never writes application source or product firmware. A successful build is
not hardware acceptance.

The image is not a security sandbox. Crabit Apps are trusted native source and
are compiled into the firmware.

## Build the image

From the repository root, with BuildKit enabled (the Docker Desktop default)
and network access for the base image, packages, and toolchain:

```sh
docker build -t crabit-sdk-a7:local -f sdk/container/Dockerfile .
```

The ARM toolchain layer downloads the official 10.3-2021.10 archive and
BuildKit verifies its SHA-256 before extraction. The BW16 layer downloads
Arduino CLI 1.6.0 (SHA-256 pinned) and then installs
`realtek:AmebaD@3.1.9` with its Linux host tools from
`package_realtek_amebad_index.json`. The installed platform, compiler and packer
are held in the resulting image rather than supplied by the host. This is not
a reproducible image build: the Ubuntu base tag, apt packages and vendor index
are not all content-pinned. The completed local image ID identifies that image;
rebuilding the same Dockerfile need not produce the same ID.

For a release baseline, record the clean source commit, completed image ID,
toolchain versions, build profiles, protocol/layout identity and artifact
hashes. The runtime wrapper requires an image ID rather than a mutable tag.
Whole-project snapshots can mount frozen source roots over the image, so also
retain their `sources_sha256`; the image ID alone does not identify those inputs.
Source labels or manifest fields are declarations, not independent proof of
which sources a build used.

These actions build Workshop SDK-App packages, not the whole-chip product
Release pair. Product STM32 and BW16 builds use their own build entries and
profiles; freezing a compatible baseline does not make their bytes identical
to the Workshop outputs. No container action here builds the product `full`
STM32 image or establishes hardware acceptance.

## Exact smoke invocation

Create a new export directory for every run. The entrypoint refuses a non-empty
one, so a run cannot silently overwrite an older artifact.

Linux shell (also usable with Docker Desktop on macOS):

```sh
mkdir -p build
export_dir="$(mktemp -d "$PWD/build/sdk-a7-container-export.XXXXXXXX")"

docker run --rm \
  --user "$(id -u):$(id -g)" \
  --network none \
  --read-only \
  --tmpfs /work:rw,size=768m,mode=1777 \
  --tmpfs /tmp:rw,size=64m,mode=1777 \
  --mount type=bind,src="$PWD/sdk/examples/timer",dst=/src/app,readonly \
  --mount type=bind,src="$export_dir",dst=/export \
  crabit-sdk-a7:local
```

Use another App folder in place of `sdk/examples/timer`. The default action
builds `stm32-watch-a7`; `build-bw16` builds the paired BW16 images and
`preview` streams NanoUI frames. There is no arbitrary command or
firmware-target passthrough.

Windows PowerShell with Docker Desktop:

```powershell
$exportDir = Join-Path (Get-Location).Path "build/sdk-a7-container-export-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $exportDir -Force | Out-Null

docker run --rm `
  --network none `
  --read-only `
  --tmpfs /work:rw,size=768m,mode=1777 `
  --tmpfs /tmp:rw,size=64m,mode=1777 `
  --mount "type=bind,src=$((Get-Location).Path)/sdk/examples/timer,dst=/src/app,readonly" `
  --mount "type=bind,src=$exportDir,dst=/export" `
  crabit-sdk-a7:local
```

The POSIX command runs as the calling user so the export is writable without
broadening its permissions. Compiler temporary files, including LTO files,
use the per-run workspace on `/work`.

Expected final stdout is one JSON line with `"ok": true`, the App ID, build ID,
ELF SHA-256, layout name, payload/capacity bytes, and the two exported paths.
Compiler and CMake progress goes to stderr.

Then verify the exported pair offline on the host, without opening a device
(use `"$export_dir/artifact.json"` in a POSIX shell):

```powershell
python tools/crabit_sdk.py flash (Join-Path $exportDir artifact.json)
```

The result must have `"ok": true`, `"written": false` and
`"a7_sdk_update": true`.

## Build the BW16 pair from the same App

The BW16 action compiles the same App into the KM4 main image and the
extension image, then exports the pair and its proof. It needs a larger
workspace because the stock packer runs from `/work` (so the tmpfs must be
executable):

```sh
mkdir -p build
export_dir="$(mktemp -d "$PWD/build/sdk-bw16-container-export.XXXXXXXX")"

docker run --rm   --user "$(id -u):$(id -g)"   --network none   --read-only   --tmpfs /work:rw,size=2g,mode=1777,exec   --tmpfs /tmp:rw,size=64m,mode=1777   --mount type=bind,src="$PWD/sdk/examples/timer",dst=/src/app,readonly   --mount type=bind,src="$export_dir",dst=/export   crabit-sdk-a7:local build-bw16
```

With Docker Desktop on Windows the invocation is the same, since
`local_app.py` supplies `--user` only on Linux.

A nested project snapshot builds A7 and BW16 without a separate SDK App. A7
boots the project's normal clock; BW16 still selects the full game catalogue
with `--arduboy30 all`. `preview-stm32-face` still uses the SDK face adapter.
The plain `build-a7` and `build-bw16` actions still build explicitly selected
SDK Apps. Project builds require an image with product build support. If a
project freezes its own older STM32 CMake configuration, merge in the product
update build option before rebuilding; the frozen configuration is not
silently replaced. For whole-project snapshots, frozen
source roots are mounted over the image's source tree. Docker Desktop for
Windows rejects bind sources with 18 or more absolute path components
(`statx` returns `EIO`), so a snapshot path near that depth is copied to a
short-lived staging folder first: the copy is re-hashed against
`sources_sha256`, mounted read-only, and removed after the run, while the
original snapshot is still verified unchanged. The plain `build-bw16` action
still uses the fixed-six profile unless a catalogue selection is supplied.

The export is the input `sdk/workshop/firmware_bundle.py` already accepts:

```
artifact.json                 checked receipt naming every member hash
games-extension.bin           extension image
report.json                   builder report (status PASS, hardware NOT TESTED)
sketch-inputs.json            hash of every staged sketch file
stock-pack/km0_km4_image2.bin main image
```

Then write one local release from an A7 export and this folder:

```sh
python sdk/workshop/firmware_bundle.py --app <a7-export> --bw16 "$export_dir"   --version 0.3.0-local.1 --channel dev --out build/releases/0.3.0-local.1
python sdk/workshop/firmware_catalog.py list --local build/releases/0.3.0-local.1
python sdk/workshop/firmware_update.py plan --local build/releases/0.3.0-local.1
```

The bundler pins the local Realtek RAM loader hash into the manifest. In WSL it
finds the Windows Arduino install under `/mnt/c/Users/<name>/AppData/Local`
when exactly one profile has it; otherwise pass `--flashloader` or set
`CRABIT_FLASHLOADER`. Nothing is written to a watch by these commands.
These direct `docker run` examples do not produce a host wrapper receipt.
Their legacy bundling path checks the existing artifact hashes but cannot
cross-check the two exports' image and snapshot identities. For the receipt
check, use both wrapper builds below instead.

## Play and build the same App version

After building the image, run these commands from the repository root in
PowerShell with Docker Desktop. Use a fresh snapshot and export directory for
each acceptance run:

```powershell
$imageId = docker image inspect --format '{{.Id}}' crabit-sdk-a7:local
New-Item -ItemType Directory -Path build -Force | Out-Null
$snapshot = "build/timer-snapshot-$([guid]::NewGuid())"
python sdk/container/local_app.py freeze sdk/examples/timer $snapshot $imageId
Write-Host $snapshot
dart sdk/preview/local_bridge.dart python sdk/container/local_app.py preview $snapshot
```

Stop any existing local bridge before starting this one. In the Windows debug
app, open **设备 → SDK 试玩**; the first connection includes a native build.
Try **LEFT/RIGHT** for focus animation and **OK** to start the timer. Copy the
`$snapshot` path to a second terminal for the build:

```powershell
$snapshot = 'build/<snapshot directory printed or chosen above>'
$exportDir = "build/a7-export-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $exportDir | Out-Null
python sdk/container/local_app.py build-a7 $snapshot $exportDir
python tools/crabit_sdk.py flash (Join-Path $exportDir artifact.json)
```

Preview prints `app_sha256` and `sdk_image_id` to the bridge log. The build
prints the same fields alongside the A7 build ID and ELF hash. Snapshotting
copies only the chosen App, rejects links, and checks the digest before either
action. Editing the original draft does not update the snapshot; to try new
edits, freeze a new one. Do not edit the snapshot directly.

After a successful wrapper build, the export also contains
`build-receipt.json`, and stdout names it as `build_receipt`. It records the
pinned image ID, App digest, optional whole-project source digest and hashes
of the fixed exported members. Preview and failed builds do not produce one.
Build both halves from the same snapshot, then require their receipts:

```powershell
$bw16Export = "build/bw16-export-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $bw16Export | Out-Null
python sdk/container/local_app.py build-bw16 $snapshot $bw16Export
$releaseDir = "build/releases/local-$([guid]::NewGuid())"
python sdk/workshop/firmware_bundle.py --app $exportDir --bw16 $bw16Export --version 0.3.0-local.1 --channel dev --require-build-receipts --out $releaseDir
```

When either half has a receipt, bundling both halves requires valid receipts
on both: image ID, App digest and optional source digest must agree, and
recorded member hashes must match. The receipts are not copied into the
release ZIP. Source declarations and strict manifest validation are separate;
see [the release contract](../workshop/firmware-release.md).

The preview container has no network or export mount. The host bridge passes
events on stdin and reads binary frames on stdout (no TTY). Flutter still
connects to the host's loopback port, not to the container.

### Windows client with an independent WSL Docker engine

Run the image build and the `freeze`, `build-a7`, and verification commands
inside WSL using Linux paths and `python3`. Docker Desktop is not required.
Keep the Dart bridge on Windows. From PowerShell at the repository root, pass
the snapshot path relative to that root:

```powershell
$snapshot = 'build/<snapshot directory>'
dart sdk/preview/local_bridge.dart wsl.exe -d Ubuntu-22.04 -- python3 sdk/container/local_app.py preview $snapshot
```

The `sdk/tests/local_bridge_smoke.dart` command accepts the same arguments
and uses a separate loopback port, so it does not interrupt a GUI session.

## What is checked

The entrypoint invokes the existing `tools/crabit_sdk.py build ... --target
stm32-watch-a7`, so the container does not fork the A7 build recipe. The build
still performs the existing closure and layout checks:

- App manifest and entry-file validation before CMake;
- the `A7OfflineUpdate` CMake preset and the same explicit update options;
- A7 v3 descriptor, contiguous PT_LOAD placement, 8-byte program and 2 KiB
  erase geometry, reserved-page exclusion, SDK update marker, build ID, and
  static RAM headroom;
- `artifact.json` written only after the ELF passes `checked_a7_elf`.

The entrypoint stages both files under `/export`, then runs the existing
`flash <artifact.json>` dry run on those copies. That re-checks the SHA-256
and A7 layout without opening a device. It publishes the ELF first and the
top-level `artifact.json` last. If the run is forcibly stopped before the
top-level manifest appears, do not use any leftover files; start the next
run with a new export directory.

The host wrapper rechecks the frozen snapshot after the container succeeds
and only then writes its receipt over the exported member hashes. A receipt
write failure is a build failure, not a successful receipt-less export.

`CRABIT_SDK_BUILD_ROOT` is an internal hook used by the entrypoint to redirect
the CLI's build output from the read-only image tree into `/work`. It must be
an absolute path; leaving it unset preserves the existing checkout-local
`build/crabit-sdk/` behavior.

## Tests that do not need a Docker engine

```sh
python -m unittest tools.tests.test_sdk_local_container tools.tests.test_sdk_local_app
```

These cover the build-root override, the runner's path/empty-export guards,
subprocess failure cleanup, an end-to-end fake CLI export/verification cycle,
static checks on the Dockerfile and entrypoint, and draft/snapshot identity.

## Known limits

- Timer was built and verified offline and its WebSocket preview exercised on
  WSL Ubuntu 22.04 with Docker Engine 28.4.0. The Windows Flutter window was
  exercised with the native WSL preview, not the Docker-backed preview.
- The Linux toolchain is version-matched by release, not compared
  byte-for-byte with the Windows install. Codegen differences from a different
  ARM release are not measured.
- The pinned ARM archive is Linux x86-64 only. On an ARM64 host, build with
  `--platform linux/amd64` (emulation) or use a native x86-64 builder.
- The image has no programmer, USB device, reset or flashing path for either
  core; BW16 writing still uses the guarded host writer and the pinned loader.
- Linux and Windows BW16 builds are not byte-identical. On the same source the
  container produced the same main image (`e4f32f24…`) but a different
  extension image, and the generated sketch files differ in line endings. Use
  one builder for every artifact of a release; do not mix them.
- Export is a directory of files, not a signed or immutable release artifact.
- Wrapper receipts are declarations and cross-checks, not independent build
  provenance or hardware acceptance. Version-store archival keeps the original
  artifact/ELF pair and drops the wrapper receipt; restoring such an archive
  does not recreate one. It remains a legacy input unless rebuilt, and
  `--require-build-receipts` rejects it.
