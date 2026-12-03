import ctypes
import re
from uuid import UUID


CDC_PARENT = "USB\\VID_0483&PID_5740\\"
CRABIT_USB_PRODUCT = "Crabit CDC + Keyboard"


def _windows_usb_product(serial):
    if not re.fullmatch(r"[A-Za-z0-9_]+", serial):
        return None
    cfg = ctypes.WinDLL("cfgmgr32")
    uint = ctypes.c_uint32

    class PropertyKey(ctypes.Structure):
        _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", uint)]

    locate = cfg.CM_Locate_DevNodeW
    locate.argtypes = [ctypes.POINTER(uint), ctypes.c_wchar_p, uint]
    locate.restype = uint
    read_property = cfg.CM_Get_DevNode_PropertyW
    read_property.argtypes = [
        uint, ctypes.POINTER(PropertyKey), ctypes.POINTER(uint),
        ctypes.c_void_p, ctypes.POINTER(uint), uint,
    ]
    read_property.restype = uint
    node = uint()
    if locate(ctypes.byref(node), CDC_PARENT + serial, 0) != 0:
        return None
    key = PropertyKey(
        (ctypes.c_ubyte * 16).from_buffer_copy(
            UUID("540b947e-8b40-45bc-a8a2-6a0b894cbda2").bytes_le
        ),
        4,
    )
    value = ctypes.create_unicode_buffer(256)
    size = uint(ctypes.sizeof(value))
    kind = uint()
    if read_property(
        node, ctypes.byref(key), ctypes.byref(kind), value, ctypes.byref(size), 0
    ) != 0 or kind.value != 0x12:
        return None
    return value.value.strip() or None


def unique_crabit_port(ports):
    serials = [(port.serial_number or "").strip() for port in ports]
    if not all(serials) or len({serial.casefold() for serial in serials}) != len(ports):
        return None
    try:
        products = [_windows_usb_product(serial) for serial in serials]
    except (OSError, AttributeError):
        return None
    if not all(products):
        return None
    matches = [
        port for port, product in zip(ports, products) if product == CRABIT_USB_PRODUCT
    ]
    return matches[0] if len(matches) == 1 else None
