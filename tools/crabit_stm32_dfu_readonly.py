"""Read-only DfuSe ROM reads for the installed-layout gate.

No device is opened here. The caller supplies one already-open, exclusively
claimed USB handle plus a pin captured from the selected watch. Only the two
exact ``gate.READ_RANGES`` are requested. Nothing is erased, programmed,
manifested, started, reset, retried or reopened.

Safety contract
---------------
* The first request is ``GETSTATE``, never ``GETSTATUS``. A pending DNLOAD from
  an earlier writer could be executed by ``GETSTATUS``. Only ``dfuIDLE`` is
  accepted; any other starting state stops before a status read, OUT request
  or cleanup.
* ``GETSTATUS`` is only used to settle this adapter's own volatile five-byte
  ``SET_ADDRESS`` (DNLOAD block 0, command 0x21). Return to ``dfuIDLE`` via
  ``ABORT`` and ``GETSTATE`` before ``UPLOAD``, and again after a complete
  ``UPLOAD`` before issuing another ``SET_ADDRESS``. Unexpected states stop.
* ``generation()`` is sampled before and after every request. A changed
  generation poisons the session. The adapter never enumerates or reopens to
  prove identity; the pin is the only descriptor evidence.
* The caller guarantees exclusive ownership of the claimed handle. This module
  can detect a replaced handle, not a second concurrent user of the same one.
* The first failure is terminal. Every later public call raises and no further
  request is issued.
"""

from dataclasses import dataclass
import re
import time

from . import crabit_stm32_layout_gate as gate


VID = 0x0483
PID = 0xDF11
CHIP_ID = "0x435"
DFU_VERSION = 0x011A
DFU_ALTERNATE = 0
DFU_CLASS = 0xFE
DFU_SUBCLASS = 0x01
DFU_PROTOCOL = 0x02

BM_CLASS_IN = 0xA1
BM_CLASS_OUT = 0x21
DFU_DNLOAD = 0x01
DFU_UPLOAD = 0x02
DFU_GETSTATUS = 0x03
DFU_GETSTATE = 0x05
DFU_ABORT = 0x06

DFU_COMMAND_BLOCK = 0
DFU_UPLOAD_BLOCK = 2
DFU_SET_ADDRESS = 0x21

DFU_APP_IDLE = 0
DFU_APP_DETACH = 1
DFU_IDLE = 2
DFU_DNLOAD_SYNC = 3
DFU_DNBUSY = 4
DFU_DNLOAD_IDLE = 5
DFU_MANIFEST_SYNC = 6
DFU_MANIFEST = 7
DFU_MANIFEST_WAIT_RESET = 8
DFU_UPLOAD_IDLE = 9
DFU_ERROR = 10

MAX_STATUS_OBSERVATIONS = 16
MAX_SESSION_OBSERVATIONS = 256
MAX_DWELL_MS = 5000
FLASH_BYTES = 0x40000
_TRANSFER_MAX = 2048

_SERIAL = re.compile(r"[0-9A-F]{12}")
_CHIP = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,31}")
_ALT_NAME = re.compile(
    r"@[ -~]{0,120}/0x08000000/0?[0-9]{1,3}\*[0-9A-Za-z]+(?:,0?[0-9]{1,3}\*[0-9A-Za-z]+)*"
)


class DfuSeError(RuntimeError):
    """The read-only session stopped; no request follows the first failure."""


@dataclass(frozen=True)
class Pin:
    """Maintainer-supplied identity of the selected watch.

    ``alt_name`` is the DfuSe internal-Flash layout string captured from the
    functional/interface descriptor. ``a7-offline-pair.md`` requires trusted
    enrollment outside this adapter.
    """

    serial: str
    # Pinned provider claim (for example the canonical STM32L432 device ID
    # ``0x435`` or a maintainer inventory label). USB DFU descriptors do not
    # carry the silicon device ID, so this label is trusted only because it is
    # pinned and rechecked against the handle snapshot.
    chip_id: str
    bcd_device: int
    configuration: int
    interface: int
    alt_name: str
    transfer_size: int
    detach_timeout_ms: int


