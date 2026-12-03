#!/usr/bin/env python3
"""Paired BW16 two-range uploader; flash writes require explicit --execute.

Preserves the locally validated prototype's protocol and erase order. The default
path does not reset/power the watch or change the STM32 bridge. Explicit
--auto-bridge opts into firmware bridge ENTER/EXIT control on the same open COM
port; auto-bridge writes default to 115200 baud and never retry. Before the
bridge ENTER, that path requires the firmware's explicit nonce-bound
CRABIT:PREFLASH:BLE OFF confirmation; a refusal or missing answer aborts with no
erase. --legacy-unmanaged-ble is an explicit opt-out for old firmware. OTA2 is
retired; there is no A/B rollback. Use only with an operator-approved board and
recovery path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import struct
import sys
import time

try:
    import serial
except ImportError:
    serial = None

if __package__:
    from . import crabit_cdc
else:
    import crabit_cdc

SYNC, ACK = 0x15, 0x06
DEFAULT_BAUD, EXPERIMENTAL_BAUD = 115200, 460800
FAST_BAUD_CODES = {EXPERIMENTAL_BAUD: 0x12, 921600: 0x14}
FLASHLOADER_ADDR = 0x082000
MAIN_ADDR, MAIN_MAX = 0x08006000, 0xF4000
EXT_ADDR, EXT_END = 0x08107000, 0x081F8000
OTA2_ADDR, OTA2_SIZE = 0x08106000, 0x1000
BRIDGE_ENTER_TIMEOUT = 9.0
BRIDGE_EXIT_TIMEOUT = 8.0


def bridge_nonce() -> str:
    """Eight lowercase hex digits, unique to one opt-in bridge session."""
    return secrets.token_hex(4)


def bridge_line(kind: str, nonce: str) -> bytes:
    """Exact ASCII control line on the bridge's already-open COM port."""
    return f"CRABIT:BW16:{kind} {nonce}\n".encode("ascii")


LOADER_RELATIVE = Path(
    "Arduino15/packages/realtek/tools/ameba_d_tools/1.1.3/imgtool_flashloader_amebad.bin"
)


