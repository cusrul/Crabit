"""Host checks for the SDK's pre-RC static resource guardrails."""

import json
from pathlib import Path
import struct
import tempfile
import unittest

from tools import build_bw16_split_games as bw16
from tools import crabit_sdk_resources as resources


class StaticResourcesTest(unittest.TestCase):
    def test_stm32_ram_counts_noload_and_alignment_gaps(self):
        start, _ = resources.STM32_RAM
        elf = bytearray(52 + 3 * 32)
        struct.pack_into("<I", elf, 28, 52)
        struct.pack_into("<HH", elf, 42, 32, 3)
        struct.pack_into("<6I", elf, 52, 1, 0, start, 0, 16, 128)
        struct.pack_into("<6I", elf, 84, 1, 0, start + 256, 0, 0, 24)
        struct.pack_into("<6I", elf, 116, 1, 0, 0x08004800, 0, 16, 16)
        self.assertEqual(resources.stm32_ram(elf)["main_ram"]["span_bytes"], 280)
        self.assertEqual(resources.stm32_ram(elf)["ram2"]["span_bytes"], 0)
        struct.pack_into("<I", elf, 84 + 20, 65536)
        with self.assertRaisesRegex(ValueError, "crosses RAM boundary"):
            resources.stm32_ram(elf)

    def test_stm32_floor_is_inclusive(self):
        floor = resources.STM32_MIN_FLASH
        resources.require_headroom("STM32 app", {"free_bytes": floor}, floor)
        with self.assertRaisesRegex(ValueError, "STM32 app"):
            resources.require_headroom("STM32 app", {"free_bytes": floor - 1}, floor)

    def test_bw16_uses_strict_target_and_checks_main_and_ram(self):
        lo, hi = resources.BW16_KM4_RAM
        main_limit = 0xF4000
        main = main_limit - resources.BW16_MIN_MAIN
        sections = {name: (32, lo, lo) for name in resources.BW16_RAM_SECTIONS}
        sections[".ram_heap.data"] = (4096, hi - resources.BW16_MIN_RAM - 4096, 0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "main-range.json"
            path.write_text(json.dumps({"target_max_length": hex(main_limit)}), encoding="ascii")
            report = bw16.sdk_static_resources(
                sections, main=main, extension=32, manifest_path=path
            )
            self.assertEqual(report["main"]["free_bytes"], resources.BW16_MIN_MAIN)
            self.assertEqual(report["km4_ram"]["free_bytes"], resources.BW16_MIN_RAM)
            with self.assertRaisesRegex(ValueError, "BW16 main"):
                bw16.sdk_static_resources(sections, main=main + 1, extension=32, manifest_path=path)
            sections[".ram_heap.data"] = (4097, sections[".ram_heap.data"][1], 0)
            with self.assertRaisesRegex(ValueError, "BW16 KM4 RAM"):
                bw16.sdk_static_resources(sections, main=main, extension=32, manifest_path=path)
            del sections[".ram_heap.data"]
            with self.assertRaisesRegex(ValueError, "Missing BW16 KM4 RAM section"):
                bw16.sdk_static_resources(sections, main=main, extension=32, manifest_path=path)
