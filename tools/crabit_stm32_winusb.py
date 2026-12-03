"""Standalone read-only ROM evidence. No CLI or deployment integration."""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import re
import struct
import time
import uuid

from . import crabit_stm32_dfu_readonly as dfu
from . import crabit_stm32_layout_gate as gate


@dataclass(frozen=True)
class Slice:
    address: int
    length: int
    sha256: str


@dataclass(frozen=True)
class Inspection:
    """Local report, not an attestation or a write authorization.

    ``simulated`` records explicit transport injection; a serialized report
    alone cannot prove its provenance. ``device.chip_id`` is inventory data.
    """

    layout: gate.Layout
    device: gate.Device
    slices: tuple[Slice, ...]
    simulated: bool


@dataclass(frozen=True)
class BaselineDescriptor:
    """Descriptor observations, not the independently supplied Stage R pin."""

    serial: str
    vid: int
    pid: int
    bcd_device: int
    ep0_max_packet_size: int
    descriptor_configuration: int
    interface: int
    active_alternate: int
    class_code: int
    subclass: int
    protocol: int
    alt_name: str
    transfer_size: int
    dfu_version: int
    detach_timeout_ms: int


@dataclass(frozen=True)
class BaselineObservation:
    """Bytes returned by one ROM session, not proof of physical layout or identity."""

    descriptor: BaselineDescriptor
    matched_prefix: Slice
    slices: tuple[Slice, ...]
    simulated: bool
    status: str = "baseline_observation_only"


@dataclass(frozen=True)
class RomErrorObservation:
    """Status of an already observed dfuERROR; no Flash access or recovery."""

    descriptor: BaselineDescriptor
    initial_state: int
    status_code: int
    poll_timeout_ms: int
    status_string_index: int
    simulated: bool


def _exact(raw, size, label):
    if type(raw) is not bytes or len(raw) != size:
        raise ValueError(f"invalid length for {label}")
    return raw


def _alternates(config):
    alternates = {}
    functional = []
    pos = 9
    while pos < len(config):
        size = config[pos]
        if size < 2 or pos + size > len(config):
            raise ValueError("invalid USB subdescriptor length")
        item = config[pos : pos + size]
        if item[1] == 4:
            if (
                size != 9
                or item[2] != 0
                or item[4] != 0
                or tuple(item[5:8]) != (dfu.DFU_CLASS, dfu.DFU_SUBCLASS, dfu.DFU_PROTOCOL)
                or item[3] in alternates
            ):
                raise ValueError("unexpected DFU interface descriptor")
            alternates[item[3]] = item[8]
        elif item[1] == 0x21:
            # USB DFU 1.1 §4.2 defines one functional descriptor for the
            # interface, including its alternate settings, not one per alt.
            if size != 9 or 0 not in alternates or item[2] & 0x03 != 0x03 or item[2] & 0xF0:
                raise ValueError("DFU functional descriptor must support UPLOAD and DNLOAD")
            functional.append(struct.unpack_from("<HHH", item, 3))
        else:
            raise ValueError("unexpected descriptor on sole DFU interface")
        pos += size
    if len(functional) != 1 or not alternates.get(0):
        raise ValueError("ambiguous or missing DFU descriptors")
    return alternates[0], functional[0]


