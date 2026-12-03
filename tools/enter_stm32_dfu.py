"""Ask one connected Crabit development watch to enter STM32 ROM DFU (no writes).

With normal-mode proof, the same handle first requires an explicit managed
pre-flash BLE stop (CRABIT:PREFLASH:BLE). No matching OFF means no ARM/ENTER;
--legacy-unmanaged-ble is an explicit opt-out for the old behavior.
"""

import argparse
import ctypes
from ctypes import wintypes
import json
import re
import secrets
import sys
import time

import serial
from serial.tools import list_ports

if __package__:
    from . import crabit_cdc
else:
    import crabit_cdc


DFU_PREFIX = "USB\\VID_0483&PID_DF11\\"
A7_UPDATE_PROTOCOL = 1


class DfuHandoffTimeout(ValueError):
    pass


def read_a7_update_protocol(connection):
    """Require a fresh reply with the exact supported protocol version."""
    nonce = secrets.token_hex(4).encode("ascii")
    request = b"CRABIT:DFU:PROTOCOL " + nonce + b"\n"
    connection.reset_input_buffer()
    if connection.write(request) != len(request):
        raise OSError("Incomplete A7 update protocol query")
    prefix = request[:-1] + b" "
    deadline = time.monotonic() + 2
    line = bytearray()
    while time.monotonic() < deadline:
        byte = connection.read(1)
        if not byte:
            continue
        if byte == b"\n":
            if line.startswith(prefix):
                if line[len(prefix) :] != str(A7_UPDATE_PROTOCOL).encode("ascii"):
                    raise ValueError("Unsupported A7 update protocol; no DFU entry")
                return A7_UPDATE_PROTOCOL
            line.clear()
        elif len(line) <= 80:
            line.extend(byte)
    raise ValueError("No A7 update protocol reply; the installed firmware may be too old")


def _parse_device_info(payload):
    """Parse the additive key=value fields of one CRABIT:INFO line."""
    parts = payload.split()
    if not parts or parts[0] != b"1":
        raise ValueError("Unsupported reader INFO protocol; no device details")
    fields = {}
    for part in parts[1:]:
        key, separator, value = part.partition(b"=")
        if not separator or not key or not value:
            continue
        try:
            fields[key.decode("ascii")] = value.decode("ascii")
        except UnicodeDecodeError as error:
            raise ValueError("Reader INFO reply is not ASCII") from error
    for key in ("scheme", "layout", "build"):
        if key not in fields:
            raise ValueError(f"Reader INFO reply is missing {key}")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", fields["scheme"]):
        raise ValueError("Reader INFO scheme is invalid")
    if not re.fullmatch(r"[0-9]{1,10}", fields["layout"]):
        raise ValueError("Reader INFO layout is invalid")
    if not re.fullmatch(r"[0-9a-f]{32}|unknown", fields["build"]):
        raise ValueError("Reader INFO build is invalid")
    return {
        "protocol": 1,
        "scheme": fields["scheme"],
        "layout_id": int(fields["layout"]),
        "build": fields["build"],
    }


def read_device_info(connection):
    """Read the read-only identity line; never enters DFU or writes Flash."""
    nonce = secrets.token_hex(4).encode("ascii")
    request = b"CRABIT:INFO " + nonce + b"\n"
    connection.reset_input_buffer()
    if connection.write(request) != len(request):
        raise OSError("Incomplete device INFO request")
    prefix = request[:-1] + b" "
    deadline = time.monotonic() + 2
    line = bytearray()
    while time.monotonic() < deadline:
        byte = connection.read(1)
        if not byte:
            continue
        if byte == b"\n":
            if line.startswith(prefix):
                return _parse_device_info(line[len(prefix) :])
            line.clear()
        elif len(line) <= 96:
            line.extend(byte)
    raise ValueError("No device INFO reply; the installed firmware predates version reporting")


