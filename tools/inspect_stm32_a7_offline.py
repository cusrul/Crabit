"""Inspect an offline-only A7 three-page STM32 ELF; never writes or deploys.

This is a read-only standards check over one ELF snapshot. It validates the
version 3 linker descriptor, PT_LOAD bounds, canonical payload identity and the
8-byte program / 2 KiB erase geometry. It also proves that the frozen v1
preflight and the SDK deployment layout parser reject the same image.
"""

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

if __package__:
    from . import check_stm32_recovery_app as recovery
    from . import crabit_boot_record as boot
    from . import crabit_sdk as sdk
else:
    import check_stm32_recovery_app as recovery
    import crabit_boot_record as boot
    import crabit_sdk as sdk


APP_START = 0x08004800
APP_END = 0x0803A800
IDENTITY_START = 0x0803A800
IDENTITY_END = 0x0803B000
KV_START = 0x0803B000
KV_END = 0x0803C000
STORE_START = 0x0803C000
STORE_END = 0x0803F800
SETTINGS_START = 0x0803F800
SETTINGS_END = 0x08040000
COMMIT_START = 0x08004000
COMMIT_END = 0x08004800
RESIDENT_START = 0x08000000
RESIDENT_END = 0x08004000
PAGE_BYTES = 0x800
PROGRAM_BYTES = 8
COMMIT_RECORD_BYTES = 32
DESCRIPTOR_VERSION = 3
DESCRIPTOR_MAGIC = 0x334B5641  # little-endian bytes "AVK3"
DESCRIPTOR = (
    DESCRIPTOR_VERSION,
    APP_START,
    APP_END,
    IDENTITY_START,
    IDENTITY_END,
    KV_START,
    KV_END,
    STORE_START,
    STORE_END,
    DESCRIPTOR_MAGIC,
)
CAPACITY = APP_END - APP_START
assert CAPACITY == 221184


def _section_header(data, shoff, shsize, index):
    return struct.unpack_from("<6I", data, shoff + shsize * index)


def descriptor(data):
    """Return and validate the non-loadable version 3 layout descriptor."""
    shoff = struct.unpack_from("<I", data, 32)[0]
    shsize, count, names_index = struct.unpack_from("<HHH", data, 46)
    if (
        shsize != 40
        or shoff < 52
        or count == 0
        or not 0 < names_index < count
        or shoff + shsize * count > len(data)
    ):
        raise ValueError("Invalid ELF section table")
    _, names_type, _, _, names_offset, names_size = _section_header(
        data, shoff, shsize, names_index
    )
    if names_type != 3 or names_offset + names_size > len(data):
        raise ValueError("Invalid ELF section name table")
    names = data[names_offset : names_offset + names_size]
    found = []
    for index in range(1, count):
        name, kind, flags, address, offset, size = _section_header(data, shoff, shsize, index)
        if not names.startswith(b".crabit_layout\0", name):
            continue
        found.append((kind, flags, address, offset, size))
    if len(found) != 1:
        raise ValueError("Expected exactly one .crabit_layout descriptor")
    kind, flags, address, offset, size = found[0]
    if kind != 1 or flags & 2 or address != 0 or size != 4 * len(DESCRIPTOR):
        raise ValueError("Invalid A7 version 3 descriptor shape")
    if offset + size > len(data):
        raise ValueError("A7 version 3 descriptor is outside the ELF")
    fields = struct.unpack_from("<10I", data, offset)
    if fields != DESCRIPTOR:
        raise ValueError("ELF is not the exact A7 three-page version 3 draft")
    return fields


def audit(path, *, expected_role=None, expected_build_id=None):
    """Read once and return offline geometry evidence."""
    path = Path(path)
    report, _ = audit_bytes(
        path.read_bytes(),
        path=path,
        expected_role=expected_role,
        expected_build_id=expected_build_id,
    )
    return report


