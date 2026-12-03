from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import crabit_cdc, crabit_debug, enter_stm32_dfu


class FakeConnection:
    def __init__(self, reply=b""):
        self.reply = deque(bytes([byte]) for byte in reply)
        self.actions = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def open(self):
        assert self.dtr is False and self.rts is False

    def reset_input_buffer(self):
        self.actions.append("clear")

    def read(self, size):
        self.actions.append(("break", self.break_condition, self.dtr, self.rts))
        return self.reply.popleft() if self.reply else b""

    def write(self, data):
        raise AssertionError(f"Unexpected application write: {data!r}")


class StopBleForFlashTest(unittest.TestCase):
    def reader(self, data):
        feed = deque(data)
        return lambda: feed.popleft() if feed else None

    def test_matching_off_is_the_only_success(self):
        writes = []
        with patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"):
            crabit_cdc.stop_ble_for_flash(
                self.reader(b"CRABIT:PREFLASH:BLE 01234567 OFF\n"), writes.append
            )
        self.assertEqual(writes, [b"CRABIT:PREFLASH:BLE 01234567\n"])

    def test_busy_is_retried_with_a_fresh_request_then_off(self):
        writes = []
        feed = b"CRABIT:PREFLASH:BLE 00000001 BUSY\n" b"CRABIT:PREFLASH:BLE 00000002 OFF\n"
        with (
            patch.object(crabit_cdc.secrets, "token_hex", side_effect=["00000001", "00000002"]),
            patch.object(crabit_cdc.time, "sleep"),
        ):
            crabit_cdc.stop_ble_for_flash(self.reader(feed), writes.append)
        self.assertEqual(
            writes,
            [b"CRABIT:PREFLASH:BLE 00000001\n", b"CRABIT:PREFLASH:BLE 00000002\n"],
        )

    def test_refused_aborts_without_retry_or_fallback(self):
        writes = []
        with patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"):
            with self.assertRaisesRegex(ValueError, "refused the managed pre-flash"):
                crabit_cdc.stop_ble_for_flash(
                    self.reader(b"CRABIT:PREFLASH:BLE 01234567 REFUSED\n"), writes.append
                )
        self.assertEqual(writes, [b"CRABIT:PREFLASH:BLE 01234567\n"])

    def test_reply_for_another_request_is_not_accepted(self):
        writes = []
        clock = [0.0]

        def advance():
            clock[0] += 0.5
            return clock[0]

        with (
            patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"),
            patch.object(crabit_cdc.time, "monotonic", side_effect=advance),
            patch.object(crabit_cdc.time, "sleep"),
        ):
            with self.assertRaisesRegex(ValueError, "No OFF confirmation"):
                crabit_cdc.stop_ble_for_flash(
                    self.reader(b"CRABIT:PREFLASH:BLE 89abcdef OFF\n"), writes.append, timeout=1
                )
        self.assertEqual(writes, [b"CRABIT:PREFLASH:BLE 01234567\n"])

    def test_no_reply_times_out_and_is_never_treated_as_off(self):
        writes = []
        clock = [0.0]

        def advance():
            clock[0] += 0.5
            return clock[0]

        with (
            patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"),
            patch.object(crabit_cdc.time, "monotonic", side_effect=advance),
            patch.object(crabit_cdc.time, "sleep"),
        ):
            with self.assertRaisesRegex(ValueError, "no matching reply arrived"):
                crabit_cdc.stop_ble_for_flash(lambda: None, writes.append, timeout=1)
        self.assertEqual(writes, [b"CRABIT:PREFLASH:BLE 01234567\n"])


class NormalModeTest(unittest.TestCase):
    def test_break_on_open_handle_and_no_data_write(self):
        conn = FakeConnection(b"unrelated\nCRABIT:BW16:CONTROL 1\n")
        crabit_cdc.prove_normal_mode(conn)
        self.assertEqual(conn.actions[0], "clear")
        self.assertTrue(all(action == ("break", True, False, False) for action in conn.actions[1:]))
        self.assertFalse(conn.break_condition)

    def test_no_arm_or_enter_without_break_response(self):
        conn = FakeConnection()
        port = SimpleNamespace(device="COM13", vid=0x0483, pid=0x5740, serial_number="watch")
        opener = Mock(return_value=conn)
        with patch.object(crabit_cdc.time, "monotonic", side_effect=[0, 1, 3]):
            with self.assertRaisesRegex(ValueError, "No normal-mode CDC BREAK response"):
                enter_stm32_dfu.enter(
                    "COM13",
                    "watch",
                    dfu_devices=set,
                    com_ports=lambda: [port],
                    open_serial=opener,
                    prove_normal_mode=True,
                )
        self.assertIsNone(opener.call_args.args[0])
        self.assertFalse(conn.break_condition)

    def test_verify_does_not_start_after_losing_normal_mode_since_baseline(self):
        reader = Mock()
        reader.query.return_value = ("END", None)
        check = Mock(side_effect=ValueError("no proof"))
        with self.assertRaisesRegex(ValueError, "no proof"):
            crabit_debug.verify_ui(reader, Mock(), {}, 2, check_mode=check)
        reader.query.assert_called_once_with(0)
        reader.start_ui.assert_not_called()