def read_dfu_status(connection, nonce):
    """Read the current firmware status, not an acknowledgement of a past ENTER."""
    connection.reset_input_buffer()
    request = b"CRABIT:DFU:STATUS " + nonce + b"\n"
    if connection.write(request) != len(request):
        raise OSError("Incomplete DFU STATUS request")
    reply = re.compile(rb"CRABIT:DFU:STATUS " + re.escape(nonce) + rb" ([a-z0-9_]{1,32})\n$")
    window = bytearray()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        window.extend(connection.read(1))
        del window[:-64]
        match = reply.search(window)
        if match:
            return match[1].decode("ascii")
    raise ValueError("No matching read-only DFU STATUS reply")


def connected_dfu():
    cfg = ctypes.WinDLL("cfgmgr32")
    list_size = cfg.CM_Get_Device_ID_List_SizeW
    list_size.argtypes = [ctypes.POINTER(wintypes.ULONG), wintypes.LPCWSTR, wintypes.ULONG]
    list_size.restype = wintypes.ULONG
    get_list = cfg.CM_Get_Device_ID_ListW
    get_list.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG]
    get_list.restype = wintypes.ULONG
    flags = 0x101  # CM_GETIDLIST_FILTER_ENUMERATOR | CM_GETIDLIST_FILTER_PRESENT
    length = wintypes.ULONG()
    status = list_size(ctypes.byref(length), "USB", flags)
    if status or not length.value:
        raise OSError(f"Unable to size Windows USB device list (CONFIGRET {status})")
    devices = ctypes.create_unicode_buffer(length.value)
    status = get_list("USB", devices, length.value, flags)
    if status:
        raise OSError(f"Unable to read Windows USB device list (CONFIGRET {status})")
    return {device for device in devices[:].split("\0") if device.upper().startswith(DFU_PREFIX)}


def observe_transition(identity, selected, dfu_devices, com_ports):
    expected = DFU_PREFIX + identity.upper()
    deadline = time.monotonic() + 15
    saw_detach = saw_dfu = saw_cdc_return = False
    while time.monotonic() < deadline:
        devices = dfu_devices()
        if len(devices) > 1:
            raise ValueError("Multiple STM32 DFU devices appeared; device identity is ambiguous")
        device = next(iter(devices), None)
        if device is not None and device.upper() != expected:
            raise ValueError("Unexpected STM32 DFU serial appeared after ENTER")
        cdc_present = any(selected(p) for p in com_ports())
        if device is not None and not cdc_present:
            return device
        saw_dfu |= device is not None
        saw_cdc_return |= saw_detach and cdc_present
        saw_detach |= not cdc_present
        time.sleep(0.25)
    if saw_dfu:
        detail = "matching ROM DFU was seen, but not with the selected CDC absent"
    elif saw_cdc_return:
        detail = "selected CDC disappeared and returned; matching ROM DFU was not seen"
    elif saw_detach:
        detail = "selected CDC disappeared; matching ROM DFU was not seen"
    else:
        detail = (
            "no CDC detach or matching ROM DFU observed "
            "(firmware refusal or a missed transition cannot be distinguished)"
        )
    raise DfuHandoffTimeout(f"DFU handoff timed out after ENTER: {detail}; do not retry blindly")


def observe_watchdog(identity, selected, dfu_devices, com_ports):
    """Require a USB-dark observation strictly before same-device ROM DFU."""
    expected = DFU_PREFIX + identity.upper()
    start = time.monotonic()
    dark = None
    while time.monotonic() - start < 25:
        before = dfu_devices()
        cdc = [p for p in com_ports() if selected(p)]
        after = dfu_devices()
        elapsed = round(time.monotonic() - start, 3)
        if any(device.upper() != expected for device in before | after):
            raise ValueError("Unexpected STM32 DFU identity during the watchdog test")
        if len(cdc) > 1 or (dark is not None and cdc):
            raise ValueError("Unexpected application CDC during the watchdog test")
        if not cdc and not before and not after:
            if dark is None:
                dark = elapsed
        elif not cdc and before and after:
            if dark is None:
                raise ValueError("ROM DFU returned without observing both interfaces absent")
            return {
                "serial": identity,
                "both_interfaces_absent_seconds": dark,
                "rom_dfu_enumerated_seconds": elapsed,
                "rom_dfu_device": next(iter(after)),
                "status": "watchdog_transition_observed",
                "flash_commands_sent": False,
            }
        time.sleep(0.15)
    state = "both interfaces absent" if dark is not None else "no confirmed USB-dark interval"
    raise ValueError(f"Watchdog test timed out ({state}); do not retry blindly")


