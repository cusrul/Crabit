"""Live A7 deployment for a watch that is already in ROM DFU.

The public API is deliberately narrow:

``read_enrollment(path, sha256)``
    Parse one operator-pinned enrollment file and return an object carrying the
    exact serial, ROM USB location, resident/identity digests and CubeProgrammer
    executable digest. The file itself must match the second argument.

``execute(...)``
    Recover an already-enumerated A7 watch through ``crabit_stm32_a7_cube``,
    start the verified application, and wait for its CDC port. The caller owns
    the CLI and decides whether ``--from-rom-dfu`` was requested.

Every CubeProgrammer operation is a separate process. ``cmgr32`` location
lookups plus Cube's single-device listing bind each invocation to the pinned
serial, chip and location, but they do not claim one atomic physical handle
across invocations. Another USB owner could in principle replace the target
between two commands; no code here can rule that out. There is no port
handoff, reset request, retry, or write after the first failure. Before the
first Cube invocation, only the known ROM errFIRMWARE status may be cleared,
once on the same handle. All Flash mutation and readback checks belong to
``crabit_stm32_a7_cube.recover``.
"""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid

from . import crabit_sdk as sdk
from . import crabit_stm32_a7_cube as cube
from . import crabit_stm32_dfu_readonly as dfu
from . import crabit_stm32_layout_gate as gate
from . import crabit_stm32_winusb as rom
from . import flash_stm32_dfu as vendor
from . import enter_stm32_dfu as handoff
from . import workshop_usb_guidance as usb_guidance
from ._crabit_winusb_native import WinUsbInterfaceAbsent

SCHEMA_VERSION = 1
CHIP_ID = dfu.CHIP_ID
ROM_INTERFACE_GUID = "{01105872-BF45-43BE-8B67-3C0F2B8CF0D9}"
SCHEMA_FIELDS = (
    "schema_version",
    "serial",
    "location",
    "resident_sha256",
    "identity_sha256",
    "programmer_sha256",
    "chip_id",
)
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SERIAL = re.compile(r"[0-9A-F]{12}")
_LOCATION = re.compile(r"[!-~]{1,256}")
_PCI_USB_LOCATION = re.compile(
    r"PCIROOT\([0-9A-F]+\)(?:#PCI\([0-9A-F]+\))+#USBROOT\(\d+\)(?:#USB\(\d+\))+"
)
_ACPI_USB_LOCATION = re.compile(r"ACPI\([A-Z0-9_]+\)(?:#ACPI\([A-Z0-9_]+\))+(?:#USB\(\d+\))+")
_ACPI_ROOT_PORT_LOCATION = re.compile(
    r"ACPI\(_SB_\)#ACPI\([A-Z0-9_]+\)#ACPI\(XHCI\)#ACPI\(RHUB\)#ACPI\(HS(0[1-9])\)"
)
_ACPI_EHCI_HUB_LOCATION = re.compile(
    r"ACPI\(_SB_\)#ACPI\([A-Z0-9_]+\)#ACPI\(EUSB\)#ACPI\(HUBN\)(?:#ACPI\(PR[0-9A-F]{2}\)){2,}"
)
_PCI_ROOT_PORT_LOCATION = re.compile(
    r"PCIROOT\([0-9A-F]+\)(?:#PCI\([0-9A-F]+\))+#USBROOT\(\d+\)#USB\((\d+)\)"
)
_ERASE_OUTPUT = "Flash page/sector erase command correctly executed."
_DOWNLOAD_OUTPUT = "Download verified successfully"
_GO_OUTPUT = "Start operation achieved successfully"
# Protocol 1 uses the full resident range recorded in the A7 pre-migration
# baseline and verified by the A7 recovery/bench, and the bench-tested Cube CLI.
# These are platform pins, not per-watch inventory or data read from the DUT.
PROTOCOL_1_RESIDENT = "a8a3c7256733754da40988a33de9cb637c7007fafb1124462d468e8e20c79109"
PROTOCOL_1_PROGRAMMER = "cc267da2541d0d9402cebca4513cdd4886a647e3c10130fc82c5f95ac7f768a8"
_CDC_PARENT = "USB\\VID_0483&PID_5740\\"


