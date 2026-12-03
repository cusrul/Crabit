"""Inspect an offline-only STM32 resident-recovery application ELF, not a flasher."""

import argparse
import json
from pathlib import Path
import struct
import sys

if __package__:
    from . import crabit_sdk as sdk
    from .crabit_sdk_resources import stm32_ram
else:
    import crabit_sdk as sdk
    from crabit_sdk_resources import stm32_ram


APP_BASE = 0x08004800
APP_END = 0x0803C000


def inspect_bytes(data):
    """Check one already-read ELF snapshot; never read the path again."""
    digest, segments = sdk._parse_elf(data, base=APP_BASE, limit=APP_END)
    # Validate the marker on this same snapshot. In-range load segments alone
    # cannot distinguish an offline KV ELF from an ordinary recovery image.
    sdk.fixed_write_regions(data)
    segments.sort()
    end = APP_BASE
    for start, stop, _ in segments:
        if start != end:
            raise ValueError("Recovery application load segments must be contiguous")
        end = stop
    _, first_end, offset = segments[0]
    if first_end - APP_BASE < 8:
        raise ValueError("First load segment must contain the reset vectors")
    msp, reset = struct.unpack_from("<II", data, offset)
    (entry,) = struct.unpack_from("<I", data, 24)
    if (
        not 0x20000000 < msp <= 0x20010000
        or msp % 8
        or reset != entry
        or not reset & 1
        or not APP_BASE + 8 <= reset - 1 <= end - 2
    ):
        raise ValueError("Recovery application has invalid STM32 reset vectors")
    return {
        "schema_version": 1,
        "layout": "stm32-usb-recovery-app-preview",
        "offline_only": True,
        "elf_sha256": digest,
        "load_segments": [sdk.address_range(start, stop) for start, stop, _ in segments],
        "image_bytes": end - APP_BASE,
        "free_bytes": APP_END - end,
        "static_ram": stm32_ram(data),
        "initial_msp": f"0x{msp:08X}",
        "reset_vector": f"0x{reset:08X}",
    }


def inspect(path):
    return inspect_bytes(path.read_bytes())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(inspect(args.elf), indent=2))
    except (OSError, ValueError) as exc:
        print(f"Recovery application check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
