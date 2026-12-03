from contextlib import redirect_stderr
import hashlib
from io import StringIO
import json
import struct
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import flash_stm32_dfu as dfu


SERIAL = "208F398D4834"
DEVICE = "USB\\VID_0483&PID_DF11\\" + SERIAL
LISTING = (
    "Total number of available STM32 device in DFU mode: 1\n"
    f"  Device Index : USB1\n  Serial number : {SERIAL}\n  Device ID : 0x0435\n"
)


class FlashDfuTest(unittest.TestCase):
    def test_device_list_requires_single_matching_device(self):
        self.assertEqual(dfu.dfu_index(LISTING, SERIAL), "USB1")
        for listing in (
            LISTING.replace("mode: 1", "mode: 2"),
            LISTING.replace("0x0435", "0x0483"),
            LISTING.replace(SERIAL, "other"),
            LISTING + "Device Index : USB2\n",
        ):
            with self.subTest(listing=listing), self.assertRaises(ValueError):
                dfu.dfu_index(listing, SERIAL)

    def test_iwdg_probe_is_read_only_and_decodes_stop_polarity(self):
        for stop in (0, 1):
            with (
                self.subTest(stop=stop),
                patch.object(dfu.handoff, "connected_dfu", return_value={DEVICE}),
                patch.object(dfu.handoff.list_ports, "comports", return_value=[]),
                patch.object(dfu.sdk, "program", return_value="cube"),
                patch.object(
                    dfu, "run_cube", side_effect=[LISTING, f"IWDG_SW : 0x1\nIWDG_STOP : 0x{stop}\n"]
                ) as run,
            ):
                result = dfu.inspect_iwdg_options(SERIAL)
                self.assertEqual(result["device"], DEVICE)
                self.assertTrue(result["software_start_selected"])
                self.assertEqual(result["stop_counter_frozen"], stop == 0)
                self.assertEqual(
                    [call.args for call in run.call_args_list],
                    [
                        ("cube", "-l", "usb"),
                        ("cube", "-c", "port=USB1", f"sn={SERIAL}", "-ob", "displ"),
                    ],
                )

    def test_iwdg_probe_rejects_missing_duplicate_or_invalid_bits(self):
        for output in (
            "",
            "IWDG_SW : 1\nIWDG_STOP : 0\nIWDG_STOP : 1\n",
            "IWDG_SW : 1\nIWDG_STOP : 10\n",
        ):
            with (
                self.subTest(output=output),
                patch.object(dfu, "require_rom_dfu_only", return_value=DEVICE),
                patch.object(dfu.sdk, "program", return_value="cube"),
                patch.object(dfu, "run_selected_dfu", return_value=output),
                self.assertRaisesRegex(ValueError, "No unambiguous IWDG_"),
            ):
                dfu.inspect_iwdg_options(SERIAL)

    def test_iwdg_probe_refuses_to_start_without_rom_dfu(self):
        with (
            patch.object(dfu.handoff, "connected_dfu", return_value=set()),
            patch.object(dfu.sdk, "program") as program,
            self.assertRaisesRegex(ValueError, "Expected exactly one ROM DFU"),
        ):
            dfu.inspect_iwdg_options(SERIAL)
        program.assert_not_called()

    def exercise(
        self,
        *,
        mismatch=False,
        wrong_usb=False,
        failed_verify=False,
        missing_cdc=False,
        progress=None,
        recovery=False,
        no_dfu=False,
        identity=b"",
        evidence=None,
        installed_layout_sha256="default",
    ):
        calls = []
        payload = b"program"
        offset = dfu.layout.IDENTITY - dfu.layout.BASE
        baseline = (
            bytes(offset)
            + identity.ljust(dfu.layout.PAGE, b"\xff")
            + bytes(dfu.sdk.DUMP_BYTES - offset - dfu.layout.PAGE)
        )
        pinned = hashlib.sha256(baseline[: dfu.LEGACY_LAYOUT_END - dfu.sdk.FLASH_START]).hexdigest()
        if installed_layout_sha256 == "default":
            installed_layout_sha256 = pinned
        wrong_pin = installed_layout_sha256 != pinned
        updated = payload + baseline[len(payload) :]
        if mismatch:
            updated = updated[:-1] + b"\x01"

        def run(exe, *args):
            if args == ("-l", "usb"):
                return LISTING
            self.assertEqual(args[:3], ("-c", "port=USB1", f"sn={SERIAL}"))
            operation = args[3]
            calls.append(operation)
            if operation == "-u":
                self.assertEqual(args[4:6], ("0x08000000", "0x40000"))
                Path(args[6]).write_bytes(baseline if len(calls) == 1 else updated)
            elif operation == "-d":
                self.assertEqual(Path(args[4]).read_bytes(), payload)
                self.assertEqual(args[5:], ("0x08000000", "-v"))
                return "" if failed_verify else "Download verified successfully"
            elif operation == "-g":
                self.assertEqual(args[4:], ("0x08000000",))
                return "Start operation achieved successfully"
            return ""

        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "image.bin"
            image.write_bytes(payload)
            port = None if recovery else "COM13"
            devices = set() if no_dfu else {DEVICE, "other"} if wrong_usb else {DEVICE}
            with (
                patch.object(dfu.handoff, "enter", return_value=DEVICE) as enter,
                patch.object(dfu.handoff, "connected_dfu", return_value=devices),
                patch.object(dfu.handoff.list_ports, "comports", return_value=[]),
                patch.object(dfu, "run_cube", side_effect=run),
                patch.object(
                    dfu,
                    "wait_for_app",
                    return_value="COM13",
                    side_effect=ValueError("CDC missing") if missing_cdc else None,
                ) as wait,
            ):
                options = dict(
                    installed_layout_sha256=installed_layout_sha256,
                    progress=progress,
                    evidence=evidence,
                )
                if wrong_usb or mismatch or failed_verify or no_dfu or identity or wrong_pin:
                    with self.assertRaises(ValueError):
                        dfu.flash("fake-exe", port, SERIAL, image, **options)
                    wait.assert_not_called()
                elif missing_cdc:
                    with self.assertRaisesRegex(ValueError, "CDC missing"):
                        dfu.flash("fake-exe", port, SERIAL, image, **options)
                    wait.assert_called_once_with(SERIAL)
                else:
                    self.assertEqual(
                        dfu.flash(
                            "fake-exe",
                            port,
                            SERIAL,
                            image,
                            installed_layout_sha256=installed_layout_sha256,
                        ),
                        ("COM13", 127),
                    )
                    wait.assert_called_once_with(SERIAL)
                if recovery:
                    enter.assert_not_called()
        return calls

    def test_read_write_read_go_order(self):
        self.assertEqual(self.exercise(), ["-u", "-d", "-u", "-g"])

    def test_legacy_refuses_nonempty_identity_after_read_without_download_or_go(self):
        for identity in (b"CRABIT-A7-LAYOUT\0", b"unknown"):
            with self.subTest(identity=identity):
                self.assertEqual(self.exercise(recovery=True, identity=identity), ["-u"])

    def test_legacy_pin_mismatch_after_read_issues_no_download_or_go(self):
        self.assertEqual(self.exercise(recovery=True, installed_layout_sha256="0" * 64), ["-u"])

    def test_legacy_pin_absence_stops_before_any_hardware_access(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "image.bin"
            image.write_bytes(b"program")
            with (
                patch.object(dfu.handoff, "enter") as enter,
                patch.object(dfu.handoff, "connected_dfu") as connected,
                patch.object(dfu, "run_cube") as cube,
                self.assertRaisesRegex(ValueError, "installed-layout-sha256"),
            ):
                dfu.flash("cube", "COM13", SERIAL, image)
            enter.assert_not_called()
            connected.assert_not_called()
            cube.assert_not_called()

    def test_legacy_pin_covers_the_code_region_but_not_store_or_settings(self):
        code = bytes(0x3C000)
        before = code + b"\x5a" * (dfu.sdk.DUMP_BYTES - len(code))
        pin = hashlib.sha256(code).hexdigest()
        dfu.refuse_unpinned_legacy_layout(before, pin)
        for readback, expected, error in (
            (before, None, "installed-layout-sha256"),
            (before[:-1], pin, "incomplete Flash readback"),
            (before, "0" * 64, "differs from the pin"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                dfu.refuse_unpinned_legacy_layout(readback, expected)

    def test_legacy_geometry_at_boundary_and_one_byte_beyond(self):
        for base in (dfu.layout.BASE, dfu.layout.APP):
            with self.subTest(base=base):
                size = dfu.layout.IDENTITY - base
                self.assertEqual(dfu.check_legacy_write_span(base, size), dfu.layout.IDENTITY)
                with self.assertRaisesRegex(ValueError, "reserved pages"):
                    dfu.check_legacy_write_span(base, size + 1)

    def test_legacy_flat_crossing_refused_before_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "image.bin"
            image.write_bytes(bytes(dfu.layout.IDENTITY - dfu.layout.BASE + 1))
            with (
                patch.object(dfu.handoff, "enter") as enter,
                patch.object(dfu, "run_cube") as cube,
                self.assertRaisesRegex(ValueError, "reserved pages"),
            ):
                dfu.flash("cube", "COM13", SERIAL, image)
            enter.assert_not_called()
            cube.assert_not_called()

    def test_programmer_verification_failure_stops_before_readback_and_go(self):
        self.assertEqual(self.exercise(failed_verify=True), ["-u", "-d"])

    def test_changed_preserved_page_prevents_go(self):
        messages = []
        self.assertEqual(self.exercise(mismatch=True, progress=messages.append), ["-u", "-d", "-u"])
        self.assertEqual(len(messages), 2)

    def test_missing_application_cdc_preserves_evidence_without_retry(self):
        messages = []
        stages = []
        self.assertEqual(
            self.exercise(
                missing_cdc=True,
                progress=messages.append,
                evidence=lambda stage, **fields: stages.append((stage, fields)),
            ),
            ["-u", "-d", "-u", "-g"],
        )
        self.assertEqual(len(messages), 4)
        self.assertIn("[0x08000000, 0x08000800)", messages[1])
        self.assertIn("image readback exact, 127 untouched pages unchanged", messages[2])
        self.assertIn("confirmed GO", messages[3])
        self.assertEqual(
            stages,
            [
                ("rom_dfu_matched", {"device": DEVICE}),
                ("flash_write_pending", {}),
                ("readback_verified", {"untouched_pages": 127}),
                ("go_pending", {}),
                ("go_confirmed", {}),
            ],
        )

    def test_guarded_bench_check_refuses_incomplete_image_before_touching_device(self):
        with (
            patch.object(dfu.sdk, "prepare_dfu") as prepare,
            patch.object(dfu.sdk, "program") as tool,
        ):

            def export(args):
                args.output.write_bytes(b"an otherwise valid application image")
                return dict(
                    elf_sha256="a" * 64,
                    bin_sha256="b" * 64,
                    base="0x08000000",
                    end_exclusive="0x08000004",
                    bytes=4,
                )

            prepare.side_effect = export
            with patch.object(dfu.sys, "platform", "win32"):
                self.assertEqual(
                    dfu.main(
                        [
                            "image.elf",
                            "--require-bench-image",
                            "--execute",
                            "--serial",
                            SERIAL,
                            "--sha256",
                            "a" * 64,
                            "--installed-layout-sha256",
                            "c" * 64,
                            "--from-rom-dfu",
                        ]
                    ),
                    1,
                )
            tool.assert_not_called()
        dfu.check_bench_image(b"".join(dfu.BENCH_MARKERS.values()))

    def test_execute_cli_requires_installed_layout_pin_before_preparing_or_opening(self):
        with (
            patch.object(dfu.sys, "platform", "win32"),
            patch.object(dfu.sdk, "prepare_dfu") as prepare,
            patch.object(dfu.sdk, "program") as program,
            redirect_stderr(StringIO()),
            self.assertRaises(SystemExit) as error,
        ):
            dfu.main(
                [
                    "image.elf",
                    "--execute",
                    "--serial",
                    SERIAL,
                    "--sha256",
                    "a" * 64,
                    "--from-rom-dfu",
                ]
            )
        self.assertEqual(error.exception.code, 2)
        prepare.assert_not_called()
        program.assert_not_called()

    def test_post_go_wait_rejects_overlap_and_only_passes_after_dfu_disappears(self):
        cdc = SimpleNamespace(device="COM13", vid=0x0483, pid=0x5740, serial_number=SERIAL)
        with (
            patch.object(dfu.handoff.list_ports, "comports", return_value=[cdc]),
            patch.object(dfu.handoff, "connected_dfu", side_effect=[{DEVICE}, set()]),
            patch.object(dfu.time, "sleep") as sleep,
        ):
            self.assertEqual(dfu.wait_for_app(SERIAL), "COM13")
            sleep.assert_called_once_with(0.25)

    def test_post_go_timeout_distinguishes_remaining_dfu_from_no_transport(self):
        for devices, message in (
            ({DEVICE}, "ROM DFU was still visible"),
            (set(), "neither matching application CDC nor ROM DFU"),
        ):
            with (
                self.subTest(devices=devices),
                patch.object(dfu.handoff.list_ports, "comports", return_value=[]),
                patch.object(dfu.handoff, "connected_dfu", return_value=devices),
                patch.object(dfu.time, "monotonic", side_effect=[0, 1, 16]),
                patch.object(dfu.time, "sleep"),
                self.assertRaisesRegex(ValueError, message),
            ):
                dfu.wait_for_app(SERIAL)

    def test_receipt_seals_plan_and_retains_stop_without_overwriting(self):
        args = SimpleNamespace(
            port=None,
            serial=SERIAL,
            from_rom_dfu=True,
            prove_normal_mode=False,
            installed_layout_sha256="c" * 64,
        )
        plan = dict(
            elf_sha256="a" * 64,
            bin_sha256="b" * 64,
            base="0x08000000",
            end_exclusive="0x08000004",
            bytes=4,
        )

        def fail(*argv, evidence, **kwargs):
            evidence("go_confirmed")
            raise ValueError("CDC missing")

        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "flash.jsonl"
            with patch.object(dfu, "flash", side_effect=fail) as flash:
                with self.assertRaisesRegex(ValueError, "CDC missing"):
                    dfu.flash_with_receipt(receipt, "exe", args, "image", plan, None)
                saved = receipt.read_bytes()
                with self.assertRaises(FileExistsError):
                    dfu.flash_with_receipt(receipt, "exe", args, "image", plan, None)
                self.assertEqual(receipt.read_bytes(), saved)
                flash.assert_called_once()
            planned, go, stopped = map(json.loads, saved.splitlines())
            self.assertEqual(
                planned,
                dict(
                    stage="planned",
                    schema_version=1,
                    serial=SERIAL,
                    entry="rom_dfu",
                    installed_layout_sha256="c" * 64,
                    **plan,
                ),
            )
            self.assertEqual(go, {"stage": "go_confirmed"})
            self.assertEqual(stopped, {"stage": "stopped", "reason": "CDC missing"})

    def test_ambiguous_windows_identity_prevents_device_operations(self):
        self.assertEqual(self.exercise(wrong_usb=True), [])

    def test_direct_rom_recovery_uses_same_checked_operations_without_cdc_entry(self):
        self.assertEqual(self.exercise(recovery=True), ["-u", "-d", "-u", "-g"])
        self.assertEqual(self.exercise(recovery=True, wrong_usb=True), [])
        self.assertEqual(self.exercise(recovery=True, no_dfu=True), [])

    def test_inspect_rom_dfu_only_reads_and_does_not_persist_the_dump(self):
        calls = []

        def run(exe, *args):
            self.assertEqual(exe, "fake-exe")
            calls.append(args)
            if args == ("-l", "usb"):
                return LISTING
            self.assertEqual(
                args[:-1], ("-c", "port=USB1", f"sn={SERIAL}", "-u", "0x08000000", "0x40000")
            )
            Path(args[-1]).write_bytes(bytes(dfu.sdk.DUMP_BYTES))

        with (
            patch.object(dfu.handoff, "enter") as enter,
            patch.object(dfu.handoff, "connected_dfu", return_value={DEVICE}),
            patch.object(dfu.handoff.list_ports, "comports", return_value=[]),
            patch.object(dfu.sdk, "program", return_value="fake-exe"),
            patch.object(dfu, "run_cube", side_effect=run),
        ):
            result = dfu.inspect_rom_dfu(SERIAL)
        self.assertEqual(
            result,
            dict(
                schema_version=1,
                status="rom_dfu_readable",
                serial=SERIAL,
                device=DEVICE,
                bytes_read=dfu.sdk.DUMP_BYTES,
            ),
        )
        self.assertEqual(len(calls), 2)
        self.assertFalse(Path(calls[-1][-1]).exists())
        enter.assert_not_called()

    def test_inspect_refuses_when_no_unique_dfu_or_when_cdc_overlaps(self):
        cdc = SimpleNamespace(vid=0x0483, pid=0x5740, serial_number=SERIAL.lower())
        for devices, ports in ((set(), []), ({DEVICE, "other"}, []), ({DEVICE}, [cdc])):
            with (
                self.subTest(devices=devices, ports=ports),
                patch.object(dfu.handoff, "connected_dfu", return_value=devices),
                patch.object(dfu.handoff.list_ports, "comports", return_value=ports),
                patch.object(dfu.sdk, "program") as programmer,
                self.assertRaises(ValueError),
            ):
                dfu.inspect_rom_dfu(SERIAL)
            programmer.assert_not_called()

    def test_inspect_does_not_pass_short_readback_or_disappearing_dfu(self):
        for read_size, error in (
            (1, "Incomplete Flash readback"),
            (dfu.sdk.DUMP_BYTES, "Expected exactly one ROM DFU"),
        ):

            def run(exe, *args):
                if args == ("-l", "usb"):
                    return LISTING
                self.assertEqual(args[3], "-u")
                Path(args[-1]).write_bytes(bytes(read_size))

            with (
                self.subTest(read_size=read_size),
                patch.object(dfu.handoff, "connected_dfu", side_effect=[{DEVICE}, {DEVICE}, set()]),
                patch.object(dfu.handoff.list_ports, "comports", return_value=[]),
                patch.object(dfu.sdk, "program", return_value="fake-exe"),
                patch.object(dfu, "run_cube", side_effect=run),
                self.assertRaisesRegex(ValueError, error),
            ):
                dfu.inspect_rom_dfu(SERIAL)

    def test_erased_write_requires_the_image_and_a_blank_tail(self):
        image = b"\x01" * 100
        erased = b"\xff" * dfu.sdk.DUMP_BYTES
        boundary = dfu.sdk.PAGE_BYTES
        after = image + b"\xff" * (dfu.sdk.DUMP_BYTES - len(image))
        self.assertEqual(
            dfu.check_erased_write(image, erased, after),
            (dfu.sdk.DUMP_BYTES - boundary) // dfu.sdk.PAGE_BYTES,
        )
        for erased_readback, after_readback, error in (
            (b"\x00" * dfu.sdk.DUMP_BYTES, after, "did not clear Flash"),
            (
                erased,
                b"\xff" * dfu.sdk.DUMP_BYTES,
                "differs from the checked BIN",
            ),
            (
                erased,
                image
                + b"\xff" * (boundary - len(image))
                + b"\x00"
                + b"\xff" * (dfu.sdk.DUMP_BYTES - boundary - 1),
                "outside the image is not erased",
            ),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                dfu.check_erased_write(image, erased_readback, after_readback)
        with self.assertRaisesRegex(ValueError, "two complete"):
            dfu.check_erased_write(image, erased[:-1], after)

    def test_erase_all_erases_verifies_writes_then_starts(self):
        payload = b"\x02" * (dfu.sdk.PAGE_BYTES * 2)
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "image.bin"
            image.write_bytes(payload)
            erased = b"\xff" * dfu.sdk.DUMP_BYTES
            after = payload + b"\xff" * (dfu.sdk.DUMP_BYTES - len(payload))
            calls = []

            def run(exe, serial, *args):
                calls.append(args)
                return {
                    "-e": "Erase successful",
                    "-d": "Download verified successfully",
                    "-g": "Start operation achieved successfully",
                }[args[0]]

            with (
                patch.object(dfu, "require_rom_dfu_only", return_value=DEVICE),
                patch.object(dfu, "run_selected_dfu", side_effect=run),
                patch.object(dfu, "read_flash", side_effect=[erased, after]),
                patch.object(dfu, "wait_for_rom_dfu"),
                patch.object(dfu, "wait_for_app", return_value="COM13"),
            ):
                port, untouched = dfu.flash_erase_all("exe", SERIAL, image)
        self.assertEqual(port, "COM13")
        self.assertEqual(untouched, 126)
        self.assertEqual(
            calls,
            [
                ("-e", "all"),
                ("-d", str(image), "0x08000000", "-v"),
                ("-g", "0x08000000"),
            ],
        )

    def test_erase_all_stops_before_writing_when_erase_did_not_clear(self):
        payload = b"\x02" * dfu.sdk.PAGE_BYTES
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "image.bin"
            image.write_bytes(payload)
            calls = []

            def run(exe, serial, *args):
                calls.append(args)
                return "Erase successful"

            with (
                patch.object(dfu, "require_rom_dfu_only", return_value=DEVICE),
                patch.object(dfu, "run_selected_dfu", side_effect=run),
                patch.object(dfu, "read_flash", return_value=b"\x00" * dfu.sdk.DUMP_BYTES),
                patch.object(dfu, "wait_for_rom_dfu"),
                self.assertRaisesRegex(ValueError, "did not clear Flash"),
            ):
                dfu.flash_erase_all("exe", SERIAL, image)
        self.assertEqual(calls, [("-e", "all")])

    def test_erase_all_execute_requires_manual_rom_dfu_and_pinned_inputs(self):
        for argv in (
            ["image.elf", "--execute", "--erase-all", "--serial", SERIAL, "--sha256", "a" * 64],
            ["image.elf", "--execute", "--erase-all", "--from-rom-dfu", "--sha256", "a" * 64],
            ["image.elf", "--execute", "--erase-all", "--from-rom-dfu", "--serial", SERIAL],
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                with patch.object(dfu, "check_legacy_write_span"):
                    dfu.main(argv)

    def _whole_chip_elf(self, payload, base=dfu.sdk.FLASH_START, entry=None):
        return self._segmented_elf([(base, payload)], entry=base + 9 if entry is None else entry)

    def _segmented_elf(self, segments, entry):
        count = len(segments)
        header = bytearray(52)
        header[:7] = b"\x7fELF\x01\x01\x01"
        header[16:20] = b"\x02\x00\x28\x00"
        struct.pack_into("<II", header, 24, entry, 52)
        struct.pack_into("<HH", header, 42, 32, count)
        body = bytearray()
        offset = 52 + 32 * count
        for base, payload in segments:
            body += struct.pack("<8I", 1, offset, base, base, len(payload), len(payload), 0, 0)
            offset += len(payload)
        for _, payload in segments:
            body += payload
        return bytes(header) + bytes(body)

    def test_full_image_export_accepts_a_whole_chip_layout(self):
        payload = struct.pack("<II", 0x20010000, dfu.sdk.FLASH_START + 9) + b"\x00" * 24
        with tempfile.TemporaryDirectory() as tmp:
            elf = Path(tmp) / "whole.elf"
            elf.write_bytes(self._whole_chip_elf(payload))
            out = Path(tmp) / "whole.bin"
            plan = dfu.prepare_full_image(elf, out)
            self.assertEqual(out.read_bytes(), payload)
            self.assertEqual(plan["bytes"], len(payload))
            self.assertEqual(plan["end_exclusive"], f"0x{dfu.sdk.FLASH_START + len(payload):08X}")
            self.assertEqual(plan["elf_sha256"], dfu.hashlib.sha256(elf.read_bytes()).hexdigest())

    def test_full_image_export_rejects_a_gap_and_a_bad_vector(self):
        head = struct.pack("<II", 0x20010000, dfu.sdk.FLASH_START + 9)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "whole.bin"
            gap = Path(tmp) / "gap.elf"
            gap.write_bytes(
                self._segmented_elf(
                    [(dfu.sdk.FLASH_START, head), (dfu.sdk.FLASH_START + 0x800, head)],
                    entry=dfu.sdk.FLASH_START + 9,
                )
            )
            with self.assertRaisesRegex(ValueError, "contiguous"):
                dfu.prepare_full_image(gap, out)
            bad = Path(tmp) / "bad.elf"
            bad.write_bytes(self._whole_chip_elf(head, entry=dfu.sdk.FLASH_START + 11))
            with self.assertRaisesRegex(ValueError, "reset vector"):
                dfu.prepare_full_image(bad, out)


if __name__ == "__main__":
    unittest.main()