@dataclass(frozen=True)
class Snapshot:
    """Descriptors of the already-open handle, captured without reenumeration."""

    generation: str | int
    claimed: bool
    vid: int
    pid: int
    bcd_device: int
    serial: str
    chip_id: str
    configuration: int
    interface: int
    alternate: int
    class_code: int
    subclass: int
    protocol: int
    alt_name: str
    transfer_size: int
    dfu_version: int
    detach_timeout_ms: int


@dataclass(frozen=True)
class Status:
    """One bounded GETSTATUS observation, including its declared dwell."""

    status: int
    poll_ms: int
    state: int
    i_string: int


def _is_int(value):
    return type(value) is int


def _valid_generation(value):
    return type(value) is int or (type(value) is str and bool(value))


def _need_range(name, value, low, high):
    if not _is_int(value) or not low <= value <= high:
        raise ValueError(f"invalid DFU pin: {name} is outside {low}..{high}")


def _validate_pin(pin):
    if type(pin) is not Pin:
        raise ValueError("invalid DFU pin: expected a Pin")
    if type(pin.serial) is not str or not _SERIAL.fullmatch(pin.serial):
        raise ValueError("invalid DFU pin: serial must be 12 uppercase hex digits")
    if type(pin.chip_id) is not str or not _CHIP.fullmatch(pin.chip_id):
        raise ValueError("invalid DFU pin: chip must be a short printable identity")
    _need_range("bcd_device", pin.bcd_device, 1, 0xFFFF)
    _need_range("configuration", pin.configuration, 1, 0xFF)
    _need_range("interface", pin.interface, 0, 0xFF)
    if type(pin.alt_name) is not str or not _ALT_NAME.fullmatch(pin.alt_name):
        raise ValueError("invalid DFU pin: alternate name is not a DfuSe flash layout")
    _need_range("transfer_size", pin.transfer_size, 8, _TRANSFER_MAX)
    if pin.transfer_size % 8:
        raise ValueError("invalid DFU pin: transfer_size must be a multiple of 8")
    _need_range("detach_timeout_ms", pin.detach_timeout_ms, 0, 0xFFFF)


def _validate_snapshot(snapshot, pin):
    if type(snapshot) is not Snapshot:
        raise ValueError("USB handle did not return a pinned descriptor snapshot")
    if snapshot.claimed is not True:
        raise ValueError("USB handle does not report a claimed interface")
    if not _valid_generation(snapshot.generation):
        raise ValueError("USB handle generation is not a non-empty scalar")
    for name, value, expected in (
        ("VID", snapshot.vid, VID),
        ("PID", snapshot.pid, PID),
        ("bcdDevice", snapshot.bcd_device, pin.bcd_device),
        ("configuration", snapshot.configuration, pin.configuration),
        ("interface", snapshot.interface, pin.interface),
        ("alternate setting", snapshot.alternate, DFU_ALTERNATE),
        ("class", snapshot.class_code, DFU_CLASS),
        ("subclass", snapshot.subclass, DFU_SUBCLASS),
        ("protocol", snapshot.protocol, DFU_PROTOCOL),
        ("transfer size", snapshot.transfer_size, pin.transfer_size),
        ("DFU version", snapshot.dfu_version, DFU_VERSION),
        ("detach timeout", snapshot.detach_timeout_ms, pin.detach_timeout_ms),
    ):
        if not _is_int(value) or value != expected:
            raise ValueError(f"USB descriptor {name} does not match the pinned target")
    for name, value, expected in (
        ("serial", snapshot.serial, pin.serial),
        ("chip", snapshot.chip_id, pin.chip_id),
        ("alternate name", snapshot.alt_name, pin.alt_name),
    ):
        if type(value) is not str or value != expected:
            raise ValueError(f"USB descriptor {name} does not match the pinned target")


def _default_sleep(poll_ms):
    time.sleep(poll_ms / 1000)