def default_flashloader() -> Path:
    override = os.environ.get("CRABIT_FLASHLOADER")
    if override:
        return Path(override)
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    standard = local / LOADER_RELATIVE
    if standard.is_file():
        return standard
    if os.name != "nt":
        # The Windows Arduino install is visible in WSL as /mnt/c/Users/...;
        # only accept it when exactly one host profile carries the loader.
        matches = sorted(
            path
            for path in Path("/mnt/c/Users").glob(f"*/AppData/Local/{LOADER_RELATIVE}")
            if path.is_file()
        )
        if len(matches) == 1:
            return matches[0]
    return standard


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_arg(value: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise argparse.ArgumentTypeError("Expected a full SHA-256 digest (64 hex digits)")
    return value.lower()


def select_cdc(serial_number: str, expected_port: str | None):
    if serial is None:
        raise FlashError("pyserial is required to identify the Crabit CDC device")
    from serial.tools.list_ports import comports

    return match_cdc(comports(), serial_number, expected_port)


def match_cdc(ports, serial_number: str, expected_port: str | None):
    matches = [
        port
        for port in ports
        if (port.vid, port.pid) == (0x0483, 0x5740)
        and (port.serial_number or "").upper() == serial_number.upper()
    ]
    if len(matches) != 1:
        raise FlashError("Expected exactly one Crabit CDC device with the requested USB serial")
    port = matches[0]
    if expected_port and port.device.casefold() != expected_port.casefold():
        raise FlashError(f"Crabit USB serial is on {port.device}, not {expected_port}")
    return port


def check_pin(label: str, data: bytes, expected: str | None):
    if expected is not None and digest(data) != expected:
        raise FlashError(f"Approved {label} SHA-256 does not match")


def recheck_cdc(selected):
    current = select_cdc(selected.serial_number, selected.device)
    if current.location != selected.location:
        raise FlashError("Crabit USB location changed since selection")


def receipt_record(stream, **fields):
    stream.write(json.dumps({"schema": 1, **fields}, sort_keys=True) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def uint8_checksum(data: bytes) -> int:
    return (0xFF + sum(data)) & 0xFF


def word_checksum(data: bytes) -> int:
    if len(data) % 4:
        raise ValueError("Checksum input must be word-aligned")
    return sum(word[0] for word in struct.iter_unpack("<I", data)) & 0xFFFFFFFF


class FlashError(RuntimeError):
    pass


class ImagePair:
    """Read and validate once before opening a port; flash these exact bytes."""

    def __init__(self, main: Path, extension: Path, report: Path, flashloader: Path):
        if main.resolve() == extension.resolve():
            raise ValueError("Main and extension must be different files")
        self.main, self.extension, self.loader = [
            p.read_bytes() for p in (main, extension, flashloader)
        ]
        if not self.loader:
            raise ValueError("Empty flashloader")
        evidence = json.loads(report.read_text(encoding="utf-8-sig"))
        self.validate(self.main, self.extension, evidence)

    @staticmethod
    def validate(main: bytes, extension: bytes, evidence: dict):
        """Shared offline image checks, independent of loader or device access."""
        for label, data, capacity in (
            ("main", main, MAIN_MAX),
            ("extension", extension, EXT_END - EXT_ADDR),
        ):
            if not 0 < len(data) <= capacity or len(data) % 4:
                raise ValueError(
                    f"Invalid {label} length 0x{len(data):X}: must fit and be word-aligned"
                )
        if not isinstance(evidence, dict) or evidence.get("status") != "PASS":
            raise ValueError(
                "Build report must have status PASS (build evidence, not hardware approval)"
            )
        expected = {
            "main_bytes": len(main),
            "extension_bytes": len(extension),
            "main_sha256": digest(main),
            "extension_sha256": digest(extension),
        }
        for key, value in expected.items():
            if evidence.get(key) != value:
                raise ValueError(f"Build report mismatch: {key}")
        addresses = {
            "main_physical_end": MAIN_ADDR - 0x08000000 + len(main),
            "extension_offset": EXT_ADDR - 0x08000000,
            "extension_end": EXT_ADDR - 0x08000000 + len(extension),
        }
        for key, value in addresses.items():
            reported = evidence.get(key)
            try:
                actual = int(str(reported), 0)
            except ValueError:
                actual = None
            if actual != value:
                raise ValueError(
                    f"Build report mismatch: {key} (report {reported!r}, expected 0x{value:X})"
                )

    def describe(self):
        for label, address, data in (
            ("main", MAIN_ADDR, self.main),
            ("extension", EXT_ADDR, self.extension),
        ):
            end = address + len(data)
            print(f"{label}: 0x{address:08X}..0x{end:08X}, {len(data)} B, SHA256 {digest(data)}")
        print(f"flashloader: {len(self.loader)} B, SHA256 {digest(self.loader)}")
        print("Erase order: OTA2 signature sector, main, extension. No A/B fallback.")
        print("Protected 0x080FA000..0x08106000 untouched; no boot image writes.")


class Protocol:
    def __init__(self, port: str, baud: int = DEFAULT_BAUD):
        if serial is None:
            raise FlashError("pyserial is required; install it in your selected Python environment")
        self.ser = serial.Serial(
            port=port,
            baudrate=baud,
            bytesize=8,
            parity=serial.PARITY_NONE,
            stopbits=1,
            timeout=0.05,
            write_timeout=10,
        )
        self.action = "initial sync"

    def close(self):
        try:
            self.ser.close()
        except OSError as error:
            # A failing close must not replace the original flash error or its exit code.
            print(f"Warning: serial close failed: {error}", file=sys.stderr)

    def read_byte(self):
        data = self.ser.read(1)
        return data[0] if data else -1

    def write(self, data: bytes):
        if self.ser.write(data) != len(data):
            raise FlashError(f"Short serial write during {self.action}")

    def wait_sync(self, count=1, timeout=10):
        deadline = time.monotonic() + timeout
        remaining = count
        while time.monotonic() < deadline:
            byte = self.read_byte()
            if byte == SYNC:
                remaining -= 1
                if remaining == 0:
                    return True
            elif byte != -1:
                remaining = count
        return False

    def wait_ack(self, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            byte = self.read_byte()
            if byte == ACK:
                return True
            if byte not in (-1, SYNC):
                raise FlashError(f"Unexpected response 0x{byte:02X} during {self.action}")
        return False

    def send(self, data: bytes, ack_timeout=10):
        if data[0] != 0x07 and not self.wait_sync():
            raise FlashError(f"Sync timeout during {self.action}")
        self.write(data)
        if not self.wait_ack(ack_timeout):
            raise FlashError(f"ACK timeout during {self.action}")

    def handshake(self):
        self.send(bytes([0x07]))
        if not self.wait_sync():
            raise FlashError(f"Handshake sync timeout during {self.action}")

    def write_block(self, address: int, data: bytes, seq_id: int, label: str):
        chunks = (len(data) + 1023) // 1024
        padded = data + b"\xFF" * (chunks * 1024 - len(data))
        self.action = f"{label} write sync"
        if not self.wait_sync():
            raise FlashError(f"Sync timeout during {self.action}")
        for index in range(chunks):
            self.action = f"{label} chunk {index + 1}/{chunks} at 0x{address + index * 1024:08X}"
            packet = bytearray(1032)
            packet[0:3] = bytes([0x02, seq_id & 0xFF, (~seq_id) & 0xFF])
            struct.pack_into("<I", packet, 3, address + index * 1024)
            packet[7:1031] = padded[index * 1024 : (index + 1) * 1024]
            packet[1031] = uint8_checksum(packet[:1031])
            self.write(packet)
            if not self.wait_ack():
                raise FlashError(f"ACK timeout during {self.action}")
            seq_id = (seq_id + 1) & 0xFF
        print(f"  wrote {label}: {len(data)} bytes", flush=True)
        return seq_id

    def erase_block(self, address: int, size: int, label: str):
        self.action = f"erase {label} at 0x{address:08X}"
        sectors = (size + 4095) // 4096
        # Reference protocol uses a 24-bit offset and a 16-bit sector count.
        command = (
            bytes([0x17])
            + (address & 0xFFFFFF).to_bytes(3, "little")
            + sectors.to_bytes(2, "little")
        )
        self.send(command, ack_timeout=120)
        print(f"  erased {label}: 0x{address:08X}, {sectors} sectors", flush=True)

    def verify(self, address: int, data: bytes, label: str):
        self.action = f"verify {label} at 0x{address:08X}"
        if not self.wait_sync():
            raise FlashError(f"Sync timeout during {self.action}")
        # Preserve the prototype's 7-byte command: 24-bit offset and length.
        command = (
            bytes([0x27])
            + (address & 0xFFFFFF).to_bytes(3, "little")
            + len(data).to_bytes(3, "little")
        )
        self.write(command)
        result = bytearray()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            byte = self.read_byte()
            if byte == -1 or (not result and byte == SYNC):
                continue
            if not result and byte != 0x27:
                raise FlashError(f"Unexpected verify response 0x{byte:02X}")
            result.append(byte)
            if len(result) == 5:
                break
        if len(result) != 5:
            raise FlashError(f"Response timeout during {self.action}")
        actual = struct.unpack("<I", result[1:])[0]
        expected = word_checksum(data)
        if actual != expected:
            raise FlashError(
                f"Checksum mismatch {label}: got 0x{actual:08X}, expected 0x{expected:08X}"
            )
        print(f"  verified {label}: checksum 0x{actual:08X}", flush=True)


class BridgeSession:
    """Opt-in STM32 flash-bridge session on an already-open COM port.

    The CDC BREAK probe must identify compatible control firmware before any
    data-interface writes. Only explicit READY/EXITED lines change state. The
    scan is byte-oriented so bytes after READY (the first download-mode sync)
    stay in the serial buffer, and exit lowers RTS before asserting CDC BREAK;
    it never writes an exit command on the data interface.
    """

    def __init__(self, protocol: Protocol):
        self.protocol = protocol
        self.nonce = bridge_nonce()
        self.ready = False

    def _wait_for(self, tokens, timeout: float):
        limit = max(len(token) for token in tokens.values())
        window = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            byte = self.protocol.read_byte()
            if byte == -1:
                continue
            window.append(byte)
            if len(window) > limit:
                del window[: len(window) - limit]
            for kind, token in tokens.items():
                if window.endswith(token):
                    return kind
        return None

    def _probe_control(self):
        """Require compatible normal-mode firmware and arm its 2 s ENTER window."""
        self.protocol.action = "probe STM32 bridge control via CDC BREAK"
        self.protocol.ser.rts = True
        self.protocol.ser.dtr = True
        self.protocol.ser.reset_input_buffer()
        try:
            self.protocol.ser.break_condition = True
            supported = self._wait_for({"CONTROL": b"CRABIT:BW16:CONTROL 1\n"}, 2)
        finally:
            self.protocol.ser.break_condition = False
        return supported

    def _managed_ble_stop(self):
        """Require the explicit pre-flash stop; the firmware never force-powers."""
        self.protocol.action = "managed pre-flash BLE stop"

        def read_byte():
            value = self.protocol.read_byte()
            return value if value >= 0 else None

        try:
            crabit_cdc.stop_ble_for_flash(
                read_byte,
                self.protocol.write,
                reset=self.protocol.ser.reset_input_buffer,
            )
        except (FlashError, OSError, ValueError) as error:
            raise FlashError(f"Managed pre-flash BLE stop was not confirmed: {error}") from error

    def enter(self, timeout: float = BRIDGE_ENTER_TIMEOUT, *, managed_ble_stop: bool = True):
        if not self._probe_control():
            raise FlashError(
                "No bridge-control reply to CDC BREAK; no entry bytes sent. "
                "Use compatible development firmware from normal USB mode."
            )
        if managed_ble_stop:
            self._managed_ble_stop()
            # The firmware's BREAK proof also reserves a short ENTER window. Do
            # not widen that window in firmware: prove normal ownership again
            # after the stop, immediately before the single ENTER line.
            if not self._probe_control():
                raise FlashError(
                    "No bridge-control reply after the managed BLE stop; no bridge "
                    "entry bytes sent. Leave the watch in normal USB mode and retry."
                )
        self.protocol.action = f"bridge enter (nonce {self.nonce})"
        print(
            f"Requesting STM32 BW16 flash bridge on the open port (nonce {self.nonce})...",
            flush=True,
        )
        self.protocol.write(bridge_line("ENTER", self.nonce))
        self.protocol.action = f"bridge enter wait (nonce {self.nonce})"
        result = self._wait_for(
            {kind: bridge_line(kind, self.nonce) for kind in ("READY", "BUSY", "FAILED")},
            timeout,
        )
        if result == "READY":
            self.ready = True
            # Windows can leave the bridge without the requested line coding if
            # it was set before FLASH ownership. Re-send it after READY,
            # before reading sync or sending any BW16 data.
            self.protocol.action = "reassert 115200 CDC line coding after READY"
            self.protocol.ser.baudrate = DEFAULT_BAUD
            print(f"Bridge READY (nonce {self.nonce}); starting binary protocol.", flush=True)
            return
        if result == "BUSY":
            raise FlashError(f"Bridge BUSY (nonce {self.nonce}); another session is active")
        if result == "FAILED":
            raise FlashError(f"Bridge FAILED (nonce {self.nonce}); check the bridge state")
        raise FlashError(
            f"Bridge enter timeout after {timeout:g}s waiting for READY/BUSY/FAILED "
            f"(nonce {self.nonce})"
        )

    def exit(self, timeout: float = BRIDGE_EXIT_TIMEOUT):
        if not self.ready:
            raise FlashError("Bridge exit requires a confirmed READY session")
        self.protocol.action = f"bridge exit (nonce {self.nonce})"
        result = None
        try:
            try:
                self.protocol.ser.rts = False
                # Windows usbser may only publish RTS changes on a DTR write.
                self.protocol.ser.dtr = True
                self.protocol.ser.break_condition = True
            except (OSError, ValueError) as error:
                raise FlashError(f"Could not assert CDC break for bridge exit: {error}") from error
            self.protocol.action = f"bridge exit wait (nonce {self.nonce})"
            result = self._wait_for(
                {kind: bridge_line(kind, self.nonce) for kind in ("EXITED", "FAILED")},
                timeout,
            )
        finally:
            try:
                self.protocol.ser.break_condition = False
            except (OSError, ValueError) as error:
                print(f"Warning: could not clear serial break: {error}", file=sys.stderr)
            try:
                self.protocol.ser.rts = True
                self.protocol.ser.dtr = True
            except (OSError, ValueError) as error:
                print(f"Warning: could not restore RTS: {error}", file=sys.stderr)
        if result == "EXITED":
            self.ready = False
            print(
                f"Bridge EXITED (nonce {self.nonce}); no data-interface exit bytes sent.",
                flush=True,
            )
            return
        if result == "FAILED":
            raise FlashError(f"Bridge exit FAILED (nonce {self.nonce})")
        raise FlashError(f"Bridge exit timeout after {timeout:g}s (nonce {self.nonce})")


def report_bridge_exit_failure(error, verified: bool):
    """Name an exit failure without implying a destructive result happened twice."""
    detail = str(error) or "interrupted"
    if verified:
        print(
            "VERIFIED WRITE, BUT AUTOMATIC BRIDGE EXIT FAILED: "
            f"{detail}. Both images were written and checksum-verified; "
            "do not re-run the erase/write. The bridge may still be active; leave it "
            "manually. No automatic retry or reset was attempted.",
            file=sys.stderr,
        )
    else:
        print(
            f"Automatic bridge exit FAILED: {detail}. "
            "The bridge may still be active; leave it manually. "
            "No automatic retry or reset was attempted.",
            file=sys.stderr,
        )


def start_flashloader(protocol: Protocol, loader: bytes, port: str, baud: int, wait: float):
    if wait:
        # The operator may still be entering download mode.
        protocol.action = f"waiting {wait:g}s before first sync"
        time.sleep(wait)
    protocol.action = "initial sync"
    print(f"Waiting for download-mode sync on {port} at {baud} baud...", flush=True)
    if not protocol.wait_sync(2):
        raise FlashError("No sync; enter BW16 download mode")
    protocol.handshake()
    protocol.write_block(FLASHLOADER_ADDR, loader, 1, "RAM flashloader")
    protocol.action = "execute RAM flashloader"
    protocol.send(bytes([0x04]))
    if not protocol.wait_sync(2):
        raise FlashError("No sync after flashloader")


def negotiate_fast_flashloader(protocol: Protocol, baud: int):
    protocol.action = f"negotiate {baud} with RAM flashloader at 115200"
    protocol.send(bytes((0x05, FAST_BAUD_CODES[baud])))
    protocol.action = f"set CDC line coding to negotiated {baud}"
    protocol.ser.baudrate = baud
    protocol.action = f"confirm RAM flashloader handshake at {baud}"
    protocol.write(b"\x07")
    if not protocol.wait_ack() or not protocol.wait_sync():
        raise FlashError("RAM flashloader did not confirm the high-speed handshake")


def preflight(
    loader: bytes,
    port: str,
    wait: float,
    baud: int,
    auto_bridge: bool = False,
    *,
    selected=None,
    managed_ble_stop: bool = True,
):
    protocol = None
    bridge = None
    exit_ok = False
    status = 0
    try:
        initial_baud = DEFAULT_BAUD if auto_bridge else baud
        protocol = Protocol(port, initial_baud)
        if selected is not None:
            protocol.action = "recheck USB identity"
            recheck_cdc(selected)
        if auto_bridge:
            bridge = BridgeSession(protocol)
            bridge.enter(managed_ble_stop=managed_ble_stop)
        start_flashloader(protocol, loader, port, initial_baud, wait)
        if auto_bridge and baud in FAST_BAUD_CODES:
            negotiate_fast_flashloader(protocol, baud)
    except (FlashError, OSError, KeyboardInterrupt) as error:
        status = 1
        action = protocol.action if protocol else "open serial port"
        print(f"PREFLIGHT FAILED during {action}: {error or 'interrupted'}", file=sys.stderr)
    finally:
        entered = bridge is not None and bridge.ready
        if entered:
            try:
                bridge.exit()
                exit_ok = True
            except (FlashError, OSError, KeyboardInterrupt) as error:
                report_bridge_exit_failure(error, verified=False)
                status = 1
        if protocol:
            protocol.close()
        if status == 0:
            if auto_bridge and baud in FAST_BAUD_CODES:
                print(f"RAM flashloader negotiation and handshake passed at {baud} baud.")
            print(
                f"PREFLIGHT PASS at {baud} baud: RAM flashloader reachable; no Flash erase/write sent."
            )
        if not auto_bridge:
            print(
                "No Flash erase/write requested. Re-enter download mode manually before the next test."
            )
        elif exit_ok:
            print(
                "No Flash erase/write requested. Bridge exit confirmed; the next run may request it again."
            )
        elif entered:
            print(
                "No Flash erase/write requested. Bridge exit was NOT confirmed; leave the bridge manually."
            )
        else:
            print(
                "No Flash erase/write requested. No confirmed READY bridge session existed to exit."
            )
    return status


def execute(
    pair: ImagePair,
    port: str,
    wait: float,
    baud: int = DEFAULT_BAUD,
    auto_bridge: bool = False,
    *,
    selected=None,
    outcome: dict | None = None,
    managed_ble_stop: bool = True,
):
    if not auto_bridge and baud != DEFAULT_BAUD and baud != EXPERIMENTAL_BAUD:
        raise ValueError("921600 requires auto-bridge")
    fast_bridge = auto_bridge and baud in FAST_BAUD_CODES
    if fast_bridge and (selected is None or outcome is None or not managed_ble_stop):
        raise ValueError("Fast auto-bridge writes require a pinned device, receipt and managed BLE stop")
    initial_baud = DEFAULT_BAUD if fast_bridge else baud
    protocol = None
    bridge = None
    destructive = False
    verified = False
    failed = False
    status = 0
    bridge_exit = "no-confirmed-ready"
    failed_phase = None
    started = time.monotonic()
    try:
        protocol = Protocol(port, initial_baud)
        if selected is not None:
            protocol.action = "recheck USB identity"
            recheck_cdc(selected)
        if auto_bridge:
            bridge = BridgeSession(protocol)
            bridge.enter(managed_ble_stop=managed_ble_stop)
        start_flashloader(protocol, pair.loader, port, initial_baud, wait)
        protocol.action = "SPI flash init"
        protocol.send(bytes([0x26, 0x01, 0x01, 0x00]))
        # Set before sending: a lost ACK cannot prove an erase did not happen.
        destructive = True
        protocol.erase_block(OTA2_ADDR, OTA2_SIZE, "OTA2 signature sector")
        protocol.erase_block(MAIN_ADDR, len(pair.main), "main image")
        protocol.erase_block(EXT_ADDR, len(pair.extension), "extension")
        protocol.action = "post-erase handshake"
        if not protocol.wait_sync():
            raise FlashError("No sync after erase")
        if fast_bridge:
            negotiate_fast_flashloader(protocol, baud)
        else:
            protocol.handshake()
        seq = protocol.write_block(MAIN_ADDR, pair.main, 1, "main image")
        protocol.write_block(EXT_ADDR, pair.extension, seq, "extension")
        protocol.action = "finish write"
        protocol.send(bytes([0x04]))
        if fast_bridge:
            protocol.action = "restore 115200 CDC line coding for verification"
            protocol.ser.baudrate = DEFAULT_BAUD
        protocol.action = "wait for verification sync"
        if not protocol.wait_sync():
            raise FlashError("No sync before verify")
        protocol.verify(MAIN_ADDR, pair.main, "main image")
        protocol.verify(EXT_ADDR, pair.extension, "extension")
        verified = True
        print("PASS: main and extension written and checksum-verified.")
        print(f"Elapsed: {time.monotonic() - started:.1f}s with image transfer at {baud} baud.")
        if not auto_bridge:
            print("Exit the flash bridge manually; this tool does not reset or power the device.")
    except (FlashError, OSError, KeyboardInterrupt) as error:
        failed = True
        status = 1
        action = protocol.action if protocol else "open serial port"
        failed_phase = action
        print(f"FAILED during {action}: {error or 'interrupted'}", file=sys.stderr)
        if destructive:
            print(
                "Flash erase/write may be incomplete; do not assume BW16 can boot. "
                "Manually re-enter the STM32 flash bridge/download mode, then rerun "
                "the SAME verified pair. No automatic retry or reset was attempted.",
                file=sys.stderr,
            )
            if auto_bridge:
                print(
                    "No automatic bridge exit was attempted after this destructive failure; "
                    "recover the bridge manually.",
                    file=sys.stderr,
                )
        else:
            print("No flash erase command was issued by this attempt.", file=sys.stderr)
    finally:
        # Exit only a confirmed READY session: after a verified write, or after a
        # safe pre-destructive failure. A destructive failure is never followed by
        # an automatic exit, retry, or reset because the bridge state is unknown.
        if bridge and bridge.ready and (verified or (failed and not destructive)):
            try:
                bridge.exit()
                bridge_exit = "confirmed"
            except (FlashError, OSError, KeyboardInterrupt) as error:
                report_bridge_exit_failure(error, verified)
                bridge_exit = "failed"
                failed_phase = failed_phase or "bridge exit"
                status = 1
        elif bridge and bridge.ready:
            bridge_exit = "not-attempted-after-erase"
        if protocol:
            protocol.close()
    if outcome is not None:
        outcome.update(
            erase_may_have_started=destructive,
            checksums_verified=verified,
            bridge_exit=bridge_exit if auto_bridge else "manual",
            failed_phase=failed_phase,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )
    return status


def probe(port: str, seconds: float, baud: int = DEFAULT_BAUD) -> int:
    protocol = Protocol(port, baud)
    try:
        deadline = time.monotonic() + seconds
        syncs = 0
        while time.monotonic() < deadline:
            if protocol.read_byte() == SYNC:
                syncs += 1
        print(f"sync 0x15 count at {baud} baud: {syncs} (no serial payload sent)")
        if not syncs:
            print(
                "No sync seen; enter BW16 download mode and retry. Nothing was sent.",
                file=sys.stderr,
            )
        return 0 if syncs else 1
    finally:
        protocol.close()


def nonnegative_seconds(value: str) -> float:
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise argparse.ArgumentTypeError("Expected finite seconds >= 0")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--probe", action="store_true", help="Listen only; no bytes sent")
    mode.add_argument(
        "--preflight", action="store_true", help="Start the RAM flashloader, no Flash erase/write"
    )
    parser.add_argument("--main", type=Path)
    parser.add_argument("--extension", type=Path)
    parser.add_argument("--report", type=Path, help="Matching split-build report.json")
    parser.add_argument("--flashloader", type=Path, default=default_flashloader())
    parser.add_argument("--port")
    parser.add_argument("--serial", help="Identify the Crabit CDC bridge by USB serial")
    parser.add_argument("--expect-main-sha256", type=sha256_arg)
    parser.add_argument("--expect-extension-sha256", type=sha256_arg)
    parser.add_argument("--expect-loader-sha256", type=sha256_arg)
    parser.add_argument("--receipt", type=Path, help="New JSONL receipt for guarded writes")
    parser.add_argument(
        "--baud",
        type=int,
        choices=[DEFAULT_BAUD, *FAST_BAUD_CODES],
        default=DEFAULT_BAUD,
        help="460800 and 921600 are experimental; run auto-bridge RAM preflight first",
    )
    parser.add_argument("--wait", type=nonnegative_seconds, default=0)
    parser.add_argument("--seconds", type=nonnegative_seconds, default=6)
    parser.add_argument("--retire-ota2", action="store_true")
    parser.add_argument(
        "--auto-bridge",
        action="store_true",
        help="Opt-in STM32 bridge control",
    )
    parser.add_argument(
        "--legacy-unmanaged-ble",
        action="store_true",
        help=(
            "Explicitly skip the managed pre-flash BLE stop (old firmware behavior); "
            "the bridge gate may refuse while BLE is active"
        ),
    )
    args = parser.parse_args(argv)
    if (args.execute or args.probe or args.preflight) and not (args.port or args.serial):
        parser.error("--port or --serial is required for device operations")
    if args.execute and not args.retire_ota2:
        parser.error("--execute requires --retire-ota2 (no A/B fallback)")
    if args.baud == 921600 and not args.auto_bridge:
        parser.error("921600 requires --auto-bridge")
    if args.auto_bridge:
        if not (args.execute or args.preflight):
            parser.error("--auto-bridge requires --preflight or --execute")
        if args.baud in FAST_BAUD_CODES:
            if not args.serial:
                parser.error("High-speed auto-bridge requires --serial and --expect-loader-sha256")
            if args.legacy_unmanaged_ble:
                parser.error("High-speed auto-bridge requires managed BLE stop")
    if args.legacy_unmanaged_ble and not args.auto_bridge:
        parser.error("--legacy-unmanaged-ble requires --auto-bridge")
    if args.legacy_unmanaged_ble:
        print(
            "LEGACY UNMANAGED BLE MODE: skipping the managed pre-flash stop; "
            "the existing bridge gate may refuse while BLE is active.",
            file=sys.stderr,
        )
    if args.serial is not None and (
        not args.serial.strip() or not (args.probe or args.auto_bridge)
    ):
        parser.error("--serial requires a nonempty Crabit USB serial and --probe or --auto-bridge")
    pins = (args.expect_main_sha256, args.expect_extension_sha256, args.expect_loader_sha256)
    guarded = args.execute and args.auto_bridge
    if guarded and not (args.serial and all(pins) and args.receipt):
        parser.error("Auto-bridge writes require --serial, all three SHA-256 pins and --receipt")
    if args.receipt and not guarded:
        parser.error("--receipt requires an auto-bridge write")
    if args.probe and any(pins):
        parser.error("Image pins are not used in listen-only probe mode")
    if args.preflight and (any(pins[:2]) or (args.serial and not pins[2])):
        parser.error(
            "Serial-selected --preflight requires --expect-loader-sha256; no image pins are used"
        )
    try:
        if args.probe:
            port = select_cdc(args.serial, args.port).device if args.serial else args.port
            return probe(port, args.seconds, args.baud)
        if args.preflight:
            loader = args.flashloader.read_bytes()
            if not loader:
                raise ValueError("Empty flashloader")
            check_pin("loader", loader, pins[2])
            selected = select_cdc(args.serial, args.port) if args.serial else None
            return preflight(
                loader,
                selected.device if selected else args.port,
                args.wait,
                args.baud,
                args.auto_bridge,
                selected=selected,
                managed_ble_stop=not args.legacy_unmanaged_ble,
            )
        if not all((args.main, args.extension, args.report)):
            parser.error("--main, --extension and --report are required")
        pair = ImagePair(args.main, args.extension, args.report, args.flashloader)
        for label, data, expected in zip(
            ("main", "extension", "loader"), (pair.main, pair.extension, pair.loader), pins
        ):
            check_pin(label, data, expected)
        pair.describe()
        if not args.execute:
            print("DRY RUN: pair validated; no serial port opened. Not hardware acceptance.")
            return 0
        if args.baud in FAST_BAUD_CODES:
            print(
                f"Experimental {args.baud}: use only after a RAM preflight on this board; no automatic fallback."
            )
        if guarded:
            port = select_cdc(args.serial, args.port)
            # Exclusive creation prevents a previous PASS from being mistaken for this attempt.
            # A lone start record means interrupted/unknown, never success.
            with args.receipt.open("x", encoding="utf-8") as stream:
                receipt_record(
                    stream,
                    event="start",
                    serial=port.serial_number,
                    port=port.device,
                    usb_location=port.location,
                    baud=args.baud,
                    main_sha256=pins[0],
                    extension_sha256=pins[1],
                    loader_sha256=pins[2],
                    ota2_retirement_acknowledged=True,
                )
                result = {}
                status = execute(
                    pair,
                    port.device,
                    args.wait,
                    args.baud,
                    auto_bridge=True,
                    selected=port,
                    outcome=result,
                    managed_ble_stop=not args.legacy_unmanaged_ble,
                )
                try:
                    receipt_record(
                        stream,
                        event="finish",
                        status="pass" if status == 0 else "fail",
                        normal_boot="not_checked",
                        **result,
                    )
                except OSError as error:
                    state = (
                        "Both images were checksum-verified."
                        if result["checksums_verified"]
                        else "Flash state is not confirmed."
                    )
                    print(
                        f"Receipt finalization FAILED: {error}. {state} Do not rerun automatically.",
                        file=sys.stderr,
                    )
                    return 1
                return status
        return execute(
            pair,
            args.port,
            args.wait,
            args.baud,
            args.auto_bridge,
            managed_ble_stop=not args.legacy_unmanaged_ble,
        )
    except (ValueError, OSError, FlashError) as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