class _Handle:
    def __init__(self, native, handles, *, chip_id, interface):
        self._native = native
        self._handles = handles
        self._generation = uuid.uuid4().hex
        self._interface = interface
        self._snapshot = self._capture(chip_id)
        self._chunks = iter(
            (addr, min(self._snapshot.transfer_size, end - addr))
            for start, end in gate.READ_RANGES
            for addr in range(start, end, self._snapshot.transfer_size)
        )
        self._next = next(self._chunks)
        self._upload = None

    def _descriptor(self, kind, index, language, length):
        return self._native.descriptor(self._handles, kind, index, language, length)

    def _capture(self, enrolled_chip):
        dev = _exact(self._descriptor(1, 0, 0, 18), 18, "device descriptor")
        vid, pid, bcd_device = struct.unpack_from("<HHH", dev, 8)
        if dev[:2] != b"\x12\x01" or dev[17] != 1 or not dev[16]:
            raise ValueError("unexpected device descriptor")
        if (vid, pid) != (dfu.VID, dfu.PID):
            raise ValueError("opened handle is not STM32 ROM DFU")
        self._ep0_max_packet_size = dev[7]
        # WinUsb_GetDescriptor need not return a partial configuration when
        # the buffer is too small. Fetch it once within a fixed cap.
        config = self._descriptor(2, 0, 0, 1024)
        if (
            type(config) is not bytes
            or not 27 <= len(config) <= 1024
            or config[:2] != b"\x09\x02"
            or int.from_bytes(config[2:4], "little") != len(config)
            or config[4] != 1
        ):
            raise ValueError("unexpected configuration header")
        alt_index, (detach_ms, transfer, version) = _alternates(config)
        if not 8 <= transfer <= 2048 or transfer % 8:
            raise ValueError("unexpected DFU transfer size")
        # The sole interface is 0; WinUsb_Initialize binds its default
        # interface handle. WinUSB, not wIndex, selects the recipient.
        alternate = self._native.active_alternate(self._handles)
        if type(alternate) is not int or alternate != 0:
            raise ValueError("internal Flash alternate is not active; no alternate change allowed")
        languages = self._string_bytes(0, 0)
        if b"\x09\x04" not in (languages[i : i + 2] for i in range(0, len(languages), 2)):
            raise ValueError("DFU descriptors do not advertise the supported string language")
        serial = self._string_bytes(dev[16], 0x0409).decode("utf-16-le")
        alt_name = self._string_bytes(alt_index, 0x0409).decode("utf-16-le")
        return dfu.Snapshot(
            generation=self._generation,
            claimed=True,
            vid=vid,
            pid=pid,
            bcd_device=bcd_device,
            serial=serial,
            chip_id=enrolled_chip,  # Inventory label, not a USB silicon measurement.
            configuration=config[5],
            interface=0,
            alternate=alternate,
            class_code=dfu.DFU_CLASS,
            subclass=dfu.DFU_SUBCLASS,
            protocol=dfu.DFU_PROTOCOL,
            alt_name=alt_name,
            transfer_size=transfer,
            dfu_version=version,
            detach_timeout_ms=detach_ms,
        )

    def _string_bytes(self, index, language):
        raw = self._descriptor(3, index, language, 254)
        if type(raw) is not bytes or not 4 <= len(raw) <= 254 or len(raw) % 2:
            raise ValueError("invalid DFU string descriptor length")
        if raw[:2] != bytes((len(raw), 3)):
            raise ValueError("invalid DFU string descriptor header")
        return raw[2:]

    def generation(self):
        # A stale OS handle is never substituted. Unplug errors from that
        # handle terminate the inspection; a fresh open gets a distinct token.
        return self._generation

    def snapshot(self):
        return self._snapshot

    def control_in(self, bm, request, value, index, length):
        if bm != dfu.BM_CLASS_IN or index != self._interface:
            raise ValueError("IN request left the pinned interface")
        if (request, value, length) == (dfu.DFU_GETSTATE, 0, 1):
            pass
        elif (request, value, length) == (dfu.DFU_GETSTATUS, 0, 6) and self._upload:
            pass
        elif request == dfu.DFU_UPLOAD and value == 2 and length == self._upload:
            self._upload = None
        else:
            raise ValueError("IN request outside the bounded inspection")
        return self._native.transfer(self._handles, bm, request, value, index, length)

    def control_out(self, bm, request, value, index, data):
        if bm != dfu.BM_CLASS_OUT or index != self._interface or value != 0:
            raise ValueError("OUT request left the pinned interface")
        if request == dfu.DFU_DNLOAD and self._next and self._upload is None:
            address, count = self._next
            if data != struct.pack("<BI", dfu.DFU_SET_ADDRESS, address):
                raise ValueError("only the next exact volatile Flash pointer is allowed")
            self._next = next(self._chunks, None)
            self._upload = count
        elif request != dfu.DFU_ABORT or data != b"":
            raise ValueError("OUT request outside the bounded inspection")
        actual = self._native.transfer(self._handles, bm, request, value, index, data)
        if type(actual) is not int or actual != len(data):
            raise OSError("short WinUSB control OUT")


