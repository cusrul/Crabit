"""Offline tests for tools/crabit_deploy.py; no device or subprocess is used."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from tools import crabit_boot_record as boot
from tools import crabit_deploy as deploy
from tools import flash_stm32_dfu as dfu
from tools import flash_stm32_recovery as recovery


SERIAL = "208F398D4834"
SHA = "a" * 64
BIN = "b" * 64
DEVICE = rf"USB\VID_0483&PID_DF11\{SERIAL}"
RECOVERY_BOOT_DATA = struct.pack("<II", 0x20010000, 0x08000009) + b"\xa5" * 24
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


def make_bench_payload(size=512):
    markers = b"".join(dfu.BENCH_MARKERS.values())
    return struct.pack("<II", 0x20010000, boot.APP_BASE + 9) + b"\x5a" * (size - 8) + markers


def make_offset_elf(path, payload):
    phoff = 52
    payload_start = phoff + 32
    header = bytearray(payload_start)
    header[:7] = b"\x7fELF\x01\x01\x01"
    header[16:20] = b"\x02\x00\x28\x00"
    (reset,) = struct.unpack_from("<I", payload, 4)
    struct.pack_into("<II", header, 24, reset, phoff)
    struct.pack_into("<HH", header, 42, 32, 1)
    struct.pack_into(
        "<6I",
        header,
        phoff,
        1,
        payload_start,
        boot.APP_BASE,
        boot.APP_BASE,
        len(payload),
        len(payload),
    )
    path.write_bytes(bytes(header) + payload)
    return path


def flash_records(*, elf_sha=SHA, entry="application_cdc", port="COM13"):
    records = []
    for stage in deploy.FLASH_STAGES:
        fields = {}
        if stage == "planned":
            fields = dict(
                schema_version=1,
                serial=SERIAL,
                entry=entry,
                elf_sha256=elf_sha,
                bin_sha256=BIN,
                base="0x08000000",
                end_exclusive="0x08000004",
                bytes=4,
            )
        elif stage == "rom_dfu_matched":
            fields = dict(device=rf"USB\VID_0483&PID_DF11\{SERIAL}")
        elif stage == "readback_verified":
            fields = dict(untouched_pages=127)
        elif stage == "application_cdc_returned":
            fields = dict(port=port)
        records.append(dict(stage=stage, **fields))
    return records


def jsonl(records):
    return "\n".join(json.dumps(record) for record in records) + "\n"


def runtime_payload(**overrides):
    report = {
        "serial": SERIAL,
        "status": "verified",
        "normal_mode": "cdc_break_verified",
        "ui": {
            "nonce": "01234567",
            "start_reply": "QUEUED",
            "session": 0x8001,
            "confirmed_seq": 5,
            "closed_seq": 9,
            "restore_confirmed": True,
        },
    }
    report.update(overrides)
    return report


def write_runtime(directory, report):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(json.dumps(report) + "\n", encoding="utf-8")
    (directory / "events.jsonl").write_text("{}\n", encoding="ascii")
    (directory / "timeline.txt").write_text("# timeline\n", encoding="ascii")


class DeployTest(unittest.TestCase):
    def setUp(self):
        self.staging = tempfile.TemporaryDirectory()
        self.addCleanup(self.staging.cleanup)
        # The execute contract is Windows-only; keep these offline tests portable.
        self.platform = patch.object(deploy.sys, "platform", "win32")
        self.platform.start()
        self.addCleanup(self.platform.stop)
        self.settle = self.enterContext(patch.object(deploy.time, "sleep"))
        self.root = Path(self.staging.name)
        self.elf = self.root / "image.elf"
        self.elf.write_bytes(b"lower stage is mocked; contents are not parsed here")
        self.output = self.root / "out"
        self.recovery_payload = make_bench_payload()
        self.recovery_elf = make_offset_elf(self.root / "recovery.elf", self.recovery_payload)
        self.recovery_elf_sha = hashlib.sha256(self.recovery_elf.read_bytes()).hexdigest()
        self.boot_bin = self.root / "resident.bin"
        self.boot_bin.write_bytes(RECOVERY_BOOT_DATA)
        self.boot_sha = hashlib.sha256(RECOVERY_BOOT_DATA).hexdigest()

    def execute_args(self, *extra, output=None, sha=SHA, port=("COM13",), entry=None):
        argv = [
            str(self.elf),
            "--execute",
            "--sha256",
            sha,
            "--installed-layout-sha256",
            "a" * 64,
            "--serial",
            SERIAL,
            "--output",
            str(output or self.output),
        ]
        if port:
            argv += ["--port", port[0]]
        if entry:
            argv.append(entry)
        return argv + list(extra)

    def recovery_args(
        self, *extra, output=None, port=("COM13",), entry=None, sha=None, boot_sha=None
    ):
        argv = [
            str(self.recovery_elf),
            "--execute",
            "--sha256",
            sha or self.recovery_elf_sha,
            "--serial",
            SERIAL,
            "--output",
            str(output or self.output),
            "--boot-bin",
            str(self.boot_bin),
            "--boot-sha256",
            boot_sha or self.boot_sha,
            "--installed-layout-sha256",
            "a" * 64,
        ]
        if port:
            argv += ["--port", port[0]]
        if entry:
            argv.append(entry)
        return argv + list(extra)

    def recovery_plan(self):
        return recovery.build_plan(
            self.recovery_elf,
            sha256=self.recovery_elf_sha,
            boot_bin=self.boot_bin,
            boot_sha256=self.boot_sha,
            require_bench_image=True,
        )

    def recovery_records(
        self,
        *,
        elf_sha=None,
        payload_sha=None,
        boot_sha=None,
        record_sha=None,
        serial=SERIAL,
        migrate=False,
        device=DEVICE,
        port="COM13",
    ):
        plan = self.recovery_plan()
        fields = {
            "planned": dict(
                schema_version=1,
                serial=serial,
                elf_sha256=elf_sha or self.recovery_elf_sha,
                payload_sha256=payload_sha or plan["payload_sha256"],
                app_bytes=len(self.recovery_payload),
                app_crc=f"0x{plan['app_crc']:08X}",
                record_sha256=record_sha or plan["record_sha256"],
                migrate=migrate,
                boot_sha256=boot_sha or self.boot_sha,
            ),
            "rom_dfu_matched": dict(device=device),
            "boot_verified": dict(sha256=boot_sha or self.boot_sha),
            "app_readback_verified": dict(payload_sha256=payload_sha or plan["payload_sha256"]),
            "commit_readback_verified": dict(record_sha256=record_sha or plan["record_sha256"]),
            "application_cdc_returned": dict(port=port),
        }
        return [dict(stage=stage, **fields.get(stage, {})) for stage in RECOVERY_STAGES]

    def recovery_runner(self, records=None, error=None, capture=None, port="COM13"):
        def run(args, plan):
            if capture is not None:
                capture.append((args, plan))
            lines = records
            if lines is None and error is None:
                lines = self.recovery_records(port=port)
            if lines is not None:
                args.receipt.write_text(jsonl(lines), encoding="ascii")
            if error is not None:
                raise error
            return port

        return run

    def flash_runner(self, records=None, code=0, capture=None):
        lines = jsonl(records if records is not None else flash_records())

        def run(argv):
            if capture is not None:
                capture.append(list(argv))
            Path(argv[argv.index("--receipt") + 1]).write_text(lines, encoding="ascii")
            return code

        return run

    def runtime_runner(self, report=None, code=0, capture=None):
        payload = report if report is not None else runtime_payload()

        def run(argv):
            if capture is not None:
                capture.append(list(argv))
            write_runtime(Path(argv[argv.index("--output") + 1]), payload)
            return code

        return run

    def rejected(self, argv):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                deploy.main(argv)
        self.assertEqual(caught.exception.code, 2)
        self.assertFalse(self.output.exists())

    def test_default_is_a_dry_run_that_never_opens_hardware_or_writes(self):
        with (
            patch.object(deploy.dfu, "main", return_value=0) as flash,
            patch.object(deploy.debug, "main") as runtime,
        ):
            self.assertEqual(
                deploy.main(
                    [
                        str(self.elf),
                        "--output",
                        str(self.output),
                        "--serial",
                        SERIAL,
                        "--sha256",
                        SHA,
                    ]
                ),
                0,
            )
        flash.assert_called_once()
        argv = flash.call_args.args[0]
        self.assertNotIn("--execute", argv)
        self.assertNotIn("--receipt", argv)
        self.assertIn("--require-bench-image", argv)
        self.assertIn("--sha256", argv)
        runtime.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_dry_run_reports_offline_check_failure(self):
        with (
            patch.object(deploy.dfu, "main", return_value=1) as flash,
            patch.object(deploy.debug, "main") as runtime,
        ):
            self.assertEqual(deploy.main([str(self.elf)]), 1)
        flash.assert_called_once()
        runtime.assert_not_called()

    def test_execute_requires_the_existing_strict_arguments(self):
        base = [str(self.elf), "--execute"]
        cases = [
            base + ["--serial", SERIAL, "--sha256", SHA],  # no --output
            base + ["--serial", SERIAL, "--output", str(self.output)],  # no --sha256
            base + ["--sha256", SHA, "--output", str(self.output)],  # no --serial
            base
            + ["--serial", SERIAL, "--sha256", SHA, "--output", str(self.output)],  # no entry mode
            [
                str(self.elf),
                "--execute",
                "--serial",
                SERIAL,
                "--sha256",
                SHA.upper(),
                "--output",
                str(self.output),
                "--port",
                "COM13",
            ],  # not lowercase hex
            [
                str(self.elf),
                "--execute",
                "--serial",
                SERIAL.lower(),
                "--sha256",
                SHA,
                "--output",
                str(self.output),
                "--port",
                "COM13",
            ],  # not uppercase serial
            self.execute_args(entry="--from-rom-dfu"),  # both entry modes
            [str(self.elf), "--port", "COM13"],  # entry flag without --execute
            [str(self.elf), "--sha256", "abc"],  # truncated SHA even for a dry run
        ]
        with (
            patch.object(deploy.dfu, "main", return_value=0) as flash,
            patch.object(deploy.debug, "main") as runtime,
        ):
            for argv in cases:
                with self.subTest(argv=argv):
                    self.rejected(argv)
            flash.assert_not_called()
            runtime.assert_not_called()

    def test_execute_requires_windows_for_the_lower_stage_handoff(self):
        with (
            patch.object(deploy.sys, "platform", "linux"),
            patch.object(deploy.dfu, "main", return_value=0) as flash,
        ):
            self.rejected(self.execute_args())
        flash.assert_not_called()

    def test_existing_output_directory_is_rejected_before_any_stage(self):
        self.output.mkdir()
        with (
            patch.object(deploy.dfu, "main", return_value=0) as flash,
            patch.object(deploy.debug, "main") as runtime,
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        flash.assert_not_called()
        runtime.assert_not_called()

    def test_flat_execute_without_installed_layout_pin_is_rejected(self):
        argv = self.execute_args()
        index = argv.index("--installed-layout-sha256")
        del argv[index : index + 2]
        with patch.object(deploy.dfu, "main") as flash:
            self.rejected(argv)
            flash.assert_not_called()

    def test_missing_elf_is_not_repointed_and_no_output_is_created(self):
        missing = self.root / "absent.elf"
        argv = [
            str(missing),
            "--execute",
            "--serial",
            SERIAL,
            "--sha256",
            SHA,
            "--installed-layout-sha256",
            "a" * 64,
            "--output",
            str(self.output),
            "--port",
            "COM13",
        ]
        with (
            patch.object(deploy.dfu, "main", return_value=0) as flash,
            patch.object(deploy.debug, "main") as runtime,
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(argv), 1)
        flash.assert_not_called()
        runtime.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_success_writes_one_summary_with_separate_stage_statuses(self):
        flash_calls, runtime_calls = [], []
        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner(capture=flash_calls)),
            patch.object(
                deploy.debug, "main", side_effect=self.runtime_runner(capture=runtime_calls)
            ),
        ):
            self.assertEqual(deploy.main(self.execute_args()), 0)
        self.assertEqual(len(flash_calls), 1)
        self.assertEqual(len(runtime_calls), 1)
        self.settle.assert_called_once_with(deploy.POST_GO_SETTLE_SECONDS)
        flash_argv = flash_calls[0]
        receipt = Path(flash_argv[flash_argv.index("--receipt") + 1])
        self.assertEqual(receipt, self.output / "flash.jsonl")
        self.assertTrue(receipt.is_file())
        self.assertIn(str(self.elf.resolve()), flash_argv)  # pinned absolute path
        self.assertIn("--port", flash_argv)
        self.assertIn("--prove-normal-mode", flash_argv)
        self.assertIn("--require-bench-image", flash_argv)
        self.assertEqual(flash_argv[flash_argv.index("--installed-layout-sha256") + 1], "a" * 64)
        self.assertNotIn("--from-rom-dfu", flash_argv)
        self.assertEqual(runtime_calls[0][0], "verify-ui")
        self.assertEqual(
            Path(runtime_calls[0][runtime_calls[0].index("--output") + 1]),
            self.output / "verify-ui",
        )
        self.assertIn("--execute", runtime_calls[0])
        self.assertIn("--prove-normal-mode", runtime_calls[0])
        self.assertNotIn("--confirm-normal-mode", runtime_calls[0])
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["flash"]["status"], "passed")
        self.assertEqual(summary["flash"]["terminal_stage"], "application_cdc_returned")
        self.assertEqual(summary["flash"]["rom_dfu_device"], rf"USB\VID_0483&PID_DF11\{SERIAL}")
        self.assertEqual(summary["flash"]["application_cdc_port"], "COM13")
        self.assertEqual(summary["flash"]["untouched_pages"], 127)
        self.assertEqual(summary["runtime"]["status"], "verified")
        self.assertEqual(
            summary["runtime"]["post_go_settle_seconds"], deploy.POST_GO_SETTLE_SECONDS
        )
        self.assertEqual(summary["runtime"]["normal_mode"], "cdc_break_verified")
        self.assertEqual(summary["runtime"]["session"], 0x8001)
        self.assertEqual(summary["runtime"]["restore_confirmed"], True)

    def test_flash_failure_stops_without_ever_verifying(self):
        reasons = []
        with (
            patch.object(
                deploy.dfu, "main", side_effect=self.flash_runner(code=1, capture=reasons)
            ),
            patch.object(deploy.debug, "main") as runtime,
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["flash"]["status"], "failed")
        self.assertEqual(summary["runtime"]["status"], "not_run")
        self.settle.assert_not_called()

    def test_interrupt_during_startup_settle_leaves_flash_passed_and_sends_no_ui(self):
        self.settle.side_effect = KeyboardInterrupt
        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner()),
            patch.object(deploy.debug, "main") as runtime,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(self.execute_args()), 1)
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["status"], "passed")
        self.assertEqual(summary["runtime"]["status"], "failed")
        self.assertIn("interrupted", summary["runtime"]["reason"])

    def test_flash_stop_reason_from_receipt_is_retained(self):
        records = flash_records()[:-1] + [dict(stage="stopped", reason="CDC did not return")]
        with (
            patch.object(
                deploy.dfu, "main", side_effect=self.flash_runner(records=records, code=1)
            ),
            patch.object(deploy.debug, "main") as runtime,
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["terminal_stage"], "stopped")
        self.assertIn("CDC did not return", summary["flash"]["reason"])

    def test_flash_exception_stops_without_retry_or_verification(self):
        with (
            patch.object(deploy.dfu, "main", side_effect=RuntimeError("link dropped")) as flash,
            patch.object(deploy.debug, "main") as runtime,
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        flash.assert_called_once()
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertIn("link dropped", summary["flash"]["reason"])

    def test_ambiguous_receipts_block_verification(self):
        good = flash_records()
        variants = {
            "duplicate planned": good + [good[0]],
            "missing cdc return": good[:-1],
            "stopped record": good[:-1] + [dict(stage="stopped", reason="CDC missing")],
            "unknown stage": good[:-1] + [dict(stage="extra_stage")],
            "reordered stages": [good[0], good[2], good[1]] + good[3:],
            "wrong elf sha": flash_records(elf_sha="c" * 64),
            "wrong serial": [dict(good[0], serial="000000000000")] + good[1:],
            "wrong dfu device": [
                good[0],
                dict(good[1], device=r"USB\VID_0483&PID_DF11\000000000000"),
            ]
            + good[2:],
            "missing dfu device": [good[0], dict(stage="rom_dfu_matched")] + good[2:],
            "no cdc port": flash_records(port=""),
            "no readback evidence": [
                (
                    dict(record, untouched_pages=None)
                    if record["stage"] == "readback_verified"
                    else record
                )
                for record in good
            ],
        }
        with patch.object(deploy.debug, "main") as runtime:
            for index, (label, records) in enumerate(variants.items()):
                with self.subTest(label=label):
                    output = self.root / f"ambiguous-{index}"
                    with patch.object(
                        deploy.dfu, "main", side_effect=self.flash_runner(records=records)
                    ):
                        with contextlib.redirect_stderr(io.StringIO()):
                            self.assertEqual(deploy.main(self.execute_args(output=output)), 1)
                    runtime.assert_not_called()
                    summary = json.loads((output / "result.json").read_text(encoding="utf-8"))
                    self.assertEqual(summary["flash"]["status"], "failed")
                    self.assertEqual(summary["runtime"]["status"], "not_run")

    def test_rejected_ui_run_remains_a_failure(self):
        rejected = runtime_payload(status="stopped", reason="STM32 rejected the UI start request")
        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner()),
            patch.object(
                deploy.debug, "main", side_effect=self.runtime_runner(report=rejected, code=1)
            ),
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["status"], "passed")
        self.assertEqual(summary["runtime"]["status"], "failed")
        self.assertIn("rejected", summary["runtime"]["reason"])

    def test_success_needs_verified_runtime_evidence_not_just_exit_zero(self):
        ui = runtime_payload()["ui"]
        variants = {
            "captured status": runtime_payload(status="captured"),
            "stopped status": runtime_payload(status="stopped", reason="timed out"),
            "missing normal mode proof": runtime_payload(normal_mode=None),
            "wrong normal mode proof": runtime_payload(normal_mode="operator_confirmed"),
            "no close sequence": runtime_payload(ui=dict(ui, closed_seq=None)),
            "close before claim": runtime_payload(ui=dict(ui, confirmed_seq=9, closed_seq=5)),
            "restore unconfirmed": runtime_payload(ui=dict(ui, restore_confirmed=False)),
            "start not queued": runtime_payload(ui=dict(ui, start_reply="BUSY")),
            "session not allocated": runtime_payload(ui=dict(ui, session=0)),
            "wrong serial": runtime_payload(serial="000000000000"),
            "missing ui evidence": runtime_payload(ui=None),
        }
        with patch.object(deploy.dfu, "main", side_effect=self.flash_runner()):
            for index, (label, report) in enumerate(variants.items()):
                with self.subTest(label=label):
                    output = self.root / f"runtime-{index}"
                    with patch.object(
                        deploy.debug, "main", side_effect=self.runtime_runner(report=report)
                    ):
                        with contextlib.redirect_stderr(io.StringIO()):
                            self.assertEqual(deploy.main(self.execute_args(output=output)), 1)
                    summary = json.loads((output / "result.json").read_text(encoding="utf-8"))
                    self.assertEqual(summary["flash"]["status"], "passed")
                    self.assertEqual(summary["runtime"]["status"], "failed")

    def test_runtime_contradiction_between_exit_code_and_report_still_fails(self):
        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner()),
            patch.object(deploy.debug, "main", side_effect=self.runtime_runner(code=1)),
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["runtime"]["status"], "failed")

    def test_runtime_without_normal_mode_proof_is_a_stop(self):
        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner()),
            patch.object(deploy.debug, "main", side_effect=SystemExit(2)) as runtime,
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        runtime.assert_called_once()
        self.assertIn("--prove-normal-mode", runtime.call_args.args[0])
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["status"], "passed")
        self.assertEqual(summary["runtime"]["status"], "failed")

    def test_missing_runtime_diagnostics_block_success(self):
        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner()),
            patch.object(deploy.debug, "main", side_effect=self.runtime_runner()),
        ):
            self.assertEqual(deploy.main(self.execute_args()), 0)  # control run
        second = self.root / "out-second"

        def no_diagnostics(argv):
            directory = Path(argv[argv.index("--output") + 1])
            directory.mkdir(parents=True)
            (directory / "report.json").write_text(
                json.dumps(runtime_payload()) + "\n", encoding="utf-8"
            )
            return 0

        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner()),
            patch.object(deploy.debug, "main", side_effect=no_diagnostics),
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args(output=second)), 1)
        summary = json.loads((second / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["runtime"]["status"], "failed")

    def test_programmer_and_rom_dfu_entry_are_forwarded_unchanged(self):
        programmer = str(self.root / "STM32_Programmer_CLI.exe")
        calls = []
        with (
            patch.object(
                deploy.dfu,
                "main",
                side_effect=self.flash_runner(
                    records=flash_records(entry="rom_dfu"), capture=calls
                ),
            ),
            patch.object(deploy.debug, "main", side_effect=self.runtime_runner()),
        ):
            self.assertEqual(
                deploy.main(
                    self.execute_args("--from-rom-dfu", "--programmer", programmer, port=None)
                ),
                0,
            )
        argv = calls[0]
        self.assertIn("--from-rom-dfu", argv)
        self.assertNotIn("--port", argv)
        self.assertNotIn("--prove-normal-mode", argv)  # no application CDC to prove
        self.assertEqual(argv[argv.index("--programmer") + 1], programmer)
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["entry"], "rom_dfu")
        self.assertEqual(summary["flash"]["entry"], "rom_dfu")

    def test_lower_stage_without_normal_mode_proof_is_a_stop(self):
        with (
            patch.object(deploy.dfu, "main", side_effect=SystemExit(2)) as flash,
            patch.object(deploy.debug, "main") as runtime,
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deploy.main(self.execute_args()), 1)
        flash.assert_called_once()
        self.assertIn("--prove-normal-mode", flash.call_args.args[0])
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["status"], "failed")
        self.assertEqual(summary["runtime"]["status"], "not_run")

    def test_recovery_success_checks_the_full_journal_then_runs_ui(self):
        recovery_calls, runtime_calls = [], []
        with (
            patch.object(deploy.sdk, "program", return_value=self.root / "cube.exe") as program,
            patch.object(deploy.handoff, "enter", return_value=DEVICE) as enter,
            patch.object(
                deploy.recovery,
                "run_plan",
                side_effect=self.recovery_runner(capture=recovery_calls),
            ) as run,
            patch.object(
                deploy.debug,
                "main",
                side_effect=self.runtime_runner(capture=runtime_calls),
            ),
        ):
            self.assertEqual(deploy.main(self.recovery_args()), 0)
        program.assert_called_once_with("STM32_Programmer_CLI.exe", None)
        enter.assert_called_once_with("COM13", SERIAL, prove_normal_mode=True)
        run.assert_called_once()
        rec_args, rec_plan = recovery_calls[0]
        self.assertIs(rec_args.migrate, False)
        self.assertEqual(rec_args.serial, SERIAL)
        self.assertIsNone(rec_args.programmer)
        self.assertEqual(rec_args.receipt, self.output / "flash.jsonl")
        self.assertEqual(rec_plan["elf_sha256"], self.recovery_elf_sha)
        self.assertEqual(
            rec_plan["payload_sha256"], hashlib.sha256(self.recovery_payload).hexdigest()
        )
        self.assertEqual(rec_plan["boot_sha256"], self.boot_sha)
        self.assertTrue(rec_plan["require_bench_image"])
        self.assertEqual(len(runtime_calls), 1)
        self.assertEqual(runtime_calls[0][0], "verify-ui")
        self.assertIn("--prove-normal-mode", runtime_calls[0])
        self.assertEqual(
            Path(runtime_calls[0][runtime_calls[0].index("--output") + 1]),
            self.output / "verify-ui",
        )
        self.settle.assert_called_once_with(deploy.POST_GO_SETTLE_SECONDS)
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["entry"], "application_cdc")
        self.assertEqual(summary["flash"]["status"], "passed")
        self.assertEqual(summary["flash"]["handoff"], "completed")
        self.assertEqual(summary["flash"]["terminal_stage"], "application_cdc_returned")
        self.assertEqual(summary["flash"]["rom_dfu_device"], DEVICE)
        self.assertEqual(summary["flash"]["migrate"], False)
        self.assertEqual(summary["flash"]["payload_sha256"], rec_plan["payload_sha256"])
        self.assertEqual(summary["flash"]["boot_sha256"], self.boot_sha)
        self.assertEqual(summary["recovery"]["migrate"], False)
        self.assertEqual(summary["runtime"]["status"], "verified")
        self.assertEqual(
            summary["runtime"]["post_go_settle_seconds"], deploy.POST_GO_SETTLE_SECONDS
        )
        self.assertEqual(summary["runtime"]["normal_mode"], "cdc_break_verified")

    def test_recovery_from_rom_dfu_skips_handoff(self):
        with (
            patch.object(deploy.sdk, "program"),
            patch.object(deploy.handoff, "enter") as enter,
            patch.object(deploy.recovery, "run_plan", side_effect=self.recovery_runner()) as run,
            patch.object(deploy.debug, "main", side_effect=self.runtime_runner()),
        ):
            self.assertEqual(deploy.main(self.recovery_args(port=None, entry="--from-rom-dfu")), 0)
        enter.assert_not_called()
        run.assert_called_once()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["entry"], "rom_dfu")
        self.assertEqual(summary["flash"]["entry"], "rom_dfu")
        self.assertNotIn("handoff", summary["flash"])

    def test_recovery_offline_preflight_stops_before_handoff_or_output(self):
        with (
            patch.object(deploy.sdk, "program") as program,
            patch.object(deploy.handoff, "enter") as enter,
            patch.object(deploy.recovery, "run_plan") as run,
            patch.object(deploy.debug, "main") as runtime,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(self.recovery_args(sha="c" * 64)), 1)
            self.assertEqual(deploy.main(self.recovery_args(boot_sha="c" * 64)), 1)
        program.assert_not_called()
        enter.assert_not_called()
        run.assert_not_called()
        runtime.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_recovery_requires_bench_markers_before_handoff(self):
        plain = make_offset_elf(
            self.root / "plain.elf",
            struct.pack("<II", 0x20010000, boot.APP_BASE + 9) + b"\x5a" * 504,
        )
        argv = self.recovery_args()
        argv[0] = str(plain)
        argv[argv.index("--sha256") + 1] = hashlib.sha256(plain.read_bytes()).hexdigest()
        with (
            patch.object(deploy.sdk, "program") as program,
            patch.object(deploy.handoff, "enter") as enter,
            patch.object(deploy.recovery, "run_plan") as run,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(argv), 1)
        program.assert_not_called()
        enter.assert_not_called()
        run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_recovery_unavailable_programmer_stops_before_handoff(self):
        with (
            patch.object(
                deploy.sdk,
                "program",
                side_effect=ValueError("Tool not found: STM32_Programmer_CLI.exe"),
            ),
            patch.object(deploy.handoff, "enter") as enter,
            patch.object(deploy.recovery, "run_plan") as run,
            patch.object(deploy.debug, "main") as runtime,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(self.recovery_args()), 1)
        enter.assert_not_called()
        run.assert_not_called()
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["status"], "failed")
        self.assertEqual(summary["flash"]["terminal_stage"], "preflight_failed")
        self.assertIn("Tool not found", summary["flash"]["reason"])

    def test_recovery_failed_handoff_prevents_any_write(self):
        with (
            patch.object(deploy.sdk, "program"),
            patch.object(
                deploy.handoff,
                "enter",
                side_effect=ValueError("DFU entry refused by the application"),
            ),
            patch.object(deploy.recovery, "run_plan") as run,
            patch.object(deploy.debug, "main") as runtime,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(self.recovery_args()), 1)
        run.assert_not_called()
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["terminal_stage"], "handoff_failed")
        self.assertIn("DFU entry refused", summary["flash"]["reason"])
        self.assertFalse((self.output / "flash.jsonl").exists())

    def test_recovery_stopped_journal_keeps_reason_and_blocks_ui(self):
        records = self.recovery_records()[:-1] + [
            dict(stage="stopped", reason="commit readback differs")
        ]
        with (
            patch.object(deploy.sdk, "program"),
            patch.object(deploy.handoff, "enter", return_value=DEVICE),
            patch.object(
                deploy.recovery,
                "run_plan",
                side_effect=self.recovery_runner(
                    records=records, error=ValueError("commit readback differs")
                ),
            ),
            patch.object(deploy.debug, "main") as runtime,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(self.recovery_args()), 1)
        runtime.assert_not_called()
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["terminal_stage"], "stopped")
        self.assertIn("commit readback differs", summary["flash"]["reason"])
        self.assertEqual(summary["runtime"]["status"], "not_run")

    def test_recovery_wrong_or_incomplete_journal_blocks_ui(self):
        good = self.recovery_records()
        variants = {
            "missing cdc return": good[:-1],
            "missing rom identity": [
                record for record in good if record["stage"] != "rom_dfu_matched"
            ],
            "missing invalidation": [
                record for record in good if record["stage"] != "commit_invalidated"
            ],
            "missing app readback": [
                record for record in good if record["stage"] != "app_readback_verified"
            ],
            "missing commit readback": [
                record for record in good if record["stage"] != "commit_readback_verified"
            ],
            "missing go": [record for record in good if record["stage"] != "go_confirmed"],
            "extra stage": good[:-1] + [dict(stage="extra_stage")],
            "reordered identity": [good[0], good[2], good[1]] + good[3:],
            "wrong elf sha": self.recovery_records(elf_sha="c" * 64),
            "wrong payload sha": self.recovery_records(payload_sha="c" * 64),
            "wrong boot sha": self.recovery_records(boot_sha="c" * 64),
            "wrong record sha": self.recovery_records(record_sha="c" * 64),
            "migration claimed": self.recovery_records(migrate=True),
            "wrong serial": self.recovery_records(serial="000000000000"),
            "wrong dfu device": self.recovery_records(
                device=rf"USB\VID_0483&PID_DF11\000000000000"
            ),
            "no cdc port": self.recovery_records(port=""),
        }
        with patch.object(deploy.debug, "main") as runtime:
            for index, (label, records) in enumerate(variants.items()):
                with self.subTest(label=label):
                    output = self.root / f"recovery-journal-{index}"
                    with (
                        patch.object(deploy.sdk, "program"),
                        patch.object(deploy.handoff, "enter", return_value=DEVICE),
                        patch.object(
                            deploy.recovery,
                            "run_plan",
                            side_effect=self.recovery_runner(records=records),
                        ),
                        contextlib.redirect_stderr(io.StringIO()),
                    ):
                        self.assertEqual(deploy.main(self.recovery_args(output=output)), 1)
                    runtime.assert_not_called()
                    summary = json.loads((output / "result.json").read_text(encoding="utf-8"))
                    self.assertEqual(summary["flash"]["status"], "failed")
                    self.assertEqual(summary["runtime"]["status"], "not_run")
        runtime.assert_not_called()

    def test_recovery_ui_failure_is_still_a_failed_deployment(self):
        rejected = runtime_payload(status="stopped", reason="no UI reply")
        with (
            patch.object(deploy.sdk, "program"),
            patch.object(deploy.handoff, "enter", return_value=DEVICE),
            patch.object(deploy.recovery, "run_plan", side_effect=self.recovery_runner()),
            patch.object(
                deploy.debug,
                "main",
                side_effect=self.runtime_runner(report=rejected, code=1),
            ),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(self.recovery_args()), 1)
        summary = json.loads((self.output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["flash"]["status"], "passed")
        self.assertEqual(summary["runtime"]["status"], "failed")
        self.assertIn("no UI reply", summary["runtime"]["reason"])

    def test_recovery_dry_run_opens_nothing_and_creates_no_output(self):
        stdout = io.StringIO()
        with (
            patch.object(deploy.sdk, "program") as program,
            patch.object(deploy.handoff, "enter") as enter,
            patch.object(deploy.recovery, "run_plan") as run,
            patch.object(deploy.debug, "main") as runtime,
            patch.object(deploy.dfu, "main") as stock_flash,
            contextlib.redirect_stdout(stdout),
        ):
            self.assertEqual(
                deploy.main(
                    [
                        str(self.recovery_elf),
                        "--boot-bin",
                        str(self.boot_bin),
                        "--boot-sha256",
                        self.boot_sha,
                        "--output",
                        str(self.output),
                    ]
                ),
                0,
            )
        program.assert_not_called()
        enter.assert_not_called()
        run.assert_not_called()
        runtime.assert_not_called()
        stock_flash.assert_not_called()
        self.assertIn("RECOVERY APP", stdout.getvalue())
        self.assertIn("DRY RUN", stdout.getvalue())
        self.assertFalse(self.output.exists())

    def test_recovery_requires_paired_boot_flags_and_rejects_migrate(self):
        cases = [
            [str(self.recovery_elf), "--boot-bin", str(self.boot_bin)],
            [str(self.recovery_elf), "--boot-sha256", self.boot_sha],
            [
                str(self.recovery_elf),
                "--boot-bin",
                str(self.boot_bin),
                "--boot-sha256",
                self.boot_sha,
                "--migrate",
            ],
            [
                str(self.recovery_elf),
                "--boot-bin",
                str(self.boot_bin),
                "--boot-sha256",
                self.boot_sha.upper(),
            ],
        ]
        with (
            patch.object(deploy.dfu, "main") as stock_flash,
            patch.object(deploy.recovery, "build_plan") as build,
        ):
            for argv in cases:
                with self.subTest(argv=argv):
                    self.rejected(argv)
        stock_flash.assert_not_called()
        build.assert_not_called()

    def test_recovery_rejects_an_existing_output_before_handoff(self):
        self.output.mkdir()
        with (
            patch.object(deploy.sdk, "program") as program,
            patch.object(deploy.handoff, "enter") as enter,
            patch.object(deploy.recovery, "run_plan") as run,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(deploy.main(self.recovery_args()), 1)
        program.assert_not_called()
        enter.assert_not_called()
        run.assert_not_called()

    def test_relative_elf_is_pinned_to_its_resolved_absolute_path(self):
        relative = os.path.relpath(self.elf)
        calls = []
        with (
            patch.object(deploy.dfu, "main", side_effect=self.flash_runner(capture=calls)),
            patch.object(deploy.debug, "main", side_effect=self.runtime_runner()),
        ):
            self.assertEqual(
                deploy.main(
                    [
                        relative,
                        "--execute",
                        "--serial",
                        SERIAL,
                        "--sha256",
                        SHA,
                        "--installed-layout-sha256",
                        "a" * 64,
                        "--output",
                        str(self.output),
                        "--port",
                        "COM13",
                    ]
                ),
                0,
            )
        self.assertEqual(calls[0][-1], str(self.elf.resolve()))


if __name__ == "__main__":
    unittest.main()