def read_info_without_proof(
    port,
    identity,
    *,
    com_ports=list_ports.comports,
    open_serial=serial.Serial,
):
    """Read the identity line without the normal-mode BREAK handshake.

    Stock/flat firmware does not implement the development BREAK reply, but it
    still answers ``CRABIT:INFO``. This helper is read-only: it opens the exact
    selected CDC port, sends only INFO, re-checks the USB identity, and closes.
    It never sends ARM, ENTER or a Flash command.
    """

    def selected(p):
        return (p.vid, p.pid, p.serial_number) == (0x0483, 0x5740, identity)

    ports = [p for p in com_ports() if selected(p)]
    if len(ports) != 1 or ports[0].device.upper() != port.upper():
        raise ValueError("Selected COM port does not uniquely match the specified Crabit serial")
    location = getattr(ports[0], "location", None)
    with open_serial(port, 115200, timeout=0.05, write_timeout=1) as connection:
        info = read_device_info(connection)
        matches = [p for p in com_ports() if selected(p)]
        if (
            len(matches) != 1
            or matches[0].device.upper() != port.upper()
            or getattr(matches[0], "location", None) != location
        ):
            raise ValueError("Crabit CDC identity/location changed during INFO read")
    return {
        "serial": identity,
        "port": port,
        **info,
        "flash_commands_sent": False,
    }


