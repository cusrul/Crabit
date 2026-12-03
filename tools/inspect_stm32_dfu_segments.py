"""Read two fixed STM32 ROM DFU ranges, excluding proposed A7 KV pages 118–119."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

if __package__:
    from . import flash_stm32_dfu as dfu
else:
    import flash_stm32_dfu as dfu


# Addresses are half-open. These are a diagnostic read plan, not proof of
# installed v2 layout and not a replacement for full verification of v1 writes.
RANGES = ((0x08000000, 0x0803B000), (0x0803C000, 0x08040000))


def inspect(serial, programmer=None):
    if not re.fullmatch(r"[0-9A-F]{12}", serial):
        raise ValueError("Expected a 12-character uppercase hexadecimal USB serial")
    device = dfu.require_rom_dfu_only(serial)
    exe = dfu.sdk.program("STM32_Programmer_CLI.exe", programmer)

    def check_identity():
        dfu.require_rom_dfu_only(serial)
        index = dfu.dfu_index(dfu.run_cube(exe, "-l", "usb"), serial)
        dfu.require_rom_dfu_only(serial)
        return index

    segments = []
    selected_index = None
    with tempfile.TemporaryDirectory(prefix="crabit-dfu-segments-") as tmp:
        for number, (start, end) in enumerate(RANGES):
            size = end - start
            address = f"0x{start:08X}"
            path = Path(tmp) / f"segment-{number}.bin"
            index = check_identity()
            if selected_index is not None and index != selected_index:
                raise ValueError("CubeProgrammer DFU index changed")
            selected_index = index
            dfu.run_cube(
                exe, "-c", f"port={index}", f"sn={serial}", "-u", address, f"0x{size:X}", str(path)
            )
            with path.open("rb") as stream:
                data = stream.read(size + 1)
            if len(data) != size:
                raise ValueError(f"Unexpected upload length at {address}; expected {size} bytes")
            if check_identity() != selected_index:
                raise ValueError("CubeProgrammer DFU index changed")
            segments.append(
                {
                    "start": address,
                    "end_exclusive": f"0x{end:08X}",
                    "bytes_read": size,
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    return {
        "schema_version": 1,
        "status": "rom_dfu_segments_readable",
        "serial": serial,
        "device": device,
        "skipped": {"start": "0x0803B000", "end_exclusive": "0x0803C000"},
        "segments": segments,
        "bytes_read": sum(segment["bytes_read"] for segment in segments),
        "writes": False,
        "go_sent": False,
        "installed_layout_verified": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="Exact uppercase Windows USB serial")
    parser.add_argument("--programmer", help="Optional STM32_Programmer_CLI.exe path")
    args = parser.parse_args(argv)
    try:
        if sys.platform != "win32":
            raise ValueError("This probe requires Windows ROM DFU enumeration")
        report = inspect(args.serial, args.programmer)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "stopped", "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
