import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools import crabit_sdk as sdk
from tools import inspect_stm32_a7_offline as audit
from tools.tests.test_flash_stm32_recovery import make_elf, make_payload
from tools.tests.test_inspect_stm32_a7_offline import descriptor


BUILD_ID = "0123456789abcdef0123456789abcdef"
SERIAL = "123456789ABC"


class A7SDKTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.receipt = self.root / "artifact.json"
        self.deploy = SimpleNamespace(
            read_enrollment=Mock(return_value=SimpleNamespace(serial=SERIAL)),
            execute=Mock(return_value={"port": "COM99"}),
            probe_protocol=Mock(return_value={"serial": SERIAL, "protocol": 1}),
        )
        # Test the SDK boundary independently of platform-specific transport.
        patcher = patch.object(
            __import__("tools"), "crabit_stm32_a7_deploy", self.deploy, create=True
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def artifact(self, size=256, *, sdk_marker=True, version=3, protocol=False):
        payload = bytearray(make_payload(size))
        identity = b"update\0" + BUILD_ID.encode("ascii") + b"\0"
        if sdk_marker:
            identity += b"CRABIT-A7-SDK-UPDATE-v1\0"
        if protocol:
            identity += b"CRABIT:DFU:PROTOCOL %s 1\n\0"
        payload[16 : 16 + len(identity)] = identity
        elf = make_elf(
            self.root / sdk.A7_ELF,
            payload,
            base=audit.APP_START,
            layout=descriptor(version=version),
        )
        pin = hashlib.sha256(elf.read_bytes()).hexdigest()
        self.receipt.write_text(
            json.dumps(
                dict(
                    schema_version=1,
                    target=sdk.A7_TARGET,
                    app_id="reflex",
                    elf=elf.name,
                    sha256=pin,
                    build_id=BUILD_ID,
                )
            ),
            encoding="ascii",
        )
        return pin, bytes(payload)

    def cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = sdk.main(["flash", str(self.receipt), *args])
        return code, json.loads(out.getvalue())

    def execute(self, pin, *, serial=SERIAL):
        return self.cli(
            "--execute",
            "--from-rom-dfu",
            "--serial",
            serial,
            "--sha256",
            pin,
            "--output",
            str(self.root / "out"),
            "--a7-enrollment",
            str(self.root / "enroll.json"),
            "--a7-enrollment-sha256",
            "a" * 64,
        )

    def test_dry_run_never_reads_enrollment_or_calls_transport(self):
        pin, _ = self.artifact()
        code, result = self.cli("--sha256", pin)
        self.assertEqual(code, 0, result)
        self.assertFalse(result["written"])
        self.assertTrue(result["layout"]["a7_sdk_update"])
        self.deploy.read_enrollment.assert_not_called()
        self.deploy.execute.assert_not_called()

    def test_product_build_keeps_update_identity_without_selecting_sdk_app(self):
        layout = {"elf_sha256": "a" * 64}
        firmware_dir = self.root / "product"
        firmware_dir.mkdir()
        with (
            patch.object(sdk, "output_dir", return_value=self.root),
            patch.object(sdk, "program", return_value="cmake"),
            patch.object(sdk.secrets, "token_hex", side_effect=("product", "b" * 32)),
            patch.object(sdk, "run") as run,
            patch.object(sdk, "checked_a7_elf", return_value=(layout, b"CRABIT:DFU:PROTOCOL %s 1\n\0")),
        ):
            result = sdk.build_a7(None, sdk.A7_PRODUCT_ID)
        configure = run.call_args_list[0].args
        self.assertIn("-DCRABIT_A7_PRODUCT_UPDATE=ON", configure)
        self.assertIn("-DCRABIT_APP_KV_ADAPTER_PROBE=OFF", configure)
        self.assertIn("-DCRABIT_A7_OFFLINE_BUILD_ID=" + "b" * 32, configure)
        self.assertFalse(any(str(arg).startswith(("-DCRABIT_SDK_APP_DIR=", "-DCRABIT_SDK_VERIFY_BUILD_ID="))
                             for arg in configure))
        self.assertEqual(result["app_id"], sdk.A7_PRODUCT_ID)

    def test_protocol_probe_requires_a_compatible_pinned_artifact(self):
        old_pin, _ = self.artifact()
        self.assertEqual(self.cli("--a7-protocol-probe", "--sha256", old_pin)[0], 1)
        pin, _ = self.artifact(protocol=True)
        for options in ((), ("--sha256", old_pin), ("--sha256", pin, "--execute")):
            self.assertEqual(self.cli("--a7-protocol-probe", *options)[0], 1)
        self.deploy.probe_protocol.assert_not_called()
        code, result = self.cli("--a7-protocol-probe", "--sha256", pin)
        self.assertEqual(code, 0, result)
        self.assertFalse(result["written"])
        self.assertEqual(result["device"], {"serial": SERIAL, "protocol": 1})
        self.deploy.probe_protocol.assert_called_once_with()
        self.deploy.execute.assert_not_called()

    def test_protocol_write_has_no_enrollment_or_manual_rom_mode(self):
        pin, payload = self.artifact(protocol=True)
        output = self.root / "out"
        options = (
            "--a7-protocol",
            "--sha256",
            pin,
            "--execute",
            "--serial",
            SERIAL,
            "--output",
            str(output),
        )
        self.assertEqual(self.cli(*options, "--from-rom-dfu")[0], 1)
        self.assertEqual(self.cli(*options, "--a7-enrollment", str(output))[0], 1)
        self.deploy.execute.assert_not_called()
        code, result = self.cli(*options)
        self.assertEqual(code, 0, result)
        self.assertTrue(result["written"])
        self.deploy.read_enrollment.assert_not_called()
        self.deploy.execute.assert_called_once_with(
            protocol_serial=SERIAL,
            payload=payload,
            payload_sha256=hashlib.sha256(payload).hexdigest(),
            programmer=None,
            output=output,
        )

    def test_actual_cli_dispatches_checked_payload_from_same_snapshot(self):
        pin, payload = self.artifact()
        code, result = self.execute(pin)
        self.assertEqual(code, 0, result)
        self.assertTrue(result["written"])
        self.assertFalse(result["app_verified"])
        self.deploy.read_enrollment.assert_called_once_with(self.root / "enroll.json", "a" * 64)
        self.deploy.execute.assert_called_once_with(
            enrollment=self.deploy.read_enrollment.return_value,
            payload=payload,
            payload_sha256=hashlib.sha256(payload).hexdigest(),
            programmer=None,
            output=self.root / "out",
        )

    def test_offline_bench_v2_overrun_or_unaligned_rejected_before_transport(self):
        for shape in (
            {"sdk_marker": False},
            {"version": 2},
            {"size": audit.CAPACITY + 1},
            {"size": audit.CAPACITY + 8},
            {"size": audit.CAPACITY - 1},
        ):
            with self.subTest(shape=shape):
                pin, _ = self.artifact(**shape)
                code, result = self.execute(pin)
                self.assertEqual(code, 1, result)
        self.deploy.read_enrollment.assert_not_called()
        self.deploy.execute.assert_not_called()

    def test_wrong_serial_or_explicit_hash_stops_before_transport(self):
        pin, _ = self.artifact()
        for args in ((pin, "F" * 12), ("f" * 64, SERIAL)):
            with self.subTest(args=args):
                code, result = self.execute(args[0], serial=args[1])
                self.assertEqual(code, 1, result)
        self.deploy.execute.assert_not_called()
