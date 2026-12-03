import hashlib
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import struct
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tools import crabit_boot_record as boot
from tools import crabit_deploy as deploy
from tools import flash_stm32_recovery as recovery


SERIAL = "208F398D4834"
DEVICE = "USB\\VID_0483&PID_DF11\\" + SERIAL
BASE = boot.APP_BASE


def make_payload(size=32, msp=0x20010000):
    return struct.pack("<II", msp, BASE + 9) + b"\x5a" * (size - 8)


def make_elf(path, payload, *, base=BASE, layout=None):
    phoff = 52
    payload_start = phoff + 32
    header = bytearray(payload_start)
    header[:7] = b"\x7fELF\x01\x01\x01"
    header[16:20] = b"\x02\x00\x28\x00"
    (reset,) = struct.unpack_from("<I", payload, 4)
    struct.pack_into("<II", header, 24, reset, phoff)
    struct.pack_into("<HH", header, 42, 32, 1)
    struct.pack_into("<6I", header, phoff, 1, payload_start, base, base, len(payload), len(payload))
    data = header + payload
    if layout is not None:
        names = b"\0.shstrtab\0.crabit_layout\0"
        names_offset = len(data)
        layout_offset = names_offset + len(names)
        section_offset = layout_offset + len(layout)
        struct.pack_into("<I", data, 32, section_offset)
        struct.pack_into("<HHH", data, 46, 40, 3, 1)
        data.extend(names + layout + bytes(40))
        data.extend(struct.pack("<10I", 1, 3, 0, 0, names_offset, len(names), 0, 0, 1, 0))
        data.extend(struct.pack("<10I", 11, 1, 0, 0, layout_offset, len(layout), 0, 0, 1, 0))
    path.write_bytes(data)
    return path


class ToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="crabit-recovery-test-")
        self.root = Path(self.tmp.name)
        self.payload = make_payload()
        self.elf = make_elf(self.root / "app.elf", self.payload)
        self.boot_data = struct.pack("<II", 0x20010000, 0x08000000 + 9) + b"\xa5" * 24
        self.boot_page = self.boot_data + b"\xff" * (0x4000 - len(self.boot_data))
        self.boot_bin = self.root / "resident.bin"
        self.boot_bin.write_bytes(self.boot_data)
        self.receipt = self.root / "receipt.jsonl"
        self.receipt.open("x").close()
        self.original = bytearray(b"\xff" * 0x40000)
        self.original[: len(self.boot_page)] = self.boot_page
        self.original[0x3C000:] = b"\x5a" * 0x4000
        self.original[0x4000:0x4020] = boot.encode(make_payload(40))
        self.invalidated = bytearray(self.original)
        self.invalidated[0x4000:0x4800] = b"\0" * 8 + b"\xff" * 2040
        self.after_app = bytearray(self.invalidated)
        start = BASE - recovery.sdk.FLASH_START
        self.after_app[start : start + len(self.payload)] = self.payload
        self.record = boot.encode(self.payload)
        self.after_commit = bytearray(self.after_app)
        self.after_commit[0x4000:0x4020] = self.record

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, **changes):
        values = dict(
            serial=SERIAL,
            sha256=hashlib.sha256(self.elf.read_bytes()).hexdigest(),
            programmer=None,
            receipt=self.receipt,
            migrate=False,
            accept_migration_risk=False,
            installed_layout_sha256=hashlib.sha256(self.original[:0x3C000]).hexdigest(),
        )
        values.update(changes)
        return SimpleNamespace(**values)

    def plan(self, *, boot_page="default"):
        data = self.boot_data if boot_page == "default" else boot_page
        return {
            "elf_path": str(self.elf),
            "payload": self.payload,
            "record": self.record,
            "payload_sha256": hashlib.sha256(self.payload).hexdigest(),
            "app_crc": boot.application_crc(self.payload),
            "elf_sha256": hashlib.sha256(self.elf.read_bytes()).hexdigest(),
            "boot_page": self.boot_page if boot_page == "default" else boot_page,
            "boot_bytes": len(self.boot_data),
            "boot_sha256": hashlib.sha256(self.boot_data).hexdigest(),
            "record_sha256": hashlib.sha256(self.record).hexdigest(),
            "require_bench_image": False,
        }

    def test_dry_run_opens_no_usb_and_prints_the_plan(self):
        output = StringIO()
        with (
            patch.object(recovery.sdk, "program") as program,
            patch.object(recovery.dfu, "require_rom_dfu_only") as require,
            redirect_stdout(output),
        ):
            code = recovery.main(
                [
                    str(self.elf),
                    "--boot-bin",
                    str(self.boot_bin),
                    "--boot-sha256",
                    hashlib.sha256(self.boot_data).hexdigest(),
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("APP CRC", output.getvalue())
        self.assertIn("DRY RUN", output.getvalue())
        program.assert_not_called()
        require.assert_not_called()

    def test_stock_layout_elf_is_rejected_before_any_usb(self):
        stock = make_elf(
            self.root / "stock.elf",
            struct.pack("<II", 0x20010000, 0x08000009) + b"\x5a" * 24,
            base=0x08000000,
        )
        with (
            patch.object(recovery.sdk, "program") as program,
            patch.object(recovery.dfu, "require_rom_dfu_only") as require,
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(recovery.main([str(stock)]), 1)
        program.assert_not_called()
        require.assert_not_called()

    def test_experimental_or_unknown_layout_is_rejected_before_any_usb(self):
        for version in (2, 3):
            with self.subTest(version=version):
                if version == 3:
                    marker = struct.pack(
                        "<10I",
                        3,
                        BASE,
                        0x0803A800,
                        0x0803A800,
                        0x0803B000,
                        0x0803B000,
                        0x0803C000,
                        0x0803C000,
                        0x0803F800,
                        0x334B5641,
                    )
                    error = "Offline A7 .crabit_layout version 3 is not deployable"
                else:
                    marker = struct.pack(
                        "<8I",
                        version,
                        BASE,
                        0x0803B000,
                        0x0803B000,
                        0x0803C000,
                        0x0803C000,
                        0x0803F800,
                        0x31564B41,
                    )
                    error = "unsupported .crabit_layout descriptor"
                elf = make_elf(self.root / "marked.elf", self.payload, layout=marker)
                errors = StringIO()
                with (
                    patch.object(recovery.sdk, "program") as program,
                    patch.object(recovery.dfu, "require_rom_dfu_only") as require,
                    redirect_stderr(errors),
                ):
                    self.assertEqual(recovery.main([str(elf)]), 1)
                self.assertIn(error, errors.getvalue())
                program.assert_not_called()
                require.assert_not_called()

    def test_existing_v1_marker_remains_compatible(self):
        marker = struct.pack("<3I", 1, *recovery.sdk.TAIL_WRITE_REGIONS[0][1:])
        elf = make_elf(self.root / "v1.elf", self.payload, layout=marker)
        plan = recovery.build_plan(elf)
        self.assertEqual(plan["payload"], self.payload)
        self.assertEqual(plan["record"], self.record)

    def test_boot_image_must_match_and_cover_its_vectors(self):
        for data, error in (
            (struct.pack("<II", 0x20010000, 0x08000001), "invalid reset vectors"),
            (b"\xff" * 32, "invalid reset vectors"),
            (b"x" * 7, "8..16384"),
            (b"x" * 0x4001, "8..16384"),
        ):
            with self.subTest(size=len(data)):
                path = self.root / "bad.bin"
                path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, error):
                    recovery.load_boot(path, None)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            recovery.load_boot(self.boot_bin, "0" * 64)

    def run_execute(
        self,
        *,
        boot_page="default",
        migrate=False,
        reads=None,
        run=None,
        receipt="default",
        installed_layout_sha256="default",
    ):
        calls = []
        receipt = self.receipt if receipt == "default" else receipt
        reads = reads or [self.original, self.invalidated, self.after_app, self.after_commit]
        if installed_layout_sha256 == "default":
            installed_layout_sha256 = hashlib.sha256(bytes(reads[0])[:0x3C000]).hexdigest()

        def cube(exe, serial, *args):
            calls.append(args)
            if run is not None:
                return run(exe, serial, *args)
            if args[0] == "-g":
                return "Start operation achieved successfully"
            return "Download verified successfully"

        with (
            patch.object(recovery.sdk, "program", return_value="cube"),
            patch.object(recovery.dfu, "require_rom_dfu_only", return_value=DEVICE),
            patch.object(recovery.dfu, "read_flash", side_effect=reads),
            patch.object(recovery.dfu, "run_selected_dfu", side_effect=cube),
            patch.object(recovery.dfu, "wait_for_app", return_value="COM13"),
        ):
            result = recovery.execute(
                self.args(
                    migrate=migrate,
                    receipt=receipt,
                    installed_layout_sha256=installed_layout_sha256,
                ),
                self.plan(boot_page=boot_page),
            )
        return result, calls

    def test_ordinary_update_invalidates_then_writes_app_then_commit_then_go(self):
        result, calls = self.run_execute()
        self.assertEqual(result, "COM13")
        self.assertEqual([call[0] for call in calls], ["-d", "-d", "-d", "-g"])
        self.assertEqual(Path(calls[0][1]).name, "invalid-commit.bin")
        self.assertEqual(calls[0][2:], ("0x08004000", "-v"))
        self.assertEqual(Path(calls[1][1]).name, "app.bin")
        self.assertEqual(calls[1][2:], ("0x08004800", "-v"))
        self.assertEqual(Path(calls[2][1]).name, "commit.bin")
        self.assertEqual(calls[2][2:], ("0x08004000", "-v"))
        self.assertEqual(calls[3], ("-g", "0x08000000"))
        records = [json.loads(line) for line in self.receipt.read_text().splitlines()]
        self.assertEqual(
            records[0]["installed_layout_sha256"],
            hashlib.sha256(bytes(self.original)[:0x3C000]).hexdigest(),
        )
        stages = [record["stage"] for record in records]
        self.assertEqual(
            stages,
            [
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
            ],
        )

    def test_ordinary_update_receipt_satisfies_the_deploy_verifier(self):
        result, _ = self.run_execute()
        self.assertEqual(result, "COM13")
        plan = recovery.build_plan(
            self.elf,
            sha256=hashlib.sha256(self.elf.read_bytes()).hexdigest(),
            boot_bin=self.boot_bin,
            boot_sha256=hashlib.sha256(self.boot_data).hexdigest(),
        )
        evidence = deploy.read_recovery_receipt(
            self.receipt, serial=SERIAL, plan=plan, entry="rom_dfu"
        )
        self.assertEqual(evidence["terminal_stage"], "application_cdc_returned")
        self.assertEqual(evidence["rom_dfu_device"], DEVICE)
        self.assertEqual(evidence["payload_sha256"], plan["payload_sha256"])
        self.assertEqual(evidence["boot_sha256"], plan["boot_sha256"])
        self.assertEqual(evidence["record_sha256"], plan["record_sha256"])
        self.assertEqual(evidence["migrate"], False)
        self.assertEqual(evidence["application_cdc_port"], "COM13")

    def test_ordinary_update_refuses_a_different_boot_region(self):
        with self.assertRaisesRegex(ValueError, "Resident boot region"):
            self.run_execute(boot_page=b"\xff" * 0x4000)

    def test_a7_or_unknown_identity_refuses_update_and_migration_without_writes(self):
        for migrate in (False, True):
            for marker in (b"CRABIT-A7-LAYOUT\0", b"unknown"):
                with self.subTest(migrate=migrate, marker=marker):
                    before = bytearray(self.original)
                    before[0x3A800 : 0x3A800 + len(marker)] = marker
                    with (
                        self.assertRaisesRegex(ValueError, "identity page is not erased"),
                        patch.object(recovery.sdk, "program", return_value="cube"),
                        patch.object(recovery.dfu, "require_rom_dfu_only", return_value=DEVICE),
                        patch.object(recovery.dfu, "read_flash", return_value=bytes(before)),
                        patch.object(recovery.dfu, "run_selected_dfu") as cube,
                    ):
                        recovery.execute(self.args(migrate=migrate, receipt=None), self.plan())
                    cube.assert_not_called()

    def test_installed_layout_pin_absence_stops_before_any_usb(self):
        for migrate in (False, True):
            with self.subTest(migrate=migrate):
                with (
                    patch.object(recovery.sdk, "program") as program,
                    patch.object(recovery.dfu, "require_rom_dfu_only") as require,
                    patch.object(recovery.dfu, "run_selected_dfu") as run,
                    self.assertRaisesRegex(ValueError, "installed-layout-sha256"),
                ):
                    recovery.execute(
                        self.args(migrate=migrate, installed_layout_sha256=None),
                        self.plan(),
                    )
                program.assert_not_called()
                require.assert_not_called()
                run.assert_not_called()

    def test_installed_layout_pin_mismatch_stops_after_read_without_writes(self):
        for migrate in (False, True):
            with self.subTest(migrate=migrate):
                with (
                    patch.object(recovery.sdk, "program", return_value="cube"),
                    patch.object(recovery.dfu, "require_rom_dfu_only", return_value=DEVICE),
                    patch.object(
                        recovery.dfu,
                        "read_flash",
                        return_value=bytes(self.original),
                    ) as read,
                    patch.object(recovery.dfu, "run_selected_dfu") as run,
                    self.assertRaisesRegex(ValueError, "differs from the pin"),
                ):
                    recovery.execute(
                        self.args(
                            migrate=migrate,
                            receipt=None,
                            installed_layout_sha256="0" * 64,
                        ),
                        self.plan(),
                    )
                self.assertEqual(read.call_count, 1)
                run.assert_not_called()

    def test_store_change_or_app_mismatch_stops_before_commit(self):
        changed = bytearray(self.after_app)
        changed[0x3F000] ^= 0xFF
        with self.assertRaisesRegex(ValueError, "Store or settings"):
            self.run_execute(reads=[self.original, self.invalidated, changed])

    def test_invalidation_readback_is_required_before_any_app_write(self):
        with self.assertRaisesRegex(ValueError, "Invalidated commit page readback"):
            self.run_execute(reads=[self.original, self.original])
        stages = [json.loads(line)["stage"] for line in self.receipt.read_text().splitlines()]
        self.assertEqual(stages[-1], "commit_invalidate_pending")

    def test_invalidation_must_not_change_any_other_page(self):
        changed = bytearray(self.invalidated)
        changed[0x4800] ^= 1
        with self.assertRaisesRegex(ValueError, "outside the commit page"):
            self.run_execute(reads=[self.original, changed])

    def test_migration_writes_the_boot_stage_first(self):
        migrated = bytearray(self.original)
        migrated[: len(self.boot_page)] = self.boot_page
        result, calls = self.run_execute(
            migrate=True,
            reads=[
                bytes(self.original),
                bytes(migrated),
                bytes(self.invalidated),
                bytes(self.after_app),
                bytes(self.after_commit),
            ],
        )
        self.assertEqual(result, "COM13")
        self.assertEqual([call[0] for call in calls], ["-d", "-d", "-d", "-d", "-g"])
        self.assertTrue(calls[0][1].endswith("resident.bin"))
        self.assertEqual(calls[0][2:], ("0x08000000", "-v"))
        self.assertEqual(calls[1][2:], ("0x08004000", "-v"))
        self.assertEqual(calls[2][2:], ("0x08004800", "-v"))
        self.assertEqual(
            stages := [json.loads(line)["stage"] for line in self.receipt.read_text().splitlines()],
            [
                "planned",
                "rom_dfu_matched",
                "boot_write_pending",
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
            ],
        )

    def test_commit_readback_mismatch_is_a_stop(self):
        wrong = bytearray(self.after_commit)
        wrong[0x4000] ^= 0xFF
        with self.assertRaisesRegex(ValueError, "Commit record readback"):
            self.run_execute(reads=[self.original, self.invalidated, self.after_app, wrong])

    def test_export_checks_the_same_single_readout_it_exports(self):
        class Snapshot:
            def __init__(self, data):
                self.data = data
                self.reads = 0

            def read_bytes(self):
                self.reads += 1
                return self.data

        snapshot = Snapshot(self.elf.read_bytes())
        payload, report, payload_sha = recovery.export_app(snapshot)
        self.assertEqual(snapshot.reads, 1)
        self.assertEqual(payload, self.payload)
        self.assertEqual(report["elf_sha256"], hashlib.sha256(snapshot.data).hexdigest())
        self.assertEqual(payload_sha, hashlib.sha256(self.payload).hexdigest())

    def test_execute_refuses_a_changed_elf_before_any_usb_or_write(self):
        plan = self.plan()
        self.elf.write_bytes(self.elf.read_bytes() + b"changed")
        with (
            patch.object(recovery.sdk, "program") as program,
            patch.object(recovery.dfu, "require_rom_dfu_only") as require,
            patch.object(recovery.dfu, "run_selected_dfu") as run,
        ):
            with self.assertRaisesRegex(ValueError, "changed after the checked plan"):
                recovery.execute(self.args(), plan)
        program.assert_not_called()
        require.assert_not_called()
        run.assert_not_called()

    def test_bench_markers_are_rechecked_before_any_usb_or_write(self):
        plan = self.plan()
        plan["require_bench_image"] = True
        with (
            patch.object(recovery.sdk, "program") as program,
            patch.object(recovery.dfu, "require_rom_dfu_only") as require,
        ):
            with self.assertRaisesRegex(ValueError, "UsbDevBench"):
                recovery.execute(self.args(), plan)
        program.assert_not_called()
        require.assert_not_called()

    def test_main_dry_run_can_require_bench_markers(self):
        output = StringIO()
        with (
            patch.object(recovery.sdk, "program") as program,
            patch.object(recovery.dfu, "require_rom_dfu_only") as require,
            redirect_stderr(output),
        ):
            self.assertEqual(
                recovery.main([str(self.elf), "--require-bench-image"]),
                1,
            )
        self.assertIn("UsbDevBench", output.getvalue())
        program.assert_not_called()
        require.assert_not_called()

    def test_run_plan_creates_new_evidence_and_records_a_stopped_reason(self):
        receipt = self.root / "run-plan.jsonl"
        args = self.args(receipt=receipt)
        with patch.object(recovery, "execute", side_effect=ValueError("link lost")):
            with self.assertRaisesRegex(ValueError, "link lost"):
                recovery.run_plan(args, self.plan())
        records = [json.loads(line) for line in receipt.read_text().splitlines()]
        self.assertEqual(records, [{"stage": "stopped", "reason": "link lost"}])

    def test_run_plan_preserves_the_original_reason_when_receipt_write_fails(self):
        receipt = self.root / "run-plan-receipt-error.jsonl"
        args = self.args(receipt=receipt)
        stderr = StringIO()
        with (
            patch.object(recovery, "execute", side_effect=ValueError("stage failure")),
            patch.object(recovery.dfu, "write_receipt", side_effect=OSError("disk full")),
            redirect_stderr(stderr),
        ):
            with self.assertRaisesRegex(ValueError, "stage failure"):
                recovery.run_plan(args, self.plan())
        self.assertIn("Could not finish receipt", stderr.getvalue())

    def test_execute_cli_requires_installed_layout_pin_before_any_usb(self):
        with (
            patch.object(recovery.sdk, "program") as program,
            patch.object(recovery.dfu, "require_rom_dfu_only") as require,
            patch.object(recovery.dfu, "run_selected_dfu") as run,
            redirect_stderr(StringIO()),
            self.assertRaises(SystemExit) as error,
        ):
            recovery.main(
                [
                    str(self.elf),
                    "--execute",
                    "--serial",
                    SERIAL,
                    "--sha256",
                    hashlib.sha256(self.elf.read_bytes()).hexdigest(),
                    "--boot-bin",
                    str(self.boot_bin),
                    "--boot-sha256",
                    hashlib.sha256(self.boot_data).hexdigest(),
                ]
            )
        self.assertEqual(error.exception.code, 2)
        program.assert_not_called()
        require.assert_not_called()
        run.assert_not_called()

    def test_migration_requires_the_explicit_risk_flag(self):
        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as error:
                recovery.main(
                    [
                        str(self.elf),
                        "--execute",
                        "--migrate",
                        "--serial",
                        SERIAL,
                        "--sha256",
                        hashlib.sha256(self.elf.read_bytes()).hexdigest(),
                        "--installed-layout-sha256",
                        "c" * 64,
                    ]
                )
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
