"""Minimal WinUSB host layer for one exact, present device interface.

This module owns the ctypes ABI only. The caller supplies an interface GUID and
an exact PnP instance ID, then decides which descriptors to read and which
bounded control requests to issue. Nothing here enumerates at import time,
reconnects, retries, resets a pipe/device, selects an alternate setting or
changes the USB configuration.

Safety contract
---------------
* The constructor loads ``kernel32``, ``setupapi`` and ``winusb`` and binds
  prototypes. It does not enumerate devices or open any handle.
* :meth:`NativeWinUsb.find_path` uses SetupAPI with ``DIGCF_PRESENT`` and
  ``DIGCF_DEVICEINTERFACE``. It returns only an interface path whose device
  instance ID matches the requested ID exactly (case-insensitively, like
  Windows) and raises if zero or several interfaces match.
* :meth:`NativeWinUsb.open` opens the interface path with ``CreateFileW``,
  ``share=0`` and ``FILE_FLAG_OVERLAPPED``. WinUSB requires the overlapped file
  flag; the control transfers below still pass a null ``OVERLAPPED`` pointer so
  each request is synchronous.
* WinUSB documents a 5000 ms default timeout for the control endpoint.
  ``PIPE_TRANSFER_TIMEOUT`` supports bulk and interrupt pipes only and has no
  effect on endpoint 0, so this layer does not call ``WinUsb_SetPipePolicy`` and
  does not reject a device based on it.
* A failure during ``open`` frees every resource acquired so far. There is no
  reopen or reinitialize path.
* Only descriptor reads, the current-alternate query and caller-supplied
  bounded control transfers are exposed.
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from ctypes import wintypes

__all__ = [
    "DEFAULT_CONTROL_TIMEOUT_MS",
    "DEVICE_INTERFACE_DETAIL_CB_SIZE",
    "MAX_CONTROL_TRANSFER",
    "MAX_DESCRIPTOR_LENGTH",
    "NativeWinUsb",
    "NativeWinUsbError",
    "NativeWinUsbTimeout",
    "WINUSB_SETUP_PACKET_SIZE",
]

# WinUSB's documented default for control transfers. The driver owns this
# value; PIPE_TRANSFER_TIMEOUT is not applicable to endpoint 0.
DEFAULT_CONTROL_TIMEOUT_MS = 5000
MAX_DESCRIPTOR_LENGTH = 4096
MAX_CONTROL_TRANSFER = 4096

_DIGCF_PRESENT = 0x02
_DIGCF_DEVICEINTERFACE = 0x10
_OPEN_EXISTING = 3
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_ATTRIBUTE_NORMAL = 0x80
_FILE_FLAG_OVERLAPPED = 0x40000000

_ERROR_INSUFFICIENT_BUFFER = 122
_ERROR_NO_MORE_ITEMS = 259
_ERROR_SEM_TIMEOUT = 121
_ERROR_TIMEOUT = 1460

_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_POINTER_BYTES = ctypes.sizeof(ctypes.c_void_p)

# SP_DEVICE_INTERFACE_DETAIL_DATA_W is byte-packed on 32-bit Windows and
# 8-byte packed on 64-bit Windows. Its DevicePath member starts at offset 4 in
# both cases; only cbSize and the trailing padding differ.
DEVICE_INTERFACE_DETAIL_CB_SIZE = 8 if _POINTER_BYTES == 8 else 6
_DETAIL_PATH_OFFSET = 4


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("ClassGuid", _GUID),
        ("DevInst", wintypes.DWORD),
        ("Reserved", ctypes.c_size_t),
    ]


class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", _GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.c_size_t),
    ]


class _WINUSB_SETUP_PACKET(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("RequestType", ctypes.c_ubyte),
        ("Request", ctypes.c_ubyte),
        ("Value", ctypes.c_ushort),
        ("Index", ctypes.c_ushort),
        ("Length", ctypes.c_ushort),
    ]


WINUSB_SETUP_PACKET_SIZE = ctypes.sizeof(_WINUSB_SETUP_PACKET)
_PUCHAR = ctypes.POINTER(ctypes.c_ubyte)
Handles = tuple[int, int]


class NativeWinUsbError(OSError):
    """The native layer could not complete a bounded operation.

    This is an ``OSError`` so callers can handle absent, busy and failed native
    targets the same way as other host I/O failures.
    """

    def __init__(self, message: str, *, winerror: int | None = None) -> None:
        super().__init__(message)
        self.winerror = winerror


class WinUsbInterfaceAbsent(NativeWinUsbError):
    pass


class NativeWinUsbTimeout(NativeWinUsbError):
    """A bounded request exceeded the default control pipe timeout."""


def _win_error(operation: str, code: int | None = None) -> NativeWinUsbError:
    if code is None:
        code = ctypes.get_last_error()
    detail = ctypes.FormatError(code).strip() if code else "no Win32 error detail"
    message = f"{operation} failed ({code}): {detail}"
    if code in (_ERROR_SEM_TIMEOUT, _ERROR_TIMEOUT):
        return NativeWinUsbTimeout(message, winerror=code)
    return NativeWinUsbError(message, winerror=code)


def _raise_win_error(operation: str, code: int | None = None) -> None:
    raise _win_error(operation, code)


def _handle_is_invalid(handle: object) -> bool:
    return handle is None or handle == 0 or handle == -1 or handle == _INVALID_HANDLE_VALUE


def _bounded_int(name: str, value: object, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if not 0 <= value <= maximum:
        raise ValueError(f"{name} must be between 0 and {maximum}")
    return value


def _parse_guid(value: str) -> _GUID:
    if not isinstance(value, str):
        raise TypeError("interface_guid must be a string")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"interface_guid is not a GUID: {value!r}") from exc
    return _GUID.from_buffer_copy(parsed.bytes_le)


def _normalize_instance_id(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("instance_id must be a string")
    if not value or "\x00" in value:
        raise ValueError("instance_id must be a non-empty string without NUL characters")
    # Windows device instance IDs are case-insensitive; this is still an exact
    # identity match, not a prefix or substring match.
    return value.casefold()


def _unpack_handles(handles: object) -> Handles:
    if not isinstance(handles, (tuple, list)) or len(handles) != 2:
        raise TypeError("handles must be a (file_handle, usb_handle) pair")
    file_handle, usb_handle = handles
    if _handle_is_invalid(file_handle):
        raise ValueError("file handle is not a valid open handle")
    if _handle_is_invalid(usb_handle):
        raise ValueError("WinUSB handle is not a valid open handle")
    return int(file_handle), int(usb_handle)


class NativeWinUsb:
    """ctypes WinUSB binding with no implicit device lifecycle.

    Loading the libraries is the only constructor work. All device access is
    explicit through ``find_path``, ``open``, the read-only helpers and
    ``close``. The caller owns synchronization and must not share the returned
    handles with another opener.
    """

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise NativeWinUsbError("WinUSB is available only on Windows")

        self._kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        self._setupapi = ctypes.WinDLL("setupapi.dll", use_last_error=True)
        self._winusb = ctypes.WinDLL("winusb.dll", use_last_error=True)
        self._bind_prototypes()

    def _bind_prototypes(self) -> None:
        kernel32 = self._kernel32
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        setupapi = self._setupapi
        setupapi.SetupDiGetClassDevsW.argtypes = [
            ctypes.POINTER(_GUID),
            wintypes.LPCWSTR,
            wintypes.HWND,
            wintypes.DWORD,
        ]
        setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
        setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_SP_DEVINFO_DATA),
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
        ]
        setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
        setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_SP_DEVICE_INTERFACE_DATA),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(_SP_DEVINFO_DATA),
        ]
        setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
        setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_SP_DEVINFO_DATA),
            wintypes.LPWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
        setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
        setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

        winusb = self._winusb
        winusb.WinUsb_Initialize.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        winusb.WinUsb_Initialize.restype = wintypes.BOOL
        winusb.WinUsb_Free.argtypes = [wintypes.HANDLE]
        winusb.WinUsb_Free.restype = wintypes.BOOL
        winusb.WinUsb_GetDescriptor.argtypes = [
            wintypes.HANDLE,
            ctypes.c_ubyte,
            ctypes.c_ubyte,
            ctypes.c_ushort,
            _PUCHAR,
            wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG),
        ]
        winusb.WinUsb_GetDescriptor.restype = wintypes.BOOL
        winusb.WinUsb_GetCurrentAlternateSetting.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_ubyte),
        ]
        winusb.WinUsb_GetCurrentAlternateSetting.restype = wintypes.BOOL
        winusb.WinUsb_ControlTransfer.argtypes = [
            wintypes.HANDLE,
            _WINUSB_SETUP_PACKET,
            _PUCHAR,
            wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG),
            ctypes.c_void_p,
        ]
        winusb.WinUsb_ControlTransfer.restype = wintypes.BOOL

    def find_path(self, interface_guid: str, instance_id: str) -> str:
        """Return the single present interface path for an exact instance ID.

        The GUID selects the device interface class. ``instance_id`` must be
        the exact PnP device instance ID, compared case-insensitively as
        Windows does. Duplicate matches are rejected rather than guessed.
        """
        guid = _parse_guid(interface_guid)
        wanted = _normalize_instance_id(instance_id)
        flags = _DIGCF_PRESENT | _DIGCF_DEVICEINTERFACE
        device_set = self._setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, flags)
        if _handle_is_invalid(device_set):
            _raise_win_error("SetupDiGetClassDevsW")

        try:
            matches = self._matching_paths(device_set, guid, wanted)
        finally:
            if not self._setupapi.SetupDiDestroyDeviceInfoList(device_set):
                # Preserve the primary lookup failure if enumeration raised.
                if sys.exc_info()[0] is None:
                    _raise_win_error("SetupDiDestroyDeviceInfoList")

        if len(matches) > 1:
            details = "\n  ".join(matches)
            raise NativeWinUsbError(
                f"instance ID {instance_id!r} matches {len(matches)} present interfaces:"
                f"\n  {details}"
            )
        if not matches:
            raise WinUsbInterfaceAbsent(f"no present interface matches instance ID {instance_id!r}")
        return matches[0]

    def _matching_paths(self, device_set: int, guid: _GUID, wanted: str) -> list[str]:
        matches: list[str] = []
        index = 0
        while True:
            interface = _SP_DEVICE_INTERFACE_DATA()
            interface.cbSize = ctypes.sizeof(interface)
            if not self._setupapi.SetupDiEnumDeviceInterfaces(
                device_set,
                None,
                ctypes.byref(guid),
                index,
                ctypes.byref(interface),
            ):
                code = ctypes.get_last_error()
                if code == _ERROR_NO_MORE_ITEMS:
                    break
                _raise_win_error("SetupDiEnumDeviceInterfaces", code)
            index += 1

            path, device_info = self._interface_detail(device_set, interface)
            if self._instance_id(device_set, device_info).casefold() == wanted:
                matches.append(path)
        return matches

    def _interface_detail(
        self, device_set: int, interface: _SP_DEVICE_INTERFACE_DATA
    ) -> tuple[str, _SP_DEVINFO_DATA]:
        required = wintypes.DWORD(0)
        device_info = _SP_DEVINFO_DATA()
        device_info.cbSize = ctypes.sizeof(device_info)

        if self._setupapi.SetupDiGetDeviceInterfaceDetailW(
            device_set,
            ctypes.byref(interface),
            None,
            0,
            ctypes.byref(required),
            ctypes.byref(device_info),
        ):
            raise NativeWinUsbError(
                "SetupDiGetDeviceInterfaceDetailW succeeded without a detail buffer"
            )
        code = ctypes.get_last_error()
        if code != _ERROR_INSUFFICIENT_BUFFER:
            _raise_win_error("SetupDiGetDeviceInterfaceDetailW", code)
        if not DEVICE_INTERFACE_DETAIL_CB_SIZE <= required.value <= 65540:
            raise NativeWinUsbError("invalid SetupAPI device-interface detail buffer length")

        capacity = required.value
        buffer = ctypes.create_string_buffer(capacity)
        ctypes.c_uint32.from_buffer(buffer).value = DEVICE_INTERFACE_DETAIL_CB_SIZE
        if not self._setupapi.SetupDiGetDeviceInterfaceDetailW(
            device_set,
            ctypes.byref(interface),
            ctypes.cast(buffer, ctypes.c_void_p),
            capacity,
            ctypes.byref(required),
            ctypes.byref(device_info),
        ):
            _raise_win_error("SetupDiGetDeviceInterfaceDetailW")

        chars = (capacity - _DETAIL_PATH_OFFSET) // ctypes.sizeof(ctypes.c_wchar)
        text = ctypes.wstring_at(ctypes.addressof(buffer) + _DETAIL_PATH_OFFSET, chars)
        path, terminator, _ = text.partition("\0")
        if not path or not terminator:
            raise NativeWinUsbError("device interface detail contained no terminated path")
        return path, device_info

    def _instance_id(self, device_set: int, device_info: _SP_DEVINFO_DATA) -> str:
        required = wintypes.DWORD(0)
        if self._setupapi.SetupDiGetDeviceInstanceIdW(
            device_set,
            ctypes.byref(device_info),
            None,
            0,
            ctypes.byref(required),
        ):
            raise NativeWinUsbError(
                "SetupDiGetDeviceInstanceIdW succeeded without an instance buffer"
            )
        code = ctypes.get_last_error()
        if code != _ERROR_INSUFFICIENT_BUFFER:
            _raise_win_error("SetupDiGetDeviceInstanceIdW", code)
        if not 2 <= required.value <= 200:  # MAX_DEVICE_ID_LEN includes NUL.
            raise NativeWinUsbError("invalid SetupAPI device instance ID buffer length")

        buffer = ctypes.create_unicode_buffer(required.value)
        if not self._setupapi.SetupDiGetDeviceInstanceIdW(
            device_set,
            ctypes.byref(device_info),
            buffer,
            required.value,
            ctypes.byref(required),
        ):
            _raise_win_error("SetupDiGetDeviceInstanceIdW")
        return buffer.value

    def open(self, path: str) -> Handles:
        """Exclusively open one interface path and initialize WinUSB.

        ``CreateFileW`` uses ``share=0`` and ``FILE_FLAG_OVERLAPPED`` because
        WinUSB requires that file flag. WinUSB's documented 5000 ms control
        transfer default is left untouched. Any failure releases the file handle
        and interface handle already acquired; nothing is retried or reopened.
        """
        if not isinstance(path, str):
            raise TypeError("path must be a string")
        if not path or "\x00" in path:
            raise ValueError("path must be a non-empty string without NUL characters")

        file_handle = self._kernel32.CreateFileW(
            path,
            _GENERIC_READ | _GENERIC_WRITE,
            0,
            None,
            _OPEN_EXISTING,
            _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OVERLAPPED,
            None,
        )
        if _handle_is_invalid(file_handle):
            _raise_win_error("CreateFileW")
        file_value = int(file_handle)

        usb_handle = wintypes.HANDLE()
        if not self._winusb.WinUsb_Initialize(file_value, ctypes.byref(usb_handle)):
            code = ctypes.get_last_error()
            self._kernel32.CloseHandle(file_value)
            _raise_win_error("WinUsb_Initialize", code)
        usb_value = usb_handle.value
        if not usb_value:
            self._kernel32.CloseHandle(file_value)
            raise NativeWinUsbError("WinUsb_Initialize returned no interface handle")

        return file_value, int(usb_value)

    def close(self, handles: Handles) -> None:
        """Free the WinUSB interface and close the file handle.

        Both resources are attempted even if one release fails. The first
        Win32 failures are reported after cleanup; the handles are not reused.
        """
        file_handle, usb_handle = _unpack_handles(handles)
        errors: list[str] = []
        if not self._winusb.WinUsb_Free(usb_handle):
            errors.append(str(_win_error("WinUsb_Free")))
        if not self._kernel32.CloseHandle(file_handle):
            errors.append(str(_win_error("CloseHandle")))
        if errors:
            raise NativeWinUsbError("; ".join(errors))

    def descriptor(
        self,
        handles: Handles,
        descriptor_type: int,
        index: int,
        language: int,
        length: int,
    ) -> bytes:
        """Read one standard descriptor through ``WinUsb_GetDescriptor``."""
        _, usb_handle = _unpack_handles(handles)
        descriptor_type = _bounded_int("descriptor_type", descriptor_type, 0xFF)
        index = _bounded_int("index", index, 0xFF)
        language = _bounded_int("language", language, 0xFFFF)
        length = _bounded_int("length", length, MAX_DESCRIPTOR_LENGTH)
        if length == 0:
            raise ValueError("length must be at least 1")

        buffer = ctypes.create_string_buffer(length)
        transferred = wintypes.ULONG(0)
        if not self._winusb.WinUsb_GetDescriptor(
            usb_handle,
            descriptor_type,
            index,
            language,
            ctypes.cast(buffer, _PUCHAR),
            length,
            ctypes.byref(transferred),
        ):
            _raise_win_error("WinUsb_GetDescriptor")

        count = int(transferred.value)
        if count > length:
            raise NativeWinUsbError(
                f"WinUsb_GetDescriptor reported {count} bytes for a {length}-byte buffer"
            )
        return buffer.raw[:count]

    def active_alternate(self, handles: Handles) -> int:
        """Query the current alternate setting; this never changes it."""
        _, usb_handle = _unpack_handles(handles)
        setting = ctypes.c_ubyte(0)
        if not self._winusb.WinUsb_GetCurrentAlternateSetting(usb_handle, ctypes.byref(setting)):
            _raise_win_error("WinUsb_GetCurrentAlternateSetting")
        return int(setting.value)

    def transfer(
        self,
        handles: Handles,
        bm: int,
        request: int,
        value: int,
        index: int,
        data_or_length: int | bytes | bytearray | memoryview,
    ) -> bytes | int:
        """Issue one bounded control transfer on the default control pipe.

        ``bm`` bit 7 selects the direction. For IN, ``data_or_length`` is the
        maximum number of bytes to read and the return value is the received
        bytes. For OUT, ``data_or_length`` is bytes-like and the return value is
        the actual number of bytes sent. The caller owns request semantics and
        must keep the request within the authorized device behavior.
        """
        _, usb_handle = _unpack_handles(handles)
        bm = _bounded_int("bm", bm, 0xFF)
        request = _bounded_int("request", request, 0xFF)
        value = _bounded_int("value", value, 0xFFFF)
        index = _bounded_int("index", index, 0xFFFF)

        direction_in = bool(bm & 0x80)
        if direction_in:
            size = _bounded_int("data_or_length", data_or_length, MAX_CONTROL_TRANSFER)
            data = b""
        else:
            if not isinstance(data_or_length, (bytes, bytearray, memoryview)):
                raise TypeError("OUT transfer data must be bytes-like")
            data = bytes(data_or_length)
            if len(data) > MAX_CONTROL_TRANSFER:
                raise ValueError(f"OUT transfer data must not exceed {MAX_CONTROL_TRANSFER} bytes")
            size = len(data)

        buffer = ctypes.create_string_buffer(max(1, size))
        if data:
            ctypes.memmove(buffer, data, size)

        setup = _WINUSB_SETUP_PACKET(bm, request, value, index, size)
        transferred = wintypes.ULONG(0)
        # The file handle is overlapped because WinUSB requires that flag.
        # A null OVERLAPPED keeps this single bounded transfer synchronous.
        if not self._winusb.WinUsb_ControlTransfer(
            usb_handle,
            setup,
            ctypes.cast(buffer, _PUCHAR),
            size,
            ctypes.byref(transferred),
            None,
        ):
            _raise_win_error("WinUsb_ControlTransfer")

        count = int(transferred.value)
        if count > size:
            raise NativeWinUsbError(
                f"WinUsb_ControlTransfer reported {count} bytes for a {size}-byte buffer"
            )
        if direction_in:
            return buffer.raw[:count]
        return count