@dataclass(frozen=True)
class Enrollment:
    """One independently pinned watch and tool identity."""

    schema_version: int
    serial: str
    location: str
    resident_sha256: str
    identity_sha256: str
    programmer_sha256: str
    chip_id: str


def _require_digest(value, field):
    if type(value) is not str or not _HEX64.fullmatch(value):
        raise ValueError(f"Enrollment {field} must be 64 lowercase hexadecimal characters")
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate enrollment field: {key}")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f"Invalid JSON constant in enrollment: {value}")


def _validate_enrollment(enrollment):
    if type(enrollment) is not Enrollment:
        raise ValueError("A read_enrollment() result is required")
    if type(enrollment.schema_version) is not int or enrollment.schema_version != SCHEMA_VERSION:
        raise ValueError(f"Enrollment schema_version must be {SCHEMA_VERSION}")
    if type(enrollment.serial) is not str or not _SERIAL.fullmatch(enrollment.serial):
        raise ValueError("Enrollment serial must be 12 uppercase hexadecimal characters")
    if type(enrollment.location) is not str or not _LOCATION.fullmatch(enrollment.location):
        raise ValueError("Enrollment location must be one printable non-empty pin")
    for field in ("resident_sha256", "identity_sha256", "programmer_sha256"):
        _require_digest(getattr(enrollment, field), field)
    if enrollment.chip_id != CHIP_ID:
        raise ValueError(f"Enrollment chip_id must be the fixed {CHIP_ID}")
    return enrollment


def read_enrollment(path, sha256):
    """Read one strict, pinned enrollment JSON document.

    The file schema is exactly ``SCHEMA_FIELDS``. ``sha256`` is the expected
    digest of the complete file, not of its JSON content after re-encoding.
    """
    _require_digest(sha256, "file sha256")
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError("Enrollment file SHA-256 does not match the expected pin")
    try:
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Enrollment is not valid UTF-8 JSON") from exc
    if type(document) is not dict or set(document) != set(SCHEMA_FIELDS):
        raise ValueError("Enrollment must contain exactly: " + ", ".join(SCHEMA_FIELDS))
    return _validate_enrollment(Enrollment(**document))


def location_paths(instance):
    """Query present-device ``LocationPaths`` without launching PowerShell.

    Adapted from the proven A7 Cube bench runner. This only works while the
    devnode is present and is intentionally live-Windows-only.
    """
    if sys.platform != "win32":
        raise OSError("LocationPaths is only available on Windows")
    import ctypes
    from ctypes import wintypes

    class PropertyKey(ctypes.Structure):
        _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", wintypes.DWORD)]

    cfg = ctypes.WinDLL("cfgmgr32")
    locate = cfg.CM_Locate_DevNodeW
    locate.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.LPCWSTR, wintypes.ULONG)
    locate.restype = wintypes.ULONG
    read = cfg.CM_Get_DevNode_PropertyW
    read.argtypes = (
        wintypes.DWORD,
        ctypes.POINTER(PropertyKey),
        ctypes.POINTER(wintypes.ULONG),
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG,
    )
    read.restype = wintypes.ULONG
    node = wintypes.DWORD()
    err = locate(ctypes.byref(node), instance, 0)
    if err:
        raise OSError(f"Cannot locate present watch devnode: CONFIGRET {err:#x}")
    key = PropertyKey(
        (ctypes.c_ubyte * 16).from_buffer_copy(
            uuid.UUID("a45c254e-df1c-4efd-8020-67d146a850e0").bytes_le
        ),
        37,
    )
    size, kind = wintypes.ULONG(8192), wintypes.ULONG()
    raw = ctypes.create_string_buffer(size.value)
    err = read(node, ctypes.byref(key), ctypes.byref(kind), raw, ctypes.byref(size), 0)
    if err or kind.value != 0x2012 or not 4 <= size.value <= len(raw) or size.value % 2:
        raise OSError(f"Invalid LocationPaths result: CONFIGRET {err:#x}, type {kind.value:#x}")
    text = raw.raw[: size.value].decode("utf-16-le")
    if not text.endswith("\0\0"):
        raise ValueError("Invalid LocationPaths string list")
    return tuple(text[:-2].split("\0"))


