"""Guarded entry tests: no BW16 bridge ENTER without the managed BLE stop."""

from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import crabit_cdc
from tools import flash_bw16

CONTROL = b"CRABIT:BW16:CONTROL 1\n"


class FakeSerialPort:
    def __init__(self):
        self.rts = False
        self.dtr = False
        self.break_condition = False
        self.reset_count = 0

    def reset_input_buffer(self):
        self.reset_count += 1


class FakeProtocol:
    def __init__(self, feed=b""):
        self.replies = deque(bytes([byte]) for byte in feed)
        self.ser = FakeSerialPort()
        self.writes = []
        self.action = ""

    def read_byte(self):
        return self.replies.popleft()[0] if self.replies else -1

    def write(self, data):
        self.writes.append(data)

    def close(self):
        pass


class BridgeEntryTest(unittest.TestCase):
    def enter(self, feed, *, managed=True, nonce="01234567"):
        protocol = FakeProtocol(feed)
        with patch.object(crabit_cdc.secrets, "token_hex", return_value=nonce):
            session = flash_bw16.BridgeSession(protocol)
            session.enter(managed_ble_stop=managed)
        return protocol, session

    def test_matching_off_then_reprobe_precedes_the_single_enter(self):
        protocol, session = self.enter(
            CONTROL
            + b"CRABIT:PREFLASH:BLE 01234567 OFF\n"
            + CONTROL
            + b"CRABIT:BW16:READY 01234567\n"
        )
        self.assertTrue(session.ready)
        self.assertEqual(
            protocol.writes,
            [
                b"CRABIT:PREFLASH:BLE 01234567\n",
                b"CRABIT:BW16:ENTER 01234567\n",
            ],
        )
        # probe, pre-flash reset, re-probe; the firmware's 2 s ENTER window is
        # refreshed instead of being widened across a multi-second stop.
        self.assertEqual(protocol.ser.reset_count, 3)

    def test_refused_stop_sends_no_bridge_enter(self):
        protocol = FakeProtocol(CONTROL + b"CRABIT:PREFLASH:BLE 01234567 REFUSED\n")
        with patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"):
            session = flash_bw16.BridgeSession(protocol)
            with self.assertRaisesRegex(flash_bw16.FlashError, "not confirmed"):
                session.enter()
        self.assertFalse(session.ready)
        self.assertIn(b"CRABIT:PREFLASH:BLE 01234567\n", protocol.writes)
        self.assertFalse(any(w.startswith(b"CRABIT:BW16:ENTER") for w in protocol.writes))

    def test_missing_reply_is_never_an_implicit_fallback(self):
        protocol = FakeProtocol(CONTROL)
        with patch.object(
            crabit_cdc, "stop_ble_for_flash", side_effect=ValueError("no matching reply arrived")
        ):
            session = flash_bw16.BridgeSession(protocol)
            with self.assertRaisesRegex(flash_bw16.FlashError, "not confirmed"):
                session.enter()
        self.assertFalse(any(w.startswith(b"CRABIT:BW16:ENTER") for w in protocol.writes))

    def test_explicit_legacy_opt_out_keeps_the_old_entry(self):
        protocol, session = self.enter(CONTROL + b"CRABIT:BW16:READY 01234567\n", managed=False)
        self.assertTrue(session.ready)
        self.assertEqual(protocol.writes, [b"CRABIT:BW16:ENTER 01234567\n"])
        self.assertEqual(protocol.ser.reset_count, 1)

    def test_execute_records_no_erase_when_stop_is_not_confirmed(self):
        protocol = FakeProtocol(CONTROL + b"CRABIT:PREFLASH:BLE 01234567 REFUSED\n")
        outcome = {}
        with (
            patch.object(flash_bw16, "Protocol", return_value=protocol),
            patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"),
        ):
            status = flash_bw16.execute(
                SimpleNamespace(loader=b"loader", main=b"", extension=b""),
                "COM13",
                0,
                auto_bridge=True,
                outcome=outcome,
            )
        self.assertEqual(status, 1)
        self.assertFalse(outcome["erase_may_have_started"])
        self.assertFalse(outcome["checksums_verified"])
        self.assertNotIn(b"CRABIT:BW16:ENTER 01234567\n", protocol.writes)

    def test_preflight_never_starts_loader_after_ble_stop_refusal(self):
        protocol = FakeProtocol(CONTROL + b"CRABIT:PREFLASH:BLE 01234567 REFUSED\n")
        with (
            patch.object(flash_bw16, "Protocol", return_value=protocol),
            patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"),
            patch.object(flash_bw16, "start_flashloader") as start_loader,
        ):
            status = flash_bw16.preflight(
                b"loader", "COM13", 0, flash_bw16.DEFAULT_BAUD, auto_bridge=True
            )
        self.assertEqual(status, 1)
        self.assertEqual(protocol.writes, [b"CRABIT:PREFLASH:BLE 01234567\n"])
        start_loader.assert_not_called()

    def test_cli_rejects_legacy_flag_without_auto_bridge(self):
        with self.assertRaises(SystemExit) as error:
            flash_bw16.main(["--legacy-unmanaged-ble"])
        self.assertEqual(error.exception.code, 2)

    def test_fast_preflight_negotiates_with_running_ram_loader_before_switching(self):
        protocol = FakeProtocol(
            CONTROL + b"CRABIT:PREFLASH:BLE 01234567 OFF\n"
            + CONTROL + b"CRABIT:BW16:READY 01234567\n"
        )
        rates_during_entry = []
        protocol.ser.baudrate = flash_bw16.DEFAULT_BAUD
        write = protocol.write

        def record_write(data):
            rates_during_entry.append(protocol.ser.baudrate)
            write(data)

        protocol.write = record_write
        protocol.send = lambda data: record_write(data)
        protocol.wait_ack = lambda: protocol.ser.baudrate == flash_bw16.EXPERIMENTAL_BAUD
        protocol.wait_sync = protocol.wait_ack

        def check_loader(link, loader, port, baud, wait):
            self.assertEqual(link.ser.baudrate, flash_bw16.DEFAULT_BAUD)
            self.assertEqual(baud, flash_bw16.DEFAULT_BAUD)

        with (
            patch.object(flash_bw16, "Protocol", return_value=protocol) as open_port,
            patch.object(crabit_cdc.secrets, "token_hex", return_value="01234567"),
            patch.object(flash_bw16, "start_flashloader", side_effect=check_loader) as start,
            patch.object(flash_bw16.BridgeSession, "exit") as leave,
        ):
            self.assertEqual(flash_bw16.preflight(
                b"loader", "COM13", 0, flash_bw16.EXPERIMENTAL_BAUD, auto_bridge=True,
            ), 0)
        open_port.assert_called_once_with("COM13", flash_bw16.DEFAULT_BAUD)
        self.assertEqual(
            rates_during_entry, [flash_bw16.DEFAULT_BAUD] * 3 + [flash_bw16.EXPERIMENTAL_BAUD],
        )
        self.assertEqual(protocol.writes[2:], [b"\x05\x12", b"\x07"])
        start.assert_called_once()
        leave.assert_called_once()

    def test_fast_auto_bridge_rejects_unpinned_device_operations(self):
        for baud, flags in (
            (460800, ["--execute", "--retire-ota2", "--serial", "test-device"]),
            (460800, ["--preflight", "--port", "COM13"]),
            (460800, ["--preflight", "--serial", "test-device"]),
            (921600, ["--execute", "--retire-ota2", "--serial", "test-device"]),
        ):
            with self.subTest(flags=flags), patch.object(flash_bw16, "Protocol") as port:
                with self.assertRaises(SystemExit) as error:
                    flash_bw16.main(["--auto-bridge", "--baud", str(baud), *flags])
                self.assertEqual(error.exception.code, 2)
                port.assert_not_called()

    def test_fast_baud_negotiation_uses_921600_code(self):
        protocol = Mock()
        protocol.ser.baudrate = 115200
        flash_bw16.negotiate_fast_flashloader(protocol, 921600)
        protocol.send.assert_called_once_with(b"\x05\x14")
        self.assertEqual(protocol.ser.baudrate, 921600)
        protocol.write.assert_called_once_with(b"\x07")
        protocol.wait_ack.assert_called_once()
        protocol.wait_sync.assert_called_once()

    def test_fast_write_keeps_erase_and_verification_at_default_baud(self):
        for negotiated in (True, False):
            with self.subTest(negotiated=negotiated):
                protocol = Mock()
                protocol.ser.baudrate = flash_bw16.DEFAULT_BAUD
                protocol.write_block.return_value = 2
                bridge = Mock(ready=True)
                steps = []
                pair = SimpleNamespace(loader=b"loader", main=b"main", extension=b"extension")
                outcome = {}

                def log(event):
                    return lambda *args: steps.append((event, protocol.ser.baudrate))

                def negotiate(link, baud):
                    log("negotiate")()
                    if not negotiated:
                        raise flash_bw16.FlashError("negotiation failed")
                    link.ser.baudrate = baud

                protocol.send.side_effect = log("send")
                protocol.erase_block.side_effect = log("erase")
                protocol.write_block.side_effect = log("write")
                protocol.verify.side_effect = log("verify")
                with (
                    patch.object(flash_bw16, "Protocol", return_value=protocol) as open_port,
                    patch.object(flash_bw16, "BridgeSession", return_value=bridge),
                    patch.object(flash_bw16, "recheck_cdc"),
                    patch.object(flash_bw16, "start_flashloader", side_effect=log("loader")),
                    patch.object(flash_bw16, "negotiate_fast_flashloader", side_effect=negotiate),
                ):
                    self.assertEqual(flash_bw16.execute(
                        pair, "COM13", 0, 921600,
                        auto_bridge=True, selected=object(), outcome=outcome,
                    ), 0 if negotiated else 1)
                open_port.assert_called_once_with("COM13", flash_bw16.DEFAULT_BAUD)
                self.assertEqual(steps[:6], [
                    (event, flash_bw16.DEFAULT_BAUD)
                    for event in ("loader", "send", "erase", "erase", "erase", "negotiate")
                ])
                self.assertTrue(outcome["erase_may_have_started"])
                if negotiated:
                    self.assertEqual(steps[6:], [
                        ("write", 921600), ("write", 921600), ("send", 921600),
                        ("verify", 115200), ("verify", 115200),
                    ])
                    self.assertTrue(outcome["checksums_verified"])
                    bridge.exit.assert_called_once()
                else:
                    self.assertEqual(len(steps), 6)
                    self.assertFalse(outcome["checksums_verified"])
                    bridge.exit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
