from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import enter_stm32_dfu as dfu


class FakeSerial:
    def __init__(self, reply):
        self.reply = deque(bytes([byte]) for byte in reply)
        self.writes = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def read(self, size):
        return self.reply.popleft() if self.reply else b""


class EnterDfuTest(unittest.TestCase):
    port = SimpleNamespace(device="COM13", vid=0x0483, pid=0x5740, serial_number="watch")
    device = r"USB\VID_0483&PID_DF11\WATCH"

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_protocol_probe_ignores_stale_reply_and_does_not_arm(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:PROTOCOL 01234568 2\nCRABIT:DFU:PROTOCOL 01234567 1\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(dfu.crabit_cdc, "stop_ble_for_flash") as stop,
        ):
            version = dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                protocol_only=True,
            )
        self.assertEqual(version, 1)
        stop.assert_not_called()
        self.assertEqual(connection.writes, [b"CRABIT:DFU:PROTOCOL 01234567\n"])

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_protocol_refuses_unsupported_reply_before_ble_stop_or_arm(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:PROTOCOL 01234567 2\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(dfu.crabit_cdc, "stop_ble_for_flash") as stop,
            self.assertRaisesRegex(ValueError, "Unsupported A7 update protocol"),
        ):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                a7_protocol=True,
            )
        stop.assert_not_called()
        self.assertEqual(connection.writes, [b"CRABIT:DFU:PROTOCOL 01234567\n"])

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_direct_info_read_does_not_require_break_or_arm(self, _nonce):
        connection = FakeSerial(
            b"CRABIT:INFO 01234568 1 scheme=a7 layout=3 build=" + b"a" * 32 + b"\n"
            b"CRABIT:INFO 01234567 1 scheme=stock layout=1 build=unknown\n"
        )
        info = dfu.read_info_without_proof(
            "COM13",
            "watch",
            com_ports=lambda: [self.port],
            open_serial=Mock(return_value=connection),
        )
        self.assertEqual(
            info,
            {
                "serial": "watch",
                "port": "COM13",
                "protocol": 1,
                "scheme": "stock",
                "layout_id": 1,
                "build": "unknown",
                "flash_commands_sent": False,
            },
        )
        self.assertEqual(connection.writes, [b"CRABIT:INFO 01234567\n"])

    def test_direct_info_refuses_a_wrong_watch_before_opening(self):
        opener = Mock()
        with self.assertRaisesRegex(ValueError, "uniquely"):
            dfu.read_info_without_proof("COM13", "watch", com_ports=lambda: [], open_serial=opener)
        opener.assert_not_called()

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_direct_info_refuses_an_identity_change_after_the_read(self, _nonce):
        connection = FakeSerial(b"CRABIT:INFO 01234567 1 scheme=stock layout=1 build=unknown\n")
        other = SimpleNamespace(device="COM14", vid=0x0483, pid=0x5740, serial_number="watch")
        ports = iter([[self.port], [other]])
        with self.assertRaisesRegex(ValueError, "changed"):
            dfu.read_info_without_proof(
                "COM13",
                "watch",
                com_ports=lambda: next(ports),
                open_serial=Mock(return_value=connection),
            )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_info_probe_reads_identity_and_never_arms(self, _nonce):
        connection = FakeSerial(
            b"CRABIT:INFO 01234568 1 scheme=a8 layout=4 build=" + b"b" * 32 + b"\n"
            b"CRABIT:INFO 01234567 1 scheme=a7 layout=3 build=" + b"a" * 32 + b" app=timer\n"
        )
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(dfu.crabit_cdc, "stop_ble_for_flash") as stop,
        ):
            info = dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                info_only=True,
            )
        self.assertEqual(
            info,
            {
                "serial": "watch",
                "port": "COM13",
                "protocol": 1,
                "scheme": "a7",
                "layout_id": 3,
                "build": "a" * 32,
                "flash_commands_sent": False,
            },
        )
        stop.assert_not_called()
        self.assertEqual(connection.writes, [b"CRABIT:INFO 01234567\n"])

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_info_requires_a_complete_identity(self, _nonce):
        connection = FakeSerial(b"CRABIT:INFO 01234567 1 scheme=a7 layout=3\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            self.assertRaisesRegex(ValueError, "missing build"),
        ):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                info_only=True,
            )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_info_rejects_an_unknown_protocol(self, _nonce):
        connection = FakeSerial(
            b"CRABIT:INFO 01234567 2 scheme=a7 layout=3 build=" + b"a" * 32 + b"\n"
        )
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            self.assertRaisesRegex(ValueError, "Unsupported reader INFO protocol"),
        ):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                info_only=True,
            )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_explicit_arm_then_enter_and_reenumerate(self, _nonce):
        port = FakeSerial(b"unrelated diagnostics\nCRABIT:DFU:ARMED 01234567\n")
        device = self.device.lower()
        self.assertEqual(
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=Mock(side_effect=[set(), {device}]),
                com_ports=Mock(side_effect=[[self.port], []]),
                open_serial=Mock(return_value=port),
            ),
            device,
        )
        self.assertEqual(
            port.writes, [b"CRABIT:DFU:ARM 01234567\n", b"CRABIT:DFU:ENTER 01234567\n"]
        )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_wrong_nonce_never_sends_enter(self, _nonce):
        port = FakeSerial(b"CRABIT:DFU:ARMED 01234568\n")
        with patch.object(dfu.time, "monotonic", side_effect=[0, *([1] * len(port.reply)), 3]):
            with self.assertRaisesRegex(ValueError, "no ENTER sent"):
                dfu.enter(
                    "COM13",
                    "watch",
                    dfu_devices=set,
                    com_ports=lambda: [self.port],
                    open_serial=Mock(return_value=port),
                )
        self.assertEqual(port.writes, [b"CRABIT:DFU:ARM 01234567\n"])

    def test_wrong_watch_or_existing_dfu_never_open_serial(self):
        open_serial = Mock()
        for identity, devices in (("different", set()), ("watch", {"present"})):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                dfu.enter(
                    "COM13",
                    identity,
                    dfu_devices=lambda: devices,
                    com_ports=lambda: [self.port],
                    open_serial=open_serial,
                )
        open_serial.assert_not_called()

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_status_reads_snapshot_without_arming_or_entering(self, _nonce):
        connection = FakeSerial(
            b"CRABIT:DFU:STATUS 01234568 idle\nCRABIT:DFU:STATUS 01234567 bw16_not_off\n"
        )
        connection.open = Mock()
        with patch.object(dfu.crabit_cdc, "prove_normal_mode") as prove:
            report = dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                status_only=True,
            )
        prove.assert_called_once_with(connection)
        self.assertEqual(report["firmware_dfu_status"], "bw16_not_off")
        self.assertEqual(report["scope"], "current_snapshot_not_bound_to_previous_enter")
        self.assertFalse(report["enter_sent"])
        self.assertEqual(connection.writes, [b"CRABIT:DFU:STATUS 01234567\n"])

    def test_status_refuses_before_sending_commands_without_normal_mode(self):
        connection = FakeSerial(b"")
        connection.open = Mock()
        with patch.object(
            dfu.crabit_cdc, "prove_normal_mode", side_effect=ValueError("not normal")
        ):
            with self.assertRaisesRegex(ValueError, "not normal"):
                dfu.enter(
                    "COM13",
                    "watch",
                    dfu_devices=set,
                    com_ports=lambda: [self.port],
                    open_serial=Mock(return_value=connection),
                    prove_normal_mode=True,
                    status_only=True,
                )
        self.assertEqual(connection.writes, [])

    def test_status_timeout_does_not_resend(self):
        connection = FakeSerial(b"")
        with patch.object(dfu.time, "monotonic", side_effect=[0, 1, 3]):
            with self.assertRaisesRegex(ValueError, "No matching read-only DFU STATUS reply"):
                dfu.read_dfu_status(connection, b"01234567")
        self.assertEqual(connection.writes, [b"CRABIT:DFU:STATUS 01234567\n"])

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_ambiguous_transition_is_not_success(self, _nonce):
        port = FakeSerial(b"CRABIT:DFU:ARMED 01234567\n")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=Mock(side_effect=[set(), {"one", "two"}]),
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=port),
            )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_wrong_rom_serial_never_confirms_transition(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:ARMED 01234567\n")
        with self.assertRaisesRegex(ValueError, "Unexpected STM32 DFU serial"):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=Mock(side_effect=[set(), {dfu.DFU_PREFIX + "OTHER"}]),
                com_ports=Mock(side_effect=[[self.port], []]),
                open_serial=Mock(return_value=connection),
            )
        self.assertEqual(len(connection.writes), 2)

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_timeout_reports_observed_usb_states_without_retry(self, _nonce):
        cases = (
            ([True, True], [set(), set()], "firmware refusal or a missed transition"),
            ([False, False], [set(), set()], "CDC disappeared; matching ROM DFU was not seen"),
            ([False, True], [set(), set()], "CDC disappeared and returned"),
            ([True, True], [{self.device}, set()], "matching ROM DFU was seen, but not"),
        )
        for cdc, devices, message in cases:
            with self.subTest(message=message):
                connection = FakeSerial(b"CRABIT:DFU:ARMED 01234567\n")
                reading = len(connection.reply)
                clock = [0, *([1] * reading), 1, 1, 2, 17]
                with (
                    patch.object(dfu.time, "monotonic", side_effect=clock),
                    patch.object(dfu.time, "sleep"),
                    self.assertRaisesRegex(ValueError, message),
                ):
                    dfu.enter(
                        "COM13",
                        "watch",
                        dfu_devices=Mock(side_effect=[set(), *devices]),
                        com_ports=Mock(
                            side_effect=[[self.port], *([self.port] if up else [] for up in cdc)]
                        ),
                        open_serial=Mock(return_value=connection),
                    )
                self.assertEqual(
                    connection.writes,
                    [
                        b"CRABIT:DFU:ARM 01234567\n",
                        b"CRABIT:DFU:ENTER 01234567\n",
                    ],
                )

    @patch.object(dfu.time, "sleep")
    def test_watchdog_requires_dark_sample_then_exact_rom_dfu(self, _sleep):
        result = dfu.observe_watchdog(
            "watch",
            lambda p: p is self.port,
            Mock(side_effect=[set(), set(), {self.device}, {self.device}]),
            Mock(side_effect=[[], []]),
        )
        self.assertEqual(result["rom_dfu_device"], self.device)
        self.assertIn("both_interfaces_absent_seconds", result)

    def test_watchdog_rejects_rom_without_dark_sample(self):
        with self.assertRaisesRegex(ValueError, "without observing both interfaces absent"):
            dfu.observe_watchdog("watch", bool, lambda: {self.device}, list)

    def test_watchdog_does_not_count_dfu_appearing_mid_sample_as_usb_dark(self):
        with (
            patch.object(dfu.time, "sleep"),
            self.assertRaisesRegex(ValueError, "without observing both interfaces absent"),
        ):
            dfu.observe_watchdog(
                "watch",
                bool,
                Mock(side_effect=[set(), {self.device}, {self.device}, {self.device}]),
                list,
            )

    def test_watchdog_times_out_even_if_both_interfaces_stay_absent(self):
        with (
            patch.object(dfu.time, "sleep"),
            patch.object(dfu.time, "monotonic", side_effect=[0, 0, 0.1, 26]),
            self.assertRaisesRegex(ValueError, "timed out \\(both interfaces absent\\)"),
        ):
            dfu.observe_watchdog("watch", bool, set, list)

    @patch.object(dfu.time, "sleep")
    def test_watchdog_rejects_wrong_rom_or_cdc_return(self, _sleep):
        for ports, device, error in (
            ([], dfu.DFU_PREFIX + "OTHER", "Unexpected STM32 DFU identity"),
            ([self.port], self.device, "Unexpected application CDC"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                dfu.observe_watchdog(
                    "watch",
                    bool,
                    Mock(side_effect=[set(), set(), {device}, {device}]),
                    Mock(side_effect=[[], ports]),
                )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_watchdog_sends_distinct_command_once_after_arm_and_mode_proof(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:ARMED 01234567\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode") as prove,
            patch.object(dfu.crabit_cdc, "stop_ble_for_flash") as stop_ble,
            patch.object(dfu, "observe_watchdog", return_value={"status": "observed"}),
        ):
            result = dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                watchdog_test=True,
            )
        prove.assert_called_once_with(connection)
        stop_ble.assert_called_once()
        self.assertEqual(result["status"], "observed")
        self.assertEqual(
            connection.writes, [b"CRABIT:DFU:ARM 01234567\n", b"CRABIT:DFU:WDT 01234567\n"]
        )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_managed_stop_runs_before_arm_on_the_open_normal_handle(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:ARMED 01234567\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(
                dfu.crabit_cdc,
                "stop_ble_for_flash",
                side_effect=lambda *args, **kwargs: connection.writes.append("stop"),
            ) as stop_ble,
            patch.object(dfu, "observe_transition", return_value=self.device),
        ):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
            )
        stop_ble.assert_called_once()
        self.assertEqual(
            connection.writes,
            ["stop", b"CRABIT:DFU:ARM 01234567\n", b"CRABIT:DFU:ENTER 01234567\n"],
        )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_managed_stop_failure_sends_no_arm_or_enter(self, _nonce):
        connection = FakeSerial(b"")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(
                dfu.crabit_cdc,
                "stop_ble_for_flash",
                side_effect=ValueError("Firmware refused the managed pre-flash BLE stop"),
            ),
        ):
            with self.assertRaisesRegex(ValueError, "No ARM or ENTER sent"):
                dfu.enter(
                    "COM13",
                    "watch",
                    dfu_devices=set,
                    com_ports=lambda: [self.port],
                    open_serial=Mock(return_value=connection),
                    prove_normal_mode=True,
                )
        self.assertEqual(connection.writes, [])

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_explicit_legacy_opt_out_skips_the_managed_stop(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:ARMED 01234567\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(dfu.crabit_cdc, "stop_ble_for_flash") as stop_ble,
            patch.object(dfu, "observe_transition", return_value=self.device),
        ):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                managed_ble_stop=False,
            )
        stop_ble.assert_not_called()
        self.assertEqual(
            connection.writes,
            [b"CRABIT:DFU:ARM 01234567\n", b"CRABIT:DFU:ENTER 01234567\n"],
        )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_unproven_legacy_call_never_negotiates(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:ARMED 01234567\n")
        with patch.object(dfu.crabit_cdc, "stop_ble_for_flash") as stop_ble:
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=Mock(side_effect=[set(), {self.device}]),
                com_ports=Mock(side_effect=[[self.port], []]),
                open_serial=Mock(return_value=connection),
            )
        stop_ble.assert_not_called()
        self.assertEqual(
            connection.writes,
            [b"CRABIT:DFU:ARM 01234567\n", b"CRABIT:DFU:ENTER 01234567\n"],
        )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_real_off_reply_precedes_the_arm_and_enter_writes(self, _nonce):
        connection = FakeSerial(b"CRABIT:PREFLASH:BLE 01234567 OFF\nCRABIT:DFU:ARMED 01234567\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(dfu, "observe_transition", return_value=self.device),
        ):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
            )
        self.assertEqual(
            connection.writes,
            [
                b"CRABIT:PREFLASH:BLE 01234567\n",
                b"CRABIT:DFU:ARM 01234567\n",
                b"CRABIT:DFU:ENTER 01234567\n",
            ],
        )

    @patch.object(dfu.secrets, "token_hex", return_value="01234567")
    def test_status_read_never_stops_ble(self, _nonce):
        connection = FakeSerial(b"CRABIT:DFU:STATUS 01234567 idle\n")
        connection.open = Mock()
        with (
            patch.object(dfu.crabit_cdc, "prove_normal_mode"),
            patch.object(dfu.crabit_cdc, "stop_ble_for_flash") as stop_ble,
        ):
            dfu.enter(
                "COM13",
                "watch",
                dfu_devices=set,
                com_ports=lambda: [self.port],
                open_serial=Mock(return_value=connection),
                prove_normal_mode=True,
                status_only=True,
            )
        stop_ble.assert_not_called()


if __name__ == "__main__":
    unittest.main()
