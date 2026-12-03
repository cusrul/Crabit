"""Run one guarded development operation: STM32 flash/update, then BW16 UI check.

The default is an offline dry run. A real run needs ``--execute``, the selected
watch serial, the full ELF SHA-256 and a new ``--output`` directory. Supplying
``--boot-bin`` with ``--boot-sha256`` selects the already-migrated offset
recovery layout: only the application and commit record change, never the
resident boot stage, and ``--migrate`` is not accepted. Without those two flags
the existing whole-flash DFU workflow is used unchanged.

Each stage reuses the existing lower-level validations; this wrapper never
reconnects, retries, forces resets or falls back to another flashing command.
The application-CDC handoff and the UI verification both pass the lower stages'
CDC BREAK ``--prove-normal-mode`` requirement; if a lower stage cannot establish
or accept that proof, the run stops without verification.

The installed-layout gate is available only through an explicit Python test
injection: ``execute_recovery(args, backend=...)`` proves the selected target,
installed layout and session from an in-memory backend before the handoff. A
simulated completion returns nonzero and is never deployment evidence. No CLI
switch exists, so the SDK ``flash`` path is unchanged.
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time

if __package__:
    from . import crabit_debug as debug, crabit_sdk as sdk
    from . import enter_stm32_dfu as handoff, flash_stm32_dfu as dfu
    from . import flash_stm32_recovery as recovery
else:
    import crabit_debug as debug
    import crabit_sdk as sdk
    import enter_stm32_dfu as handoff
    import flash_stm32_dfu as dfu
    import flash_stm32_recovery as recovery


SHA256 = re.compile(r"[0-9a-f]{64}")
SERIAL = re.compile(r"[0-9A-F]{12}")
NONCE = re.compile(r"[0-9a-f]{8}")
# USB can enumerate before the UI task starts servicing the expiring
# BREAK request. This is only settling time, not evidence of application readiness.
POST_GO_SETTLE_SECONDS = 5
# A simulated test run never reuses the success status code, so the SDK route
# cannot turn a simulated receipt into ``written: True``.
SIMULATED_EXIT = 3
# Exact ordered evidence required from flash_stm32_dfu --receipt; anything else
# is ambiguous and blocks UI verification.
FLASH_STAGES = (
    "planned",
    "rom_dfu_matched",
    "flash_write_pending",
    "readback_verified",
    "go_pending",
    "go_confirmed",
    "application_cdc_returned",
)
# Exact ordered journal for an ordinary offset-recovery update. Migration is
# deliberately absent: this wrapper never rewrites the resident boot stage.
RECOVERY_STAGES = (
    "planned",
    "rom_dfu_matched",
    "boot_verified",
    "commit_invalidate_pending",
    "commit_invalidated",
    "app_write_pending",
    "app_readback_verified",
    "commit_write_pending",
    "commit_readback_verified",
    "go_pending",
    "go_confirmed",
    "application_cdc_returned",
)


def parse_args(argv=None):
    """Parse and validate the wrapper CLI; execute-only rules stay strict."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument(
        "--execute", action="store_true", help="Allow the flash and UI verification stages"
    )
    entry = parser.add_mutually_exclusive_group()
    entry.add_argument("--port", help="Application CDC port for the normal handoff")
    entry.add_argument(
        "--from-rom-dfu",
        action="store_true",
        help="Recover a watch already in ROM DFU; does not trigger entry",
    )
    parser.add_argument("--serial")
    parser.add_argument("--sha256", help="Full ELF SHA-256; required for --execute")
    parser.add_argument(
        "--installed-layout-sha256",
        help="Trusted SHA-256 of installed STM32 pages 0–119",
    )
    parser.add_argument(
        "--boot-bin",
        type=Path,
        help="Pinned resident boot BIN; with --boot-sha256 selects the offset recovery layout",
    )
    parser.add_argument(
        "--boot-sha256",
        help="Full SHA-256 of the resident boot BIN; required with --boot-bin",
    )
    parser.add_argument("--programmer", help="Full path to STM32_Programmer_CLI.exe if not on PATH")
    parser.add_argument("--output", type=Path, help="New directory for receipts and diagnostics")
    parser.add_argument(
        "--seconds", type=float, default=20, help="UI verification budget in seconds, (0, 600]"
    )
    args = parser.parse_args(argv)
    if not 0 < args.seconds <= 600:
        parser.error("--seconds must be in (0, 600]")
    if args.serial is not None and not SERIAL.fullmatch(args.serial):
        parser.error("--serial must be exactly 12 uppercase hexadecimal characters")
    if args.sha256 is not None and not SHA256.fullmatch(args.sha256):
        parser.error("--sha256 must be a full lowercase SHA-256")
    if (args.boot_bin is None) != (args.boot_sha256 is None):
        parser.error("--boot-bin and --boot-sha256 must be used together")
    if args.boot_sha256 is not None and not SHA256.fullmatch(args.boot_sha256):
        parser.error("--boot-sha256 must be a full lowercase SHA-256")
    if args.installed_layout_sha256 is not None and not SHA256.fullmatch(
        args.installed_layout_sha256
    ):
        parser.error("--installed-layout-sha256 must be a full lowercase SHA-256")
    if not args.execute:
        if args.port or args.from_rom_dfu:
            parser.error("--port and --from-rom-dfu require --execute")
        return args
    if sys.platform != "win32":
        parser.error("--execute requires Windows")
    if args.output is None:
        parser.error("--execute requires a new --output directory")
    if not (args.port or args.from_rom_dfu):
        parser.error("--execute requires --port or --from-rom-dfu")
    if args.serial is None:
        parser.error("--execute requires --serial")
    if args.sha256 is None:
        parser.error("--execute requires the full ELF --sha256")
    if args.installed_layout_sha256 is None:
        parser.error("--execute requires --installed-layout-sha256")
    return args