def _rom_instance(serial):
    return f"USB\\VID_{dfu.VID:04X}&PID_{dfu.PID:04X}\\{serial}"


def _check_location(serial, location):
    if location not in location_paths(_rom_instance(serial)):
        raise ValueError("Pinned ROM USB location was not present for the selected watch")


def _prepare_rom(serial, receipt):
    with rom._open_rom(serial, ROM_INTERFACE_GUID, None, appearance_timeout=8) as (native, handles):
        handle = rom._Handle(native, handles, chip_id=CHIP_ID, interface=0)
        pin, profile = rom._observation_profile(handle, serial)
        dfu._validate_pin(pin)
        dfu._validate_snapshot(handle.snapshot(), pin)

        def state():
            result = handle.control_in(dfu.BM_CLASS_IN, dfu.DFU_GETSTATE, 0, 0, 1)
            return rom._exact(result, 1, "state")[0]

        initial = state()
        receipt("initial_rom_state", state=initial)
        if initial == dfu.DFU_IDLE:
            return
        if initial != dfu.DFU_ERROR:
            raise ValueError(f"ROM is not idle (state {initial}); no Cube connection")
        if (
            profile.bcd_device,
            profile.ep0_max_packet_size,
            profile.alt_name,
            profile.detach_timeout_ms,
        ) != (0x2200, 64, "@Internal Flash  /0x08000000/0128*0002Kg", 255):
            raise ValueError("ROM profile does not qualify for a status clear")
        status = rom._exact(
            native.transfer(handles, dfu.BM_CLASS_IN, dfu.DFU_GETSTATUS, 0, 0, 6),
            6,
            "error status",
        )
        receipt("rom_error_status", status=status.hex())
        if status != bytes((0x0A, 0, 0, 0, dfu.DFU_ERROR, 0)):
            raise ValueError("Unknown ROM error; no clear or Cube connection")
        receipt("rom_clear_pending")
        actual = native.transfer(handles, dfu.BM_CLASS_OUT, 0x04, 0, 0, b"")
        if type(actual) is not int or actual != 0 or state() != dfu.DFU_IDLE:
            raise ValueError("ROM did not confirm one clear to idle; no Cube connection")
        receipt("rom_idle_after_one_clear")


def _command_kind(args):
    """Whitelist the only transport operations this module can issue."""
    if not args or any(type(arg) is not str for arg in args):
        raise ValueError("Unsupported CubeProgrammer operation; no request sent")
    if (
        len(args) == 4
        and args[0] == "-u"
        and re.fullmatch(r"0x[0-9A-F]+", args[1])
        and re.fullmatch(r"0x[0-9A-F]+", args[2])
        and args[3]
    ):
        return "read"
    if args[0] == "-e":
        if len(args) == 2 and re.fullmatch(r"\d+", args[1]):
            return "erase"
        if len(args) == 3 and re.fullmatch(r"\[\d+", args[1]) and re.fullmatch(r"\d+\]", args[2]):
            return "erase"
    if (
        len(args) == 5
        and args[:2] == ("--skipErase", "-d")
        and args[2]
        and re.fullmatch(r"0x[0-9A-F]{8}", args[3])
        and args[4] == "-v"
    ):
        return "download"
    if args == ("-g", "0x08000000"):
        return "go"
    raise ValueError("Unsupported CubeProgrammer operation; no request sent")


def _check_output(kind, output):
    marker = {
        "erase": _ERASE_OUTPUT,
        "download": _DOWNLOAD_OUTPUT,
        "go": _GO_OUTPUT,
    }.get(kind)
    if marker is not None and marker not in output:
        raise ValueError(f"CubeProgrammer did not confirm the {kind} operation")


