import struct
import tempfile
import unittest
from pathlib import Path

from tools import inspect_stm32_a7_offline as offline
from tools.tests.test_flash_stm32_recovery import make_elf, make_payload


def descriptor(*, version=3, app_end=offline.APP_END):
    return struct.pack(
        "<10I",
        version,
        offline.APP_START,
        app_end,
        offline.IDENTITY_START,
        offline.IDENTITY_END,
        offline.KV_START,
        offline.KV_END,
        offline.STORE_START,
        offline.STORE_END,
        offline.DESCRIPTOR_MAGIC,
    )


class OfflineA7Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="a7-offline-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def image(self, size=0x180, *, layout=None, role=None, build_id=None):
        payload = bytearray(make_payload(size))
        if role is not None:
            marker = role.encode("ascii") + b"\0"
            payload[8 : 8 + len(marker)] = marker
        if build_id is not None:
            marker = build_id.encode("ascii") + b"\0"
            start = 8 + (len(role) + 1 if role else 0)
            payload[start : start + len(marker)] = marker
        return make_elf(
            self.root / "image.elf", bytes(payload), base=offline.APP_START, layout=layout
        )

    def test_accepts_exact_three_page_descriptor_and_reports_geometry(self):
        elf = self.image(0x1FF, layout=descriptor())
        report = offline.audit(elf)
        self.assertEqual(report["descriptor_version"], 3)
        self.assertEqual(report["payload_bytes"], 0x1FF)
        self.assertEqual(report["capacity_bytes"], 221184)
        self.assertEqual(report["spare_raw_bytes"], 221184 - 0x1FF)
        self.assertTrue(report["exact_fit"])
        self.assertEqual(report["program_geometry"]["program_end_exclusive"], "0x08004A00")
        self.assertEqual(report["erase_geometry"]["erase_end_exclusive"], "0x08005000")
        self.assertEqual(report["erase_geometry"]["last_page_inclusive"], 9)
        self.assertEqual(
            [item["check"] for item in report["deployment_refusals"]],
            [
                "frozen_v1_preflight",
                "sdk_deployment_layout",
                "sdk_deployment_preflight",
            ],
        )
        self.assertFalse(report["writes"])

    def test_descriptor_must_be_the_exact_version_three_draft(self):
        for bad in (
            descriptor(version=2),
            descriptor(app_end=offline.KV_START),
            descriptor(app_end=offline.APP_END + 2048),
        ):
            with self.subTest(layout=bad):
                elf = self.image(layout=bad)
                with self.assertRaisesRegex(ValueError, "exact A7 three-page"):
                    offline.audit(elf)

    def test_v1_and_v2_markers_are_not_the_offline_layout(self):
        for marker in (
            struct.pack("<3I", 1, offline.STORE_START, offline.STORE_END),
            struct.pack("<8I", 2, 0, 0, 0, 0, 0, 0, 0),
        ):
            with self.subTest(marker=marker):
                elf = self.image(layout=marker)
                with self.assertRaises(ValueError):
                    offline.audit(elf)

    def test_role_and_build_id_are_checked_against_payload(self):
        build_id = "0123456789abcdef0123456789abcdef"
        elf = self.image(layout=descriptor(), role="update", build_id=build_id)
        report = offline.audit(elf, expected_role="update", expected_build_id=build_id)
        self.assertEqual(report["role"], "update")
        self.assertEqual(report["build_id"], build_id)
        with self.assertRaisesRegex(ValueError, "role is 'update'"):
            offline.audit(elf, expected_role="rollback")
        with self.assertRaisesRegex(ValueError, "does not contain the expected build ID"):
            offline.audit(elf, expected_build_id="f" * 32)

    def test_rounded_extent_cannot_cross_the_app_boundary(self):
        # A parser-level check: 2049 bytes fit raw but the following 2 KiB
        # erase would still fit; make the payload end exactly at the cap by
        # shrinking the window in a synthetic descriptor is rejected above.
        # Here the payload is large enough that its 8-byte rounding is tested.
        elf = self.image(221183, layout=descriptor())
        report = offline.audit(elf)
        self.assertEqual(report["spare_raw_bytes"], 1)
        self.assertEqual(report["program_geometry"]["spare_bytes"], 0)
        self.assertEqual(report["erase_geometry"]["spare_bytes"], 0)
        self.assertEqual(report["erase_geometry"]["last_page_inclusive"], 116)


if __name__ == "__main__":
    unittest.main()