@contextmanager
def _open_rom(serial, interface_guid, native, *, appearance_timeout=0):
    from ._crabit_winusb_native import NativeWinUsb, WinUsbInterfaceAbsent

    if type(interface_guid) is not str or not re.fullmatch(
        r"\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}", interface_guid
    ):
        raise ValueError("expected the registered WinUSB device-interface GUID")
    if native is None:
        native = NativeWinUsb()
    instance = rf"USB\VID_{dfu.VID:04X}&PID_{dfu.PID:04X}\{serial}"
    deadline = time.monotonic() + appearance_timeout
    while True:
        try:
            path = native.find_path(interface_guid, instance)
            break
        except WinUsbInterfaceAbsent as exc:
            if not appearance_timeout:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WinUsbInterfaceAbsent(
                    f"WinUSB interface did not appear within {appearance_timeout:g}s for {instance!r}"
                ) from exc
            time.sleep(min(0.2, remaining))
    handles = native.open(path)
    try:
        yield native, handles
    except BaseException as exc:
        try:
            native.close(handles)
        except Exception as close_error:
            exc.add_note(f"WinUSB handle release also failed: {close_error}")
        raise
    native.close(handles)  # Fail closed: no receipt if teardown did not complete.


def _digest_slices(reads):
    return tuple(
        Slice(read.address, len(read.data), hashlib.sha256(read.data).hexdigest()) for read in reads
    )


def inspect_installed(pin, enrollment, *, interface_guid, _native=None):
    """Inspect an already present authorized ROM target with independent pins.

    ``_native`` is a test injection only. This never changes device mode,
    transfers Flash data OUT, or returns a handle usable by a writer.
    """
    dfu._validate_pin(pin)
    if (
        type(enrollment) is not gate.Enrollment
        or (enrollment.serial, enrollment.chip_id) != (pin.serial, pin.chip_id)
        or not isinstance(enrollment.layout, gate.Layout)
        or any(
            type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest)
            for digest in (enrollment.resident_sha256, enrollment.identity_sha256)
        )
        or pin.interface != 0
    ):
        raise ValueError("independent ROM layout enrollment and interface 0 are required")
    with _open_rom(pin.serial, interface_guid, _native) as (native, handles):
        handle = _Handle(native, handles, chip_id=pin.chip_id, interface=pin.interface)
        reader = dfu.DfuSeReader(handle, pin)
        reads = reader.read_installed()
        layout = gate.identify(enrollment, reader.device, reads)
        return Inspection(layout, reader.device, _digest_slices(reads), _native is not None)


class _BaselineHandle(_Handle):
    """Refuse a mismatched resident prefix or repeated base block on upload."""

    def __init__(self, native, handles, prefix):
        super().__init__(native, handles, chip_id=dfu.CHIP_ID, interface=0)
        self._prefix = prefix
        self._base_block = None

    def control_in(self, bm, request, value, index, length):
        raw = super().control_in(bm, request, value, index, length)
        if request != dfu.DFU_UPLOAD or type(raw) is not bytes or len(raw) != length:
            return raw
        if self._base_block is None:
            if hashlib.sha256(raw[: self._prefix.length]).hexdigest() != self._prefix.sha256:
                raise ValueError("USB upload does not match the independent resident prefix")
            self._base_block = raw
        elif raw == self._base_block:
            raise ValueError("suspected ROM pointer alias: UPLOAD repeats the complete base block")
        return raw


def _observation_profile(handle, serial):
    snapshot = handle.snapshot()
    if (
        snapshot.configuration != 1
        or handle._ep0_max_packet_size not in (8, 16, 32, 64)
        or snapshot.transfer_size != gate.PAGE
        or not re.fullmatch(r"@Internal Flash {0,4}/0x08000000/0?128\*0{0,3}2Kg", snapshot.alt_name)
    ):
        raise ValueError(
            "unexpected STM32L432 ROM Flash geometry: "
            f"config={snapshot.configuration}, EP0={handle._ep0_max_packet_size}, "
            f"transfer={snapshot.transfer_size}, alternate name={snapshot.alt_name!r}"
        )
    pin = dfu.Pin(
        serial=serial,
        chip_id=dfu.CHIP_ID,
        bcd_device=snapshot.bcd_device,
        configuration=1,
        interface=0,
        alt_name=snapshot.alt_name,
        transfer_size=gate.PAGE,
        detach_timeout_ms=snapshot.detach_timeout_ms,
    )
    descriptor = BaselineDescriptor(
        serial=snapshot.serial,
        vid=snapshot.vid,
        pid=snapshot.pid,
        bcd_device=snapshot.bcd_device,
        ep0_max_packet_size=handle._ep0_max_packet_size,
        descriptor_configuration=snapshot.configuration,
        interface=snapshot.interface,
        active_alternate=snapshot.alternate,
        class_code=snapshot.class_code,
        subclass=snapshot.subclass,
        protocol=snapshot.protocol,
        alt_name=snapshot.alt_name,
        transfer_size=snapshot.transfer_size,
        dfu_version=snapshot.dfu_version,
        detach_timeout_ms=snapshot.detach_timeout_ms,
    )
    return pin, descriptor