def _check_payload(payload, payload_sha256):
    if type(payload) is not bytes:
        raise ValueError("A7 payload must be exact bytes")
    _require_digest(payload_sha256, "payload sha256")
    if hashlib.sha256(payload).hexdigest() != payload_sha256:
        raise ValueError("A7 payload does not match its pin")
    size = len(payload)
    if not 8 <= size <= gate.APP_CAPACITY or size % 8:
        raise ValueError(
            "A7 payload must be 8-byte aligned and occupy App pages 9-116 "
            f"(8..{gate.APP_CAPACITY} bytes)"
        )
    return size


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_programmer(programmer, expected_sha256):
    exe = Path(sdk.program("STM32_Programmer_CLI.exe", programmer)).resolve(strict=True)
    _check_programmer(exe, expected_sha256)
    return exe


def _check_programmer(exe, expected_sha256):
    if _file_sha256(exe) != expected_sha256:
        raise ValueError("CubeProgrammer executable does not match the trusted pin")


def _protocol_programmer():
    install = Path(__file__).resolve().parents[2]
    bundled = install / "workshop-programmer"
    if bundled.exists() or (install / "workshop-images").is_dir():
        exe = (bundled / "bin" / "STM32_Programmer_CLI.exe").resolve(strict=True)
        _check_programmer(exe, PROTOCOL_1_PROGRAMMER)
        return exe
    relative = Path("STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin/STM32_Programmer_CLI.exe")
    for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(name)
        if root and (candidate := Path(root) / relative).is_file():
            if _file_sha256(candidate) == PROTOCOL_1_PROGRAMMER:
                return candidate.resolve(strict=True)
    return _resolve_programmer(None, PROTOCOL_1_PROGRAMMER)


def _protocol_target(expected_serial=None):
    ports = [
        port for port in handoff.list_ports.comports() if (port.vid, port.pid) == (0x0483, 0x5740)
    ]
    no_ports = not ports
    if len(ports) > 1 and sys.platform == "win32":
        from .crabit_windows_cdc import unique_crabit_port

        selected = unique_crabit_port(ports)
        ports = [selected] if selected is not None else []
    if len(ports) != 1:
        raise ValueError(
            "Connect exactly one Crabit watch by USB in normal mode"
            + (usb_guidance.cdc_help(Path(__file__).resolve().parents[1]) if no_ports else "")
        )
    port = ports[0]
    serial = port.serial_number
    if (
        not isinstance(serial, str)
        or not _SERIAL.fullmatch(serial)
        or (expected_serial is not None and serial != expected_serial)
    ):
        raise ValueError("Crabit CDC identity is unavailable or changed")
    # Query the composite parent, not the CDC interface (which has a different
    # Windows location suffix). This live path must survive re-enumeration.
    paths = location_paths(_CDC_PARENT + serial)
    if len(paths) == 1 and _LOCATION.fullmatch(paths[0]):
        return serial, port.device, paths[0]
    # Windows can report PCI and ACPI aliases on the same composite devnode.
    # Carry only the canonical PCI USB path forward; the ROM must expose
    # that exact path. Never fall back to matching a shared alias.
    if len(paths) == 2 and all(_LOCATION.fullmatch(path) for path in paths):
        pci = [path for path in paths if _PCI_USB_LOCATION.fullmatch(path)]
        acpi = [path for path in paths if _ACPI_USB_LOCATION.fullmatch(path)]
        if len(pci) == len(acpi) == 1 and pci[0].rsplit("#", 1)[1] == acpi[0].rsplit("#", 1)[1]:
            return serial, port.device, pci[0]
        if len(pci) == 1:
            other = next(path for path in paths if path != pci[0])
            if (
                _ACPI_EHCI_HUB_LOCATION.fullmatch(other)
                and other.count("#ACPI(PR") == pci[0].count("#USB(")
            ):
                return serial, port.device, pci[0]
            pci_port = _PCI_ROOT_PORT_LOCATION.fullmatch(pci[0])
            acpi_port = _ACPI_ROOT_PORT_LOCATION.fullmatch(other)
            if pci_port and acpi_port and int(pci_port[1]) == int(acpi_port[1]):
                return serial, port.device, pci[0]
    raise ValueError("Crabit CDC physical USB location is ambiguous")