class DfuSeReader:
    """Issue only read-only DfuSe requests through one injected handle.

    The handle provides ``snapshot()``, ``generation()``,
    ``control_in(bmRequestType, bRequest, wValue, wIndex, wLength)`` and
    ``control_out(bmRequestType, bRequest, wValue, wIndex, data)``. Control
    methods return bytes (IN) or None (OUT) and raise on failure. Neither method
    may retry, reconnect or clear a stall on its own. ``snapshot()`` returns
    descriptors cached from the already-claimed handle and must not enumerate
    or reopen. The optional ``sleep`` callable receives the exact declared poll
    dwell in milliseconds.
    """

    def __init__(self, handle, pin, *, sleep=None):
        _validate_pin(pin)
        for name in ("snapshot", "generation", "control_in", "control_out"):
            if not callable(getattr(handle, name, None)):
                raise ValueError(f"USB handle does not provide {name}()")
        self._sleep = sleep or _default_sleep
        if not callable(self._sleep):
            raise ValueError("sleep must be callable")
        snapshot = handle.snapshot()
        _validate_snapshot(snapshot, pin)
        try:
            generation = handle.generation()
        except Exception as exc:
            raise ValueError("USB handle generation is unavailable") from exc
        if not _valid_generation(generation):
            raise ValueError("USB handle generation is not a non-empty scalar")
        if generation != snapshot.generation:
            raise ValueError("USB handle generation changed before the pinned snapshot")
        self._handle = handle
        self._pin = pin
        self._generation = generation
        self._device = gate.Device(pin.serial, pin.chip_id, f"{pin.serial}:{generation}")
        self._observations = []
        self._failure = None
        self._status_window = False
        self._address_ready = False

    @property
    def poisoned(self):
        return self._failure is not None

    @property
    def failure(self):
        return self._failure

    @property
    def observations(self):
        return tuple(self._observations)

    @property
    def device(self):
        return self._device

    def read_installed(self):
        """Read exactly the resident pages and identity page from ``gate``."""
        self._require_live()
        try:
            self._check_generation()
            state = self._get_state()
            if state != DFU_IDLE:
                self._poison(f"starting DFU state {state} is not dfuIDLE; only GETSTATE was issued")
            reads = tuple(
                gate.Read(self._device, start, self._read_range(start, end))
                for start, end in gate.READ_RANGES
            )
            self._check_generation()
            return reads
        except DfuSeError:
            raise
        except Exception as exc:
            self._poison(f"unexpected {type(exc).__name__} while reading")

    def _read_range(self, start, end):
        if not _is_int(start) or not _is_int(end) or (start, end) not in gate.READ_RANGES:
            self._poison("read is not one of the exact installed-layout ranges")
        data = bytearray()
        while len(data) < end - start:
            address = start + len(data)
            count = min(self._pin.transfer_size, end - start - len(data))
            self._set_address(address)
            data.extend(self._upload(count))
            self._abort_to_idle()
        return bytes(data)

    def _set_address(self, address):
        if (
            not _is_int(address)
            or address % 8
            or not gate.BASE <= address < gate.BASE + FLASH_BYTES
        ):
            self._poison("SET_ADDRESS is outside the pinned ROM window")
        self._status_window = True
        self._address_ready = False
        self._out(
            DFU_DNLOAD,
            DFU_COMMAND_BLOCK,
            bytes((DFU_SET_ADDRESS,)) + address.to_bytes(4, "little"),
        )
        self._await_dnload_idle()
        self._abort_to_idle()
        self._address_ready = True

    def _await_dnload_idle(self):
        for remaining in range(MAX_STATUS_OBSERVATIONS, 0, -1):
            observation = self._get_status()
            if observation.status != 0:
                self._status_window = False
                self._poison(
                    f"SET_ADDRESS reported status 0x{observation.status:02X} "
                    f"in state {observation.state}"
                )
            if observation.state == DFU_DNLOAD_IDLE:
                self._status_window = False
                self._pause(observation.poll_ms)
                return
            if observation.state == DFU_DNBUSY:
                if remaining == 1:
                    break
                self._pause(observation.poll_ms)
                continue
            self._status_window = False
            self._poison(f"unexpected DFU state {observation.state} after SET_ADDRESS")
        self._status_window = False
        self._poison(
            "SET_ADDRESS did not settle within " f"{MAX_STATUS_OBSERVATIONS} status observations"
        )

    def _upload(self, count):
        if not _is_int(count) or not 8 <= count <= self._pin.transfer_size:
            self._poison("UPLOAD length is outside the pinned transfer size")
        if not self._address_ready:
            self._poison("UPLOAD requested without this adapter's SET_ADDRESS")
        self._address_ready = False
        self._status_window = False
        data = self._in(DFU_UPLOAD, DFU_UPLOAD_BLOCK, count)
        if len(data) != count:
            self._poison(f"short UPLOAD response: {len(data)} of {count} bytes")
        return data

    def _abort_to_idle(self):
        self._abort()
        state = self._get_state()
        if state != DFU_IDLE:
            self._poison(f"ABORT left DFU state {state}, not dfuIDLE")

    def _abort(self):
        self._status_window = False
        self._address_ready = False
        self._out(DFU_ABORT, 0, b"")

    def _get_state(self):
        raw = self._in(DFU_GETSTATE, 0, 1)
        if len(raw) != 1:
            self._poison(f"GETSTATE returned {len(raw)} bytes, expected 1")
        state = raw[0]
        if state > DFU_ERROR:
            self._poison(f"GETSTATE returned unknown DFU state {state}")
        return state

    def _get_status(self):
        if not self._status_window:
            self._poison("GETSTATUS outside this adapter's own SET_ADDRESS")
        if len(self._observations) >= MAX_SESSION_OBSERVATIONS:
            self._poison("status observation bound reached")
        raw = self._in(DFU_GETSTATUS, 0, 6)
        if len(raw) != 6:
            self._poison(f"GETSTATUS returned {len(raw)} bytes, expected 6")
        status = raw[0]
        poll_ms = int.from_bytes(raw[1:4], "little")
        state = raw[4]
        i_string = raw[5]
        if state > DFU_ERROR:
            self._poison(f"GETSTATUS returned unknown DFU state {state}")
        if poll_ms > MAX_DWELL_MS:
            self._poison(f"declared status dwell {poll_ms} ms exceeds the {MAX_DWELL_MS} ms bound")
        observation = Status(status, poll_ms, state, i_string)
        self._observations.append(observation)
        return observation

    def _pause(self, poll_ms):
        if not _is_int(poll_ms) or not 0 <= poll_ms <= MAX_DWELL_MS:
            self._poison("declared status dwell is outside the bound")
        if poll_ms:
            try:
                self._sleep(poll_ms)
            except Exception as exc:
                self._poison(f"declared status dwell failed ({type(exc).__name__})")

    def _in(self, request, value, length):
        self._require_live()
        self._check_generation()
        try:
            data = self._handle.control_in(BM_CLASS_IN, request, value, self._pin.interface, length)
        except Exception as exc:
            self._poison(f"control IN 0x{request:02X} failed ({type(exc).__name__})")
        self._check_generation()
        if type(data) is not bytes:
            self._poison(f"control IN 0x{request:02X} returned a non-bytes payload")
        return data

    def _out(self, request, value, data):
        self._require_live()
        self._check_generation()
        try:
            result = self._handle.control_out(
                BM_CLASS_OUT, request, value, self._pin.interface, data
            )
        except Exception as exc:
            self._poison(f"control OUT 0x{request:02X} failed ({type(exc).__name__})")
        self._check_generation()
        if result is not None:
            self._poison(f"control OUT 0x{request:02X} returned a non-None value")

    def _generation_now(self):
        try:
            value = self._handle.generation()
        except Exception as exc:
            self._poison(f"handle generation is unavailable ({type(exc).__name__})")
        if not _valid_generation(value):
            self._poison("handle generation is not a non-empty scalar")
        return value

    def _check_generation(self):
        if self._generation_now() != self._generation:
            self._poison("USB handle generation changed; the pinned ROM session is gone")

    def _require_live(self):
        if self._failure is not None:
            raise DfuSeError(f"read-only DFU session is poisoned: {self._failure}")

    def _poison(self, reason):
        if self._failure is None:
            self._failure = str(reason)
        raise DfuSeError(f"read-only DFU stopped: {self._failure}")
