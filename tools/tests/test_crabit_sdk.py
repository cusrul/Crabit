import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(TOOLS.parent))
from tools import crabit_sdk as sdk, crabit_sdk_manifest  # noqa: E402
from tools import check_stm32_recovery_app as recovery_app  # noqa: E402

CMAKE = shutil.which("cmake")
CMAKE_MODULE = TOOLS.parent / "sdk" / "cmake" / "CrabitSdkApp.cmake"


class NewAppTest(unittest.TestCase):
    def test_program_resolves_the_standard_cube_install_without_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = (
                Path(tmp)
                / "STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin"
                / "STM32_Programmer_CLI.exe"
            )
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"x")
            env = {
                "ProgramW6432": "",
                "ProgramFiles": tmp,
                "ProgramFiles(x86)": "",
                "LOCALAPPDATA": "",
            }
            with (
                patch.dict(sdk.os.environ, env),
                patch.object(sdk.shutil, "which", return_value=None),
            ):
                self.assertEqual(sdk.program("STM32_Programmer_CLI.exe"), binary.resolve())
                with self.assertRaisesRegex(ValueError, "Tool not found"):
                    sdk.program("not-a-tool.exe")

    def test_program_accepts_an_explicit_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "STM32_Programmer_CLI.exe"
            binary.write_bytes(b"x")
            with patch.object(sdk.shutil, "which", return_value=None):
                self.assertEqual(sdk.program("ignored", str(binary)), binary.resolve())

    def test_program_reports_a_missing_explicit_tool(self):
        with self.assertRaisesRegex(ValueError, "Tool not found"):
            sdk.program("ignored", "C:/does/not/exist.exe")

    def cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            status = sdk.main(list(map(str, args)))
        return status, json.loads(output.getvalue())

    def test_build_requires_explicit_target_before_dispatch(self):
        errors = StringIO()
        with patch.object(sdk, "build") as build:
            with redirect_stderr(errors), self.assertRaises(SystemExit) as caught:
                sdk.main(["build", "example"])
            self.assertEqual(caught.exception.code, 2)
            self.assertIn("required: --target", errors.getvalue())
            build.assert_not_called()

    def test_templates_produce_independent_valid_apps(self):
        with tempfile.TemporaryDirectory() as tmp:
            for template, headers in (
                ("blank", {"app.h"}),
                ("dashboard", {"app.h", "dashboard_model.h"}),
            ):
                with self.subTest(template=template):
                    destination = Path(tmp) / f"New {template}"
                    status, result = self.cli(
                        "new",
                        destination,
                        "--id",
                        template,
                        "--title",
                        "新应用",
                        "--template",
                        template,
                    )
                    self.assertEqual(status, 0, result)
                    self.assertEqual(result["app_id"], template)
                    self.assertEqual(
                        {file.name for file in destination.iterdir()}, headers | {"app.json"}
                    )
                    self.assertEqual(crabit_sdk_manifest.load_app(destination).title, "新应用")

    def test_invalid_id_and_existing_destination_are_not_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            invalid = Path(tmp) / "Invalid name"
            status, result = self.cli("new", invalid)
            self.assertEqual(status, 1)
            self.assertIn("--id", result["error"])
            self.assertFalse(invalid.exists())
            destination = Path(tmp) / "starter"
            status, result = self.cli("new", destination)
            self.assertEqual(status, 0, result)
            self.assertEqual(result["app_id"], "starter")
            header = destination / "app.h"
            header.write_text("user change", encoding="utf-8")
            status, result = self.cli("new", destination, "--template", "dashboard")
            self.assertEqual(status, 1)
            self.assertIn("Destination already exists", result["error"])
            self.assertEqual(header.read_text(encoding="utf-8"), "user change")

    def test_bw16_validation_checks_its_supported_public_includes(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "starter"
            self.assertEqual(self.cli("new", destination)[0], 0)
            (destination / "app.h").write_text("#include <crabit/phone.h>\n", encoding="utf-8")
            status, result = self.cli("validate", destination, "--target", sdk.BW16_TARGET)
            self.assertEqual(status, 1)
            self.assertIn("bw16-experience does not provide", result["error"])

    def test_bw16_build_resolves_toolchain_overrides_only_for_bw16(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "starter"
            self.assertEqual(self.cli("new", destination)[0], 0)
            sdk_dir, tools_dir = Path(tmp) / "sdk", Path(tmp) / "tools"
            options = ("--sdk", sdk_dir, "--tools", tools_dir)
            with patch.object(sdk, "build_bw16", return_value={}) as builder:
                status, result = self.cli(
                    "build", destination, "--target", sdk.BW16_TARGET, *options
                )
                self.assertEqual(status, 0, result)
                builder.assert_called_once_with(
                    destination.resolve(),
                    "starter",
                    sdk=sdk_dir,
                    tools=tools_dir,
                    arduboy30=None,
                )
            # --arduboy30 is a BW16 image profile choice; every other target
            # must reject it before CMake or an output directory exists.
            with patch.object(sdk, "build_bw16", return_value={}) as builder:
                status, result = self.cli(
                    "build",
                    destination,
                    "--target",
                    sdk.BW16_TARGET,
                    *options,
                    "--arduboy30",
                    "all",
                )
                self.assertEqual(status, 0, result)
                builder.assert_called_once_with(
                    destination.resolve(),
                    "starter",
                    sdk=sdk_dir,
                    tools=tools_dir,
                    arduboy30=["all"],
                )
            status, result = self.cli("build", destination, "--target", sdk.TARGET, *options)
            self.assertEqual(status, 1)
            self.assertIn("only supported for bw16-experience", result["error"])
            status, result = self.cli(
                "build", destination, "--target", sdk.TARGET, "--arduboy30", "all"
            )
            self.assertEqual(status, 1)
            self.assertIn("only supported for bw16-experience", result["error"])

    def test_scenario_asserts_rendered_output_and_validates_before_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scene = root / "scene.json"
            bitmap = b"BM" + bytes(24)
            spec = {
                "schema_version": 1,
                "frames": 4,
                "actions": [{"event": "OK", "at_ms": 100}],
                "expected_bmp_sha256": hashlib.sha256(bitmap).hexdigest(),
            }

            def render(args):
                self.assertEqual((args.frames, args.step_ms, args.clock_ms), (4, 100, 0))
                self.assertEqual(args.action, ["OK@100"])
                args.headless.write_bytes(bitmap)
                return {"app_id": "demo"}

            scene.write_text(json.dumps(spec), encoding="utf-8")
            with patch.object(sdk, "preview", side_effect=render) as draw:
                status, result = self.cli("test", root, scene)
                self.assertEqual(status, 0, result)
                self.assertEqual(result["bmp_sha256"], spec["expected_bmp_sha256"])
                spec["expected_bmp_sha256"] = "0" * 64
                scene.write_text(json.dumps(spec), encoding="utf-8")
                status, result = self.cli("test", root, scene)
                self.assertEqual(status, 1)
                self.assertIn("actual " + hashlib.sha256(bitmap).hexdigest(), result["error"])
                scene.write_text("{}", encoding="utf-8")
                self.assertEqual(self.cli("test", root, scene)[0], 1)
                self.assertEqual(draw.call_count, 2)


class ReadbackCheckTest(unittest.TestCase):
    """Offline audit of full raw flash dumps; no build tool or device is involved."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    @staticmethod
    def payload(size):
        # Non-zero, non-trivial bytes so a blank dump can never equal the image.
        return bytes((index * 37 + 11) % 255 + 1 for index in range(size))

    def build_elf(self, segments, descriptor=None, entry=sdk.FLASH_START + 1):
        count = len(segments)
        phoff = 52
        payload_start = phoff + 32 * count
        header = bytearray(payload_start)
        header[:7] = b"\x7fELF\x01\x01\x01"
        header[16:20] = b"\x02\x00\x28\x00"
        struct.pack_into("<II", header, 24, entry, phoff)
        struct.pack_into("<HH", header, 42, 32, count)
        blob = bytearray()
        for index, (physical, virtual, payload) in enumerate(segments):
            offset = payload_start + len(blob)
            blob.extend(payload)
            struct.pack_into(
                "<6I",
                header,
                phoff + index * 32,
                1,
                offset,
                virtual,
                physical,
                len(payload),
                len(payload),
            )
        if descriptor is not None:
            names = b"\0.shstrtab\0.crabit_layout\0"
            names_offset = payload_start + len(blob)
            blob.extend(names)
            descriptor_offset = payload_start + len(blob)
            blob.extend(descriptor)
            shoff = payload_start + len(blob)
            struct.pack_into("<I", header, 32, shoff)
            struct.pack_into("<HHH", header, 46, 40, 3, 1)
            blob.extend(bytes(40))
            blob.extend(struct.pack("<10I", 1, 3, 0, 0, names_offset, len(names), 0, 0, 1, 0))
            blob.extend(
                struct.pack("<10I", 11, 1, 0, 0, descriptor_offset, len(descriptor), 0, 0, 1, 0)
            )
        elf = self.root / "image.elf"
        elf.write_bytes(bytes(header) + bytes(blob))
        return elf

    def test_prepare_dfu_exports_only_load_bytes_and_never_overwrites(self):
        start = sdk.FLASH_START
        marker = struct.pack("<3I", 1, 0x0803C000, sdk.FLASH_END)
        first = struct.pack("<II", 0x20010000, start + 9) + self.payload(24)
        second = self.payload(16)
        segments = [(start, start, first), (start + len(first), 0x20000000, second)]
        elf = self.build_elf(segments, marker, entry=start + 9)
        output = self.root / "dfu.bin"
        args = argparse.Namespace(elf=elf, output=output)
        result = sdk.prepare_dfu(args)
        self.assertEqual(output.read_bytes(), first + second)
        self.assertEqual(result["elf_sha256"], hashlib.sha256(elf.read_bytes()).hexdigest())
        self.assertEqual(result["bin_sha256"], hashlib.sha256(first + second).hexdigest())
        with self.assertRaises(FileExistsError):
            sdk.prepare_dfu(args)

    def test_prepare_dfu_rejects_legacy_gaps_overlap_and_invalid_vectors(self):
        start, store = sdk.FLASH_START, 0x0803C000
        marker = struct.pack("<3I", 1, store, sdk.FLASH_END)
        for descriptor, size, second, stack, error in (
            (None, 16, start + 16, 0x20010000, "tail-store"),
            (marker, 16, start + 24, 0x20010000, "contiguous"),
            (marker, 16, start + 12, 0x20010000, "contiguous"),
            (marker, store - start, store, 0x20010000, "before the store"),
            (marker, 16, start + 16, 0, "invalid Cortex-M reset vector"),
        ):
            with self.subTest(error=error, second=second):
                first = struct.pack("<II", stack, start + 9) + bytes(size - 8)
                elf = self.build_elf(
                    [(start, start, first), (second, 0x20000000, bytes(8))],
                    descriptor,
                    entry=start + 9,
                )
                output = self.root / "dfu.bin"
                with self.assertRaisesRegex(ValueError, error):
                    sdk.prepare_dfu(argparse.Namespace(elf=elf, output=output))
                self.assertFalse(output.exists())

    def test_prepare_dfu_rejects_offset_app_even_with_tail_store_marker(self):
        start = recovery_app.APP_BASE
        marker = struct.pack("<3I", 1, *sdk.TAIL_WRITE_REGIONS[0][1:])
        payload = struct.pack("<II", 0x20010000, start + 9) + self.payload(24)
        firmware = self.build_elf([(start, start, payload)], marker, entry=start + 9)
        output = self.root / "dfu.bin"
        with self.assertRaisesRegex(ValueError, "ELF does not start at STM32 flash base"):
            sdk.prepare_dfu(argparse.Namespace(elf=firmware, output=output))
        self.assertFalse(output.exists())

    def test_offline_recovery_app_checks_layout_vectors_and_image_end(self):
        base, limit = recovery_app.APP_BASE, recovery_app.APP_END
        stack = 0x20010000
        for first, next_addr, msp, reset, entry, error in (
            (base, base + 32, stack, base + 9, base + 9, None),
            (sdk.FLASH_START, base + 32, stack, base + 9, base + 9, "outside STM32 flash"),
            (base, limit - 4, stack, base + 9, base + 9, "outside STM32 flash"),
            (base, base + 24, stack, base + 9, base + 9, "contiguous"),
            (base, base + 36, stack, base + 9, base + 9, "contiguous"),
            (base, base + 32, stack + 8, base + 9, base + 9, "invalid STM32 reset vectors"),
            (base, base + 32, stack, base + 8, base + 8, "invalid STM32 reset vectors"),
            (base, base + 32, stack, base + 41, base + 41, "invalid STM32 reset vectors"),
            (base, base + 32, stack, base + 9, base + 13, "invalid STM32 reset vectors"),
        ):
            with self.subTest(first=first, next_addr=next_addr, msp=msp, reset=reset, entry=entry):
                vectors = struct.pack("<II", msp, reset) + self.payload(24)
                elf = self.build_elf(
                    [(first, first, vectors), (next_addr, 0x20000000, bytes(8))], entry=entry
                )
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        recovery_app.inspect(elf)
                else:
                    report = recovery_app.inspect(elf)
                    self.assertTrue(report["offline_only"])
                    self.assertEqual(report["image_bytes"], 40)
                    self.assertEqual(report["free_bytes"], limit - base - 40)
                    self.assertEqual(
                        report["elf_sha256"], hashlib.sha256(elf.read_bytes()).hexdigest()
                    )

    def write_dump(self, name, data):
        path = self.root / name
        path.write_bytes(bytes(data))
        return path

    def before_dump(self, segments):
        before = bytearray(b"\xff" * sdk.DUMP_BYTES)
        for _, lo, hi in sdk.FIXED_WRITE_REGIONS:
            for page in sdk.page_range(lo, hi):
                # Evidence that the dump is not pre-erased flash.
                before[page * sdk.PAGE_BYTES] = 0x5A
        for physical, _, payload in segments:
            start = physical - sdk.FLASH_START
            before[start : start + len(payload)] = bytes(len(payload))
        return before

    def programmed(self, before, segments):
        after = bytearray(before)
        touched = {
            page
            for physical, _, payload in segments
            for page in sdk.page_range(physical, physical + len(payload))
        }
        for page in touched:
            after[page * sdk.PAGE_BYTES : (page + 1) * sdk.PAGE_BYTES] = b"\xff" * sdk.PAGE_BYTES
        for physical, _, payload in segments:
            start = physical - sdk.FLASH_START
            after[start : start + len(payload)] = payload
        return after

    def check(self, elf, before, after, name="case"):
        before_path = self.write_dump(f"{name}-before.bin", before)
        after_path = self.write_dump(f"{name}-after.bin", after)
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.object(sdk, "run") as run,
            patch.object(sdk, "program") as program,
        ):
            code = sdk.main(["check-readback", str(elf), str(before_path), str(after_path)])
        run.assert_not_called()
        program.assert_not_called()
        return code, json.loads(output.getvalue()), output.getvalue()

    def split_segments(self):
        return [
            (sdk.FLASH_START, sdk.FLASH_START, self.payload(0x180)),
            (0x0803C000, 0x20000000, self.payload(0x240)),
        ]

    def test_tail_descriptor_allows_old_location_but_guards_new_location(self):
        tail = sdk.TAIL_WRITE_REGIONS[0][1]
        marker = struct.pack("<3I", 1, tail, sdk.FLASH_END)
        segments = [
            (sdk.FLASH_START, sdk.FLASH_START, self.payload(0x20000)),
            (0x08020000, 0x20000000, self.payload(0x240)),
        ]
        legacy = sdk.inspect_elf_layout(self.build_elf(segments))[1]
        self.assertEqual(legacy["overlaps"][0]["region"], "legacy-armory")
        elf = self.build_elf(segments, marker)
        layout = sdk.inspect_elf_layout(elf)[1]
        self.assertFalse(layout["overlaps"])
        self.assertFalse(layout["split_flash_offline_only"])
        self.assertEqual(layout["unreserved_tail_before_settings"]["end_exclusive"], "0x0803C000")

        before = self.before_dump(segments)
        for index in sdk.page_range(tail, sdk.FLASH_END):
            before[index * sdk.PAGE_BYTES] = 0x5A
        code, result, _ = self.check(elf, before, self.programmed(before, segments))
        self.assertEqual(code, 0)
        self.assertEqual([p["page"] for p in result["fixed_write_pages"]], list(range(120, 128)))

        segments[1] = (tail - 8, 0x20000000, segments[1][2])
        elf = self.build_elf(segments, marker)
        self.assertEqual(sdk.inspect_elf_layout(elf)[1]["overlaps"][0]["region"], "tail-store")
        code, result, _ = self.check(elf, before, self.programmed(before, segments))
        self.assertEqual(code, 1)
        self.assertIn("tail-store", result["error"])

    def test_unknown_tail_descriptor_is_rejected_not_treated_as_legacy(self):
        elf = self.build_elf(
            self.split_segments(), struct.pack("<3I", 2, 0x0803C000, sdk.FLASH_END)
        )
        with self.assertRaisesRegex(ValueError, "unsupported .crabit_layout"):
            sdk.inspect_elf_layout(elf)

    def test_offline_a7_three_page_descriptor_is_not_deployable(self):
        marker = struct.pack(
            "<10I",
            3,
            0x08004800,
            0x0803A800,
            0x0803A800,
            0x0803B000,
            0x0803B000,
            0x0803C000,
            0x0803C000,
            0x0803F800,
            0x334B5641,
        )
        elf = self.build_elf(self.split_segments(), marker)
        with self.assertRaisesRegex(ValueError, "Offline A7 .crabit_layout version 3"):
            sdk.inspect_elf_layout(elf)

    def test_pass_uses_physical_addresses_and_images_only_digests(self):
        segments = self.split_segments()
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        after = self.programmed(before, segments)
        expected = sdk.inspect_elf(elf)[1]
        self.assertEqual(
            expected, ((sdk.FLASH_START, sdk.FLASH_START + 0x180), (0x0803C000, 0x0803C240))
        )
        code, result, raw = self.check(elf, before, after)
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(result["post_state"], "matches-image-blank-residual")
        self.assertEqual([page["page"] for page in result["image"]["touched_pages"]], [0, 120])
        self.assertEqual(result["image"]["file_backed_bytes"], 0x180 + 0x240)
        self.assertEqual(result["outside_image_pages"]["changed"], [])
        self.assertTrue(result["evidence"]["sufficient"])
        self.assertEqual(result["failures"], [])
        self.assertIn("not proof that an erase command ran", " ".join(result["limitations"]))
        second = result["image"]["file_backed_segments"][1]
        self.assertEqual(second["start"], "0x0803C000")
        self.assertEqual(second["image_sha256"], hashlib.sha256(segments[1][2]).hexdigest())
        # Only page ids, ranges and digests: payload bytes never reach stdout.
        self.assertNotIn(segments[0][2].hex(), raw)
        self.assertNotIn(segments[1][2].hex(), raw)

    def test_physical_segment_absent_from_dump_fails_with_physical_page(self):
        segments = self.split_segments()
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        after = self.programmed(before, [segments[0]])
        after[120 * sdk.PAGE_BYTES : (120 + 1) * sdk.PAGE_BYTES] = b"\xff" * sdk.PAGE_BYTES
        code, result, _ = self.check(elf, before, after)
        self.assertEqual(code, 2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["verdict"], "fail")
        self.assertEqual(result["post_state"], "partial")
        self.assertEqual(
            result["failures"], [{"reason": "image-bytes-not-present-after", "pages": [120]}]
        )
        self.assertEqual(
            [
                page["page"]
                for page in result["image"]["touched_pages"]
                if page["state"] == "all-ff"
            ],
            [120],
        )

    def test_expected_blank_payload_page_is_not_a_partial_image(self):
        segments = [
            (
                sdk.FLASH_START,
                sdk.FLASH_START,
                self.payload(sdk.PAGE_BYTES) + b"\xff" * sdk.PAGE_BYTES,
            )
        ]
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        code, result, _ = self.check(elf, before, self.programmed(before, segments))
        self.assertEqual(code, 0)
        self.assertEqual(result["post_state"], "matches-image-blank-residual")
        self.assertEqual(result["image"]["touched_pages"][1]["state"], "all-ff")

    def test_protected_settings_change_fails(self):
        segments = self.split_segments()
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        after = self.programmed(before, segments)
        settings = sdk.FIXED_WRITE_REGIONS[1][1] - sdk.FLASH_START
        after[settings + 4] ^= 0xFF
        code, result, _ = self.check(elf, before, after)
        self.assertEqual(code, 2)
        self.assertEqual(
            result["failures"], [{"reason": "pages-outside-image-changed", "pages": [127]}]
        )
        self.assertEqual(result["outside_image_pages"]["changed"][0]["page"], 127)

    def test_image_overlapping_reserved_regions_is_rejected(self):
        reserved = [start for _, start, _ in sdk.FIXED_WRITE_REGIONS]
        for address in reserved:
            with self.subTest(address=hex(address)):
                segments = [
                    (sdk.FLASH_START, sdk.FLASH_START, self.payload(0x100)),
                    (address, sdk.FLASH_START, self.payload(0x20)),
                ]
                elf = self.build_elf(segments)
                before = self.before_dump(segments)
                code, result, _ = self.check(elf, before, before)
                self.assertEqual(code, 1)
                self.assertFalse(result["ok"])
                self.assertIn("fixed write region", result["error"])

    def test_unrelated_gap_page_change_fails(self):
        segments = [
            (sdk.FLASH_START, sdk.FLASH_START, self.payload(0x180)),
            (0x08004000, 0x08004000, self.payload(0x180)),
        ]
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        after = self.programmed(before, segments)
        after[4 * sdk.PAGE_BYTES + 7] = 0x33
        code, result, _ = self.check(elf, before, after)
        self.assertEqual(code, 2)
        self.assertEqual(
            result["failures"], [{"reason": "pages-outside-image-changed", "pages": [4]}]
        )
        self.assertEqual(result["post_state"], "matches-image-blank-residual")

    def test_corrupt_payload_byte_fails(self):
        segments = self.split_segments()
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        after = self.programmed(before, segments)
        after[0x10] ^= 0x01
        code, result, _ = self.check(elf, before, after)
        self.assertEqual(code, 2)
        self.assertEqual(result["post_state"], "partial")
        self.assertEqual(
            result["failures"], [{"reason": "image-bytes-not-present-after", "pages": [0]}]
        )

    def test_pre_erased_fixed_page_is_inconclusive_not_pass(self):
        segments = self.split_segments()
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        before[56 * sdk.PAGE_BYTES] = 0xFF  # that page now looks untouched or already erased
        after = self.programmed(before, segments)
        code, result, _ = self.check(elf, before, after)
        self.assertEqual(code, 3)
        self.assertFalse(result["ok"])
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertFalse(result["evidence"]["sufficient"])
        self.assertEqual(result["failures"], [])
        self.assertEqual(
            result["evidence"]["insufficient"],
            [
                {
                    "reason": "fixed-write-page-before-all-ff",
                    "region": "legacy-armory",
                    "page": 56,
                    "start": "0x0801C000",
                    "end_exclusive": "0x0801C800",
                }
            ],
        )

    def test_protected_change_takes_precedence_over_insufficient_evidence(self):
        segments = self.split_segments()
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        before[56 * sdk.PAGE_BYTES] = 0xFF
        after = self.programmed(before, segments)
        after[127 * sdk.PAGE_BYTES] = 0xFF
        code, result, _ = self.check(elf, before, after)
        self.assertEqual((code, result["verdict"]), (2, "fail"))
        self.assertFalse(result["evidence"]["sufficient"])
        self.assertEqual(
            result["failures"], [{"reason": "pages-outside-image-changed", "pages": [127]}]
        )

    def test_flash_segments_can_abut_both_sides_of_reserved_hole(self):
        _, lo, hi = sdk.FIXED_WRITE_REGIONS[0]
        segments = [
            (sdk.FLASH_START, sdk.FLASH_START, self.payload(lo - sdk.FLASH_START)),
            (hi, hi, self.payload(0x180)),
        ]
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        code, result, _ = self.check(elf, before, self.programmed(before, segments))
        self.assertEqual((code, result["verdict"]), (0, "pass"))
        self.assertEqual(result["outside_image_pages"]["changed"], [])

    def test_no_op_evidence_is_inconclusive(self):
        segment = (sdk.FLASH_START, sdk.FLASH_START, self.payload(0x180))
        elf = self.build_elf([segment])
        before = self.before_dump([segment])
        before[:0x180] = segment[2]  # dump was captured after (or already contains) the image
        code, result, _ = self.check(elf, before, before)
        self.assertEqual(code, 3)
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertEqual(result["post_state"], "unchanged")
        self.assertEqual(result["failures"], [])
        self.assertEqual(
            result["evidence"]["insufficient"],
            [
                {
                    "reason": "segment-before-already-matches-image",
                    "physical_start": "0x08000000",
                    "physical_end_exclusive": "0x08000180",
                }
            ],
        )

    def test_same_page_gap_keeps_residual_observation_not_outside_change(self):
        segments = [
            (sdk.FLASH_START, sdk.FLASH_START + 0x100, self.payload(0x10)),
            (sdk.FLASH_START + 0x20, sdk.FLASH_START + 0x120, self.payload(0x10)),
        ]
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        after = self.programmed(before, segments)
        after[0x10:0x20] = b"\x00" * 0x10  # non-FF gap inside an image page
        code, result, _ = self.check(elf, before, after)
        self.assertEqual(code, 0)
        self.assertEqual(result["post_state"], "matches-image-with-residual")
        self.assertEqual([page["page"] for page in result["image"]["touched_pages"]], [0])
        self.assertTrue(result["image"]["touched_pages"][0]["non_image_residual"])
        self.assertEqual(result["outside_image_pages"]["changed"], [])

    def test_dumps_must_be_exact_full_flash_size(self):
        segments = self.split_segments()
        elf = self.build_elf(segments)
        before = self.before_dump(segments)
        for size in (sdk.DUMP_BYTES - 1, sdk.DUMP_BYTES + 1, 0):
            with self.subTest(size=size):
                data = bytes(before[:size]) if size <= sdk.DUMP_BYTES else bytes(before) + b"\x00"
                code, result, _ = self.check(elf, data, data, name=f"size{size}")
                self.assertEqual(code, 1)
                self.assertFalse(result["ok"])
                self.assertIn("Expected a raw", result["error"])

    def test_overlapping_program_headers_are_rejected(self):
        elf = self.build_elf(
            [
                (sdk.FLASH_START, sdk.FLASH_START, self.payload(0x400)),
                (sdk.FLASH_START + 0x200, sdk.FLASH_START, self.payload(0x100)),
            ]
        )
        before = bytearray(b"\xff" * sdk.DUMP_BYTES)
        code, result, _ = self.check(elf, before, before)
        self.assertEqual(code, 1)
        self.assertIn("overlap", result["error"])


class AppSdkTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.app = self.root / "my app"
        self.app.mkdir()
        (self.app / "app.h").touch()
        self.manifest = self.app / "app.json"
        self.manifest.write_text('{"schema_version":1,"id":"timer"}', encoding="utf-8")

    def make_elf(self):
        firmware = self.root / "crabit_st.elf"
        data = bytearray(96)
        data[:7] = b"\x7fELF\x01\x01\x01"
        data[16:20] = b"\x02\x00\x28\x00"
        struct.pack_into("<II", data, 24, sdk.FLASH_START + 1, 52)
        struct.pack_into("<HH", data, 42, 32, 1)
        struct.pack_into("<6I", data, 52, 1, 84, sdk.FLASH_START, sdk.FLASH_START, 12, 12)
        firmware.write_bytes(data)
        return firmware

    def add_load_segment(self, start):
        firmware = self.root / "crabit_st.elf"
        data = bytearray(firmware.read_bytes())
        data.extend(bytes(40))
        struct.pack_into("<H", data, 44, 2)
        struct.pack_into("<I", data, 56, 116)
        struct.pack_into("<6I", data, 84, 1, 128, 0x20000000, start, 8, 8)
        firmware.write_bytes(data)
        return firmware

    def flash_args(self, **kwargs):
        firmware = self.make_elf()
        receipt = self.root / "artifact.json"
        receipt.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "target": sdk.TARGET,
                    "elf": firmware.name,
                    "sha256": sdk.elf_hash(firmware),
                }
            ),
            encoding="utf-8",
        )
        return argparse.Namespace(
            **({"artifact": receipt, "execute": False, "probe": None, "programmer": None} | kwargs)
        )

    def test_manifest(self):
        self.assertEqual(sdk.read_app(self.app), (self.app, "timer"))
        for spec in (
            [],
            {"schema_version": True, "id": "timer"},
            {"schema_version": 1, "id": "../timer"},
            {"schema_version": 1, "id": True},
            {"schema_version": 1, "id": "timer", "header": "other.h"},
            {"schema_version": 1, "id": "timer", "title": 123},
            {"schema_version": 1, "id": "timer", "description": None},
        ):
            with self.subTest(spec=spec):
                self.manifest.write_text(json.dumps(spec), encoding="utf-8")
                with self.assertRaises(ValueError):
                    sdk.read_app(self.app)

    def test_validate_never_invokes_build_tools_or_touches_artifact(self):
        output = StringIO()
        with patch.object(sdk, "run") as run, redirect_stdout(output):
            self.assertEqual(sdk.main(["validate", str(self.app)]), 0)
            run.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["app_id"], "timer")

    def test_schema2_build_rejects_an_unsupported_target_before_any_tool(self):
        self.manifest.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "id": "timer",
                    "sdk_api": "0.1",
                    "targets": {"stm32-watch": "1"},
                    "requires": ["sensors.read"],
                }
            ),
            encoding="utf-8",
        )
        args = argparse.Namespace(app=self.app, target=sdk.BW16_TARGET)
        with (
            patch.object(sdk, "output_dir") as output,
            patch.object(sdk, "program") as tool,
            patch.object(sdk, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "does not support target"):
                sdk.build(args)
        output.assert_not_called()
        tool.assert_not_called()
        run.assert_not_called()

    def test_preview_uses_the_preview_selector_before_configuring(self):
        def reject(directory, *, target=None, preview=False):
            self.assertEqual((Path(directory), target, preview), (self.app, None, True))
            raise ValueError("preview selector reached")

        output = StringIO()
        with (
            patch.object(sdk.sys, "platform", "win32"),
            patch.object(sdk, "load_app", side_effect=reject) as shared,
            patch.object(sdk, "program") as tool,
            patch.object(sdk, "run") as run,
            redirect_stdout(output),
        ):
            self.assertEqual(sdk.main(["preview", str(self.app)]), 1)
        shared.assert_called_once()
        tool.assert_not_called()
        run.assert_not_called()
        self.assertIn("preview selector reached", json.loads(output.getvalue())["error"])

    def test_default_flash_only_validates(self):
        args = self.flash_args()
        with patch.object(sdk, "program") as program, patch.object(sdk, "run") as run:
            self.assertFalse(sdk.flash(args)["written"])
            program.assert_not_called()
            run.assert_not_called()

    def test_cli_passes_deterministic_preview_options_only_to_headless_host(self):
        bitmap = self.root / "out.bmp"
        output = StringIO()
        options = [
            "--frames",
            "3",
            "--step-ms",
            "100",
            "--clock-ms",
            "200",
            "--action",
            "OK",
            "--action",
            "BACK@200",
        ]

        def run(*args):
            if str(args[0]).endswith(".exe"):
                self.assertEqual([str(v) for v in args[3:]], ["--expect-app-id", "timer", *options])
                args[2].write_bytes(b"BM")

        with (
            patch.object(sdk.sys, "platform", "win32"),
            patch.object(sdk, "output_dir", return_value=self.root),
            patch.object(sdk, "program", return_value="cmake"),
            patch.object(sdk, "run", side_effect=run) as invoked,
            redirect_stdout(output),
        ):
            self.assertEqual(sdk.main(["preview", str(self.app), *options]), 1)
            invoked.assert_not_called()
            self.assertEqual(
                sdk.main(["preview", str(self.app), "--headless", str(bitmap), *options]), 0
            )
        self.assertEqual(bitmap.read_bytes(), b"BM")

    def test_wrong_target_and_external_elf_path_are_rejected(self):
        for invalid in ({"target": "bw16"}, {"elf": "../crabit_st.elf"}):
            with self.subTest(invalid=invalid):
                args = self.flash_args()
                receipt = json.loads(args.artifact.read_text(encoding="utf-8"))
                args.artifact.write_text(json.dumps(receipt | invalid), encoding="utf-8")
                with (
                    patch.object(sdk, "program") as program,
                    self.assertRaisesRegex(ValueError, "artifact"),
                ):
                    sdk.flash(args)
                program.assert_not_called()

    def test_tampered_firmware_is_rejected(self):
        args = self.flash_args()
        with (self.root / "crabit_st.elf").open("ab") as stream:
            stream.write(b"x")
        with patch.object(sdk, "run") as run, self.assertRaisesRegex(ValueError, "SHA256"):
            sdk.flash(args)
        run.assert_not_called()

    def test_arm_elf_outside_board_flash_is_rejected(self):
        firmware = self.make_elf()
        data = bytearray(firmware.read_bytes())
        struct.pack_into("<I", data, 64, sdk.FLASH_END - 2)
        firmware.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "outside STM32 flash"):
            sdk.elf_hash(firmware)

    def test_layout_checks_physical_addresses_and_half_open_bounds(self):
        _, lo, hi = sdk.FIXED_WRITE_REGIONS[0]
        for address, blocked in ((lo - 8, False), (lo - 4, True), (hi, False)):
            with self.subTest(address=address):
                self.make_elf()
                firmware = self.add_load_segment(address)
                output = StringIO()
                with redirect_stdout(output):
                    code = sdk.main(["check-layout", str(firmware)])
                result = json.loads(output.getvalue())
                self.assertEqual(code, 2 if blocked else 0)
                self.assertEqual(result["ok"], not blocked)
                self.assertFalse(result["layout"]["app_storage_configured"])
                self.assertEqual(result["layout"]["split_flash_offline_only"], address == hi)
                tail = result["layout"]["unreserved_tail_before_settings"]
                expected_tail = hi + (sdk.PAGE_BYTES if address == hi else 0)
                self.assertEqual(tail["start"], f"0x{expected_tail:08X}")
                self.assertEqual(
                    tail["whole_pages"], (sdk.FLASH_END - expected_tail) // sdk.PAGE_BYTES
                )
                if blocked:
                    self.assertEqual(
                        result["layout"]["overlaps"],
                        [
                            {
                                "region": "legacy-armory",
                                "start": f"0x{lo:08X}",
                                "end_exclusive": f"0x{lo + 4:08X}",
                            }
                        ],
                    )

    def test_overlapping_image_never_opens_programmer(self):
        args = self.flash_args(probe="A123456789ABCDEF")
        firmware = self.add_load_segment(sdk.FIXED_WRITE_REGIONS[0][1])
        spec = json.loads(args.artifact.read_text(encoding="utf-8"))
        args.artifact.write_text(
            json.dumps(spec | {"sha256": sdk.elf_hash(firmware)}), encoding="utf-8"
        )
        with patch.object(sdk, "program") as program, patch.object(sdk, "run") as run:
            result = sdk.flash(args)
            self.assertFalse(result["written"])
            self.assertTrue(result["layout"]["overlaps"])
            args.execute = True
            with self.assertRaisesRegex(ValueError, "overlaps.*No device was opened"):
                sdk.flash(args)
            program.assert_not_called()
            run.assert_not_called()

    def test_clean_split_image_is_offline_only_even_with_regular_receipt(self):
        args = self.flash_args(probe="A123456789ABCDEF")
        firmware = self.add_load_segment(sdk.SPLIT_FLASH_BOUNDARY)
        spec = json.loads(args.artifact.read_text(encoding="utf-8"))
        args.artifact.write_text(
            json.dumps(spec | {"sha256": sdk.elf_hash(firmware)}), encoding="utf-8"
        )
        with patch.object(sdk, "program") as program, patch.object(sdk, "run") as run:
            result = sdk.flash(args)
            self.assertFalse(result["written"])
            self.assertFalse(result["layout"]["overlaps"])
            self.assertTrue(result["layout"]["split_flash_offline_only"])
            args.execute = True
            with self.assertRaisesRegex(ValueError, "offline-only.*No device was opened"):
                sdk.flash(args)
            program.assert_not_called()
            run.assert_not_called()

    def test_offset_image_is_offline_only_even_with_regular_receipt(self):
        args = self.flash_args(execute=True, probe="A123456789ABCDEF")
        firmware = args.artifact.parent / "crabit_st.elf"
        data = bytearray(firmware.read_bytes())
        struct.pack_into("<II", data, 60, 0x08004800, 0x08004800)
        firmware.write_bytes(data)
        spec = json.loads(args.artifact.read_text(encoding="utf-8"))
        args.artifact.write_text(
            json.dumps(spec | {"sha256": hashlib.sha256(data).hexdigest()}), encoding="utf-8"
        )
        with patch.object(sdk, "program") as program, patch.object(sdk, "run") as run:
            with self.assertRaisesRegex(ValueError, "ELF does not start at STM32 flash base"):
                sdk.flash(args)
            program.assert_not_called()
            run.assert_not_called()

    def test_layout_audit_reports_settings_but_release_receipt_rejects_it(self):
        self.make_elf()
        firmware = self.add_load_segment(sdk.FLASH_END)
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(sdk.main(["check-layout", str(firmware)]), 2)
        layout = json.loads(output.getvalue())["layout"]
        self.assertEqual(layout["overlaps"][0]["region"], "system-settings")
        self.assertEqual(layout["unreserved_tail_before_settings"]["whole_pages"], 0)
        with self.assertRaisesRegex(ValueError, "outside STM32 flash"):
            sdk.elf_hash(firmware)

    def test_execute_requires_probe_and_checks_swd_identity_before_write_verify(self):
        args = self.flash_args(execute=True)
        with (
            patch.object(sdk, "program", return_value="programmer") as program,
            patch.object(sdk, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "--probe"):
                sdk.flash(args)
            program.assert_not_called()
            run.assert_not_called()
            args.probe = "A123456789ABCDEF"
            with self.assertRaisesRegex(ValueError, "--installed-layout-sha256"):
                sdk.flash(args)
            program.assert_not_called()
            run.assert_not_called()
            installed = b"known" + b"\xff" * (0x3C000 - 5)
            args.installed_layout_sha256 = hashlib.sha256(installed).hexdigest()
            expected_digest = sdk.elf_hash(self.root / "crabit_st.elf")

            def write(*command):
                if command[4] == "-u":
                    self.assertEqual(command[5:7], ("0x08000000", "0x3C000"))
                    command[7].write_bytes(installed)
                    return
                self.assertEqual(
                    command[:5], ("programmer", "-c", "port=SWD", "sn=A123456789ABCDEF", "-w")
                )
                self.assertNotEqual(command[5].parent, self.root)
                self.assertEqual(sdk.elf_hash(command[5]), expected_digest)
                self.assertEqual(command[6:], ("-v",))

            run.side_effect = write
            self.assertTrue(sdk.flash(args)["written"])
            self.assertEqual([call.args[4] for call in run.call_args_list], ["-u", "-w"])

            for data, error in (
                (bytes(0x3C000), "identity page is not erased"),
                (b"\xff" * 0x3C000, "readback differs from pin"),
                (installed[:-1], "incomplete SWD readback"),
            ):
                with self.subTest(error=error):
                    run.reset_mock()
                    run.side_effect = lambda *command: command[7].write_bytes(data)
                    with self.assertRaisesRegex(ValueError, error):
                        sdk.flash(args)
                    self.assertEqual([call.args[4] for call in run.call_args_list], ["-u"])

    def test_build_receipt_only_after_success(self):
        firmware = self.make_elf()
        args = argparse.Namespace(app=self.app, target=sdk.TARGET)
        with (
            patch.object(sdk, "output_dir", return_value=self.root),
            patch.object(sdk, "program", return_value="cmake"),
        ):
            with patch.object(sdk, "run") as run:
                result = sdk.build(args)
                self.assertIn("MinSizeRel", run.call_args_list[0].args)
                stored = json.loads(Path(result["artifact"]).read_text(encoding="utf-8"))
                self.assertEqual(stored["sha256"], sdk.elf_hash(firmware))
            with patch.object(sdk, "run", side_effect=subprocess.CalledProcessError(1, "cmake")):
                with self.assertRaises(subprocess.CalledProcessError):
                    sdk.build(args)
            self.assertFalse(Path(result["artifact"]).exists())

    def test_bw16_build_pairs_images_and_only_dispatches_guarded_flash(self):
        if sdk.__package__:
            from tools import flash_bw16 as writer
        else:
            import flash_bw16 as writer
        app, app_id = sdk.read_app(self.app)
        args = argparse.Namespace(app=self.app, target=sdk.BW16_TARGET)

        def build_fixture(python, script, output_flag, out, *selection):
            self.assertEqual(python, sdk.sys.executable)
            self.assertEqual(script, sdk.ROOT / "tools" / "build_bw16_split_games.py")
            self.assertEqual(output_flag, "--output")
            product = out.name == "product"
            self.assertEqual(selection, ("--workshop-product",) if product else ("--sdk-app", app))
            self.assertFalse(out.exists())
            (out / "stock-pack").mkdir(parents=True)
            files = {
                "main_sha256": ("stock-pack/km0_km4_image2.bin", b"main"),
                "extension_sha256": ("games-extension.bin", b"ext0"),
                "sketch_manifest_sha256": ("sketch-inputs.json", b"{}"),
            }
            report = {
                "status": "PASS",
                "strict_range_check": "PASS",
                "extension_checks": "PASS",
                "original_sdk_archive_unchanged": True,
                "hardware": "NOT TESTED",
                "flashable": False,
                "main_bytes": 4,
                "extension_bytes": 4,
                "main_physical_end": "0x6004",
                "extension_offset": "0x107000",
                "extension_end": "0x107004",
                "sdk_app": None if product else {
                    "id": app_id, "folder": app.as_posix(), "entry_linked": "PASS"
                },
            }
            for hash_field, (name, data) in files.items():
                (out / name).write_bytes(data)
                report[hash_field] = hashlib.sha256(data).hexdigest()
            (out / "report.json").write_text(json.dumps(report), encoding="utf-8")
            if out.name == "mismatch":
                (out / "games-extension.bin").write_bytes(b"foreign extension")

        with (
            patch.object(sdk, "output_dir", return_value=self.root),
            patch.object(sdk.secrets, "token_hex", side_effect=("product", "first", "mismatch", "failed")),
            patch.object(sdk, "run", side_effect=build_fixture) as run,
            patch.object(sdk, "program") as program,
        ):
            clean = sdk.build(argparse.Namespace(
                app=None, target=sdk.BW16_TARGET, bw16_product=True,
            ))
            self.assertEqual(clean["app_id"], sdk.BW16_PRODUCT_ID)
            self.assertEqual(sdk.flash(argparse.Namespace(
                artifact=Path(clean["artifact"]), execute=False,
            ))["app_id"], sdk.BW16_PRODUCT_ID)
            run.assert_called_once()
            run.reset_mock()
            result = sdk.build(args)
            receipt = Path(result["artifact"])
            stored = json.loads(receipt.read_text(encoding="utf-8"))
            self.assertEqual(stored["target"], sdk.BW16_TARGET)
            self.assertEqual(stored["app_id"], app_id)
            self.assertIs(stored["flashable"], False)
            for key in ("main", "extension", "sketch_manifest", "report"):
                data = (receipt.parent / stored[key]["path"]).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), stored[key]["sha256"])
            offline = argparse.Namespace(artifact=receipt, execute=False)
            self.assertEqual(
                sdk.flash(offline), {**stored, "written": False, "app_verified": False}
            )
            live_args = {
                "artifact": receipt,
                "execute": True,
                "port": "COM13",
                "serial": "TEST-SERIAL",
                "bw16_flashloader": self.root / "loader.bin",
                "expect_loader_sha256": "a" * 64,
                "expect_main_sha256": stored["main"]["sha256"],
                "expect_extension_sha256": stored["extension"]["sha256"],
                "retire_ota2": True,
                "receipt": self.root / "write.jsonl",
            }
            with patch.object(writer, "main", return_value=0) as write:
                for invalid, error in (
                    ({"serial": None}, "write requires"),
                    ({"retire_ota2": False}, "no A/B fallback"),
                    ({"expect_loader_sha256": "bad"}, "full lowercase"),
                    ({"expect_main_sha256": "b" * 64}, "does not match"),
                    ({"from_rom_dfu": True}, "STM32 options"),
                    ({"execute": False}, "require --execute"),
                ):
                    with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, error):
                        sdk.flash(argparse.Namespace(**{**live_args, **invalid}))
                write.assert_not_called()
                flashed = sdk.flash(argparse.Namespace(**live_args))
                self.assertTrue(flashed["written"])
                self.assertFalse(flashed["app_verified"])
                self.assertEqual(flashed["normal_boot"], "not_checked")
                write.assert_called_once()
                argv = write.call_args.args[0]
                self.assertEqual(
                    argv[:5],
                    [
                        "--execute",
                        "--auto-bridge",
                        "--retire-ota2",
                        "--serial",
                        live_args["serial"],
                    ],
                )
                for option, value in (
                    ("--main", receipt.parent / stored["main"]["path"]),
                    ("--extension", receipt.parent / stored["extension"]["path"]),
                    ("--report", receipt.parent / stored["report"]["path"]),
                    ("--flashloader", live_args["bw16_flashloader"]),
                    ("--receipt", live_args["receipt"]),
                    ("--port", live_args["port"]),
                    ("--expect-loader-sha256", live_args["expect_loader_sha256"]),
                    ("--expect-main-sha256", live_args["expect_main_sha256"]),
                    ("--expect-extension-sha256", live_args["expect_extension_sha256"]),
                ):
                    self.assertEqual(argv[argv.index(option) + 1], str(value))
                write.reset_mock()
                write.return_value = 1
                with self.assertRaisesRegex(ValueError, "Do not retry"):
                    sdk.flash(argparse.Namespace(**live_args))
                write.assert_called_once()

            fast_args = argparse.Namespace(**live_args, bw16_fast=True)
            with patch.object(writer, "main", side_effect=(0, 0)) as write:
                self.assertTrue(sdk.flash(fast_args)["written"])
                preflight, execute = [call.args[0] for call in write.call_args_list]
                self.assertIn("--preflight", preflight)
                self.assertNotIn("--execute", preflight)
                self.assertIn("--execute", execute)
                for argv in (preflight, execute):
                    self.assertIn("--auto-bridge", argv)
                    self.assertEqual(argv[argv.index("--baud") + 1], "921600")
                    self.assertEqual(argv[argv.index("--serial") + 1], live_args["serial"])
                    self.assertEqual(argv[argv.index("--expect-loader-sha256") + 1],
                                     live_args["expect_loader_sha256"])
            with patch.object(writer, "main", return_value=1) as write:
                with self.assertRaisesRegex(ValueError, "RAM preflight failed"):
                    sdk.flash(fast_args)
                write.assert_called_once()
                self.assertIn("--preflight", write.call_args.args[0])

            # Exercise the real writer's argument parser, pins and receipts;
            # only USB identity enumeration and the write transport are faked.
            loader = b"test flashloader"
            live_args["bw16_flashloader"].write_bytes(loader)
            live_args["expect_loader_sha256"] = hashlib.sha256(loader).hexdigest()
            target = argparse.Namespace(device="COM13", serial_number="TEST-SERIAL", location="1")
            with (
                patch.object(writer, "select_cdc", return_value=target) as select,
                patch.object(writer, "execute", return_value=0) as execute,
            ):
                self.assertTrue(sdk.flash(argparse.Namespace(**live_args))["written"])
                select.assert_called_once_with("TEST-SERIAL", "COM13")
                execute.assert_called_once()
                raw = live_args["receipt"].read_text(encoding="utf-8")
                start, finish = [json.loads(line) for line in raw.splitlines()]
                self.assertEqual(start["main_sha256"], stored["main"]["sha256"])
                self.assertEqual(start["extension_sha256"], stored["extension"]["sha256"])
                self.assertEqual(start["loader_sha256"], live_args["expect_loader_sha256"])
                self.assertEqual(finish["normal_boot"], "not_checked")
                with self.assertRaisesRegex(ValueError, "Do not retry"):
                    sdk.flash(argparse.Namespace(**live_args))
                execute.assert_called_once()
                self.assertEqual(live_args["receipt"].read_text(encoding="utf-8"), raw)
            receipt.write_text(
                json.dumps({**stored, "main": {**stored["main"], "path": "../other.bin"}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "does not match the verified build files"):
                sdk.flash(offline)
            receipt.write_text(json.dumps(stored), encoding="utf-8")
            image = receipt.parent / stored["extension"]["path"]
            original = image.read_bytes()
            image.write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "extension does not match"):
                sdk.flash(offline)
            image.write_bytes(original)
            report = receipt.parent / stored["report"]["path"]
            original_report = report.read_bytes()
            report.write_text(
                json.dumps({**json.loads(original_report), "extension_offset": "0x106000"}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Build report mismatch: extension_offset"):
                sdk.flash(offline)
            report.write_bytes(original_report)
            run.assert_called_once()
            program.assert_not_called()
            with self.assertRaisesRegex(ValueError, "extension does not match"):
                sdk.build(args)
            run.side_effect = subprocess.CalledProcessError(1, "split builder")
            with self.assertRaisesRegex(ValueError, "BW16 split build failed"):
                sdk.build(args)
            self.assertFalse((self.root / "mismatch" / "artifact.json").exists())
            self.assertFalse((self.root / "failed" / "artifact.json").exists())
            self.assertTrue(receipt.is_file())

    def test_a7_build_enables_managed_preflash_stop_in_explicit_configure(self):
        layout = {"elf_sha256": "d" * 64}
        (self.root / "a7out").mkdir()
        with (
            patch.object(sdk, "output_dir", return_value=self.root),
            patch.object(sdk, "program", return_value="cmake"),
            patch.object(sdk, "run") as run,
            patch.object(sdk, "checked_a7_elf", return_value=(layout, b"payload")),
            patch.object(sdk.secrets, "token_hex", side_effect=("a7out", "build")),
        ):
            result = sdk.build_a7(self.app, "timer")
        configure = run.call_args_list[0].args
        self.assertIn("A7OfflineUpdate", configure)
        self.assertIn("-DCRABIT_BW16_USB_BRIDGE_CONTROL=ON", configure)
        self.assertIn("-DCRABIT_MANAGED_PREFLASH_STOP=ON", configure)
        self.assertEqual(run.call_args_list[1].args[-1], "crabit_st")
        self.assertEqual(result["target"], sdk.A7_TARGET)

    def test_sdk_bw16_legacy_override_is_explicit_and_only_for_execution(self):
        receipt = self.root / "bw16-artifact.json"
        stored = {
            "schema_version": 1,
            "target": sdk.BW16_TARGET,
            "app_id": "timer",
            "flashable": False,
            "main": {"path": "main.bin", "sha256": "a" * 64},
            "extension": {"path": "extension.bin", "sha256": "b" * 64},
            "loader": {"path": "loader.bin", "sha256": "c" * 64},
            "report": {"path": "report.json"},
        }
        receipt.write_text(json.dumps(stored), encoding="utf-8")
        loader = self.root / "loader.bin"
        loader.write_bytes(b"loader")
        args = argparse.Namespace(
            artifact=receipt,
            execute=True,
            serial="TEST-SERIAL",
            port=None,
            from_rom_dfu=False,
            sha256=None,
            boot_bin=None,
            boot_sha256=None,
            output=None,
            probe=None,
            programmer=None,
            bw16_flashloader=loader,
            expect_main_sha256=stored["main"]["sha256"],
            expect_extension_sha256=stored["extension"]["sha256"],
            expect_loader_sha256=stored["loader"]["sha256"],
            retire_ota2=True,
            receipt=self.root / "write.jsonl",
            legacy_unmanaged_ble=True,
        )

        # Dry-run never accepts a live old-firmware override.
        with self.assertRaisesRegex(ValueError, "require --execute"):
            sdk.flash(
                argparse.Namespace(artifact=receipt, execute=False, legacy_unmanaged_ble=True)
            )

        with (
            patch.object(sdk, "bw16_build_receipt", return_value=stored),
            patch("tools.flash_bw16.main", return_value=0) as write,
        ):
            sdk.flash(args)
            argv = write.call_args.args[0]
            self.assertIn("--legacy-unmanaged-ble", argv)
            self.assertEqual(argv[argv.index("--serial") + 1], "TEST-SERIAL")
            args.legacy_unmanaged_ble = False
            sdk.flash(args)
            self.assertNotIn("--legacy-unmanaged-ble", write.call_args.args[0])

        # The same override on the recovery first-install target is refused
        # before any deployment call, so it cannot spread to the STM32 path.
        other = self.root / "recovery-artifact.json"
        other.write_text(
            json.dumps({"schema_version": 1, "target": sdk.RECOVERY_TARGET}), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "only accepted for a bw16-experience"):
            sdk.flash(argparse.Namespace(artifact=other, execute=False, legacy_unmanaged_ble=True))

    def test_recovery_build_and_flash_gate_use_loadable_image(self):
        recovery = sdk.recovery_tools()
        build_id = "1234567890abcdef" * 2
        start = recovery.boot.APP_BASE
        payload = (
            struct.pack("<II", 0x20010000, start + 9)
            + b"".join(recovery.dfu.BENCH_MARKERS.values())
            + build_id.encode("ascii")
            + b"\0"
        )
        header = bytearray(self.make_elf().read_bytes()[:84])
        struct.pack_into("<I", header, 24, start + 9)
        struct.pack_into("<6I", header, 52, 1, 84, start, start, len(payload), len(payload))
        firmware = self.root / sdk.RECOVERY_ELF
        firmware.write_bytes(header + payload)
        with (
            patch.object(sdk, "output_dir", return_value=self.root),
            patch.object(sdk, "program", return_value="cmake"),
            patch.object(sdk, "run") as run,
            patch.object(sdk.secrets, "token_hex", return_value=build_id),
        ):
            result = sdk.build(argparse.Namespace(app=self.app, target=sdk.RECOVERY_TARGET))
        self.assertIn("AppOffsetBench", run.call_args_list[0].args)
        self.assertIn(f"-DCRABIT_SDK_VERIFY_BUILD_ID={build_id}", run.call_args_list[0].args)
        self.assertEqual(result["sha256"], hashlib.sha256(firmware.read_bytes()).hexdigest())
        args = argparse.Namespace(artifact=Path(result["artifact"]), execute=False)
        offline = sdk.flash(args)
        self.assertFalse(offline["written"])
        self.assertFalse(offline["app_verified"])
        self.assertEqual(offline["build_id"], build_id)
        args.sha256 = "f" * 64
        with self.assertRaisesRegex(ValueError, "Explicit ELF SHA256"):
            sdk.flash(args)
        args.sha256 = result["sha256"]
        args.execute = True
        for key, value in {
            "port": "COM13",
            "serial": "208F398D4834",
            "boot_bin": self.root / "resident.bin",
            "boot_sha256": "b" * 64,
            "output": self.root / "deploy",
            "from_rom_dfu": False,
            "programmer": None,
        }.items():
            setattr(args, key, value)
        with (
            patch.object(recovery, "load_boot") as load_boot,
            patch("tools.crabit_deploy.main", return_value=0) as deploy,
        ):
            with self.assertRaisesRegex(ValueError, "--installed-layout-sha256"):
                sdk.flash(args)
            deploy.assert_not_called()
            load_boot.reset_mock()
            args.installed_layout_sha256 = "a" * 64
            args.legacy_unmanaged_ble = True
            with self.assertRaisesRegex(ValueError, "only accepted for a bw16-experience"):
                sdk.flash(args)
            deploy.assert_not_called()
            args.legacy_unmanaged_ble = False
            flashed = sdk.flash(args)
            self.assertTrue(flashed["written"])
            self.assertFalse(flashed["app_verified"])
            load_boot.assert_called_once_with(args.boot_bin, args.boot_sha256)
            deploy.assert_called_once_with(
                [
                    str(firmware),
                    "--execute",
                    "--serial",
                    args.serial,
                    "--sha256",
                    args.sha256,
                    "--boot-bin",
                    str(args.boot_bin),
                    "--boot-sha256",
                    args.boot_sha256,
                    "--installed-layout-sha256",
                    args.installed_layout_sha256,
                    "--output",
                    str(args.output),
                    "--port",
                    args.port,
                ]
            )
            args.from_rom_dfu = True
            with self.assertRaisesRegex(ValueError, "exactly one"):
                sdk.flash(args)
            self.assertEqual(deploy.call_count, 1)
            # First install on an older image uses the explicit already-enumerated
            # ROM DFU entry; it never invents a normal-owner fallback.
            args.port = None
            sdk.flash(args)
            self.assertEqual(deploy.call_count, 2)
            rom_argv = deploy.call_args.args[0]
            self.assertIn("--from-rom-dfu", rom_argv)
            self.assertNotIn("--port", rom_argv)
            self.assertNotIn("--legacy-unmanaged-ble", rom_argv)
        # A string from debug/ELF metadata outside the load segment is not proof.
        firmware.write_bytes(header + payload.replace(build_id.encode(), b"0" * 32) + payload)
        with self.assertRaisesRegex(ValueError, "missing from the loadable image"):
            sdk.flash(args)


class Schema2ManifestTest(unittest.TestCase):
    """Opt-in schema 2 declarations; schema 1 stays the unchanged default."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.app = self.root / "app"
        self.app.mkdir()
        (self.app / "app.h").write_text("/* entry */\n", encoding="utf-8")
        self.manifest = self.app / "app.json"

    def write(self, spec):
        self.manifest.write_text(json.dumps(spec), encoding="utf-8")

    @staticmethod
    def portable(**changes):
        spec = {
            "schema_version": 2,
            "id": "timer",
            "sdk_api": "0.1",
            "targets": {"stm32-watch": "1", "bw16-experience": "1"},
            "requires": ["clock", "input", "ui"],
        }
        spec.update(changes)
        return spec

    def assertRejected(self, spec, message, **kwargs):
        self.write(spec)
        with self.assertRaisesRegex(ValueError, message):
            crabit_sdk_manifest.load_app(self.app, **kwargs)

    def test_schema1_still_ignores_unknown_members_and_needs_no_declarations(self):
        self.write(
            {
                "schema_version": 1,
                "id": "timer",
                "sdk_api": "9.9",
                "targets": {"unknown": "9"},
                "requires": ["storage.kv"],
                "extra": {"ignored": True},
            }
        )
        app = crabit_sdk_manifest.load_app(self.app)
        self.assertEqual(app.schema_version, 1)
        self.assertIsNone(app.sdk_api)
        self.assertEqual((app.targets, app.requires), ((), ()))
        for kwargs in (
            {"target": "stm32-watch"},
            {"target": "bw16-experience"},
            {"preview": True},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(crabit_sdk_manifest.load_app(self.app, **kwargs).app_id, "timer")

    def test_portable_and_stm32_declarations_select_targets(self):
        self.write(self.portable())
        app = crabit_sdk_manifest.load_app(self.app)
        self.assertEqual(app.targets, (("bw16-experience", "1"), ("stm32-watch", "1")))
        for kwargs in (
            {"target": "stm32-watch"},
            {"target": "bw16-experience"},
            {"preview": True},
        ):
            with self.subTest(kwargs=kwargs):
                crabit_sdk_manifest.load_app(self.app, **kwargs)

        self.write(
            self.portable(
                targets={"stm32-watch": "1"},
                requires=["clock", "input", "phone.read", "sensors.read", "ui"],
            )
        )
        crabit_sdk_manifest.load_app(self.app, target="stm32-watch")
        crabit_sdk_manifest.load_app(self.app, preview=True)
        with self.assertRaisesRegex(ValueError, "does not support target"):
            crabit_sdk_manifest.load_app(self.app, target="bw16-experience")

    def test_sdk_api_compatibility(self):
        self.write(self.portable(sdk_api="0.1"))
        self.assertEqual(crabit_sdk_manifest.load_app(self.app).sdk_api, "0.1")
        for token, message in (
            ("0.2", "newer SDK API"),
            ("1.0", "major versions must match"),
            ("0", "major.minor"),
            ("0.1.0", "major.minor"),
            ("01.1", "major.minor"),
            (1, "major.minor"),
            (True, "major.minor"),
            (None, "major.minor"),
        ):
            with self.subTest(token=token):
                self.assertRejected(self.portable(sdk_api=token), message)

    def test_targets_must_be_known_and_current(self):
        for targets, message in (
            ({}, "non-empty targets"),
            ([], "non-empty targets"),
            ({"linux": "1"}, "unknown target"),
            ({"stm32-watch": "2"}, "provides contract"),
            ({"stm32-watch": "1.0"}, "integer string"),
            ({"stm32-watch": 1}, "integer string"),
            ({"stm32-watch": None}, "integer string"),
        ):
            with self.subTest(targets=targets):
                self.assertRejected(self.portable(targets=targets), message)

    def test_requires_must_be_known_distinct_and_available(self):
        for requires, message in (
            (["storage.kv"], "unknown capability"),
            (["flash.raw"], "unknown capability"),
            (["ui", "ui"], "more than once"),
            ("ui", "array of capability strings"),
            ([1], "array of capability strings"),
        ):
            with self.subTest(requires=requires):
                self.assertRejected(self.portable(requires=requires), message)
        # Every declared target must provide every requirement.
        self.assertRejected(
            self.portable(requires=["sensors.read"]),
            "bw16-experience.*sensors.read",
        )

    def test_schema2_requires_sdk_api_and_targets(self):
        missing_api = self.portable()
        missing_api.pop("sdk_api")
        self.assertRejected(missing_api, "requires sdk_api")
        missing_targets = self.portable()
        missing_targets.pop("targets")
        self.assertRejected(missing_targets, "requires a non-empty targets object")

    def test_preview_provides_every_published_target_capability(self):
        for target in crabit_sdk_manifest.TARGETS.values():
            with self.subTest(target=target.name):
                self.assertLessEqual(target.capabilities, crabit_sdk_manifest.PREVIEW_CAPABILITIES)

    def test_sdk_api_constant_matches_the_public_header(self):
        header = (TOOLS.parent / "sdk/include/crabit/sdk.h").read_text(encoding="utf-8")
        values = {
            name: re.search(rf"#define CRABIT_SDK_VERSION_{name} (\d+)", header).group(1)
            for name in ("MAJOR", "MINOR")
        }
        self.assertEqual(
            f"{values['MAJOR']}.{values['MINOR']}",
            crabit_sdk_manifest.SDK_API_VERSION,
        )

    def test_cli_validate_can_precheck_one_target(self):
        self.write(self.portable(targets={"stm32-watch": "1"}))
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(sdk.main(["validate", str(self.app)]), 0)
        self.assertEqual(json.loads(output.getvalue())["app_id"], "timer")
        rejected = StringIO()
        with redirect_stdout(rejected):
            self.assertEqual(
                sdk.main(["validate", str(self.app), "--target", "bw16-experience"]), 1
            )
        result = json.loads(rejected.getvalue())
        self.assertFalse(result["ok"])
        self.assertIn("does not support target", result["error"])


class ManifestParityTest(unittest.TestCase):
    """The CLI and CMake must accept and reject the same app folders.

    Both run tools/crabit_sdk_manifest.py, so these tests compare the actual
    Python CLI against the actual sdk/cmake/CrabitSdkApp.cmake function instead
    of restating the rules.  No compiler or firmware build is involved.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.app = self.root / "app with space"
        self.app.mkdir()
        (self.app / "app.h").write_text("/* entry */\n", encoding="utf-8")
        self.manifest = self.app / "app.json"

    def write(self, text, encoding="utf-8"):
        self.manifest.write_text(text, encoding=encoding)

    def cmake_load(self, selector=""):
        """Run crabit_sdk_load_app in cmake -P script mode; returns the process."""
        script = self.root / "load-app.cmake"
        script.write_text(
            f'include("{CMAKE_MODULE.as_posix()}")\n'
            f'crabit_sdk_load_app("{self.app.as_posix()}"{selector})\n'
            'message(STATUS "id=[${CRABIT_SDK_APP_ID}]")\n'
            'message(STATUS "title=[${CRABIT_SDK_APP_TITLE}]")\n'
            "get_property(_deps DIRECTORY PROPERTY CMAKE_CONFIGURE_DEPENDS)\n"
            'message(STATUS "deps=[${_deps}]")\n',
            encoding="utf-8",
        )
        return subprocess.run(
            [CMAKE, "-P", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def assertCMakeRejects(self):
        result = self.cmake_load()
        self.assertNotEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    @staticmethod
    def message(result):
        # CMake wraps long message() lines; compare whole phrases.
        return " ".join(result.stderr.split())

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_cmake_accepts_the_same_valid_manifest(self):
        self.write(
            '{"schema_version": 1, "id": "timer", "title": "Timer",'
            ' "description": "d", "header": "app.h", "extra": {"ignored": true}}'
        )
        loaded = crabit_sdk_manifest.load_app(self.app)
        self.assertEqual(loaded.app_id, "timer")
        self.assertEqual(loaded.title, "Timer")
        result = self.cmake_load()
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("id=[timer]", result.stdout)
        self.assertIn("title=[Timer]", result.stdout)
        deps = result.stdout.split("deps=[", 1)[1].split("]", 1)[0]
        self.assertIn((self.app / "app.json").as_posix(), deps)
        self.assertIn("crabit_sdk_manifest.py", deps)

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_comment_manifest_is_rejected_by_cli_and_cmake(self):
        # CMake's JSON reader used to accept comments while the CLI did not.
        self.write('// timer app\n{"schema_version": 1, "id": "timer"}')
        with self.assertRaises(ValueError):
            sdk.read_app(self.app)
        result = self.assertCMakeRejects()
        self.assertIn("not valid JSON", result.stderr)
        self.assertNotIn("id=[timer]", result.stdout)

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_bom_manifest_stays_accepted_by_cli_and_cmake(self):
        # CMake accepted a UTF-8 BOM before; one validator keeps that tolerance.
        self.write('\ufeff{"schema_version": 1, "id": "timer"}')
        self.assertEqual(sdk.read_app(self.app), (self.app, "timer"))
        result = self.cmake_load()
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("id=[timer]", result.stdout)

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_rejections_match_cmake(self):
        cases = {
            "empty-object": {},
            "array": [],
            "schema-bool": {"schema_version": True, "id": "timer"},
            "schema-float": {"schema_version": 1.0, "id": "timer"},
            "schema-missing": {"id": "timer"},
            "id-missing": {"schema_version": 1},
            "id-uppercase": {"schema_version": 1, "id": "Timer"},
            "id-dotdot": {"schema_version": 1, "id": "../timer"},
            "id-number": {"schema_version": 1, "id": 1},
            "id-too-long": {"schema_version": 1, "id": "a" * 49},
            "header": {"schema_version": 1, "id": "timer", "header": "main.h"},
            "header-number": {"schema_version": 1, "id": "timer", "header": 1},
            "title-number": {"schema_version": 1, "id": "timer", "title": 123},
            "title-lone-surrogate": {"schema_version": 1, "id": "timer", "title": "\ud800"},
            "description-null": {"schema_version": 1, "id": "timer", "description": None},
        }
        for name, spec in cases.items():
            with self.subTest(case=name):
                self.write(json.dumps(spec))
                with self.assertRaises(ValueError):
                    sdk.read_app(self.app)
                with self.assertRaises(ValueError):
                    crabit_sdk_manifest.load_app(self.app)
                self.assertCMakeRejects()
        self.write('{"schema_version": 1, "id": "timer",}')
        with self.assertRaises(ValueError):
            sdk.read_app(self.app)
        self.assertCMakeRejects()

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_missing_entry_files_match_cmake(self):
        self.write('{"schema_version": 1, "id": "timer"}')
        (self.app / "app.h").unlink()
        with self.assertRaisesRegex(ValueError, "app.h"):
            sdk.read_app(self.app)
        self.assertIn("app.h", self.assertCMakeRejects().stderr)
        (self.app / "app.h").write_text("", encoding="utf-8")
        self.manifest.unlink()
        with self.assertRaises(ValueError):
            sdk.read_app(self.app)
        self.assertCMakeRejects()

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_title_defaults_to_the_id_in_both(self):
        # "off" is a valid App id, not a CMake boolean.
        self.write('{"schema_version": 1, "id": "off"}')
        self.assertEqual(crabit_sdk_manifest.load_app(self.app).title, "off")
        result = self.cmake_load()
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("title=[off]", result.stdout)

    @unittest.skipUnless(CMAKE and shutil.which("ninja"), "cmake and ninja are required")
    def test_app_json_edit_triggers_cmake_reconfigure(self):
        self.write('{"schema_version": 1, "id": "timer", "title": "Timer"}')
        project = self.root / "probe"
        project.mkdir()
        (project / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.22)\n"
            "project(crabit_sdk_manifest_probe NONE)\n"
            f'include("{CMAKE_MODULE.as_posix()}")\n'
            f'crabit_sdk_load_app("{self.app.as_posix()}")\n',
            encoding="utf-8",
        )
        build = self.root / "probe-build"
        configure = subprocess.run(
            [CMAKE, "-S", project, "-B", build, "-G", "Ninja"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(configure.returncode, 0, msg=configure.stdout + configure.stderr)

        def build_app():
            return subprocess.run(
                [CMAKE, "--build", build],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

        initial = build_app()
        self.assertEqual(initial.returncode, 0, initial.stderr)
        self.assertNotIn("Re-running CMake", initial.stdout)
        self.write('// comment\n{"schema_version": 1, "id": "timer"}')
        updated = build_app()
        self.assertNotEqual(updated.returncode, 0)
        self.assertIn("not valid JSON", updated.stdout + updated.stderr)

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_schema2_selector_matches_cli_for_targets_and_preview(self):
        portable = {
            "schema_version": 2,
            "id": "timer",
            "sdk_api": "0.1",
            "targets": {"stm32-watch": "1", "bw16-experience": "1"},
            "requires": ["clock", "input", "ui"],
        }
        self.write(json.dumps(portable))
        self.assertEqual(
            crabit_sdk_manifest.load_app(self.app, target="bw16-experience").app_id,
            "timer",
        )
        for selector in (" TARGET stm32-watch", " TARGET bw16-experience", " PREVIEW"):
            with self.subTest(selector=selector):
                result = self.cmake_load(selector)
                self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
                self.assertIn("id=[timer]", result.stdout)

        sensors = {
            **portable,
            "targets": {"stm32-watch": "1"},
            "requires": ["clock", "input", "phone.read", "sensors.read", "ui"],
        }
        self.write(json.dumps(sensors))
        self.assertEqual(
            crabit_sdk_manifest.load_app(self.app, target="stm32-watch").app_id, "timer"
        )
        self.assertEqual(self.cmake_load(" TARGET stm32-watch").returncode, 0)
        self.assertEqual(self.cmake_load(" PREVIEW").returncode, 0)
        rejected = self.cmake_load(" TARGET bw16-experience")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("does not support target", self.message(rejected))
        with self.assertRaisesRegex(ValueError, "does not support target"):
            crabit_sdk_manifest.load_app(self.app, target="bw16-experience")

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_cmake_rejects_schema2_declaration_errors(self):
        portable = {
            "schema_version": 2,
            "id": "timer",
            "sdk_api": "0.1",
            "targets": {"stm32-watch": "1", "bw16-experience": "1"},
            "requires": ["clock", "input", "ui"],
        }
        for changes, message in (
            ({"sdk_api": "0.2"}, "newer SDK API"),
            ({"sdk_api": "1.0"}, "major versions must match"),
            ({"requires": ["storage.kv"]}, "unknown capability"),
            ({"targets": {"stm32-watch": "2", "bw16-experience": "1"}}, "provides contract"),
            ({"targets": {"linux": "1"}}, "unknown target"),
            ({"requires": ["sensors.read"]}, "does not provide required capability"),
        ):
            with self.subTest(changes=changes):
                self.write(json.dumps({**portable, **changes}))
                with self.assertRaisesRegex(ValueError, message):
                    crabit_sdk_manifest.load_app(self.app)
                result = self.cmake_load(" PREVIEW")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, self.message(result))

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_cmake_rejects_conflicting_schema2_selectors(self):
        self.write(
            json.dumps(
                {
                    "schema_version": 2,
                    "id": "timer",
                    "sdk_api": "0.1",
                    "targets": {"stm32-watch": "1", "bw16-experience": "1"},
                    "requires": ["ui"],
                }
            )
        )
        result = self.cmake_load(" TARGET stm32-watch PREVIEW")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not both", self.message(result))

    @unittest.skipUnless(CMAKE, "cmake is required")
    def test_including_the_module_alone_needs_no_python(self):
        script = self.root / "include-only.cmake"
        script.write_text(
            f'include("{CMAKE_MODULE.as_posix()}")\n'
            "if(DEFINED Python3_EXECUTABLE)\n"
            '  message(FATAL_ERROR "include() searched for Python")\n'
            "endif()\n"
            'message(STATUS "no-python-needed")\n',
            encoding="utf-8",
        )
        result = subprocess.run(
            [CMAKE, "-P", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("no-python-needed", result.stdout)


class SharedValidatorTest(unittest.TestCase):
    """crabit_sdk.py must delegate to the one manifest validator."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name).resolve() / "app"
        self.app.mkdir()
        (self.app / "app.h").write_text("", encoding="utf-8")

    def test_read_app_uses_the_shared_validator(self):
        loaded = crabit_sdk_manifest.App(self.app, "timer", "Timer")
        with patch.object(sdk, "load_app", return_value=loaded) as shared:
            self.assertEqual(sdk.read_app(self.app), (self.app, "timer"))
        shared.assert_called_once_with(self.app, target=None, preview=False)
        with patch.object(sdk, "load_app", return_value=loaded) as shared:
            sdk.read_app(self.app, target="bw16-experience")
        shared.assert_called_once_with(self.app, target="bw16-experience", preview=False)

    def test_validate_output_keeps_its_interface(self):
        (self.app / "app.json").write_text('{"schema_version": 1, "id": "timer"}', encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(sdk.main(["validate", str(self.app)]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(set(result), {"ok", "app_id", "directory", "manifest"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["app_id"], "timer")
        self.assertEqual(result["manifest"], str(self.app / "app.json"))

    def test_cli_reports_a_manifest_error_as_json(self):
        (self.app / "app.json").write_text("// comment\n{}", encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(sdk.main(["validate", str(self.app)]), 1)
        result = json.loads(output.getvalue())
        self.assertFalse(result["ok"])
        self.assertIn("not valid JSON", result["error"])


if __name__ == "__main__":
    unittest.main()