def _protocol_handoff(target, *, probe):
    serial, port, location = target

    def check_target():
        if _protocol_target(serial) != target:
            raise ValueError("Crabit CDC port or physical USB location changed")

    try:
        result = handoff.enter(
            port,
            serial,
            prove_normal_mode=True,
            a7_protocol=not probe,
            protocol_only=probe,
            check_target=check_target,
        )
    except handoff.DfuHandoffTimeout as exc:
        raise handoff.DfuHandoffTimeout(
            str(exc) + usb_guidance.dfu_help(Path(__file__).resolve().parents[1])
        ) from exc
    if probe:
        return result
    _check_location(serial, location)


def probe_protocol():
    """Read-only readiness check. The writer repeats compatibility on its own handle."""
    if sys.platform != "win32":
        raise ValueError("Live A7 deployment requires Windows")
    _protocol_programmer()
    target = _protocol_target()
    protocol = _protocol_handoff(target, probe=True)
    return {"serial": target[0], "protocol": protocol}


def check_protocol_programmer():
    exe = _protocol_programmer()
    help_text = vendor.run_cube(exe, "--help")
    if not re.search(r"STM32CubeProgrammer v2\.22\.0\b", help_text):
        raise ValueError("CubeProgrammer did not report the expected version")


def check_protocol_target(serial):
    if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
        raise ValueError("Crabit CDC identity is unavailable")
    _protocol_target(serial)


def _protocol_enrollment(serial, location):
    """Enrollment-shaped identity for the protocol handoff; no layout pin.

    A7 protocol 1 is compiled only into the A7 application and it answered
    from the live device, so the writer does not claim to recognise a pinned
    installed resident or identity page. The programmer digest, USB location
    and every write readback still apply; only the layout pin is skipped.
    """
    return Enrollment(SCHEMA_VERSION, serial, location, "", "", PROTOCOL_1_PROGRAMMER, CHIP_ID)