def audit_bytes(data, *, path, expected_role=None, expected_build_id=None):
    """Validate and export the exact same ELF snapshot."""
    elf_sha256 = hashlib.sha256(data).hexdigest()
    _, segments = sdk._parse_elf(data, base=APP_START, limit=APP_END)
    words = descriptor(data)
    segments.sort()
    payload = bytearray()
    load_spans = []
    end = APP_START
    for start, stop, offset in segments:
        if start != end or not APP_START <= start < stop <= APP_END:
            raise ValueError("A7 PT_LOAD segments must be contiguous and inside the App")
        if offset + (stop - start) > len(data):
            raise ValueError("A7 PT_LOAD file range is invalid")
        payload.extend(data[offset : offset + (stop - start)])
        load_spans.append((start, stop))
        end = stop
    payload = bytes(payload)
    if len(payload) != end - APP_START:
        raise ValueError("A7 canonical payload length differs from the load envelope")
    msp, reset = boot._check_vectors(payload)

    for start, stop in load_spans:
        for lo, hi, what in (
            (IDENTITY_START, IDENTITY_END, "layout identity"),
            (KV_START, KV_END, "App KV"),
            (STORE_START, STORE_END, "Store"),
            (SETTINGS_START, SETTINGS_END, "Settings"),
        ):
            if start < hi and lo < stop:
                raise ValueError(f"A7 load segment overlaps the reserved {what} range")

    raw_end = APP_START + len(payload)
    program_end = (raw_end + PROGRAM_BYTES - 1) & -PROGRAM_BYTES
    erase_end = (raw_end + PAGE_BYTES - 1) & -PAGE_BYTES
    if program_end > APP_END or erase_end > APP_END:
        raise ValueError("A7 rounded program or erase extent crosses the App boundary")
    if raw_end > APP_END:
        raise ValueError("A7 raw payload exceeds the 221184-byte hard cap")

    build_id_bytes = expected_build_id.encode("ascii") + b"\0" if expected_build_id else b""
    role = None
    for candidate in (b"update", b"rollback"):
        if candidate + b"\0" in payload:
            if role is not None:
                raise ValueError("A7 payload contains both update and rollback roles")
            role = candidate.decode("ascii")
    build_id = None
    if expected_build_id:
        if not expected_build_id.islower() or len(expected_build_id) != 32:
            raise ValueError("Expected build ID must be 32 lowercase hex characters")
        expected_build_id = expected_build_id.lower()
        if build_id_bytes not in payload:
            raise ValueError("A7 payload does not contain the expected build ID")
        build_id = expected_build_id
    if expected_role and role != expected_role:
        raise ValueError(f"A7 payload role is {role!r}, expected {expected_role!r}")

    def sdk_preflight(data):
        # Same-snapshot equivalent of sdk.inspect_elf_layout: parse first
        # (offset Apps fail the full-Flash base check), then read the marker.
        sdk._parse_elf(data, limit=sdk.FLASH_END)
        sdk.fixed_write_regions(data)

    refusals = []
    for name, check in (
        ("frozen_v1_preflight", recovery.inspect_bytes),
        ("sdk_deployment_layout", sdk.fixed_write_regions),
        ("sdk_deployment_preflight", sdk_preflight),
    ):
        try:
            check(data)
        except ValueError as exc:
            refusals.append({"check": name, "rejected": True, "reason": str(exc)})
        else:
            raise ValueError(f"A7 image was unexpectedly accepted by {name}")

    report = {
        "schema_version": 1,
        "layout": "stm32-a7-three-page-offline-v3",
        "offline_only": True,
        "writes": False,
        "requires_separate_deployment_authorization": True,
        "elf": str(Path(path).resolve()),
        "elf_sha256": elf_sha256,
        "descriptor_version": words[0],
        "descriptor_words": [f"0x{word:08X}" for word in words],
        "role": role,
        "build_id": build_id,
        "partitions": {
            "resident": [RESIDENT_START, RESIDENT_END],
            "commit": [COMMIT_START, COMMIT_END],
            "app": [APP_START, APP_END],
            "layout_identity_reserved_not_provisioned": [IDENTITY_START, IDENTITY_END],
            "app_kv_pages_118_119": [KV_START, KV_END],
            "store": [STORE_START, STORE_END],
            "settings": [SETTINGS_START, SETTINGS_END],
        },
        "load_segments": [
            {"start": f"0x{start:08X}", "end_exclusive": f"0x{stop:08X}"}
            for start, stop in load_spans
        ],
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "payload_bytes": len(payload),
        "capacity_bytes": CAPACITY,
        "spare_raw_bytes": APP_END - raw_end,
        "program_geometry": {
            "base": f"0x{APP_START:08X}",
            "granule_bytes": PROGRAM_BYTES,
            "program_end_exclusive": f"0x{program_end:08X}",
            "program_bytes": program_end - APP_START,
            "spare_bytes": APP_END - program_end,
        },
        "erase_geometry": {
            "base": f"0x{APP_START:08X}",
            "page_bytes": PAGE_BYTES,
            "erase_end_exclusive": f"0x{erase_end:08X}",
            "erase_bytes": erase_end - APP_START,
            "spare_bytes": APP_END - erase_end,
            "first_page": 9,
            "last_page_inclusive": 9 + (erase_end - APP_START) // PAGE_BYTES - 1,
        },
        "commit_geometry": {
            "page": 8,
            "span": [COMMIT_START, COMMIT_END],
            "record_bytes": COMMIT_RECORD_BYTES,
            "program_end_exclusive": f"0x{COMMIT_START + COMMIT_RECORD_BYTES:08X}",
            "erase_bytes": PAGE_BYTES,
        },
        "initial_msp": f"0x{msp:08X}",
        "reset_vector": f"0x{reset:08X}",
        "exact_fit": program_end <= APP_END and erase_end <= APP_END,
        "deployment_refusals": refusals,
    }
    return report, payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    parser.add_argument("--role", choices=("update", "rollback"))
    parser.add_argument("--build-id", help="Expected 32 lowercase hex artifact identity")
    args = parser.parse_args(argv)
    try:
        report = audit(args.elf, expected_role=args.role, expected_build_id=args.build_id)
    except (OSError, ValueError, struct.error) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
