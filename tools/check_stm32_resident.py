"""Check an offline resident-boot ELF: layout, vectors and boot-region size."""

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

if __package__:
    from . import crabit_boot_record as boot, crabit_sdk as sdk
else:
    import crabit_boot_record as boot
    import crabit_sdk as sdk


BOOT_END = boot.COMMIT_BASE


def inspect(path):
    data = path.read_bytes()
    digest, segments = sdk._parse_elf(data, base=sdk.FLASH_START, limit=BOOT_END)
    segments.sort()
    end = 0
    for start, stop, _ in segments:
        if start != end + sdk.FLASH_START:
            raise ValueError("Resident boot load segments must be contiguous from Flash base")
        end = stop - sdk.FLASH_START
    if end == 0 or end > BOOT_END:
        raise ValueError("Resident boot image exceeds the 16 KiB boot region")
    _, first_end, offset = segments[0]
    if first_end - sdk.FLASH_START < 8:
        raise ValueError("Resident boot image lacks its vector table")
    msp, reset = struct.unpack_from("<II", data, offset)
    (entry,) = struct.unpack_from("<I", data, 24)
    if (
        not 0x20000000 < msp <= 0x20010000
        or msp % 8
        or reset != entry
        or not reset & 1
        or not sdk.FLASH_START + 8 <= reset - 1 <= sdk.FLASH_START + end - 2
    ):
        raise ValueError("Resident boot image has invalid STM32 reset vectors")
    payload = b"".join(data[offset : offset + stop - start] for start, stop, offset in segments)
    return {
        "schema_version": 1,
        "layout": "stm32-usb-resident-preview",
        "offline_only": True,
        "elf_sha256": digest,
        "image_bytes": end,
        "limit_bytes": BOOT_END - sdk.FLASH_START,
        "initial_msp": f"0x{msp:08X}",
        "reset_vector": f"0x{reset:08X}",
        "bin_sha256": hashlib.sha256(payload).hexdigest(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(inspect(args.elf), indent=2))
    except (OSError, ValueError) as exc:
        print(f"Resident boot check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
