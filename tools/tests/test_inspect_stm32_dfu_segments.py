from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import inspect_stm32_dfu_segments as probe


SERIAL = "208F398D4834"
DEVICE = "USB\\VID_0483&PID_DF11\\" + SERIAL
LISTING = (
    "Total number of available STM32 device in DFU mode: 1\n"
    f"Device Index : USB1\nSerial number : {SERIAL}\nDevice ID : 0x0435\n"
)
UPLOADS = [
    ("0x08000000", "0x3B000"),
    ("0x0803C000", "0x4000"),
]


class SegmentProbeTest(unittest.TestCase):
    def exercise(self, *, fault=None, when=1, code=0, serial=SERIAL):
        uploads, operations, temp_files = [], [], []
        devices, ports = {DEVICE}, []

        def run(exe, *args):
            nonlocal devices, ports
            self.assertEqual(exe, "cube")
            operations.append(args[:2])
            if args == ("-l", "usb"):
                listing_number = operations.count(args)
                if listing_number == when:
                    if fault == "listing":
                        return LISTING.replace("0x0435", "0x0483")
                    if fault == "index":
                        return LISTING.replace("USB1", "USB2")
                    if fault == "after_listing":
                        devices = set()
                return LISTING
            self.assertEqual(args[:4], ("-c", "port=USB1", f"sn={SERIAL}", "-u"))
            self.assertEqual(len(args), 7)
            self.assertEqual(args[4:6], UPLOADS[len(uploads)])
            uploads.append(args[4:6])
            length = int(args[5], 16)
            path = Path(args[6])
            temp_files.append(path)
            if len(uploads) == when:
                if fault == "missing":
                    return ""
                if fault == "short":
                    length -= 1
                if fault == "long":
                    length += 1
                if fault == "transfer":
                    raise ValueError("CubeProgrammer upload failed")
                if fault == "detached":
                    devices = set()
                if fault == "another":
                    devices = {DEVICE, "another"}
                if fault == "cdc":
                    ports = [SimpleNamespace(vid=0x0483, pid=0x5740, serial_number=SERIAL)]
            path.write_bytes(bytes([len(uploads)]) * length)
            return ""

        if fault == "wrong_initial":
            devices = {"USB\\VID_0483&PID_DF11\\FFFFFFFFFFFF"}
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(probe.sys, "platform", "win32"),
            patch.object(probe.dfu.handoff, "connected_dfu", side_effect=lambda: devices),
            patch.object(probe.dfu.handoff.list_ports, "comports", side_effect=lambda: ports),
            patch.object(probe.dfu.sdk, "program", return_value="cube") as program,
            patch.object(probe.dfu, "run_cube", side_effect=run),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            self.assertEqual(probe.main(["--serial", serial]), code, stderr.getvalue())

        self.assertTrue(all(not path.exists() for path in temp_files))
        if code:
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(json.loads(stderr.getvalue())["status"], "stopped")
        else:
            self.assertEqual(stderr.getvalue(), "")
        return uploads, operations, program.called, stdout.getvalue() or stderr.getvalue()

    def test_exact_uploads_checks_and_hash_only_receipt(self):
        uploads, operations, _, output = self.exercise()
        self.assertEqual(uploads, UPLOADS)
        self.assertEqual(operations, [("-l", "usb"), ("-c", "port=USB1"), ("-l", "usb")] * 2)
        report = json.loads(output)
        self.assertEqual(report["bytes_read"], 258048)
        self.assertEqual(report["skipped"], {"start": "0x0803B000", "end_exclusive": "0x0803C000"})
        for i, segment in enumerate(report["segments"], 1):
            digest = hashlib.sha256(bytes([i]) * segment["bytes_read"]).hexdigest()
            self.assertEqual(segment["sha256"], digest)
        for key in ("writes", "go_sent", "installed_layout_verified"):
            self.assertIs(report[key], False)

    def test_bad_initial_identity_or_serial_is_refused_before_programmer(self):
        for options in ({"fault": "wrong_initial"}, {"serial": SERIAL.lower()}):
            with self.subTest(options=options):
                self.assertEqual(self.exercise(code=1, **options)[:3], ([], [], False))

    def test_upload_failure_stops_without_later_operations(self):
        for fault in ("missing", "short", "long", "transfer", "detached", "another", "cdc"):
            for when in (1, 2):
                with self.subTest(fault=fault, when=when):
                    uploads, operations, _, _ = self.exercise(fault=fault, when=when, code=1)
                    self.assertEqual(uploads, UPLOADS[:when])
                    self.assertEqual(
                        operations,
                        [("-l", "usb"), ("-c", "port=USB1"), ("-l", "usb")] * (when - 1)
                        + [("-l", "usb"), ("-c", "port=USB1")],
                    )

    def test_listing_mismatch_before_between_and_after_uploads(self):
        for fault, points in (
            ("listing", range(1, 5)),
            ("index", range(2, 5)),
            ("after_listing", range(1, 5)),
        ):
            for when in points:
                with self.subTest(fault=fault, when=when):
                    uploads, operations, _, _ = self.exercise(fault=fault, when=when, code=1)
                    self.assertEqual(uploads, UPLOADS[: when // 2])
                    self.assertEqual(operations.count(("-l", "usb")), when)