def run_stage(label, function, argv):
    """Call one pinned lower-stage main; any nonzero exit or exception stops."""
    try:
        code = function(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        return 1, f"{label} exited before completing (exit {code})"
    except KeyboardInterrupt:
        return 1, f"{label} interrupted; inspect the saved evidence before any further action"
    except Exception as exc:  # noqa: BLE001 - any stage exception must stop the run
        return 1, f"{label} raised {type(exc).__name__}: {exc}"
    if code != 0:
        return 1, f"{label} exited {code}"
    return 0, None


def read_flash_receipt(path, *, serial, elf_sha256, entry):
    """Return checked flash evidence; any gap or contradiction is a hard failure."""
    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Flash receipt is missing or unreadable: {exc}") from exc
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError as exc:
            raise ValueError("Flash receipt is not valid JSONL") from exc
        if not isinstance(record, dict) or not isinstance(record.get("stage"), str):
            raise ValueError("Flash receipt line is not a stage record")
        records.append(record)
    stopped = next((record for record in records if record["stage"] == "stopped"), None)
    if stopped is not None:
        raise ValueError(
            "Flash receipt records a stopped stage: "
            + str(stopped.get("reason") or "no reason recorded")
        )
    stages = [record["stage"] for record in records]
    if stages != list(FLASH_STAGES):
        raise ValueError(
            "Flash receipt stage sequence is ambiguous or incomplete: "
            + (", ".join(stages) or "empty")
        )
    planned, matched, readback, returned = records[0], records[1], records[3], records[-1]
    if type(planned.get("schema_version")) is not int or planned["schema_version"] != 1:
        raise ValueError("Flash receipt plan has an unsupported schema")
    if planned.get("serial") != serial:
        raise ValueError("Flash receipt serial does not match the selected watch")
    if planned.get("elf_sha256") != elf_sha256:
        raise ValueError("Flash receipt ELF SHA-256 does not match the requested image")
    if planned.get("entry") != entry:
        raise ValueError("Flash receipt entry mode does not match the requested handoff")
    device = rf"USB\VID_0483&PID_DF11\{serial}"
    if matched.get("device") != device:
        raise ValueError("Flash receipt ROM DFU instance does not match the selected watch")
    if not SHA256.fullmatch(str(planned.get("bin_sha256"))):
        raise ValueError("Flash receipt lacks a full BIN SHA-256")
    untouched = readback.get("untouched_pages")
    if type(untouched) is not int or untouched < 0:
        raise ValueError("Flash receipt lacks readback evidence")
    port = returned.get("port")
    if not isinstance(port, str) or not port:
        raise ValueError("Flash receipt lacks the application CDC return")
    return {
        "terminal_stage": "application_cdc_returned",
        "entry": entry,
        "rom_dfu_device": device,
        "bin_sha256": planned["bin_sha256"],
        "application_cdc_port": port,
        "untouched_pages": untouched,
    }


def recovery_plan(args):
    """Build the offline recovery plan; any mismatch stops before a handoff."""
    return recovery.build_plan(
        args.elf.resolve(),
        sha256=args.sha256,
        boot_bin=args.boot_bin.resolve(),
        boot_sha256=args.boot_sha256,
        require_bench_image=True,
    )


def print_recovery_plan(plan):
    base = recovery.boot.APP_BASE
    print(
        f"RECOVERY APP {plan['payload_sha256']}: {len(plan['payload'])} bytes at "
        f"0x{base:08X}..0x{base + len(plan['payload']):08X} (exclusive)\n"
        f"RECOVERY BOOT {plan['boot_sha256']}: {plan['boot_bytes']} bytes; "
        f"APP CRC 0x{plan['app_crc']:08X}",
        flush=True,
    )


def read_recovery_receipt(path, *, serial, plan, entry):
    """Return checked offset-recovery evidence; any gap or contradiction fails."""
    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Recovery receipt is missing or unreadable: {exc}") from exc
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError as exc:
            raise ValueError("Recovery receipt is not valid JSONL") from exc
        if not isinstance(record, dict) or not isinstance(record.get("stage"), str):
            raise ValueError("Recovery receipt line is not a stage record")
        records.append(record)
    stopped = next((record for record in records if record["stage"] == "stopped"), None)
    if stopped is not None:
        raise ValueError(
            "Recovery receipt records a stopped stage: "
            + str(stopped.get("reason") or "no reason recorded")
        )
    stages = [record["stage"] for record in records]
    if stages != list(RECOVERY_STAGES):
        raise ValueError(
            "Recovery receipt stage sequence is ambiguous or incomplete: "
            + (", ".join(stages) or "empty")
        )
    fields = {record["stage"]: record for record in records}
    planned = fields["planned"]
    if type(planned.get("schema_version")) is not int or planned["schema_version"] != 1:
        raise ValueError("Recovery receipt plan has an unsupported schema")
    if planned.get("serial") != serial:
        raise ValueError("Recovery receipt serial does not match the selected watch")
    if planned.get("elf_sha256") != plan["elf_sha256"]:
        raise ValueError("Recovery receipt ELF SHA-256 does not match the requested image")
    if planned.get("payload_sha256") != plan["payload_sha256"]:
        raise ValueError("Recovery receipt payload SHA-256 does not match the checked app")
    if planned.get("boot_sha256") != plan["boot_sha256"]:
        raise ValueError("Recovery receipt resident SHA-256 does not match the pinned boot")
    if planned.get("app_bytes") != len(plan["payload"]):
        raise ValueError("Recovery receipt application size does not match the checked app")
    if planned.get("app_crc") != f"0x{plan['app_crc']:08X}":
        raise ValueError("Recovery receipt application CRC does not match the checked app")
    if planned.get("record_sha256") != plan["record_sha256"]:
        raise ValueError("Recovery receipt commit SHA-256 does not match the checked record")
    if type(planned.get("migrate")) is not bool or planned["migrate"] is not False:
        raise ValueError("Recovery receipt does not prove an ordinary application-only update")
    device = rf"USB\VID_0483&PID_DF11\{serial}"
    if fields["rom_dfu_matched"].get("device") != device:
        raise ValueError("Recovery receipt ROM DFU instance does not match the selected watch")
    if fields["boot_verified"].get("sha256") != plan["boot_sha256"]:
        raise ValueError("Recovery receipt does not verify the pinned resident boot image")
    if fields["app_readback_verified"].get("payload_sha256") != plan["payload_sha256"]:
        raise ValueError("Recovery receipt does not verify the exact application readback")
    if fields["commit_readback_verified"].get("record_sha256") != plan["record_sha256"]:
        raise ValueError("Recovery receipt does not verify the exact commit readback")
    port = fields["application_cdc_returned"].get("port")
    if not isinstance(port, str) or not port:
        raise ValueError("Recovery receipt lacks the application CDC return")
    return {
        "terminal_stage": "application_cdc_returned",
        "entry": entry,
        "rom_dfu_device": device,
        "payload_sha256": plan["payload_sha256"],
        "boot_sha256": plan["boot_sha256"],
        "app_bytes": len(plan["payload"]),
        "app_crc": planned["app_crc"],
        "record_sha256": plan["record_sha256"],
        "migrate": False,
        "application_cdc_port": port,
    }


def read_runtime_report(directory, *, serial):
    """Return checked UI evidence; an unverified report never counts as success."""
    path = directory / "report.json"
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"UI verification report is missing: {exc}") from exc
    except ValueError as exc:
        raise ValueError("UI verification report is not valid JSON") from exc
    if not isinstance(spec, dict):
        raise ValueError("UI verification report is not an object")
    if spec.get("serial") != serial:
        raise ValueError("UI verification report serial does not match the selected watch")
    if spec.get("status") != "verified":
        reason = spec.get("reason") or spec.get("status") or "missing status"
        raise ValueError(f"UI verification did not establish a verified status: {reason}")
    if spec.get("normal_mode") != "cdc_break_verified":
        raise ValueError("UI verification did not prove normal mode with a CDC BREAK reply")
    ui = spec.get("ui")
    if not isinstance(ui, dict):
        raise ValueError("UI verification report lacks UI evidence")
    if ui.get("start_reply") != "QUEUED":
        raise ValueError("UI verification report lacks an accepted start request")
    if not NONCE.fullmatch(str(ui.get("nonce"))):
        raise ValueError("UI verification report lacks a start request nonce")
    session = ui.get("session")
    if type(session) is not int or not 0x8000 <= session <= 0xFFFF:
        raise ValueError("UI verification report lacks an allocated UI session")
    confirmed, closed = ui.get("confirmed_seq"), ui.get("closed_seq")
    if type(confirmed) is not int or type(closed) is not int or not confirmed < closed:
        raise ValueError("UI verification report lacks ordered claim and close records")
    if ui.get("restore_confirmed") is not True:
        raise ValueError("UI verification report does not confirm STM32 display restore")
    for name in ("events.jsonl", "timeline.txt"):
        evidence = directory / name
        if not evidence.is_file() or evidence.stat().st_size == 0:
            raise ValueError(f"UI verification diagnostics are missing: {name}")
    return {
        "report": f"{directory.name}/report.json",
        "normal_mode": spec["normal_mode"],
        "session": session,
        "confirmed_seq": confirmed,
        "closed_seq": closed,
        "restore_confirmed": True,
    }


