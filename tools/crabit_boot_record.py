"""Commit-record contract for the single-USB STM32 recovery layout.

The resident boot stage uses the STM32 CRC unit with its default polynomial
(0x04C11DB7), initial value 0xFFFFFFFF and no reflection or final xor. Host
code must reproduce that bit-for-bit; the unit tests pin a known vector.
"""

import struct

MAGIC = 0x31424352  # "RCB1"
VERSION = 1
FLAG_VALID = 1
APP_BASE = 0x08004800
APP_END = 0x0803C000
COMMIT_BASE = 0x08004000
PAGE_BYTES = 0x800
RECORD_BYTES = 32
_RECORD = struct.Struct("<8I")
_HEAD = struct.Struct("<7I")


def stm32_crc32(data):
    """CRC-32/MPEG-2 without the final xor, over bytes in memory order."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = (
                ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
                if crc & 0x80000000
                else (crc << 1) & 0xFFFFFFFF
            )
    return crc


def application_crc(payload):
    return stm32_crc32(payload + b"\xff" * (-len(payload) % 4))


def _vectors(payload):
    if len(payload) < 8:
        raise ValueError("Application payload lacks reset vectors")
    return struct.unpack_from("<II", payload)


def _check_vectors(payload):
    msp, reset = _vectors(payload)
    if not 0x20000000 < msp <= 0x20010000 and not 0x10000000 < msp <= 0x10004000:
        raise ValueError("Application initial MSP is outside STM32 RAM")
    if msp % 8:
        raise ValueError("Application initial MSP is not 8-byte aligned")
    if not reset & 1:
        raise ValueError("Application reset vector lacks the Thumb bit")
    entry = reset & ~1
    if not APP_BASE + 8 <= entry <= APP_BASE + len(payload) - 2:
        raise ValueError("Application reset vector is outside the image")
    return msp, reset


def encode(payload):
    """Return the 32-byte record for one validated application payload."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) > APP_END - APP_BASE:
        raise ValueError("Application payload exceeds the recovery partition")
    payload = bytes(payload)
    msp, reset = _check_vectors(payload)
    head = _HEAD.pack(
        MAGIC, VERSION, len(payload), application_crc(payload), msp, reset, FLAG_VALID
    )
    return head + struct.pack("<I", stm32_crc32(head))


def commit_page(record):
    """Return the whole commit page with the record first and erased bytes after."""
    if len(record) != RECORD_BYTES:
        raise ValueError("Commit record must be exactly 32 bytes")
    return record + b"\xff" * (PAGE_BYTES - RECORD_BYTES)


def decode(record):
    """Validate one record (or its first 32 bytes) and return its fields."""
    if len(record) < RECORD_BYTES:
        raise ValueError("Commit record is truncated")
    fields = _RECORD.unpack(record[:RECORD_BYTES])
    (magic, version, app_bytes, app_crc, msp, reset, flags, record_crc) = fields
    if magic != MAGIC or version != VERSION or flags != FLAG_VALID:
        raise ValueError("Commit record identity or version is invalid")
    if app_bytes < 8 or app_bytes > APP_END - APP_BASE:
        raise ValueError("Commit record application size is invalid")
    if record_crc != stm32_crc32(record[:28]):
        raise ValueError("Commit record CRC does not match")
    if not 0x20000000 < msp <= 0x20010000 and not 0x10000000 < msp <= 0x10004000:
        raise ValueError("Commit record initial MSP is invalid")
    if msp % 8 or not reset & 1 or not APP_BASE + 8 <= (reset & ~1) <= APP_BASE + app_bytes - 2:
        raise ValueError("Commit record reset vector is invalid")
    return {"app_bytes": app_bytes, "app_crc": app_crc, "initial_msp": msp, "reset_vector": reset}


def verify(payload, record):
    """Check that a record authorizes exactly this payload."""
    fields = decode(record)
    if fields["app_bytes"] != len(payload):
        raise ValueError("Commit record size differs from the application payload")
    if fields["app_crc"] != application_crc(payload):
        raise ValueError("Commit record CRC differs from the application payload")
    msp, reset = _check_vectors(payload)
    if (fields["initial_msp"], fields["reset_vector"]) != (msp, reset):
        raise ValueError("Commit record vectors differ from the application payload")
    return fields