def _observation_serial(serial):
    if type(serial) is not str or not re.fullmatch("[0-9A-F]{12}", serial):
        raise ValueError("expected the exact 12-digit ROM serial")


def observe_rom_error(serial, *, interface_guid, _native):
    """Test-only probe for a future separately approved ROM diagnostic.

    Explicit mock injection is required; this is not wired to SDK or deploy.
    DFU 1.1 Appendix A.2.11 permits GETSTATUS without transition only in
    the state checked here. Never clear status or issue an OUT request.
    """
    from ._crabit_winusb_native import NativeWinUsb

    if _native is None or isinstance(_native, NativeWinUsb):
        raise ValueError("ROM error observation currently requires a test transport")
    _observation_serial(serial)
    with _open_rom(serial, interface_guid, _native) as (native, handles):
        handle = _Handle(native, handles, chip_id=dfu.CHIP_ID, interface=0)
        pin, descriptor = _observation_profile(handle, serial)
        dfu._validate_pin(pin)
        dfu._validate_snapshot(handle.snapshot(), pin)
        state = _exact(handle.control_in(dfu.BM_CLASS_IN, dfu.DFU_GETSTATE, 0, 0, 1), 1, "state")
        if state != bytes((dfu.DFU_ERROR,)):
            raise ValueError(f"ROM diagnostic stopped at state {state[0]}; no GETSTATUS")
        # Separate from _Handle: the ordinary reader may call GETSTATUS
        # only after dispatching its own address command. This path sends
        # only the one fixed IN request on the same exclusive handle.
        raw = native.transfer(handles, dfu.BM_CLASS_IN, dfu.DFU_GETSTATUS, 0, 0, 6)
        status = _exact(raw, 6, "error status")
        if status[4] != dfu.DFU_ERROR or not 1 <= status[0] <= 0x0F:
            raise ValueError("unexpected DFU error response")
        return RomErrorObservation(
            descriptor, state[0], status[0], int.from_bytes(status[1:4], "little"), status[5], True
        )


def collect_baseline(serial, resident_prefix, *, interface_guid, _native=None):
    """One bounded observation on an already-enumerated STM32L432 ROM.

    The serial, registered interface GUID and independently verified base
    prefix must be pinned by the operator before opening the device, from
    independent evidence of the authorized v1 install. This library cannot
    verify the provenance of caller-supplied inputs. Live descriptor fields
    are qualified against the fixed ROM protocol/geometry before any DFU
    request, then captured, not treated as independent enrollment. This does
    not invoke the installed-layout gate or return a write or Stage R receipt.
    """
    _observation_serial(serial)
    if (
        type(resident_prefix) is not Slice
        or type(resident_prefix.address) is not int
        or resident_prefix.address != gate.BASE
        or type(resident_prefix.length) is not int
        or not 1024 <= resident_prefix.length <= gate.PAGE
        or type(resident_prefix.sha256) is not str
        or not re.fullmatch("[0-9a-f]{64}", resident_prefix.sha256)
    ):
        raise ValueError("expected an independently verified resident base prefix")
    with _open_rom(serial, interface_guid, _native) as (native, handles):
        handle = _BaselineHandle(native, handles, resident_prefix)
        pin, descriptor = _observation_profile(handle, serial)
        reads = dfu.DfuSeReader(handle, pin).read_installed()
        return BaselineObservation(
            descriptor, resident_prefix, _digest_slices(reads), _native is not None
        )
