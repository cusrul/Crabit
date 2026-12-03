"""Flash one Crabit over USB DFU; by default validate the image offline only.

Every legacy write requires ``--installed-layout-sha256``, an independent pin
of installed Flash pages 0..119 [0x08000000, 0x0803C000). Store/settings bytes
are outside that identity.

``--erase-all`` is a separate, explicit manufacturing/service mode: it
mass-erases the whole Flash (Store/settings included), writes one complete
image from the flash base, verifies the erased tail and starts the chip. It
needs an already-enumerated ROM DFU (``--from-rom-dfu``), never enters DFU
itself and never retries.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time

if __package__:
    from . import crabit_sdk as sdk, enter_stm32_dfu as handoff
    from . import crabit_stm32_layout_gate as layout
else:
    import crabit_sdk as sdk
    import crabit_stm32_layout_gate as layout
    import enter_stm32_dfu as handoff

BENCH_MARKERS = {
    "CDC BREAK proof": b"CRABIT:BW16:CONTROL 1\n\0",
    "diagnostic history": b"CRABIT:D1:\0",
    "self-closing UI verification": b"CRABIT:UI:VERIFY\0",
    "future application-to-DFU entry": b"CRABIT:DFU:ARM\0",
}
# Pages 0..119 hold the whole installed code layout: resident boot, commit
# record and application. Store/settings at 0x0803C000 and later are excluded.
LEGACY_LAYOUT_END = 0x0803C000
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def check_bench_image(payload):
    missing = [name for name, marker in BENCH_MARKERS.items() if marker not in payload]
    if missing:
        raise ValueError("Target BIN lacks UsbDevBench protocol markers: " + ", ".join(missing))


def run_cube(exe, *args):
    result = subprocess.run([str(exe), *args], capture_output=True, timeout=90)
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    errors = [line.strip() for line in output.splitlines() if re.search(r"\bError\s*:", line, re.I)]
    if result.returncode or errors:
        raise ValueError(
            f"CubeProgrammer {result.returncode}: {'; '.join(errors) or 'operation failed'}"
        )
    return output


def dfu_index(listing, serial):
    def field(name):
        return re.findall(
            rf"^[ \t]*{name}[ \t]*:[ \t]*(\S+)", listing, re.MULTILINE | re.IGNORECASE
        )

    count = field("Total number of available STM32 device in DFU mode")
    index, identities, parts = field("Device Index"), field("Serial number"), field("Device ID")
    if (
        count != ["1"]
        or len(index) != 1
        or not re.fullmatch(r"USB[1-9][0-9]*", index[0])
        or [sn.upper() for sn in identities] != [serial]
        or len(parts) != 1
        or not re.fullmatch(r"0x0*435", parts[0], re.IGNORECASE)
    ):
        raise ValueError(
            "Expected exactly one CubeProgrammer DFU device with the specified serial and ID 0x435"
        )
    return index[0]


def check_written(image, before, after):
    if len(before) != sdk.DUMP_BYTES or len(after) != sdk.DUMP_BYTES:
        raise ValueError("Expected two complete STM32 Flash readbacks")
    if not after.startswith(image):
        raise ValueError("Program readback differs from the checked BIN")
    boundary = (len(image) + sdk.PAGE_BYTES - 1) & -sdk.PAGE_BYTES
    if before[boundary:] != after[boundary:]:
        raise ValueError("One or more untouched Flash pages changed")
    return (sdk.DUMP_BYTES - boundary) // sdk.PAGE_BYTES


def check_erased_write(image, erased, after):
    """Check a mass-erased write: image exact, everything after it still blank."""
    if len(erased) != sdk.DUMP_BYTES or len(after) != sdk.DUMP_BYTES:
        raise ValueError("Expected two complete STM32 Flash readbacks")
    if erased != b"\xff" * sdk.DUMP_BYTES:
        raise ValueError("Mass erase did not clear Flash; check WRP/RDP before writing")
    if not after.startswith(image):
        raise ValueError("Program readback differs from the checked BIN")
    boundary = (len(image) + sdk.PAGE_BYTES - 1) & -sdk.PAGE_BYTES
    if after[boundary:] != b"\xff" * (sdk.DUMP_BYTES - boundary):
        raise ValueError("Flash outside the image is not erased after a full erase")
    return (sdk.DUMP_BYTES - boundary) // sdk.PAGE_BYTES


def check_legacy_write_span(base, size):
    """Keep even an old-layout image out of pages reserved by A7."""
    end = (base + size + layout.PAGE - 1) & -layout.PAGE
    if size <= 0 or end > layout.IDENTITY:
        raise ValueError("Legacy write would reach A7 reserved pages; no write allowed")
    return end


def prepare_full_image(elf, output):
    """Export one contiguous whole-chip payload for ``--erase-all``; no layout pin.

    ``sdk.prepare_dfu`` enforces the v1 tail-store descriptor for incremental
    App writes. A whole-chip install legitimately spans the boot stage, the
    commit record and the application, so it is exported here instead: one
    contiguous range from the Flash base, never past the physical end, with a
    valid Cortex-M reset vector. Erasing everything is what makes the missing
    layout pin acceptable; this function still opens no device.
    """
    data = Path(elf).read_bytes()
    digest, segments = sdk._parse_elf(data, limit=sdk.PHYSICAL_FLASH_END)
    image = bytearray()
    end = sdk.FLASH_START
    for start, stop, offset in sorted(segments):
        if start != end:
            raise ValueError("Whole-chip payload must be contiguous from the Flash base")
        image += data[offset : offset + (stop - start)]
        end = stop
    if len(image) < 8:
        raise ValueError("Whole-chip payload lacks a Cortex-M reset vector")
    stack, reset = struct.unpack_from("<II", image)
    (entry,) = struct.unpack_from("<I", data, 24)
    if (
        not 0x20000000 < stack <= 0x20010000
        or stack & 7
        or reset != entry
        or not reset & 1
        or not sdk.FLASH_START + 8 <= reset - 1 < end
    ):
        raise ValueError("Whole-chip payload has an invalid Cortex-M reset vector")
    output = Path(output)
    with output.open("xb") as stream:
        stream.write(image)
    return {
        "bin": str(output),
        "elf_sha256": digest,
        "bin_sha256": hashlib.sha256(image).hexdigest(),
        "base": f"0x{sdk.FLASH_START:08X}",
        "end_exclusive": f"0x{end:08X}",
        "bytes": len(image),
    }


def refuse_reserved_identity(before):
    """A legacy writer cannot interpret a populated A7 identity page."""
    offset = layout.IDENTITY - layout.BASE
    if before[offset : offset + layout.PAGE] != b"\xff" * layout.PAGE:
        raise ValueError("A7 identity page is not erased; legacy writer refused without writing")


def require_installed_layout_sha256(expected):
    """Validate the independent pin before any device is opened or written."""
    if not isinstance(expected, str) or not _SHA256.fullmatch(expected):
        raise ValueError(
            "Unknown installed layout: --installed-layout-sha256 is required; no device was opened"
        )
    return expected.lower()


def refuse_unpinned_legacy_layout(before, expected):
    """Refuse a full readback unless its code region matches the independent pin.

    ``before`` is the complete 0x08000000..0x08040000 readback. Only pages 0..119
    (through 0x0803C000, exclusive) are compared, so Store/settings bytes never
    become part of the installed-layout identity.
    """
    expected = require_installed_layout_sha256(expected)
    code_bytes = LEGACY_LAYOUT_END - sdk.FLASH_START
    if len(before) != sdk.DUMP_BYTES:
        raise ValueError("Unknown installed layout: incomplete Flash readback; no write allowed")
    if hashlib.sha256(before[:code_bytes]).hexdigest() != expected:
        raise ValueError(
            "Unknown installed layout: Flash readback differs from the pin; "
            "legacy writer refused without writing"
        )


def wait_for_app(serial, seconds=15):
    deadline = time.monotonic() + seconds
    expected = handoff.DFU_PREFIX + serial
    saw_dfu = saw_cdc = False
    detail = "neither matching application CDC nor ROM DFU was observed"
    while time.monotonic() < deadline:
        ports = [
            p.device
            for p in handoff.list_ports.comports()
            if (p.vid, p.pid, p.serial_number) == (0x0483, 0x5740, serial)
        ]
        in_dfu = expected in {device.upper() for device in handoff.connected_dfu()}
        if len(ports) > 1:
            raise ValueError("GO confirmed, but application CDC identity is ambiguous")
        if len(ports) == 1 and not in_dfu:
            return ports[0]
        saw_dfu |= in_dfu
        saw_cdc |= bool(ports)
        if in_dfu:
            detail = (
                "CDC and ROM DFU were both present for the target"
                if ports
                else "matching ROM DFU was still visible, without application CDC"
            )
        elif saw_cdc:
            detail = "application CDC was seen only alongside matching ROM DFU, then disappeared"
        elif saw_dfu:
            detail = "matching ROM DFU disappeared, but no application CDC was observed"
        time.sleep(0.25)
    raise ValueError(f"GO confirmed, but application CDC return was not established: {detail}")


def write_receipt(stream, stage, **fields):
    stream.write(json.dumps(dict(stage=stage, **fields), ensure_ascii=True) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def require_rom_dfu_only(serial):
    expected = handoff.DFU_PREFIX + serial
    if {device.upper() for device in handoff.connected_dfu()} != {expected}:
        raise ValueError("Expected exactly one ROM DFU device with the specified serial")
    if any(
        (p.vid, p.pid, (p.serial_number or "").upper()) == (0x0483, 0x5740, serial)
        for p in handoff.list_ports.comports()
    ):
        raise ValueError("Selected watch still has an application CDC port; operation refused")
    return expected


def run_selected_dfu(exe, serial, *args):
    expected = handoff.DFU_PREFIX + serial
    if {device.upper() for device in handoff.connected_dfu()} != {expected}:
        raise ValueError("Windows DFU identity changed or another device appeared")
    index = dfu_index(run_cube(exe, "-l", "usb"), serial)
    return run_cube(exe, "-c", f"port={index}", f"sn={serial}", *args)


def read_flash(exe, serial, path):
    run_selected_dfu(exe, serial, "-u", "0x08000000", "0x40000", str(path))
    data = path.read_bytes()
    if len(data) != sdk.DUMP_BYTES:
        raise ValueError("Incomplete Flash readback")
    return data


def wait_for_rom_dfu(serial, seconds=30):
    """Wait only for the same DFU device to re-enumerate after a mass erase."""
    deadline = time.monotonic() + seconds
    last = None
    while time.monotonic() < deadline:
        try:
            return require_rom_dfu_only(serial)
        except ValueError as error:
            last = error
            time.sleep(0.25)
    if last is not None:
        raise last
    raise ValueError("ROM DFU did not re-enumerate after erase")


def inspect_rom_dfu(serial, programmer=None):
    """Prove ROM identity and readability without entering DFU, writing or sending GO."""
    device = require_rom_dfu_only(serial)
    exe = sdk.program("STM32_Programmer_CLI.exe", programmer)
    with tempfile.TemporaryDirectory(prefix="crabit-dfu-inspect-") as tmp:
        size = len(read_flash(exe, serial, Path(tmp) / "readback.bin"))
        require_rom_dfu_only(serial)
    return {
        "schema_version": 1,
        "status": "rom_dfu_readable",
        "serial": serial,
        "device": device,
        "bytes_read": size,
    }


def inspect_iwdg_options(serial, programmer=None):
    """Read the two IWDG option bits; no connection attempt through application CDC."""
    device = require_rom_dfu_only(serial)
    exe = sdk.program("STM32_Programmer_CLI.exe", programmer)
    output = run_selected_dfu(exe, serial, "-ob", "displ")
    require_rom_dfu_only(serial)
    options = {}
    for name in ("IWDG_SW", "IWDG_STOP"):
        rows = re.findall(rf"(?im)^[ \t]*{name}[ \t]*:[ \t]*([^\r\n]*)", output)
        match = (
            re.match(r"(?:0x)?([01])(?=[ \t(]|$)", rows[0], re.IGNORECASE)
            if len(rows) == 1
            else None
        )
        if match is None:
            raise ValueError(f"No unambiguous {name} bit in CubeProgrammer option display")
        options[name] = int(match[1])
    # STM32L432 FLASH_OPTR: SW=1 selects software start; STOP=0 freezes the counter.
    return {
        "schema_version": 1,
        "serial": serial,
        "device": device,
        "option_bits": options,
        "software_start_selected": options["IWDG_SW"] == 1,
        "stop_counter_frozen": options["IWDG_STOP"] == 0,
    }


def flash(
    exe,
    port,
    serial,
    image,
    *,
    installed_layout_sha256=None,
    progress=None,
    evidence=None,
    prove_normal_mode=False,
):
    def record(stage, **fields):
        if evidence is not None:
            evidence(stage, **fields)

    payload = image.read_bytes()
    boundary = check_legacy_write_span(sdk.FLASH_START, len(payload))
    # Absence must stop before any USB handoff or DFU identity probe.
    installed_layout = require_installed_layout_sha256(installed_layout_sha256)
    expected = handoff.DFU_PREFIX + serial
    if port is None:
        require_rom_dfu_only(serial)
    else:
        device = (
            handoff.enter(port, serial, prove_normal_mode=True)
            if prove_normal_mode
            else handoff.enter(port, serial)
        )
        if device.upper() != expected:
            raise ValueError("Windows DFU serial differs from the selected watch; no write allowed")
    record("rom_dfu_matched", device=expected)
    if progress is not None:
        progress("Matched ROM DFU; checking Flash before programming.")

    def cube(*args):
        return run_selected_dfu(exe, serial, *args)

    before = read_flash(exe, serial, image.with_name("before.bin"))
    refuse_reserved_identity(before)
    refuse_unpinned_legacy_layout(before, installed_layout)
    if progress is not None:
        progress(
            f"{expected}: programming may erase pages [0x{sdk.FLASH_START:08X}, "
            f"0x{boundary:08X}) via {exe}. No automatic rollback; "
            "recovery requires a reachable transport and a checked recovery image."
        )
    record("flash_write_pending")
    output = cube("-d", str(image), "0x08000000", "-v")
    if "Download verified successfully" not in output:
        raise ValueError("CubeProgrammer did not confirm download verification")
    untouched = check_written(
        payload, before, read_flash(exe, serial, image.with_name("after.bin"))
    )
    record("readback_verified", untouched_pages=untouched)
    if progress is not None:
        progress(f"Flash verified: image readback exact, {untouched} untouched pages unchanged.")
    record("go_pending")
    output = cube("-g", "0x08000000")
    if "Start operation achieved successfully" not in output:
        raise ValueError("CubeProgrammer did not confirm GO")
    record("go_confirmed")
    if progress is not None:
        progress("CubeProgrammer confirmed GO; waiting for the selected application CDC.")
    app_port = wait_for_app(serial)
    record("application_cdc_returned", port=app_port)
    return app_port, untouched


def flash_erase_all(
    exe,
    serial,
    image,
    *,
    progress=None,
    evidence=None,
):
    """Mass-erase the whole STM32 Flash, then write one checked image.

    This deliberately discards Store/settings and every other page. It is an
    explicit manufacturing/service operation, not a guarded incremental update.
    """

    def record(stage, **fields):
        if evidence is not None:
            evidence(stage, **fields)

    payload = image.read_bytes()
    if not payload or len(payload) > sdk.DUMP_BYTES:
        raise ValueError("Complete image is empty or larger than STM32 Flash")
    expected = require_rom_dfu_only(serial)
    record("rom_dfu_matched", device=expected, mode="erase_all")
    if progress is not None:
        progress("Matched ROM DFU; mass-erasing the whole Flash (settings included).")
    record("erase_pending")
    run_selected_dfu(exe, serial, "-e", "all")
    record("erase_issued")
    wait_for_rom_dfu(serial)
    erased = read_flash(exe, serial, image.with_name("erased.bin"))
    if erased != b"\xff" * sdk.DUMP_BYTES:
        raise ValueError(
            "Mass erase did not clear Flash; check WRP/RDP and stop. No write was issued."
        )
    record("erased")
    if progress is not None:
        progress("Full erase verified; writing the complete image.")
    record("flash_write_pending")
    output = run_selected_dfu(exe, serial, "-d", str(image), "0x08000000", "-v")
    if "Download verified successfully" not in output:
        raise ValueError("CubeProgrammer did not confirm download verification")
    untouched = check_erased_write(
        payload, erased, read_flash(exe, serial, image.with_name("after.bin"))
    )
    record("readback_verified", erased_pages=untouched)
    if progress is not None:
        progress(f"Flash verified: image exact, {untouched} pages remain erased.")
    record("go_pending")
    output = run_selected_dfu(exe, serial, "-g", "0x08000000")
    if "Start operation achieved successfully" not in output:
        raise ValueError("CubeProgrammer did not confirm GO")
    record("go_confirmed")
    if progress is not None:
        progress("CubeProgrammer confirmed GO; waiting for the selected application CDC.")
    app_port = wait_for_app(serial)
    record("application_cdc_returned", port=app_port)
    return app_port, untouched


def flash_erase_all_with_receipt(receipt, exe, args, image, plan, progress):
    if receipt is None:
        return flash_erase_all(exe, args.serial, image, progress=progress)
    with receipt.open("x", encoding="ascii") as stream:

        def evidence(stage, **fields):
            write_receipt(stream, stage, **fields)

        evidence(
            "planned",
            schema_version=1,
            mode="erase_all",
            serial=args.serial,
            entry="rom_dfu",
            elf_sha256=plan["elf_sha256"],
            bin_sha256=plan["bin_sha256"],
            base=plan["base"],
            end_exclusive=plan["end_exclusive"],
            bytes=plan["bytes"],
        )
        try:
            return flash_erase_all(
                exe,
                args.serial,
                image,
                progress=progress,
                evidence=evidence,
            )
        except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            try:
                evidence("stopped", reason=str(exc) or type(exc).__name__)
            except OSError as receipt_error:
                print(
                    f"Could not finish receipt: {receipt_error}. Inspect the last persisted stage.",
                    file=sys.stderr,
                )
            raise


def flash_with_receipt(receipt, exe, args, image, plan, progress):
    installed_layout = require_installed_layout_sha256(
        getattr(args, "installed_layout_sha256", None)
    )
    options = {
        "installed_layout_sha256": installed_layout,
        "prove_normal_mode": bool(getattr(args, "prove_normal_mode", False)),
    }
    if receipt is None:
        return flash(exe, args.port, args.serial, image, progress=progress, **options)
    with receipt.open("x", encoding="ascii") as stream:

        def evidence(stage, **fields):
            write_receipt(stream, stage, **fields)

        evidence(
            "planned",
            schema_version=1,
            serial=args.serial,
            entry="rom_dfu" if args.from_rom_dfu else "application_cdc",
            elf_sha256=plan["elf_sha256"],
            installed_layout_sha256=installed_layout,
            bin_sha256=plan["bin_sha256"],
            base=plan["base"],
            end_exclusive=plan["end_exclusive"],
            bytes=plan["bytes"],
        )
        try:
            return flash(
                exe,
                args.port,
                args.serial,
                image,
                progress=progress,
                evidence=evidence,
                **options,
            )
        except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            try:
                evidence("stopped", reason=str(exc) or type(exc).__name__)
            except OSError as receipt_error:
                print(
                    f"Could not finish receipt: {receipt_error}. Inspect the last persisted stage.",
                    file=sys.stderr,
                )
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("--execute", action="store_true")
    entry = parser.add_mutually_exclusive_group()
    entry.add_argument("--port", help="Application CDC port for the normal handoff")
    entry.add_argument(
        "--from-rom-dfu",
        action="store_true",
        help="Recover a watch that is already in ROM DFU; does not trigger entry",
    )
    parser.add_argument("--serial")
    parser.add_argument(
        "--sha256", help="Expected SHA-256 of the selected ELF; required for writes"
    )
    parser.add_argument(
        "--installed-layout-sha256",
        help=(
            "Trusted SHA-256 of installed Flash [0x08000000, 0x0803C000); "
            "required for legacy writes"
        ),
    )
    parser.add_argument("--programmer", help="Full path to STM32_Programmer_CLI.exe if not on PATH")
    parser.add_argument("--receipt", type=Path, help="New JSONL evidence file for --execute")
    parser.add_argument(
        "--prove-normal-mode",
        action="store_true",
        help="Require CDC BREAK proof (also the default with --execute --port)",
    )
    parser.add_argument(
        "--require-bench-image",
        action="store_true",
        help="Require target BIN markers for the guarded deploy workflow",
    )
    parser.add_argument(
        "--erase-all",
        action="store_true",
        help=(
            "Mass-erase the entire Flash (Store/settings included), then write the "
            "image. Requires --execute --from-rom-dfu; not a guarded incremental update."
        ),
    )
    args = parser.parse_args(argv)
    if args.prove_normal_mode and not (args.execute and args.port):
        parser.error("--prove-normal-mode requires --execute with --port")
    if args.receipt is not None and not args.execute:
        parser.error("--receipt requires --execute")
    if args.erase_all:
        if args.installed_layout_sha256:
            parser.error("--erase-all does not use --installed-layout-sha256")
        if args.port or args.prove_normal_mode:
            parser.error("--erase-all requires manual ROM DFU entry, not --port")
        if args.execute and (
            sys.platform != "win32"
            or not args.from_rom_dfu
            or not re.fullmatch(r"[0-9A-F]{12}", args.serial or "")
            or not re.fullmatch(r"[0-9a-f]{64}", args.sha256 or "")
        ):
            parser.error(
                "--erase-all --execute requires Windows, --from-rom-dfu, --serial " "and --sha256"
            )
    elif args.execute and (
        sys.platform != "win32"
        or not (args.port or args.from_rom_dfu)
        or not re.fullmatch(r"[0-9A-F]{12}", args.serial or "")
        or not re.fullmatch(r"[0-9a-f]{64}", args.sha256 or "")
        or not _SHA256.fullmatch(args.installed_layout_sha256 or "")
    ):
        parser.error(
            "--execute requires Windows, --port or --from-rom-dfu, --serial, --sha256 "
            "and --installed-layout-sha256"
        )
    args.prove_normal_mode = bool(args.execute and args.port)
    try:
        with tempfile.TemporaryDirectory(prefix="crabit-dfu-") as tmp:
            image = Path(tmp) / "image.bin"
            plan = (
                prepare_full_image(args.elf, image)
                if args.erase_all
                else sdk.prepare_dfu(argparse.Namespace(elf=args.elf, output=image))
            )
            if not args.erase_all:
                check_legacy_write_span(sdk.FLASH_START, image.stat().st_size)
            if args.sha256 and args.sha256 != plan["elf_sha256"]:
                raise ValueError("ELF SHA-256 does not match the requested image")
            print(
                f"ELF {plan['elf_sha256']}\nBIN {plan['bin_sha256']}: "
                f"{plan['bytes']} bytes at {plan['base']}..{plan['end_exclusive']} (exclusive)",
                flush=True,
            )
            if args.require_bench_image:
                check_bench_image(image.read_bytes())
            if not args.execute:
                print("DRY RUN: no USB devices opened.")
                return 0
            if args.erase_all:
                print(
                    "FULL ERASE: mass erase the whole Flash (Store/settings included), "
                    "then write the image. No layout pin is used.",
                    flush=True,
                )
                exe = sdk.program("STM32_Programmer_CLI.exe", args.programmer)
                started = time.monotonic()
                port, _ = flash_erase_all_with_receipt(
                    args.receipt,
                    exe,
                    args,
                    image,
                    plan,
                    progress=lambda message: print(message, flush=True),
                )
                print(
                    f"PASS: full erase complete; application back on {port} "
                    f"in {time.monotonic() - started:.1f}s."
                )
                return 0
            print(
                "Programming the application only; no mass erase. "
                "Will check untouched pages before starting the app.",
                flush=True,
            )
            exe = sdk.program("STM32_Programmer_CLI.exe", args.programmer)
            started = time.monotonic()
            port, _ = flash_with_receipt(
                args.receipt,
                exe,
                args,
                image,
                plan,
                progress=lambda message: print(message, flush=True),
            )
            print(f"PASS: application back on {port} in {time.monotonic() - started:.1f}s.")
            return 0
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        reason = str(exc) or type(exc).__name__
        print(f"STM32 DFU stopped: {reason}. No automatic retry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
