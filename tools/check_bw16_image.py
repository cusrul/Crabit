#!/usr/bin/env python3
"""Strict BW16 main-image range guard; the portable form of check-bw16-image.ps1.

The stock packer writes one flat image starting at flash offset 0x6000. It must
stop before the protected settings/FTL boundary at 0xFC000, and a product build
also keeps the 0xF4000 target margin. The companion manifest keeps the same
keys as the PowerShell guard so downstream checks read either one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

IMAGE_FLASH_OFFSET = 0x6000
FIRST_RESERVED_OFFSET = 0xFC000
TARGET_MAX_LENGTH = 0xF4000


class RangeError(ValueError):
    """The image would cross a boundary this guard protects."""


def check(image, *, profile="product", manifest=None, strict_target=False):
    image = Path(image)
    if not image.is_file():
        raise RangeError(f"No BW16 image: {image}")
    length = image.stat().st_size
    physical_end = IMAGE_FLASH_OFFSET + length
    hard_max = FIRST_RESERVED_OFFSET - IMAGE_FLASH_OFFSET
    if length > hard_max:
        raise RangeError(
            "BW16 image crosses the protected FTL/settings boundary: "
            f"length=0x{length:X}, physical_end=0x{physical_end:X}, "
            f"hard_end=0x{FIRST_RESERVED_OFFSET:X}"
        )
    if strict_target and length > TARGET_MAX_LENGTH:
        raise RangeError(
            "BW16 image exceeds the target margin: "
            f"length=0x{length:X}, target=0x{TARGET_MAX_LENGTH:X}"
        )
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    record = {
        "schema": "crabit-bw16-image-range-v1",
        "profile": profile,
        "image": str(image.resolve()),
        "sha256": digest,
        "file_length": length,
        "file_length_hex": f"0x{length:X}",
        "image_flash_offset": f"0x{IMAGE_FLASH_OFFSET:X}",
        "physical_end_exclusive": f"0x{physical_end:X}",
        "first_reserved_offset": f"0x{FIRST_RESERVED_OFFSET:X}",
        "hard_max_length": f"0x{hard_max:X}",
        "target_max_length": f"0x{TARGET_MAX_LENGTH:X}",
        "status": "PASS" if length <= TARGET_MAX_LENGTH else "PASS_WITHOUT_TARGET_MARGIN",
    }
    target = Path(manifest) if manifest else image.with_name(f"{image.name}.bw16-range.json")
    target.write_text(json.dumps(record) + "\n", encoding="ascii")
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--profile", default="product")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--strict-target", action="store_true")
    args = parser.parse_args(argv)
    try:
        record = check(
            args.image,
            profile=args.profile,
            manifest=args.manifest,
            strict_target=args.strict_target,
        )
    except (OSError, RangeError) as error:
        print(f"BW16 image check failed: {error}")
        return 1
    print(
        f"BW16 image {record['status']}: length={record['file_length_hex']}, "
        f"physical_end={record['physical_end_exclusive']}, sha256={record['sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
