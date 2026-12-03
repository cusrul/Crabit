#!/usr/bin/env python3
"""Synchronize the BW16 sketch's shared-header mirror from firmware/shared."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tools/bw16_shared_headers.json"
SKETCH = ROOT / "firmware/rtl8720dn/NanoUI"
KEYS = frozenset({"$comment", "source_root", "staged_root", "headers"})
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.h")


def load() -> tuple[Path, Path, list[str]]:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != KEYS:
        raise ValueError("shared-header manifest has unexpected keys")
    if data["source_root"] != "firmware/shared" or data["staged_root"] != "src/crabit_shared":
        raise ValueError("shared-header manifest roots changed")
    headers = data["headers"]
    if not isinstance(headers, list) or not headers:
        raise ValueError("shared-header manifest must list headers")
    if len({name.casefold() for name in headers}) != len(headers):
        raise ValueError("shared-header manifest lists a header more than once")
    for name in headers:
        if not isinstance(name, str) or not NAME.fullmatch(name) or ".." in name:
            raise ValueError(f"invalid shared-header name: {name!r}")
    return ROOT / data["source_root"], SKETCH / data["staged_root"], headers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report drift without writing")
    args = parser.parse_args(argv)
    source, target, headers = load()
    changed = 0
    for name in headers:
        origin = source / name
        mirror = target / name
        if not origin.is_file() or not mirror.parent.is_dir():
            print(f"missing shared header pair: {name}", file=sys.stderr)
            return 1
        expected = origin.read_bytes()
        if mirror.read_bytes() != expected:
            changed += 1
            if not args.check:
                shutil.copyfile(origin, mirror)
                if mirror.read_bytes() != expected:
                    print(f"copy verification failed: {name}", file=sys.stderr)
                    return 1
                print(f"updated {mirror.relative_to(ROOT)}")
    if args.check and changed:
        print(
            f"{changed} BW16 shared header mirror(s) differ from firmware/shared", file=sys.stderr
        )
        return 1
    print(f"BW16 shared headers match firmware/shared ({len(headers)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
