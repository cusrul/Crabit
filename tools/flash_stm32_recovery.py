"""Offline-first tool for the single-USB resident-recovery layout, not a product flasher.

This writes only the application partition and its commit record. The resident
boot stage at 0x08000000 is written once, by an explicitly acknowledged
migration; ordinary updates never touch it. Every write is followed by a full
Flash readback and an untouched-region check. There is no retry or reset.

The installed-layout gate is available only through an explicit Python test
injection: ``execute(..., backend=...)`` proves the exact device/session/read
evidence and the backend's effective operations before simulating the same
three steps. It never opens USB, a programmer or a device. No CLI switch exists.

Legacy and migration writes require ``--installed-layout-sha256``, an
independent pin of installed Flash pages 0..119 [0x08000000, 0x0803C000);
Store/settings bytes are outside that identity. This pin is not the offline
layout gate.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

if __package__:
    from . import crabit_boot_record as boot, check_stm32_recovery_app as app_check
    from . import crabit_sdk as sdk, flash_stm32_dfu as dfu
else:
    import crabit_boot_record as boot
    import check_stm32_recovery_app as app_check
    import crabit_sdk as sdk
    import flash_stm32_dfu as dfu


def prove_simulated_layout(args, plan, backend):
    """Test-only: keep the draft gate out of ordinary recovery imports."""
    if getattr(backend, "simulated", False) is not True:
        raise ValueError("No verified live layout backend exists; no write was issued")
    if getattr(args, "migrate", False):
        raise ValueError("Layout gate refuses migration; no write was issued")
    if __package__:
        from . import crabit_stm32_layout_gate as gate
    else:
        import crabit_stm32_layout_gate as gate
    image = getattr(args, "layout_image_layout", None)
    if not isinstance(image, gate.Layout):
        raise ValueError("Layout gate needs the checked image layout; no write was issued")
    return gate.prove(backend, image, len(plan["payload"]), serial=args.serial)


def export_app(elf):
    data = elf.read_bytes()
    # Check and export the same snapshot; a second read could see another file.
    report = app_check.inspect_bytes(data)
    _, segments = sdk._parse_elf(data, base=boot.APP_BASE, limit=boot.APP_END)
    segments.sort()
    payload = b"".join(data[offset : offset + stop - start] for start, stop, offset in segments)
    if len(payload) != report["image_bytes"]:
        raise ValueError("Export does not match the checked application layout")
    msp, reset = boot._check_vectors(payload)
    if reset != int(report["reset_vector"], 16) or msp != int(report["initial_msp"], 16):
        raise ValueError("Export vectors differ from the checked application")
    return payload, report, hashlib.sha256(payload).hexdigest()


def load_boot(path, expected_sha):
    data = path.read_bytes()
    if expected_sha and hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError("Resident boot image SHA-256 does not match the requested image")
    if len(data) < 8 or len(data) > 0x4000:
        raise ValueError("Resident boot image must be 8..16384 bytes")
    msp, reset = boot._vectors(data)
    if (
        not 0x20000000 < msp <= 0x20010000
        or msp % 8
        or not reset & 1
        or not 0x08000000 + 8 <= reset - 1 <= 0x08000000 + len(data) - 2
    ):
        raise ValueError("Resident boot image has invalid reset vectors")
    return data


def build_plan(elf, *, sha256=None, boot_bin=None, boot_sha256=None, require_bench_image=False):
    """Build the checked write plan without opening any USB device."""
    payload, report, payload_sha = export_app(elf)
    dfu.check_legacy_write_span(boot.APP_BASE, len(payload))
    if sha256 and sha256 != report["elf_sha256"]:
        raise ValueError("ELF SHA-256 does not match the requested image")
    if require_bench_image:
        dfu.check_bench_image(payload)
    record = boot.encode(payload)
    boot_page = None
    boot_bytes = 0
    boot_sha = None
    if boot_bin:
        boot_page = load_boot(boot_bin, boot_sha256)
        boot_bytes = len(boot_page)
        boot_sha = hashlib.sha256(boot_page).hexdigest()
    return {
        "elf_path": str(Path(elf).resolve()),
        "payload": payload,
        "record": record,
        "payload_sha256": payload_sha,
        "app_crc": boot.application_crc(payload),
        "elf_sha256": report["elf_sha256"],
        "boot_page": boot_page,
        "boot_bytes": boot_bytes,
        "boot_sha256": boot_sha,
        "record_sha256": hashlib.sha256(record).hexdigest(),
        "require_bench_image": bool(require_bench_image),
    }


def revalidate_plan(plan):
    """Re-read the ELF path and refuse writes if the checked snapshot changed."""
    try:
        data = Path(plan["elf_path"]).read_bytes()
    except OSError as exc:
        raise ValueError(f"Application ELF is no longer readable: {exc}") from exc
    if hashlib.sha256(data).hexdigest() != plan["elf_sha256"]:
        raise ValueError("Application ELF changed after the checked plan; no write allowed")
    if plan.get("require_bench_image"):
        dfu.check_bench_image(plan["payload"])


def check_image(after, payload, boot_page, original):
    start = boot.APP_BASE - sdk.FLASH_START
    if after[start : start + len(payload)] != payload:
        raise ValueError("Application readback differs from the checked ELF")
    if (
        after[: len(boot_page)] != boot_page
        or after[len(boot_page) : 0x4000] != original[len(boot_page) : 0x4000]
    ):
        raise ValueError("Resident boot region changed or does not match the pinned image")
    if after[0x3C000:] != original[0x3C000:]:
        raise ValueError("Store or settings region changed during the update")


def execute(args, plan, backend=None):
    if plan["boot_page"] is None:
        raise ValueError("--boot-bin and --boot-sha256 are required for both update modes")
    # The plan may have been checked before a handoff. Re-check the exact source
    # and payload markers now so a changed file can never reach a write.
    revalidate_plan(plan)
    if backend is not None:
        # Explicit test-only injection: trusted enrollment, selected target,
        # current session, exact bounded reads and backend effective steps.
        proof = prove_simulated_layout(args, plan, backend)
        if proof.device != getattr(args, "layout_expected_device", proof.device):
            raise ValueError("ROM session changed since deploy preflight; no write was issued")
        if __package__:
            from . import crabit_stm32_layout_gate as gate
        else:
            import crabit_stm32_layout_gate as gate
        return gate.run(backend, proof)
    dfu.check_legacy_write_span(boot.APP_BASE, len(plan["payload"]))
    # The independent installed-layout pin must exist before any device access.
    installed_layout = dfu.require_installed_layout_sha256(
        getattr(args, "installed_layout_sha256", None)
    )
    exe = sdk.program("STM32_Programmer_CLI.exe", args.programmer)
    device = dfu.require_rom_dfu_only(args.serial)
    with tempfile.TemporaryDirectory(prefix="crabit-recovery-") as staging:
        staging = Path(staging)
        payload = staging / "app.bin"
        payload.write_bytes(plan["payload"])
        record_file = staging / "commit.bin"
        committed = boot.commit_page(plan["record"])
        record_file.write_bytes(committed)
        invalid_file = staging / "invalid-commit.bin"
        # A non-erased, invalid magic makes the download program the page
        # rather than potentially skipping a wholly erased (all-FF) input.
        invalid = b"\0" * 8 + b"\xff" * (len(committed) - 8)
        invalid_file.write_bytes(invalid)
        boot_file = staging / "resident.bin"
        boot_file.write_bytes(plan["boot_page"])
        with args.receipt.open("a", encoding="ascii") if args.receipt else _NoReceipt() as stream:

            def evidence(stage, **fields):
                if args.receipt:
                    dfu.write_receipt(stream, stage, **fields)

            evidence(
                "planned",
                schema_version=1,
                serial=args.serial,
                elf_sha256=plan["elf_sha256"],
                installed_layout_sha256=installed_layout,
                payload_sha256=plan["payload_sha256"],
                app_bytes=len(plan["payload"]),
                app_crc=f"0x{plan['app_crc']:08X}",
                record_sha256=plan["record_sha256"],
                migrate=bool(args.migrate),
                boot_sha256=plan["boot_sha256"],
            )
            evidence("rom_dfu_matched", device=device)
            before = dfu.read_flash(exe, args.serial, staging / "before.bin")
            dfu.require_rom_dfu_only(args.serial)
            dfu.refuse_reserved_identity(before)
            dfu.refuse_unpinned_legacy_layout(before, installed_layout)
            original = before
            if args.migrate:
                evidence("boot_write_pending")
                out = dfu.run_selected_dfu(
                    exe, args.serial, "-d", str(boot_file), "0x08000000", "-v"
                )
                if "Download verified successfully" not in out:
                    raise ValueError("CubeProgrammer did not confirm the resident boot download")
                after = dfu.read_flash(exe, args.serial, staging / "after-boot.bin")
                if after[: len(plan["boot_page"])] != plan["boot_page"]:
                    raise ValueError("Resident boot readback differs from the pinned image")
                if after[0x3C000:] != original[0x3C000:]:
                    raise ValueError("Store or settings changed during the boot migration")
                evidence("boot_verified", sha256=plan["boot_sha256"])
                before = after
                original = after
            elif before[: len(plan["boot_page"])] != plan["boot_page"]:
                raise ValueError(
                    "Resident boot region is absent or differs from the pinned image; "
                    "refusing an ordinary update"
                )
            else:
                evidence("boot_verified", sha256=plan["boot_sha256"])

            evidence("commit_invalidate_pending")
            out = dfu.run_selected_dfu(
                exe, args.serial, "-d", str(invalid_file), "0x08004000", "-v"
            )
            if "Download verified successfully" not in out:
                raise ValueError("CubeProgrammer did not confirm commit invalidation")
            after = dfu.read_flash(exe, args.serial, staging / "after-invalidate.bin")
            if after[0x4000:0x4800] != invalid:
                raise ValueError("Invalidated commit page readback differs")
            if after[:0x4000] != before[:0x4000] or after[0x4800:] != before[0x4800:]:
                raise ValueError("Flash outside the commit page changed during invalidation")
            evidence("commit_invalidated")

            evidence("app_write_pending")
            out = dfu.run_selected_dfu(exe, args.serial, "-d", str(payload), "0x08004800", "-v")
            if "Download verified successfully" not in out:
                raise ValueError("CubeProgrammer did not confirm the application download")
            after = dfu.read_flash(exe, args.serial, staging / "after-app.bin")
            check_image(after, plan["payload"], plan["boot_page"], original)
            if after[0x4000:0x4800] != invalid:
                raise ValueError("Invalidated commit page changed during application download")
            evidence("app_readback_verified", payload_sha256=plan["payload_sha256"])

            evidence("commit_write_pending")
            out = dfu.run_selected_dfu(exe, args.serial, "-d", str(record_file), "0x08004000", "-v")
            if "Download verified successfully" not in out:
                raise ValueError("CubeProgrammer did not confirm the commit record download")
            after = dfu.read_flash(exe, args.serial, staging / "after-commit.bin")
            if after[0x4000:0x4800] != committed:
                raise ValueError("Commit record readback differs from the checked record")
            check_image(after, plan["payload"], plan["boot_page"], original)
            evidence("commit_readback_verified", record_sha256=plan["record_sha256"])

            dfu.require_rom_dfu_only(args.serial)
            evidence("go_pending")
            out = dfu.run_selected_dfu(exe, args.serial, "-g", "0x08000000")
            if "Start operation achieved successfully" not in out:
                raise ValueError("CubeProgrammer did not confirm GO")
            evidence("go_confirmed")
            port = dfu.wait_for_app(args.serial)
            evidence("application_cdc_returned", port=port)
            return port


class _NoReceipt:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def run_plan(args, plan, backend=None):
    """Create new receipt evidence, execute one checked plan, and record any stop."""
    if args.receipt is not None:
        args.receipt.open("x", encoding="ascii").close()
    try:
        result = execute(args, plan, backend)
    except (OSError, ValueError, KeyboardInterrupt) as exc:
        if args.receipt is not None:
            try:
                with args.receipt.open("a", encoding="ascii") as stream:
                    dfu.write_receipt(stream, "stopped", reason=str(exc) or type(exc).__name__)
            except OSError as receipt_error:
                print(
                    f"Could not finish receipt: {receipt_error}. "
                    "The last persisted stage remains.",
                    file=sys.stderr,
                )
        raise
    if args.receipt is not None and backend is not None:
        # A distinct stage so no real deployment receipt verifier can accept it.
        with args.receipt.open("a", encoding="ascii") as stream:
            dfu.write_receipt(
                stream,
                "simulated",
                schema_version=1,
                layout=result.layout.value,
                writes=result.writes,
            )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="One-time write of the resident boot stage; explicitly acknowledged",
    )
    parser.add_argument("--accept-migration-risk", action="store_true")
    parser.add_argument("--serial")
    parser.add_argument("--sha256", help="Expected SHA-256 of the offset application ELF")
    parser.add_argument(
        "--installed-layout-sha256",
        help=(
            "Trusted SHA-256 of installed Flash [0x08000000, 0x0803C000); "
            "required for every write"
        ),
    )
    parser.add_argument("--boot-bin", type=Path, help="Pinned resident boot BIN")
    parser.add_argument("--boot-sha256", help="Expected SHA-256 of the resident boot BIN")
    parser.add_argument("--programmer", help="Full path to STM32_Programmer_CLI.exe")
    parser.add_argument("--receipt", type=Path, help="New JSONL evidence file")
    parser.add_argument(
        "--require-bench-image",
        action="store_true",
        help="Require the checked application payload to contain UsbDevBench markers",
    )
    args = parser.parse_args(argv)
    if args.execute and (
        sys.platform != "win32"
        or not re.fullmatch(r"[0-9A-F]{12}", args.serial or "")
        or not re.fullmatch(r"[0-9a-f]{64}", args.sha256 or "")
        or not re.fullmatch(r"[0-9a-fA-F]{64}", args.installed_layout_sha256 or "")
    ):
        parser.error("--execute requires Windows, --serial, --sha256 and --installed-layout-sha256")
    if args.receipt is not None and not args.execute:
        parser.error("--receipt requires --execute")
    if args.migrate and not args.execute:
        parser.error("--migrate requires --execute")
    if args.migrate and not args.accept_migration_risk:
        parser.error("--migrate requires --accept-migration-risk")
    try:
        plan = build_plan(
            args.elf,
            sha256=args.sha256,
            boot_bin=args.boot_bin,
            boot_sha256=args.boot_sha256,
            require_bench_image=args.require_bench_image,
        )
        print(
            f"ELF {plan['elf_sha256']}\nAPP {plan['payload_sha256']}: "
            f"{len(plan['payload'])} bytes at "
            f"0x{boot.APP_BASE:08X}..0x{boot.APP_BASE + len(plan['payload']):08X} (exclusive)\n"
            f"APP CRC 0x{plan['app_crc']:08X}; record {len(plan['record'])} bytes",
            flush=True,
        )
        if plan["boot_page"] is not None:
            print(f"BOOT {plan['boot_sha256']}: {plan['boot_bytes']} bytes", flush=True)
        if not args.execute:
            print(
                "DRY RUN: no USB devices opened. A normal update needs an already migrated "
                "watch; --migrate is a one-time, explicitly acknowledged layout change."
            )
            return 0
        port = run_plan(args, plan)
        print(f"PASS: application back on {port}. No automatic retry.", flush=True)
        return 0
    except (OSError, ValueError) as exc:
        print(f"Recovery layout tool stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