def receipt_hint(path):
    """Best-effort terminal stage for a failed flash; never a success signal."""
    try:
        records = [json.loads(line) for line in path.read_text(encoding="ascii").splitlines()]
    except (OSError, ValueError):
        return {}
    stages = [
        record["stage"]
        for record in records
        if isinstance(record, dict) and isinstance(record.get("stage"), str)
    ]
    if not stages:
        return {}
    hint = {"terminal_stage": stages[-1]}
    if stages[-1] == "stopped":
        for record in reversed(records):
            if isinstance(record, dict) and record.get("stage") == "stopped":
                reason = record.get("reason")
                if isinstance(reason, str) and reason:
                    hint["receipt_reason"] = reason
                break
    return hint


def runtime_hint(directory, *, serial):
    """Best-effort report status/reason for a failed UI stage; never success."""
    try:
        spec = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(spec, dict) or spec.get("serial") != serial:
        return {}
    hint = {}
    if isinstance(spec.get("status"), str):
        hint["report_status"] = spec["status"]
    if isinstance(spec.get("reason"), str) and spec["reason"]:
        hint["reason"] = spec["reason"]
    return hint


def write_summary(path, summary):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(summary, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def summarize_failure(output, summary):
    """Persist the summary and report the first failed stage; always nonzero."""
    summary["status"] = "failed"
    try:
        write_summary(output / "result.json", summary)
    except OSError as exc:
        print(f"Deploy stopped: could not write the result summary: {exc}", file=sys.stderr)
        return 1
    stage = "flash" if summary["flash"]["status"] == "failed" else "runtime"
    reason = summary[stage].get("reason") or summary[stage]["status"]
    print(f"Deploy stopped in the {stage} stage: {reason}. No automatic retry.", file=sys.stderr)
    print(f"Summary: {output / 'result.json'}", file=sys.stderr)
    return 1


def dry_run(args):
    """Run only the offline image check; never create the output directory."""
    if args.boot_bin is not None:
        try:
            plan = recovery_plan(args)
        except (OSError, ValueError) as exc:
            print(
                f"Deploy stopped during the offline recovery check: {exc}. "
                "No device was opened.",
                file=sys.stderr,
            )
            return 1
        print_recovery_plan(plan)
        print(
            "DRY RUN: no device opened and nothing written. Add --execute with --serial, "
            "--sha256, --installed-layout-sha256 and a new --output directory to update and verify."
        )
        if args.output is not None:
            print(f"Would use new directory: {args.output.resolve()}")
        return 0
    elf = args.elf.resolve()
    argv = ["--require-bench-image"]
    if args.serial:
        argv += ["--serial", args.serial]
    if args.sha256:
        argv += ["--sha256", args.sha256]
    argv.append(str(elf))
    code, error = run_stage("flash stage", dfu.main, argv)
    if code:
        print(
            f"Deploy stopped during the offline check: {error}. No device was opened.",
            file=sys.stderr,
        )
        return 1
    print(
        "DRY RUN: no device opened and nothing written. Add --execute with --serial, "
        "--sha256, --installed-layout-sha256 and a new --output directory to flash and verify."
    )
    if args.output is not None:
        print(f"Would use new directory: {args.output.resolve()}")
    return 0


def verify_after_startup(argv):
    print(
        f"CDC returned; allowing {POST_GO_SETTLE_SECONDS}s for application startup "
        "before the first diagnostic probe.",
        flush=True,
    )
    time.sleep(POST_GO_SETTLE_SECONDS)
    return debug.main(argv)


def verify_runtime(args, output, summary):
    """Run the mandatory UI stage and persist a failure; return None on success."""
    runtime_dir = output / "verify-ui"
    runtime_argv = [
        "verify-ui",
        "--serial",
        args.serial,
        "--output",
        str(runtime_dir),
        "--seconds",
        str(args.seconds),
        "--prove-normal-mode",
        "--execute",
    ]
    summary["runtime"]["post_go_settle_seconds"] = POST_GO_SETTLE_SECONDS
    code, error = run_stage("UI verification", verify_after_startup, runtime_argv)
    if code:
        hint = runtime_hint(runtime_dir, serial=args.serial)
        reason = hint.pop("reason", None) or error
        summary["runtime"].update(status="failed", reason=reason, **hint)
        return summarize_failure(output, summary)
    try:
        evidence = read_runtime_report(runtime_dir, serial=args.serial)
    except ValueError as exc:
        summary["runtime"].update(status="failed", reason=str(exc))
        return summarize_failure(output, summary)
    summary["runtime"].update(status="verified", **evidence)
    return None


def execute(args):
    elf = args.elf.resolve()
    if not elf.is_file():
        print(f"Deploy stopped: ELF not found: {elf}. No device was opened.", file=sys.stderr)
        return 1
    entry = "rom_dfu" if args.from_rom_dfu else "application_cdc"
    output = args.output.resolve()
    try:
        output.mkdir(parents=True)  # Fresh leaf only; never reuse prior evidence.
    except OSError as exc:
        print(
            f"Deploy stopped: cannot create a fresh output directory {output}: {exc}",
            file=sys.stderr,
        )
        return 1
    receipt = output / "flash.jsonl"
    runtime_dir = output / "verify-ui"
    summary = {
        "schema_version": 1,
        "operation": "crabit-deploy",
        "serial": args.serial,
        "elf": {"path": str(elf), "sha256": args.sha256},
        "entry": entry,
        "flash": {"status": "not_run", "receipt": receipt.name},
        "runtime": {"status": "not_run", "report": f"{runtime_dir.name}/report.json"},
    }

    flash_argv = [
        "--execute",
        "--require-bench-image",
        "--serial",
        args.serial,
        "--sha256",
        args.sha256,
        "--installed-layout-sha256",
        args.installed_layout_sha256,
        "--receipt",
        str(receipt),
    ]
    if args.port:
        # Normal-mode proof is required only for the application-CDC handoff; a
        # watch already in ROM DFU has no application CDC to prove.
        flash_argv += ["--port", args.port, "--prove-normal-mode"]
    else:
        flash_argv.append("--from-rom-dfu")
    if args.programmer:
        flash_argv += ["--programmer", args.programmer]
    flash_argv.append(str(elf))
    code, error = run_stage("flash stage", dfu.main, flash_argv)
    if code:
        hint = receipt_hint(receipt)
        reason = hint.pop("receipt_reason", None) or error
        summary["flash"].update(status="failed", reason=reason, **hint)
        return summarize_failure(output, summary)
    try:
        evidence = read_flash_receipt(
            receipt, serial=args.serial, elf_sha256=args.sha256, entry=entry
        )
    except ValueError as exc:
        summary["flash"].update(status="failed", reason=str(exc), **receipt_hint(receipt))
        return summarize_failure(output, summary)
    summary["flash"].update(status="passed", **evidence)
    failed = verify_runtime(args, output, summary)
    if failed is not None:
        return failed
    summary["status"] = "passed"
    try:
        write_summary(output / "result.json", summary)
    except OSError as exc:
        print(f"Deploy stopped: could not write the result summary: {exc}", file=sys.stderr)
        return 1
    print(f"PASS: flash readback and UI verification succeeded; {output}")
    return 0


def execute_recovery(args, backend=None):
    """Update an already-migrated offset layout with one exact recovery journal."""
    elf = args.elf.resolve()
    if not elf.is_file():
        print(f"Deploy stopped: ELF not found: {elf}. No device was opened.", file=sys.stderr)
        return 1
    try:
        plan = recovery_plan(args)
    except (OSError, ValueError) as exc:
        print(
            f"Deploy stopped during the offline recovery check: {exc}. No device was opened.",
            file=sys.stderr,
        )
        return 1
    entry = "rom_dfu" if args.from_rom_dfu else "application_cdc"
    simulated = backend is not None
    installed_pin = getattr(args, "installed_layout_sha256", None)
    if not simulated and not SHA256.fullmatch(installed_pin or ""):
        print("Unknown installed layout: supply --installed-layout-sha256.", file=sys.stderr)
        return 1
    if simulated:
        # One common gate before the first mutating request, including the CDC
        # handoff on the application route. Only tests inject a backend.
        try:
            proof = recovery.prove_simulated_layout(args, plan, backend)
        except ValueError as exc:
            print(
                f"Deploy stopped during the offline layout gate: {exc}. No device was opened.",
                file=sys.stderr,
            )
            return 1
    output = args.output.resolve()
    try:
        output.mkdir(parents=True)  # Fresh leaf only; never reuse prior evidence.
    except OSError as exc:
        print(
            f"Deploy stopped: cannot create a fresh output directory {output}: {exc}",
            file=sys.stderr,
        )
        return 1
    receipt = output / "flash.jsonl"
    summary = {
        "schema_version": 1,
        "operation": "crabit-deploy",
        "serial": args.serial,
        "elf": {"path": str(elf), "sha256": args.sha256},
        "entry": entry,
        "recovery": {
            "boot_bin": str(args.boot_bin.resolve()),
            "boot_sha256": plan["boot_sha256"],
            "payload_sha256": plan["payload_sha256"],
            "app_bytes": len(plan["payload"]),
            "app_crc": f"0x{plan['app_crc']:08X}",
            "migrate": False,
        },
        "flash": {"status": "not_run", "receipt": receipt.name},
        "runtime": {"status": "not_run", "report": "verify-ui/report.json"},
    }
    if simulated:
        summary["layout_gate"] = {
            "backend": "in-memory",
            "layout": proof.layout.value,
        }
    else:
        try:
            sdk.program("STM32_Programmer_CLI.exe", args.programmer)
        except (OSError, ValueError) as exc:
            summary["flash"].update(
                status="failed", reason=str(exc), terminal_stage="preflight_failed"
            )
            return summarize_failure(output, summary)
        if args.port:
            # One guarded normal-mode proof and handoff; recovery never resets or retries.
            try:
                device = handoff.enter(args.port, args.serial, prove_normal_mode=True)
            except KeyboardInterrupt:
                summary["flash"].update(
                    status="failed",
                    reason=(
                        "CDC handoff interrupted; inspect the watch state before any further action"
                    ),
                    terminal_stage="handoff_failed",
                )
                return summarize_failure(output, summary)
            except Exception as exc:  # noqa: BLE001 - any handoff failure must stop
                summary["flash"].update(
                    status="failed",
                    reason=f"CDC handoff failed: {type(exc).__name__}: {exc}",
                    terminal_stage="handoff_failed",
                )
                return summarize_failure(output, summary)
            expected = rf"USB\VID_0483&PID_DF11\{args.serial}"
            if not isinstance(device, str) or device.upper() != expected:
                summary["flash"].update(
                    status="failed",
                    reason="CDC handoff returned a different ROM DFU identity; no write allowed",
                    terminal_stage="handoff_failed",
                )
                return summarize_failure(output, summary)
            summary["flash"]["handoff"] = "completed"
    recovery_args = argparse.Namespace(
        serial=args.serial,
        programmer=None if simulated else args.programmer,
        receipt=receipt,
        migrate=False,
        installed_layout_sha256=installed_pin,
        layout_image_layout=getattr(args, "layout_image_layout", None),
        layout_expected_device=proof.device if simulated else None,
    )
    try:
        if simulated:
            result = recovery.run_plan(recovery_args, plan, backend=backend)
        else:
            result = recovery.run_plan(recovery_args, plan)
    except KeyboardInterrupt:
        error = (
            "recovery flash stage interrupted; inspect the saved evidence "
            "before any further action"
        )
    except Exception as exc:  # noqa: BLE001 - any lower-stage exception must stop
        error = f"recovery flash stage raised {type(exc).__name__}: {exc}"
    else:
        error = None
    if error is not None:
        if simulated:
            summary["layout_gate"]["writes"] = len(backend.writes)
        hint = receipt_hint(receipt)
        reason = hint.pop("receipt_reason", None) or error
        summary["flash"].update(status="failed", reason=reason, **hint)
        return summarize_failure(output, summary)
    if simulated:
        summary["flash"].update(
            status="simulated", terminal_stage="simulated", layout=result.layout.value
        )
        summary["layout_gate"]["writes"] = result.writes
        summary["runtime"].update(status="not_run_simulated")
        summary["status"] = "simulated"
        try:
            write_summary(output / "result.json", summary)
        except OSError as exc:
            print(f"Deploy stopped: could not write the summary: {exc}", file=sys.stderr)
            return 1
        print(
            f"SIMULATED: {result.writes} exact in-memory write step(s); no device was opened, "
            "no hardware write occurred and this is not deployment evidence."
        )
        return SIMULATED_EXIT
    try:
        evidence = read_recovery_receipt(receipt, serial=args.serial, plan=plan, entry=entry)
    except ValueError as exc:
        summary["flash"].update(status="failed", reason=str(exc), **receipt_hint(receipt))
        return summarize_failure(output, summary)
    summary["flash"].update(status="passed", **evidence)
    failed = verify_runtime(args, output, summary)
    if failed is not None:
        return failed
    summary["status"] = "passed"
    try:
        write_summary(output / "result.json", summary)
    except OSError as exc:
        print(f"Deploy stopped: could not write the result summary: {exc}", file=sys.stderr)
        return 1
    print(f"PASS: recovery readback and UI verification succeeded; {output}")
    return 0


def main(argv=None):
    args = parse_args(argv)
    if not args.execute:
        return dry_run(args)
    if args.boot_bin is not None:
        return execute_recovery(args)
    return execute(args)


if __name__ == "__main__":
    raise SystemExit(main())