def execute(*, enrollment=None, payload, payload_sha256, programmer, output, protocol_serial=None):
    """Update one A7 watch via protocol CDC handoff or enrolled ROM DFU.

    ``output`` is a new JSONL receipt path. On success the returned dictionary
    contains that path (``receipt``), the selected ``serial``, and the
    application CDC ``port`` observed for the same serial. Any failure records
    a stopped receipt stage and re-raises; GO is never sent after a failure and
    no command is retried.
    """
    auto = protocol_serial is not None
    if auto:
        if (
            enrollment is not None
            or programmer is not None
            or not _SERIAL.fullmatch(protocol_serial)
        ):
            raise ValueError("Invalid protocol-based A7 write options")
    else:
        _validate_enrollment(enrollment)
    _check_payload(payload, payload_sha256)
    if sys.platform != "win32":
        raise ValueError("Live A7 deployment requires Windows")
    if not auto:
        exe = _resolve_programmer(programmer, enrollment.programmer_sha256)
    output = Path(output)

    with output.open("x", encoding="ascii") as stream:
        writes_attempted = 0

        def receipt(stage, **fields):
            vendor.write_receipt(stream, stage, **fields)

        def invoke(*args):
            nonlocal writes_attempted
            kind = _command_kind(args)
            _check_location(enrollment.serial, enrollment.location)
            vendor.require_rom_dfu_only(enrollment.serial)
            _check_programmer(exe, enrollment.programmer_sha256)
            listing = vendor.run_cube(exe, "-l", "usb")
            index = vendor.dfu_index(listing, enrollment.serial)
            _check_location(enrollment.serial, enrollment.location)
            vendor.require_rom_dfu_only(enrollment.serial)
            _check_programmer(exe, enrollment.programmer_sha256)
            if kind in ("erase", "download"):
                writes_attempted += 1
            receipt("command_pending", args=list(args), writes_attempted=writes_attempted)
            output_text = vendor.run_cube(
                exe,
                "-vb",
                "3",
                "-c",
                f"port={index}",
                f"sn={enrollment.serial}",
                *args,
            )
            _check_output(kind, output_text)
            receipt(
                "command_returned",
                args=list(args),
                output=output_text,
                writes_attempted=writes_attempted,
            )
            return output_text

        try:
            if auto:
                exe = _protocol_programmer()
                target = _protocol_target(protocol_serial)
                enrollment = _protocol_enrollment(target[0], target[2])
            receipt(
                "a7_deploy_started",
                schema_version=SCHEMA_VERSION,
                serial=enrollment.serial,
                location=enrollment.location,
                payload_sha256=payload_sha256,
                programmer_sha256=enrollment.programmer_sha256,
                writes_attempted=writes_attempted,
                **(
                    {"protocol": handoff.A7_UPDATE_PROTOCOL, "layout_proof": "a7-protocol"}
                    if auto
                    else {}
                ),
            )
            if auto:
                receipt("cdc_handoff_started", serial=enrollment.serial, writes_attempted=0)
                _protocol_handoff(target, probe=False)
            _check_location(enrollment.serial, enrollment.location)
            device = vendor.require_rom_dfu_only(enrollment.serial)
            receipt("rom_dfu_matched", device=device, writes_attempted=writes_attempted)
            try:
                _prepare_rom(enrollment.serial, receipt)
            except WinUsbInterfaceAbsent as exc:
                raise type(exc)(
                    str(exc) + usb_guidance.dfu_help(Path(__file__).resolve().parents[1])
                ) from exc
            _check_location(enrollment.serial, enrollment.location)
            with tempfile.TemporaryDirectory(prefix="crabit-a7-deploy-") as staging:
                result = cube.recover(
                    invoke,
                    Path(staging),
                    payload=payload,
                    payload_sha256=payload_sha256,
                    device=gate.Device(enrollment.serial, enrollment.chip_id, uuid.uuid4().hex),
                    enrollment=gate.Enrollment(
                        enrollment.serial,
                        enrollment.chip_id,
                        gate.Layout.A7,
                        enrollment.resident_sha256,
                        enrollment.identity_sha256,
                    ),
                    verify_layout=not auto,
                )
            receipt(
                "cube_recovery_readback_matched",
                writes_attempted=writes_attempted,
                **result,
            )
            receipt("go_pending", writes_attempted=writes_attempted)
            invoke("-g", "0x08000000")
            receipt("go_confirmed", writes_attempted=writes_attempted)
            port = vendor.wait_for_app(enrollment.serial)
            receipt(
                "application_cdc_returned",
                serial=enrollment.serial,
                port=port,
                writes_attempted=writes_attempted,
            )
            return {
                "schema_version": SCHEMA_VERSION,
                "status": "application_cdc_returned",
                "serial": enrollment.serial,
                "port": port,
                "receipt": str(output),
                "programmer": str(exe),
                "app_sha256": payload_sha256,
                "commit_page_sha256": result["commit_page_sha256"],
                "store_sha256": result["store_sha256"],
                "settings_sha256": result["settings_sha256"],
                "writes_attempted": writes_attempted,
                **({"protocol": handoff.A7_UPDATE_PROTOCOL} if auto else {}),
            }
        except (Exception, KeyboardInterrupt) as exc:
            try:
                receipt(
                    "a7_deploy_stopped",
                    error=str(exc) or type(exc).__name__,
                    writes_attempted=writes_attempted,
                )
            except OSError as receipt_error:
                print(
                    f"Could not finish receipt: {receipt_error}. "
                    "Inspect the last persisted stage.",
                    file=sys.stderr,
                )
            raise
