import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import check_stm32_resident as resident
from tools import crabit_boot_record as boot


class ResidentCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="crabit-resident-test-")
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def elf(self, base=0x08000000, msp=0x20010000, reset=0x08000009, size=32):
        payload = struct.pack("<II", msp, reset) + b"\x5a" * (size - 8)
        phoff, start = 52, 84
        header = bytearray(start)
        header[:7] = b"\x7fELF\x01\x01\x01"
        header[16:20] = b"\x02\x00\x28\x00"
        struct.pack_into("<II", header, 24, reset, phoff)
        struct.pack_into("<HH", header, 42, 32, 1)
        struct.pack_into("<6I", header, phoff, 1, start, base, base, len(payload), len(payload))
        path = self.root / "resident.elf"
        path.write_bytes(bytes(header) + payload)
        return path

    def test_valid_boot_region_and_vectors(self):
        report = resident.inspect(self.elf())
        self.assertTrue(report["offline_only"])
        self.assertEqual(report["image_bytes"], 32)
        self.assertEqual(report["limit_bytes"], boot.COMMIT_BASE - 0x08000000)

    def test_rejects_out_of_region_or_bad_vectors(self):
        for kwargs, error in (
            (dict(base=0x08004000), "outside STM32 flash"),
            (dict(reset=0x08000001), "invalid STM32 reset vectors"),
            (dict(msp=0x20000000), "invalid STM32 reset vectors"),
            (dict(size=0x4001), "outside STM32 flash"),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaisesRegex(ValueError, error):
                    resident.inspect(self.elf(**kwargs))

    def test_cli_reports_failure_without_a_traceback(self):
        with patch("sys.stderr"):
            self.assertEqual(resident.main([str(self.root / "missing.elf")]), 1)


if __name__ == "__main__":
    unittest.main()