def enter(
    port,
    identity,
    *,
    dfu_devices=connected_dfu,
    com_ports=list_ports.comports,
    open_serial=serial.Serial,
    prove_normal_mode=False,
    watchdog_test=False,
    status_only=False,
    managed_ble_stop=True,
    a7_protocol=False,
    protocol_only=False,
    info_only=False,
    check_target=None,
):
    if info_only and (a7_protocol or protocol_only or watchdog_test or status_only):
        raise ValueError("INFO is a read-only mode and cannot be combined with DFU modes")
    if info_only and not prove_normal_mode:
        raise ValueError("INFO requires normal-mode proof")
    if (a7_protocol or protocol_only) and (
        not prove_normal_mode or not managed_ble_stop or watchdog_test or status_only
    ):
        raise ValueError("A7 protocol requires normal-mode proof and the managed DFU path")
    if status_only and (watchdog_test or not prove_normal_mode):
        raise ValueError("DFU status requires normal-mode proof and cannot be combined with WDT")
    if watchdog_test and not prove_normal_mode:
        raise ValueError("Watchdog test requires CDC normal-mode proof")

    def selected(p):
        return (p.vid, p.pid, p.serial_number) == (0x0483, 0x5740, identity)

    ports = [p for p in com_ports() if selected(p)]
    if len(ports) != 1 or ports[0].device.upper() != port.upper():
        raise ValueError("Selected COM port does not uniquely match the specified Crabit serial")
    if dfu_devices():
        raise ValueError("Disconnect other STM32 DFU devices before requesting entry")

    nonce = secrets.token_hex(4).encode("ascii")
    location = getattr(ports[0], "location", None)

    def check_open_identity():
        matches = [p for p in com_ports() if selected(p)]
        if (
            len(matches) != 1
            or matches[0].device.upper() != port.upper()
            or getattr(matches[0], "location", None) != location
        ):
            raise ValueError("Crabit CDC identity/location changed after opening the port")
        if check_target is not None:
            check_target()

    with open_serial(
        None if prove_normal_mode else port, 115200, timeout=0.05, write_timeout=1
    ) as connection:
        if prove_normal_mode:
            connection.dtr = connection.rts = False
            connection.port = port
            connection.open()
            check_open_identity()
            crabit_cdc.prove_normal_mode(connection)
            check_open_identity()
        if info_only:
            info = read_device_info(connection)
            check_open_identity()
            return {
                "serial": identity,
                "port": port,
                **info,
                "flash_commands_sent": False,
            }
        if a7_protocol or protocol_only:
            version = read_a7_update_protocol(connection)
            check_open_identity()
            if protocol_only:
                return version
        if status_only:
            status = read_dfu_status(connection, nonce)
            check_open_identity()
            return {
                "serial": identity,
                "port": port,
                "firmware_dfu_status": status,
                "scope": "current_snapshot_not_bound_to_previous_enter",
                "enter_sent": False,
                "flash_commands_sent": False,
            }
        if managed_ble_stop and prove_normal_mode:
            # The same normal-owner handle now asks for an explicit pre-flash
            # BLE stop. A refusal, busy deadline or old firmware ends here:
            # ARM/ENTER are never sent without the matching OFF confirmation.
            def read_byte():
                data = connection.read(1)
                return data[0] if data else None

            def write(data):
                if connection.write(data) != len(data):
                    raise OSError("Incomplete BLE stop request; no ARM/ENTER sent")

            try:
                crabit_cdc.stop_ble_for_flash(read_byte, write, reset=connection.reset_input_buffer)
            except ValueError as error:
                raise ValueError(f"{error} No ARM or ENTER sent.") from error
        if a7_protocol:
            check_open_identity()
            if dfu_devices():
                raise ValueError("Another ROM DFU device appeared; no ENTER sent")
        connection.reset_input_buffer()
        arm = b"CRABIT:DFU:ARM " + nonce + b"\n"
        if connection.write(arm) != len(arm):
            raise OSError("Incomplete ARM request; no ENTER sent")
        expected = b"CRABIT:DFU:ARMED " + nonce + b"\n"
        window = bytearray()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            byte = connection.read(1)
            if not byte:
                continue
            window.extend(byte)
            if len(window) > len(expected):
                del window[0]
            if window == expected:
                break
        else:
            raise ValueError("No matching DFU arm reply; no ENTER sent")
        if a7_protocol:
            check_open_identity()
            if dfu_devices():
                raise ValueError("Another ROM DFU device appeared; no ENTER sent")
        command = b"WDT" if watchdog_test else b"ENTER"
        request = b"CRABIT:DFU:" + command + b" " + nonce + b"\n"
        if connection.write(request) != len(request):
            raise OSError(f"Incomplete {command.decode('ascii')} request; DFU state unconfirmed")

        # Don't drop DTR/close the CDC handle between the request and device detach.
        if watchdog_test:
            return observe_watchdog(identity, selected, dfu_devices, com_ports)
        return observe_transition(identity, selected, dfu_devices, com_ports)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--serial", required=True, help="Crabit CDC USB serial number")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--enter",
        action="store_true",
        help="Explicitly allow the development watch to enter ROM DFU",
    )
    mode.add_argument(
        "--verify-iwdg",
        action="store_true",
        help="Explicitly run one bench-only watchdog fault and observe USB recovery",
    )
    mode.add_argument("--status", action="store_true", help="Read DFU status without ARM or ENTER")
    mode.add_argument(
        "--info",
        action="store_true",
        help="Read the read-only firmware identity without ARM or ENTER",
    )
    parser.add_argument(
        "--legacy-unmanaged-ble",
        action="store_true",
        help=(
            "Explicitly skip the managed pre-flash BLE stop (old behavior); the "
            "existing DFU gate may refuse while BLE is active"
        ),
    )
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("DFU enumeration currently requires Windows")
    if args.legacy_unmanaged_ble and args.status:
        parser.error("--legacy-unmanaged-ble cannot be combined with --status")
    try:
        device = enter(
            args.port,
            args.serial,
            prove_normal_mode=True,
            watchdog_test=args.verify_iwdg,
            status_only=args.status,
            info_only=args.info,
            managed_ble_stop=not args.legacy_unmanaged_ble,
        )
    except (OSError, ValueError) as exc:
        operation = "status read" if args.status else "INFO read" if args.info else "entry"
        print(f"DFU {operation} failed: {exc}. No Flash commands sent.", file=sys.stderr)
        return 1
    if args.verify_iwdg or args.status or args.info:
        print(json.dumps(device, indent=2))
    else:
        print(f"STM32 DFU enumerated: {device}. No Flash commands sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
