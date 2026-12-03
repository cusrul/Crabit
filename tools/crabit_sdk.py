"""Crabit App SDK v0.1 local CLI. App directories contain trusted native code."""

import argparse
from contextlib import redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile

if __package__:
    from .crabit_sdk_manifest import APP_ID_PATTERN, SCHEMA_VERSION, TARGETS, load_app
else:
    from crabit_sdk_manifest import APP_ID_PATTERN, SCHEMA_VERSION, TARGETS, load_app


ROOT = Path(__file__).resolve().parents[1]
STM32 = ROOT / "firmware" / "stm32"
PREVIEW = ROOT / "sdk" / "preview"
APP_TEMPLATES = {
    "blank": (ROOT / "sdk" / "templates" / "blank", ("app.h",)),
    "dashboard": (ROOT / "sdk" / "examples" / "dashboard", ("app.h", "dashboard_model.h")),
    "timer": (ROOT / "sdk" / "examples" / "timer", ("app.h", "timer_model.h")),
}
TARGET = "stm32l432cb-swd"
RECOVERY_TARGET = "stm32-watch"
A7_TARGET = "stm32-watch-a7"
BW16_TARGET = "bw16-experience"
A7_ENROLLMENT_OPTIONS = ("a7_enrollment", "a7_enrollment_sha256")
BW16_WRITE_OPTIONS = (
    "bw16_flashloader",
    "expect_main_sha256",
    "expect_extension_sha256",
    "expect_loader_sha256",
    "retire_ota2",
    "receipt",
)
RECOVERY_ELF = "crabit_st_app_offset.elf"
A7_ELF = "crabit_st_a7_update.elf"
# CLI build targets are deployment/receipt identities; schema 2 manifests
# declare the firmware contract they were written for.  Both STM32 paths use
# the same STM32 contract, so the mapping is many-to-one.
MANIFEST_TARGETS = {
    TARGET: "stm32-watch",
    RECOVERY_TARGET: "stm32-watch",
    A7_TARGET: "stm32-watch",
    BW16_TARGET: "bw16-experience",
}
BUILD_ID = re.compile(r"[0-9a-f]{32}")
MCU = "STM32L432KCU6"  # TARGET is the existing receipt identifier, not the part number.
# Leave the last page (CONFIG_FLASH_ADDR in sys_config.h) out of any App image.
FLASH_START, FLASH_END = 0x08000000, 0x0803F800
PAGE_BYTES = 0x800
PHYSICAL_FLASH_END = FLASH_END + PAGE_BYTES
DUMP_BYTES = PHYSICAL_FLASH_END - FLASH_START
FLASH_PAGES = DUMP_BYTES // PAGE_BYTES
READBACK_EXIT_CODES = {"pass": 0, "fail": 2, "inconclusive": 3}
# Known, fixed firmware write regions; not a proposed App storage partition.
FIXED_WRITE_REGIONS = (
    ("legacy-armory", 0x0801C000, 0x0801F800),
    ("system-settings", FLASH_END, PHYSICAL_FLASH_END),
)
SPLIT_FLASH_BOUNDARY = FIXED_WRITE_REGIONS[0][2]
TAIL_WRITE_REGIONS = (
    ("tail-store", 0x0803C000, FLASH_END),
    FIXED_WRITE_REGIONS[1],
)


def read_app(directory, target=None, preview=False):
    """Return the canonical app directory and id; rules live in crabit_sdk_manifest.

    ``target``/``preview`` select the schema 2 target or preview capability
    check; schema 1 folders carry no declarations and pass either way.
    """
    app = load_app(directory, target=target, preview=preview)
    return app.directory, app.app_id


def output_dir(app, app_id, target):
    # Distinct checkouts with the same app id don't share a CMake cache.
    identity = hashlib.sha256(str(app).encode("utf-8")).hexdigest()[:12]
    # The local A7 container image is immutable and runs with a read-only root,
    # so its entrypoint redirects this build root into an ephemeral writable
    # mount.  An unset variable keeps the existing checkout-local output.
    configured = os.environ.get("CRABIT_SDK_BUILD_ROOT")
    root = ROOT / "build" / "crabit-sdk" if configured is None else Path(configured)
    if not root.is_absolute():
        raise ValueError("CRABIT_SDK_BUILD_ROOT must be an absolute path")
    return root / f"{app_id}-{identity}" / target


def validate(args):
    target = getattr(args, "target", None)
    if target == BW16_TARGET:
        if __package__:
            from .build_bw16_split_games import load_sdk_app
        else:
            from build_bw16_split_games import load_sdk_app
        snapshot = load_sdk_app(args.app)
        app, app_id = snapshot.directory, snapshot.app_id
    else:
        app, app_id = read_app(args.app, target=target)
    return {"app_id": app_id, "directory": str(app), "manifest": str(app / "app.json")}


def new_app(args):
    app_id = args.app_id if args.app_id is not None else args.directory.name
    if not APP_ID_PATTERN.fullmatch(app_id):
        raise ValueError(
            "App ID must match [a-z][a-z0-9_-]{0,47}; use --id to override the folder name"
        )
    title = args.title if args.title is not None else app_id
    # Read the entire fixed template and validate metadata before creating anything.
    folder, names = APP_TEMPLATES[args.template]
    files = {name: (folder / name).read_bytes() for name in names}
    spec = {"schema_version": SCHEMA_VERSION, "id": app_id, "title": title, "header": "app.h"}
    files["app.json"] = (json.dumps(spec, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    destination = args.directory
    try:
        destination.mkdir()  # Parent must exist; never write into an existing folder.
    except FileExistsError as exc:
        raise ValueError(f"Destination already exists: {destination}. Choose a new path.") from exc
    for name, content in files.items():
        with (destination / name).open("xb") as stream:
            stream.write(content)
    return {**validate(argparse.Namespace(app=destination)), "template": args.template}


def run(*argv, cwd=ROOT):
    subprocess.run([str(arg) for arg in argv], cwd=cwd, stdout=sys.stderr, check=True)


# CubeProgrammer's installer does not add its bin directory to PATH, so the
# workshop and CLI paths resolve the tool from the standard install roots.
_TOOL_FALLBACKS = {
    "stm32_programmer_cli.exe": (
        "STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin/STM32_Programmer_CLI.exe",
    ),
}
_TOOL_ROOTS = ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")


def program(name, explicit=None):
    if explicit:
        found = shutil.which(str(explicit))
        if not found and Path(str(explicit)).is_file():
            found = str(explicit)
        if not found:
            raise ValueError(f"Tool not found: {explicit}")
        return Path(found).resolve()
    found = shutil.which(name)
    if not found:
        for variable in _TOOL_ROOTS:
            root = os.environ.get(variable)
            if not root:
                continue
            for relative in _TOOL_FALLBACKS.get(name.lower(), ()):
                candidate = Path(root) / relative
                if candidate.is_file():
                    return candidate.resolve()
        raise ValueError(f"Tool not found: {name}")
    return Path(found).resolve()


def preview(args):
    if sys.platform != "win32":
        raise ValueError("The v0.1 preview requires Windows")
    headless_options = []
    for flag, value in (
        ("--frames", args.frames),
        ("--step-ms", args.step_ms),
        ("--clock-ms", args.clock_ms),
    ):
        if value is not None:
            headless_options.extend((flag, value))
    for action in args.action:
        headless_options.extend(("--action", action))
    if headless_options and not args.headless:
        raise ValueError("Deterministic preview options require --headless")
    app, app_id = read_app(args.app, preview=True)
    compiler = program("g++", args.cxx) if args.cxx else None
    # CMake may reset other -D selections when a cached compiler changes.
    target = "windows"
    if compiler is not None:
        key = hashlib.sha256(compiler.as_posix().encode("utf-8")).hexdigest()[:12]
        target += f"-{key}"
    out = output_dir(app, app_id, target)
    cmake = program("cmake")
    configure = [
        cmake,
        "-S",
        PREVIEW,
        "-B",
        out,
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCRABIT_SDK_APP_DIR={app.as_posix()}",
    ]
    if compiler is not None:
        configure.append(f"-DCMAKE_CXX_COMPILER={compiler.as_posix()}")
    run(*configure)
    run(cmake, "--build", out, "--target", "crabit_sdk_preview")
    exe = out / "crabit_sdk_preview.exe"
    result = {"app_id": app_id, "executable": str(exe)}
    if args.headless:
        bmp = args.headless.resolve()
        bmp.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=bmp.parent) as staging:
            rendered = Path(staging) / "preview.bmp"
            run(exe, "--headless", rendered, "--expect-app-id", app_id, *headless_options)
            with rendered.open("rb") as stream:
                if stream.read(2) != b"BM":
                    raise ValueError("Preview did not produce a bitmap")
            rendered.replace(bmp)
        result["bitmap"] = str(bmp)
    else:
        run(exe, "--expect-app-id", app_id)
    return result


def test_app(args):
    if __package__:
        from .crabit_sdk_scenario import action_arguments, check_bitmap, load_scenario
    else:
        from crabit_sdk_scenario import action_arguments, check_bitmap, load_scenario
    scenario = load_scenario(args.scenario)
    with tempfile.TemporaryDirectory(prefix="crabit-sdk-test-") as staging:
        bitmap = Path(staging) / "frame.bmp"
        rendered = preview(
            argparse.Namespace(
                app=args.app,
                cxx=args.cxx,
                headless=bitmap,
                frames=scenario.frames,
                step_ms=scenario.step_ms,
                clock_ms=scenario.clock_ms,
                action=action_arguments(scenario),
            )
        )
        digest = check_bitmap(bitmap, scenario)
    return {
        "app_id": rendered["app_id"],
        "scenario": str(args.scenario.resolve()),
        "verdict": "pass",
        "bmp_sha256": digest,
    }


def _parse_elf(data, *, limit=FLASH_END, base=FLASH_START):
    """Return (sha256, [(physical_start, physical_end, file_offset), ...]) for one ELF snapshot.

    The caller keeps ``data`` unchanged; every segment records the file range that
    backs its flash bytes, so readback audits can map physical addresses to bytes
    without re-reading or normalising the file.
    """
    # Only 32-bit little-endian ARM executables, never a host preview executable.
    if len(data) < 52 or data[:7] != b"\x7fELF\x01\x01\x01" or data[16:20] != b"\x02\x00\x28\x00":
        raise ValueError("Expected a 32-bit ARM ELF executable")
    entry, phoff = struct.unpack_from("<II", data, 24)
    phsize, count = struct.unpack_from("<HH", data, 42)
    if (
        phsize != 32
        or not count
        or phoff < 52
        or phoff + phsize * count > len(data)
        or not base <= entry < limit
    ):
        raise ValueError("Bad ELF program header or STM32 entry point")
    segments = []
    for i in range(count):
        kind, offset, _, physical, size, memory = struct.unpack_from(
            "<6I", data, phoff + i * phsize
        )
        if kind != 1 or size == 0:  # Skip non-loadable and BSS-only segments.
            continue
        if (
            size > memory
            or offset + size > len(data)
            or not base <= physical < physical + size <= limit
        ):
            raise ValueError("ELF load segment is outside STM32 flash or its file")
        segments.append((physical, physical + size, offset))
    if not any(start == base for start, _, _ in segments):
        what = "STM32 flash base" if base == FLASH_START else f"0x{base:08X}"
        raise ValueError(f"ELF does not start at {what}")
    return hashlib.sha256(data).hexdigest(), segments


def inspect_elf(path, *, limit=FLASH_END):
    digest, segments = _parse_elf(path.read_bytes(), limit=limit)
    return digest, tuple(sorted((start, end) for start, end, _ in segments))


def elf_hash(path):
    return inspect_elf(path)[0]


def fixed_write_regions(data):
    """Read the non-loadable linker descriptor; unmarked ELFs keep legacy rules."""
    shoff = struct.unpack_from("<I", data, 32)[0]
    shsize, count, names_index = struct.unpack_from("<HHH", data, 46)
    if shoff == 0 and count == 0:
        return FIXED_WRITE_REGIONS
    if (
        shsize != 40
        or shoff < 52
        or shoff + shsize * count > len(data)
        or not 0 < names_index < count
    ):
        raise ValueError("Bad ELF section table")

    def section(index):
        return struct.unpack_from("<6I", data, shoff + shsize * index)

    _, names_type, _, _, offset, size = section(names_index)
    if names_type != 3 or offset + size > len(data):
        raise ValueError("Bad ELF section name table")
    names = data[offset : offset + size]
    found = False
    for index in range(1, count):
        name, kind, flags, address, offset, size = section(index)
        if not names.startswith(b".crabit_layout\0", name):
            continue
        raw = data[offset : offset + size]
        # Version 3 is the offline-only A7 three-page draft. It has no
        # deployment path; reject it explicitly even though the exact v1
        # descriptor comparison below would also reject it.
        if len(raw) >= 4 and struct.unpack_from("<I", raw)[0] == 3:
            raise ValueError("Offline A7 .crabit_layout version 3 is not deployable")
        expected = struct.pack("<3I", 1, *TAIL_WRITE_REGIONS[0][1:])
        if (
            found
            or kind != 1
            or flags & 2
            or address != 0
            or size != len(expected)
            or data[offset : offset + size] != expected
        ):
            raise ValueError("Invalid or unsupported .crabit_layout descriptor")
        found = True
    return TAIL_WRITE_REGIONS if found else FIXED_WRITE_REGIONS


def layout_report(segments, regions=FIXED_WRITE_REGIONS):
    def bounds(start, end):
        return {"start": f"0x{start:08X}", "end_exclusive": f"0x{end:08X}"}

    legacy = regions == FIXED_WRITE_REGIONS
    tail_end = FLASH_END if legacy else regions[0][1]
    occupied_end = max([end for _, end in segments] + ([SPLIT_FLASH_BOUNDARY] if legacy else []))
    tail_start = min(tail_end, (occupied_end + PAGE_BYTES - 1) & -PAGE_BYTES)
    overlaps = [
        {"region": name, **bounds(max(start, lo), min(end, hi))}
        for start, end in segments
        for name, lo, hi in regions
        if start < hi and lo < end
    ]
    return {
        "mcu": MCU,
        "load_segments": [bounds(*segment) for segment in segments],
        "fixed_write_regions": [
            {"name": name, **bounds(start, end)} for name, start, end in regions
        ],
        "overlaps": overlaps,
        # For a non-overlapping ELF that starts at Flash base, any segment
        # above the fixed hole makes this a split image, regardless of filename.
        "split_flash_offline_only": legacy
        and not overlaps
        and any(start >= SPLIT_FLASH_BOUNDARY for start, _ in segments),
        "app_storage_configured": False,
        "unreserved_tail_before_settings": {
            **bounds(tail_start, tail_end),
            "whole_pages": (tail_end - tail_start) // PAGE_BYTES,
        },
    }


def inspect_elf_layout(path, *, limit=FLASH_END):
    data = path.read_bytes()
    digest, segments = _parse_elf(data, limit=limit)
    ranges = sorted((start, end) for start, end, _ in segments)
    return digest, layout_report(ranges, fixed_write_regions(data))


def check_layout(args):
    path = args.elf.resolve(strict=True)
    digest, layout = inspect_elf_layout(path, limit=PHYSICAL_FLASH_END)
    return {"elf": str(path), "sha256": digest, "layout": layout}


def prepare_dfu(args):
    """Export only the continuous file-backed application payload; no USB access."""
    data = args.elf.read_bytes()
    digest, segments = _parse_elf(data)
    regions = fixed_write_regions(data)
    if regions != TAIL_WRITE_REGIONS:
        raise ValueError("DFU export requires the current continuous tail-store layout")
    store_start = regions[0][1]
    end = FLASH_START
    image = bytearray()
    for start, stop, offset in sorted(segments):
        if start != end or stop > store_start:
            raise ValueError(
                "DFU payload must be contiguous from Flash base and end before the store"
            )
        image.extend(data[offset : offset + stop - start])
        end = stop
    if len(image) < 8:
        raise ValueError("DFU payload lacks a Cortex-M reset vector")
    stack, reset = struct.unpack_from("<II", image)
    (entry,) = struct.unpack_from("<I", data, 24)
    if (
        not 0x20000000 < stack <= 0x20010000
        or stack & 7
        or reset != entry
        or not reset & 1
        or not FLASH_START + 8 <= reset - 1 < end
    ):
        raise ValueError("DFU payload has an invalid Cortex-M reset vector")
    output = args.output.resolve()
    with output.open("xb") as stream:
        stream.write(image)
    return {
        "bin": str(output),
        "elf_sha256": digest,
        "bin_sha256": hashlib.sha256(image).hexdigest(),
        "base": f"0x{FLASH_START:08X}",
        "end_exclusive": f"0x{end:08X}",
        "bytes": len(image),
    }


def all_ff(data):
    return data.count(0xFF) == len(data)


def page_index(address):
    return (address - FLASH_START) // PAGE_BYTES


def page_bounds(index):
    start = FLASH_START + index * PAGE_BYTES
    return start, start + PAGE_BYTES


def page_slice(dump, index):
    start = index * PAGE_BYTES
    return dump[start : start + PAGE_BYTES]


def page_range(start, end):
    return range(page_index(start), page_index(end - 1) + 1)


def address_range(start, end):
    return {"start": f"0x{start:08X}", "end_exclusive": f"0x{end:08X}"}


def read_dump(path):
    """Load one exact raw dump of the whole physical flash, without parsing or trimming."""
    raw = path.read_bytes()
    if len(raw) != DUMP_BYTES:
        raise ValueError(
            f"Expected a raw {DUMP_BYTES}-byte dump covering "
            f"0x{FLASH_START:08X}..0x{PHYSICAL_FLASH_END:08X}; got {len(raw)} bytes"
        )
    return raw


def validate_readback_image(segments, regions):
    """Reject images whose physical-to-file mapping this audit cannot interpret."""
    reach = None
    for start, end, _ in sorted(segments):
        if reach is not None and start < reach:
            raise ValueError(
                "ELF file-backed load segments overlap; "
                "physical addresses are ambiguous for readback"
            )
        reach = end if reach is None else max(reach, end)
        for name, lo, hi in regions:
            if start < hi and lo < end:
                raise ValueError(
                    f"ELF overlaps the fixed write region {name}; "
                    "check-readback requires an image clear of reserved flash"
                )


def payload_chunks(data, segments, index):
    """File-backed byte ranges that land on one physical page, in address order."""
    lo, hi = page_bounds(index)
    chunks = []
    for start, end, offset in segments:
        first, last = max(start, lo), min(end, hi)
        if first < last:
            chunks.append((first, last, data[offset + first - start : offset + last - start]))
    return chunks


def page_has_non_ff_residual(dump, index, segments):
    """True when a touched page keeps non-FF bytes outside the image payload.

    Only the page's own content is inspected; it says nothing about why those
    bytes survived, because a readback cannot show whether a write occurred.
    """
    lo, hi = page_bounds(index)
    cursor = lo
    for start, end, _ in segments:
        first, last = max(start, lo), min(end, hi)
        if first >= last:
            continue
        if cursor < first and not all_ff(dump[cursor - FLASH_START : first - FLASH_START]):
            return True
        cursor = max(cursor, last)
    return cursor < hi and not all_ff(dump[cursor - FLASH_START : hi - FLASH_START])


def check_readback(args):
    """Audit before/after raw flash dumps against one offline ELF image.

    Page IDs, address ranges and digests are reported; payload bytes never are.
    """
    elf_path = args.elf.resolve(strict=True)
    data = elf_path.read_bytes()
    digest, segments = _parse_elf(data, limit=PHYSICAL_FLASH_END)
    regions = fixed_write_regions(data)
    validate_readback_image(segments, regions)
    segments.sort()
    before_path = args.before.resolve(strict=True)
    after_path = args.after.resolve(strict=True)
    before = read_dump(before_path)
    after = read_dump(after_path)

    touched = sorted({index for start, end, _ in segments for index in page_range(start, end)})
    touched_set = set(touched)

    mismatch_pages = set()
    segment_records = []
    total_bytes = 0
    for start, end, offset in segments:
        size = end - start
        total_bytes += size
        expected = data[offset : offset + size]
        prior = before[start - FLASH_START : end - FLASH_START]
        observed = after[start - FLASH_START : end - FLASH_START]
        for index in page_range(start, end):
            page_lo, page_hi = page_bounds(index)
            lo, hi = max(start, page_lo), min(end, page_hi)
            if observed[lo - start : hi - start] != data[offset + lo - start : offset + hi - start]:
                mismatch_pages.add(index)
        segment_records.append(
            {
                **address_range(start, end),
                "file_offset": offset,
                "size": size,
                "image_sha256": hashlib.sha256(expected).hexdigest(),
                "before_sha256": hashlib.sha256(prior).hexdigest(),
                "before_differs_from_image": prior != expected,
                "after_matches_image": observed == expected,
            }
        )

    page_records = []
    for index in touched:
        observed = page_slice(after, index)
        page_start = index * PAGE_BYTES + FLASH_START
        chunks = payload_chunks(data, segments, index)
        matches = all(
            observed[lo - page_start : hi - page_start] == chunk for lo, hi, chunk in chunks
        )
        if all_ff(observed):
            state = "all-ff"
        elif matches:
            state = "matches-image"
        else:
            state = "differs"
        page_records.append(
            {
                "page": index,
                **address_range(*page_bounds(index)),
                "before_sha256": hashlib.sha256(page_slice(before, index)).hexdigest(),
                "after_sha256": hashlib.sha256(observed).hexdigest(),
                "state": state,
                "non_image_residual": page_has_non_ff_residual(after, index, segments),
            }
        )

    fixed_pages = []
    for name, lo, hi in regions:
        for index in page_range(lo, hi):
            page_lo, page_hi = page_bounds(index)
            first, last = max(lo, page_lo), min(hi, page_hi)
            fixed_pages.append(
                {
                    "region": name,
                    "page": index,
                    **address_range(page_lo, page_hi),
                    # Reserved pages are never erased by the image, so a blank before
                    # dump cannot distinguish untouched from already-erased flash.
                    "before_non_ff": not all_ff(before[first - FLASH_START : last - FLASH_START]),
                    "before_sha256": hashlib.sha256(page_slice(before, index)).hexdigest(),
                    "after_sha256": hashlib.sha256(page_slice(after, index)).hexdigest(),
                }
            )

    outside = [index for index in range(FLASH_PAGES) if index not in touched_set]
    changed = []
    for index in outside:
        prior, observed = page_slice(before, index), page_slice(after, index)
        if prior != observed:
            changed.append(
                {
                    "page": index,
                    **address_range(*page_bounds(index)),
                    "before_sha256": hashlib.sha256(prior).hexdigest(),
                    "after_sha256": hashlib.sha256(observed).hexdigest(),
                }
            )

    insufficient = []
    for record in fixed_pages:
        if not record["before_non_ff"]:
            insufficient.append(
                {
                    "reason": "fixed-write-page-before-all-ff",
                    "region": record["region"],
                    "page": record["page"],
                    "start": record["start"],
                    "end_exclusive": record["end_exclusive"],
                }
            )
    for record in segment_records:
        if not record["before_differs_from_image"]:
            insufficient.append(
                {
                    "reason": "segment-before-already-matches-image",
                    "physical_start": record["start"],
                    "physical_end_exclusive": record["end_exclusive"],
                }
            )

    failures = []
    if mismatch_pages:
        failures.append(
            {"reason": "image-bytes-not-present-after", "pages": sorted(mismatch_pages)}
        )
    if changed:
        failures.append(
            {
                "reason": "pages-outside-image-changed",
                "pages": [record["page"] for record in changed],
            }
        )

    # This describes only pages touched by the payload, not the audit verdict.
    if all(page_slice(before, index) == page_slice(after, index) for index in touched):
        post_state = "unchanged"
    elif all(record["state"] == "all-ff" for record in page_records):
        post_state = "all-ff"
    elif not mismatch_pages:
        post_state = (
            "matches-image-blank-residual"
            if not any(record["non_image_residual"] for record in page_records)
            else "matches-image-with-residual"
        )
    else:
        post_state = "partial"

    if failures:
        verdict = "fail"
    elif insufficient:
        verdict = "inconclusive"
    else:
        verdict = "pass"

    return {
        "verdict": verdict,
        "elf": str(elf_path),
        "elf_sha256": digest,
        "dumps": {
            "before": {
                "path": str(before_path),
                "bytes": len(before),
                "sha256": hashlib.sha256(before).hexdigest(),
            },
            "after": {
                "path": str(after_path),
                "bytes": len(after),
                "sha256": hashlib.sha256(after).hexdigest(),
            },
        },
        "flash": {
            "mcu": MCU,
            "start": f"0x{FLASH_START:08X}",
            "end_exclusive": f"0x{PHYSICAL_FLASH_END:08X}",
            "page_bytes": PAGE_BYTES,
            "pages": FLASH_PAGES,
        },
        "image": {
            "file_backed_segments": segment_records,
            "file_backed_bytes": total_bytes,
            "touched_pages": page_records,
        },
        "fixed_write_pages": fixed_pages,
        "outside_image_pages": {"count": len(outside), "changed": changed},
        "failures": failures,
        "evidence": {"sufficient": not insufficient, "insufficient": insufficient},
        "post_state": post_state,
        "limitations": [
            "Readback observation only: 'all-ff' describes observed page bytes, "
            "not proof that an erase command ran; the audit cannot show which "
            "erase or write commands actually executed.",
            "Pass means the raw dumps are consistent with an isolated image write, "
            "not that hardware erase behaviour is validated.",
        ],
    }


def recovery_tools():
    """Lazy import: generic SDK/preview commands do not need USB dependencies."""
    if __package__:
        from . import flash_stm32_recovery as recovery
    else:
        import flash_stm32_recovery as recovery
    return recovery


def checked_recovery_elf(firmware, build_id):
    if not isinstance(build_id, str) or not BUILD_ID.fullmatch(build_id):
        raise ValueError("Expected a 32-character lowercase SDK build ID")
    recovery = recovery_tools()
    payload, report, _ = recovery.export_app(firmware)
    recovery.dfu.check_bench_image(payload)
    if build_id.encode("ascii") + b"\0" not in payload:
        raise ValueError("Expected SDK build ID is missing from the loadable image")
    return report


BW16_PRODUCT_ID = "bw16-product"
A7_PRODUCT_ID = "stm32-product"


def bw16_report_app_id(report):
    if not isinstance(report, dict) or "sdk_app" not in report:
        raise ValueError("BW16 build report is missing sdk_app")
    sdk_app = report["sdk_app"]
    if sdk_app is None:
        return BW16_PRODUCT_ID
    if isinstance(sdk_app, dict) and isinstance(sdk_app.get("id"), str):
        return sdk_app["id"]
    raise ValueError("Invalid sdk_app in BW16 build report")


def bw16_build_receipt(out, app_id, *, app=None):
    if not isinstance(app_id, str) or not APP_ID_PATTERN.fullmatch(app_id):
        raise ValueError("Invalid App ID in BW16 artifact")

    def read_member(relative):
        member = out / relative
        if not member.resolve(strict=True).is_relative_to(out.resolve()):
            raise ValueError(f"BW16 artifact member escapes artifact directory: {relative}")
        return member.read_bytes()

    report_path = out / "report.json"
    report_bytes = read_member(report_path.name)
    report = json.loads(report_bytes)
    report_app_id = bw16_report_app_id(report)
    sdk_app = report["sdk_app"]
    selection_valid = (
        app is None if sdk_app is None else (
            (app is None or sdk_app.get("folder") == app.as_posix())
            and sdk_app.get("entry_linked") == "PASS"
        )
    )
    if (
        not selection_valid
        or report_app_id != app_id
        or any(
            report.get(check) != "PASS"
            for check in ("status", "strict_range_check", "extension_checks")
        )
        or report.get("original_sdk_archive_unchanged") is not True
        or report.get("hardware") != "NOT TESTED"
        or report.get("flashable") is not False
    ):
        raise ValueError(f"Unverified BW16 build report: {report_path}")

    files = {
        "main": ("stock-pack/km0_km4_image2.bin", "main_sha256"),
        "extension": ("games-extension.bin", "extension_sha256"),
        "sketch_manifest": ("sketch-inputs.json", "sketch_manifest_sha256"),
    }
    checked, contents = {}, {}
    for name, (relative, hash_field) in files.items():
        content = read_member(relative)
        digest = hashlib.sha256(content).hexdigest()
        if not content or report.get(hash_field) != digest:
            raise ValueError(f"BW16 {name} does not match {report_path}")
        checked[name] = {"path": relative, "sha256": digest}
        contents[name] = content
    if __package__:
        from .flash_bw16 import ImagePair
    else:
        from flash_bw16 import ImagePair
    ImagePair.validate(contents["main"], contents["extension"], report)
    return {
        "schema_version": 1,
        "target": BW16_TARGET,
        "app_id": app_id,
        "hardware": "NOT TESTED",
        "flashable": False,
        "report": {"path": report_path.name, "sha256": hashlib.sha256(report_bytes).hexdigest()},
        **checked,
    }


def build_bw16(app, app_id, *, sdk=None, tools=None, arduboy30=None):
    # The split builder requires a fresh directory; never replace a prior pair.
    out = output_dir(app if app is not None else ROOT, app_id, BW16_TARGET) / secrets.token_hex(8)
    overrides = []
    if sdk is not None:
        overrides.extend(("--sdk", sdk.resolve()))
    if tools is not None:
        overrides.extend(("--tools", tools.resolve()))
    for game in arduboy30 or ():
        overrides.extend(("--arduboy30", game))
    try:
        run(
            sys.executable,
            ROOT / "tools" / "build_bw16_split_games.py",
            "--output",
            out,
            *(("--sdk-app", app) if app is not None else ("--workshop-product",)),
            *overrides,
        )
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            f"BW16 split build failed; inspect logs and any report under {out}"
        ) from exc
    result = bw16_build_receipt(out, app_id, app=app)
    receipt = out / "artifact.json"
    pending = receipt.with_suffix(".tmp")
    pending.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    pending.replace(receipt)
    return {**result, "artifact": str(receipt)}


def build(args):
    build_target = getattr(args, "target", None)
    if build_target not in MANIFEST_TARGETS:
        raise ValueError("Build requires an explicit supported --target")
    sdk, tools = getattr(args, "sdk", None), getattr(args, "tools", None)
    arduboy30 = getattr(args, "arduboy30", None)
    bw16_product = getattr(args, "bw16_product", False)
    a7_product = getattr(args, "a7_product", False)
    if build_target != BW16_TARGET and (sdk is not None or tools is not None or arduboy30 or bw16_product):
        raise ValueError("BW16 build options are only supported for bw16-experience")
    if a7_product:
        if build_target != A7_TARGET or args.app is not None:
            raise ValueError("--a7-product requires stm32-watch-a7 without an SDK App directory")
        return build_a7(None, A7_PRODUCT_ID)
    if bw16_product:
        if args.app is not None:
            raise ValueError("--bw16-product does not accept an SDK App directory")
        return build_bw16(None, BW16_PRODUCT_ID, sdk=sdk, tools=tools, arduboy30=arduboy30)
    if args.app is None:
        raise ValueError("Build requires an App directory or an explicit product mode")
    # Reject a wrong target, unknown capability or incompatible declaration
    # before CMake, the BW16 builder or any output directory is invoked.
    app, app_id = read_app(args.app, target=MANIFEST_TARGETS[build_target])
    if build_target == BW16_TARGET:
        return build_bw16(app, app_id, sdk=sdk, tools=tools, arduboy30=arduboy30)
    if build_target == A7_TARGET:
        return build_a7(app, app_id)
    recovery = build_target == RECOVERY_TARGET
    out = output_dir(app, app_id, "stm32-recovery" if recovery else "stm32")
    receipt = out / "artifact.json"
    receipt.unlink(missing_ok=True)
    cmake = program("cmake")
    build_id = secrets.token_hex(16) if recovery else None
    run(
        cmake,
        "--preset",
        "AppOffsetBench" if recovery else "MinSizeRel",
        "-B",
        out,
        "-DCRABIT_FLASH_LAYOUT_TRIAL=OFF",
        f"-DCRABIT_SDK_APP_DIR={app.as_posix()}",
        *(
            (
                "-DCRABIT_BENCH_IWDG=OFF",
                f"-DCRABIT_SDK_VERIFY_BUILD_ID={build_id}",
            )
            if recovery
            else ()
        ),
        cwd=STM32,
    )
    run(cmake, "--build", out, "--target", "crabit_st")
    firmware = out / (RECOVERY_ELF if recovery else "crabit_st.elf")
    if recovery:
        layout = checked_recovery_elf(firmware, build_id)
        if __package__:
            from . import crabit_sdk_resources as resources
        else:
            import crabit_sdk_resources as resources
        resources.require_headroom("STM32 application", layout, resources.STM32_MIN_FLASH)
        resources.require_headroom(
            "STM32 main RAM", layout["static_ram"]["main_ram"], resources.STM32_MIN_RAM
        )
        digest = layout["elf_sha256"]
    else:
        digest, layout = inspect_elf_layout(firmware)
    result = {
        "schema_version": 1,
        "target": RECOVERY_TARGET if recovery else TARGET,
        "app_id": app_id,
        "elf": firmware.name,
        "sha256": digest,
    }
    if recovery:
        result["build_id"] = build_id
    pending = receipt.with_suffix(".tmp")
    pending.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    pending.replace(receipt)
    return {**result, "artifact": str(receipt), "elf": str(firmware), "layout": layout}


def checked_a7_elf(firmware, build_id):
    if not isinstance(build_id, str) or not BUILD_ID.fullmatch(build_id):
        raise ValueError("Expected a 32-character lowercase SDK build ID")
    if __package__:
        from . import crabit_sdk_resources as resources
        from . import inspect_stm32_a7_offline as audit
    else:
        import crabit_sdk_resources as resources
        import inspect_stm32_a7_offline as audit
    data = firmware.read_bytes()
    layout, payload = audit.audit_bytes(
        data, path=firmware, expected_role="update", expected_build_id=build_id
    )
    if b"CRABIT-A7-SDK-UPDATE-v1\0" not in payload:
        raise ValueError("A7 image lacks the SDK update marker; offline/bench images are refused")
    if len(payload) % audit.PROGRAM_BYTES:
        raise ValueError("A7 payload is not aligned to an STM32 Flash doubleword")
    layout["layout"] = "stm32-a7-three-page-v3"
    layout["offline_only"] = False
    layout["a7_sdk_update"] = True
    layout["partitions"]["layout_identity"] = layout["partitions"].pop(
        "layout_identity_reserved_not_provisioned"
    )
    layout["static_ram"] = resources.stm32_ram(data)
    resources.require_headroom(
        "STM32 main RAM", layout["static_ram"]["main_ram"], resources.STM32_MIN_RAM
    )
    return layout, payload


def build_a7(app, app_id):
    out = output_dir(app if app is not None else ROOT, app_id, A7_TARGET) / secrets.token_hex(8)
    build_id = secrets.token_hex(16)
    cmake = program("cmake")
    selection = (
        ("-DCRABIT_A7_PRODUCT_UPDATE=ON", "-DCRABIT_APP_KV_ADAPTER_PROBE=OFF")
        if app is None else (
            "-DCRABIT_A7_SDK_UPDATE=ON",
            f"-DCRABIT_SDK_APP_DIR={app.as_posix()}",
            f"-DCRABIT_SDK_VERIFY_BUILD_ID={build_id}",
        )
    )
    run(
        cmake,
        "--preset",
        "A7OfflineUpdate",
        "-B",
        out,
        *selection,
        "-DCRABIT_FLASH_LAYOUT_TRIAL=OFF",
        "-DCRABIT_BENCH_IWDG=OFF",
        "-DCRABIT_DIAG_HISTORY=ON",
        "-DCRABIT_DIAG_UI_START=ON",
        "-DCRABIT_SDK_CDC_INPUT=ON",
        "-DCRABIT_POWER_SCREEN_ONLY=ON",
        "-DCRABIT_BW16_USB_BRIDGE_CONTROL=ON",
        "-DCRABIT_STM32_USB_DFU_CONTROL=ON",
        "-DCRABIT_MANAGED_PREFLASH_STOP=ON",
        "-DCRABIT_COMPANION_SKIP_LEGACY_AUTOSTART=ON",
        f"-DCRABIT_A7_OFFLINE_BUILD_ID={build_id}",
        cwd=STM32,
    )
    run(cmake, "--build", out, "--target", "crabit_st")
    firmware = out / A7_ELF
    layout, payload = checked_a7_elf(firmware, build_id)
    if app is None and b"CRABIT:DFU:PROTOCOL %s 1\n\0" not in payload:
        raise ValueError("A7 product image lacks update protocol 1")
    receipt = out / "artifact.json"
    spec = {
        "schema_version": 1,
        "target": A7_TARGET,
        "app_id": app_id,
        "elf": firmware.name,
        "sha256": layout["elf_sha256"],
        "build_id": build_id,
    }
    with receipt.open("x", encoding="utf-8") as stream:
        json.dump(spec, stream, indent=2)
        stream.write("\n")
    return {**spec, "artifact": str(receipt), "elf": str(firmware), "layout": layout}


def read_a7_artifact(receipt, spec):
    app_id = spec.get("app_id")
    if (
        spec.get("elf") != A7_ELF
        or not isinstance(app_id, str)
        or not APP_ID_PATTERN.fullmatch(app_id)
    ):
        raise ValueError("Expected a Crabit SDK A7 build artifact.json")
    firmware = receipt.parent / A7_ELF
    if not firmware.resolve(strict=True).is_relative_to(receipt.parent):
        raise ValueError("A7 ELF escapes the artifact directory")
    layout, payload = checked_a7_elf(firmware, spec.get("build_id"))
    if layout["elf_sha256"] != spec.get("sha256"):
        raise ValueError("A7 ELF SHA256 does not match artifact.json")
    return firmware, layout, payload


def flash_a7(args, receipt, spec):
    if any(getattr(args, name, None) for name in ("port", "probe", "boot_bin", "boot_sha256")):
        raise ValueError("A7 does not accept explicit ports, probes, or boot writes")
    firmware, layout, payload = read_a7_artifact(receipt, spec)
    digest = getattr(args, "sha256", None)
    if digest is not None and digest != spec["sha256"]:
        raise ValueError("Explicit A7 ELF SHA256 does not match artifact.json")
    result = {
        **spec,
        "elf": str(firmware),
        "layout": layout,
        "written": False,
        "app_verified": False,
    }
    protocol = getattr(args, "a7_protocol", False)
    protocol_probe = getattr(args, "a7_protocol_probe", False)
    if protocol or protocol_probe:
        if (
            not digest
            or any(
                getattr(args, name, None)
                for name in ("from_rom_dfu", "programmer", *A7_ENROLLMENT_OPTIONS)
            )
            or (protocol_probe and (args.execute or args.serial or args.output))
            or (protocol and not (args.execute and args.serial and args.output))
        ):
            raise ValueError("Invalid A7 protocol options; no device was opened")
        # Refuse an old Workshop ELF that would remove support after restart.
        if b"CRABIT:DFU:PROTOCOL %s 1\n\0" not in payload:
            raise ValueError("Build with an SDK image supporting A7 update protocol 1")
        if not __package__:
            sys.path.insert(0, str(ROOT))
        from tools import crabit_stm32_a7_deploy as deploy

        if protocol_probe:
            return {**result, "device": deploy.probe_protocol()}
        evidence = deploy.execute(
            protocol_serial=args.serial,
            payload=payload,
            payload_sha256=layout["payload_sha256"],
            programmer=None,
            output=args.output,
        )
        return {**result, "written": True, "deployment": evidence}
    if not args.execute:
        if any(
            getattr(args, name, None)
            for name in ("from_rom_dfu", "serial", "output", "programmer", *A7_ENROLLMENT_OPTIONS)
        ):
            raise ValueError("A7 device, enrollment, and programmer options require --execute")
        return result
    if not all(
        getattr(args, name, None)
        for name in ("from_rom_dfu", "serial", "output", "sha256", *A7_ENROLLMENT_OPTIONS)
    ):
        raise ValueError(
            "A7 write requires --from-rom-dfu, --serial, --output, --sha256, "
            "--a7-enrollment and --a7-enrollment-sha256"
        )
    if not __package__:
        # The bounded ROM helpers use package-relative imports. Direct script
        # execution otherwise adds only tools/ to Python's import path.
        sys.path.insert(0, str(ROOT))
    from tools import crabit_stm32_a7_deploy as deploy

    enrollment = deploy.read_enrollment(args.a7_enrollment, args.a7_enrollment_sha256)
    if enrollment.serial != args.serial:
        raise ValueError("A7 enrollment serial does not match the requested watch")
    evidence = deploy.execute(
        enrollment=enrollment,
        payload=payload,
        payload_sha256=layout["payload_sha256"],
        programmer=getattr(args, "programmer", None),
        output=args.output,
    )
    return {**result, "written": True, "deployment": evidence}


def read_recovery_artifact(receipt, spec):
    if spec.get("elf") != RECOVERY_ELF or not isinstance(spec.get("app_id"), str):
        raise ValueError("Expected a Crabit SDK STM32 recovery build artifact.json")
    if not APP_ID_PATTERN.fullmatch(spec["app_id"]):
        raise ValueError("Invalid App ID in artifact.json")
    firmware = receipt.parent / RECOVERY_ELF
    layout = checked_recovery_elf(firmware, spec.get("build_id"))
    if layout["elf_sha256"] != spec.get("sha256"):
        raise ValueError("ELF SHA256 does not match artifact.json")
    return firmware, layout


def flash_recovery(args, receipt, spec):
    if getattr(args, "probe", None):
        raise ValueError("--probe is not supported for the resident recovery layout")
    firmware, layout = read_recovery_artifact(receipt, spec)
    result = {
        "target": RECOVERY_TARGET,
        "elf": str(firmware),
        "app_id": spec["app_id"],
        "build_id": spec["build_id"],
        "sha256": spec["sha256"],
        "layout": layout,
        "written": False,
        "app_verified": False,
    }
    digest = getattr(args, "sha256", None)
    if digest is not None and digest != spec["sha256"]:
        raise ValueError("Explicit ELF SHA256 does not match artifact.json")
    boot_bin = getattr(args, "boot_bin", None)
    boot_sha256 = getattr(args, "boot_sha256", None)
    if (boot_bin is None) != (boot_sha256 is None):
        raise ValueError("--boot-bin and --boot-sha256 must be used together")
    if boot_bin is not None:
        if not re.fullmatch(r"[0-9a-f]{64}", boot_sha256):
            raise ValueError("--boot-sha256 must be a full lowercase SHA-256")
        recovery_tools().load_boot(boot_bin, boot_sha256)
    if not args.execute:
        if getattr(args, "port", None) or getattr(args, "from_rom_dfu", False):
            raise ValueError("USB entry selection requires --execute")
        return result
    if not digest or boot_bin is None or not args.serial or args.output is None:
        raise ValueError(
            "Recovery write requires --sha256, --boot-bin, --boot-sha256, "
            "--serial and a new --output directory"
        )
    if bool(args.port) == bool(args.from_rom_dfu):
        raise ValueError("Recovery write requires exactly one of --port or --from-rom-dfu")
    installed_pin = getattr(args, "installed_layout_sha256", None)
    if not installed_pin or not re.fullmatch(r"[0-9a-f]{64}", installed_pin):
        raise ValueError("Recovery write requires a trusted --installed-layout-sha256")
    if __package__:
        from . import crabit_deploy as deploy
    else:
        import crabit_deploy as deploy
    argv = [
        str(firmware),
        "--execute",
        "--serial",
        args.serial,
        "--sha256",
        digest,
        "--boot-bin",
        str(boot_bin),
        "--boot-sha256",
        boot_sha256,
        "--installed-layout-sha256",
        installed_pin,
        "--output",
        str(args.output),
    ]
    argv += ["--port", args.port] if args.port else ["--from-rom-dfu"]
    if args.programmer:
        argv += ["--programmer", args.programmer]
    with redirect_stdout(sys.stderr):
        try:
            status = deploy.main(argv)
        except SystemExit as exc:
            raise ValueError(
                f"Guarded recovery deployment rejected its arguments ({exc.code})"
            ) from exc
        if status:
            raise ValueError(f"Guarded recovery deployment failed; inspect {args.output}")
    return {**result, "written": True, "deployment": str(args.output / "result.json")}


def flash_bw16_artifact(args, receipt, spec):
    legacy_unmanaged_ble = bool(getattr(args, "legacy_unmanaged_ble", False))
    fast = getattr(args, "bw16_fast", False)
    if fast and legacy_unmanaged_ble:
        raise ValueError("High-speed BW16 requires managed BLE stop")
    for name in (
        "from_rom_dfu",
        "sha256",
        "boot_bin",
        "boot_sha256",
        "output",
        "probe",
        "programmer",
    ):
        if getattr(args, name, None):
            raise ValueError("STM32 options are not accepted for BW16 artifacts")
    if not args.execute and (
        legacy_unmanaged_ble or fast
        or any(getattr(args, name, None) for name in ("serial", "port", *BW16_WRITE_OPTIONS))
    ):
        raise ValueError("BW16 device and writer options require --execute")
    checked = bw16_build_receipt(receipt.parent, spec.get("app_id"))
    if spec != checked or spec.get("flashable") is not False:
        raise ValueError("BW16 artifact.json does not match the verified build files")
    result = {**checked, "written": False, "app_verified": False}
    if not args.execute:
        return result

    options = {name: getattr(args, name, None) for name in BW16_WRITE_OPTIONS}
    serial = getattr(args, "serial", None)
    if not serial or not serial.strip() or not all(options.values()):
        raise ValueError(
            "BW16 write requires --serial, --bw16-flashloader, all three SHA-256 pins, "
            "--retire-ota2 (no A/B fallback) and a new --receipt"
        )
    for label in ("main", "extension", "loader"):
        pin = options[f"expect_{label}_sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", pin):
            raise ValueError(f"Expected full lowercase BW16 {label} SHA-256")
        if label != "loader" and pin != checked[label]["sha256"]:
            raise ValueError(f"Explicit BW16 {label} SHA-256 does not match artifact.json")
    if __package__:
        from . import flash_bw16 as writer
    else:
        import flash_bw16 as writer
    argv = ["--execute", "--auto-bridge", "--retire-ota2", "--serial", serial]
    if legacy_unmanaged_ble:
        argv.append("--legacy-unmanaged-ble")
    for label in ("main", "extension", "report"):
        argv += [f"--{label}", str(receipt.parent / checked[label]["path"])]
    argv += [
        "--flashloader",
        str(options["bw16_flashloader"]),
        "--receipt",
        str(options["receipt"]),
    ]
    for label in ("main", "extension", "loader"):
        argv += [f"--expect-{label}-sha256", options[f"expect_{label}_sha256"]]
    if getattr(args, "port", None):
        argv += ["--port", args.port]
    with redirect_stdout(sys.stderr):
        if fast:
            speed = ["--baud", "921600"]
            preflight = [
                "--preflight", "--auto-bridge", "--serial", serial, *speed,
                "--flashloader", str(options["bw16_flashloader"]),
                "--expect-loader-sha256", options["expect_loader_sha256"],
            ]
            if getattr(args, "port", None):
                preflight += ["--port", args.port]
            if writer.main(preflight):
                raise ValueError("BW16 921600 RAM preflight failed; no flash write requested.")
            argv += speed
        if writer.main(argv):
            raise ValueError(
                f"Guarded BW16 write failed; inspect {options['receipt']}. Do not retry."
            )
    return {
        **result,
        "written": True,
        "write_receipt": str(options["receipt"]),
        "normal_boot": "not_checked",
    }


def flash(args):
    receipt = args.artifact.resolve(strict=True)
    spec = json.loads(receipt.read_text(encoding="utf-8"))
    if (
        not isinstance(spec, dict)
        or type(spec.get("schema_version")) is not int
        or spec["schema_version"] != 1
    ):
        raise ValueError("Expected a Crabit SDK build artifact.json")
    if spec.get("target") != A7_TARGET and any(
        getattr(args, name, None)
        for name in (*A7_ENROLLMENT_OPTIONS, "a7_protocol", "a7_protocol_probe")
    ):
        raise ValueError("A7 deployment options require a stm32-watch-a7 artifact")
    installed_pin = getattr(args, "installed_layout_sha256", None)
    if installed_pin is not None and spec.get("target") not in (TARGET, RECOVERY_TARGET):
        raise ValueError("--installed-layout-sha256 is only for legacy STM32")
    if getattr(args, "legacy_unmanaged_ble", False) and spec.get("target") != BW16_TARGET:
        raise ValueError("--legacy-unmanaged-ble is only accepted for a bw16-experience artifact")
    if spec.get("target") == BW16_TARGET:
        return flash_bw16_artifact(args, receipt, spec)
    if getattr(args, "bw16_fast", False) or any(
        getattr(args, name, None) for name in BW16_WRITE_OPTIONS
    ):
        raise ValueError("BW16 writer options require a bw16-experience artifact")
    if spec.get("target") == A7_TARGET:
        return flash_a7(args, receipt, spec)
    if spec.get("target") == RECOVERY_TARGET:
        return flash_recovery(args, receipt, spec)
    if spec.get("target") != TARGET or spec.get("elf") != "crabit_st.elf":
        raise ValueError("Expected a Crabit SDK STM32 build artifact.json")
    if any(
        getattr(args, name, None)
        for name in (
            "port",
            "from_rom_dfu",
            "serial",
            "sha256",
            "boot_bin",
            "boot_sha256",
            "output",
        )
    ):
        raise ValueError("USB recovery options require an artifact built with --target stm32-watch")
    firmware = receipt.parent / "crabit_st.elf"
    digest, layout = inspect_elf_layout(firmware)
    if digest != spec.get("sha256"):
        raise ValueError("ELF SHA256 does not match artifact.json")
    result = {
        "target": TARGET,
        "elf": str(firmware),
        "sha256": digest,
        "written": False,
        "layout": layout,
    }
    if args.execute:
        if layout["overlaps"]:
            raise ValueError(
                "ELF overlaps a fixed firmware write region; inspect with check-layout. "
                "No device was opened."
            )
        if layout["split_flash_offline_only"]:
            raise ValueError(
                "Split-Flash ELF is offline-only until erase behavior is validated. "
                "No device was opened."
            )
        if __package__:
            from . import crabit_stm32_layout_gate as stm32_layout
        else:
            import crabit_stm32_layout_gate as stm32_layout
        if any(
            int(segment["end_exclusive"], 16) > stm32_layout.IDENTITY
            for segment in layout["load_segments"]
        ):
            raise ValueError("Legacy write would reach A7 reserved pages; no device was opened")
        if not args.probe or not re.fullmatch(r"[0-9A-Fa-f]{8,64}", args.probe):
            raise ValueError("Writing requires --probe with the selected ST-LINK serial number")
        if not installed_pin or not re.fullmatch(r"[0-9a-fA-F]{64}", installed_pin):
            raise ValueError("Unknown installed layout: supply --installed-layout-sha256")
        cli = program("STM32_Programmer_CLI", args.programmer)
        # A rebuild can replace the build-tree ELF while the programmer runs.
        # Write a private snapshot and check those exact bytes before opening SWD.
        with tempfile.TemporaryDirectory() as staging:
            snapshot = Path(staging) / firmware.name
            shutil.copyfile(firmware, snapshot)
            if elf_hash(snapshot) != digest:
                raise ValueError("ELF changed after verification; rebuild or retry")
            connection = ("-c", "port=SWD", f"sn={args.probe}")
            installed = Path(staging) / "installed.bin"
            code_bytes = 120 * stm32_layout.PAGE
            identity_start = stm32_layout.IDENTITY - stm32_layout.BASE
            run(
                cli,
                *connection,
                "-u",
                f"0x{stm32_layout.BASE:08X}",
                f"0x{code_bytes:X}",
                installed,
            )
            data = installed.read_bytes()
            if len(data) != code_bytes:
                raise ValueError("Unknown installed layout: incomplete SWD readback")
            if data[identity_start : identity_start + stm32_layout.PAGE] != (
                b"\xff" * stm32_layout.PAGE
            ):
                raise ValueError("A7 identity page is not erased; legacy SWD write refused")
            if hashlib.sha256(data).hexdigest() != installed_pin.lower():
                raise ValueError("Unknown installed layout: SWD readback differs from pin")
            run(cli, *connection, "-w", snapshot, "-v")
        result["written"] = True
    return result


def verify_app(args):
    receipt = args.artifact.resolve(strict=True)
    spec = json.loads(receipt.read_text(encoding="utf-8"))
    if (
        not isinstance(spec, dict)
        or type(spec.get("schema_version")) is not int
        or spec["schema_version"] != 1
        or spec.get("target") not in (RECOVERY_TARGET, A7_TARGET)
    ):
        raise ValueError("verify-app requires a stm32-watch or stm32-watch-a7 artifact.json")
    if spec["target"] == A7_TARGET:
        read_a7_artifact(receipt, spec)
    else:
        read_recovery_artifact(receipt, spec)
    if __package__:
        from . import crabit_sdk_verify
    else:
        import crabit_sdk_verify
    proof = crabit_sdk_verify.verify(
        args.port, args.serial, spec["app_id"], spec["build_id"], dashboard=args.dashboard
    )
    return {
        "target": spec["target"],
        "app_id": spec["app_id"],
        "build_id": spec["build_id"],
        "sha256": spec["sha256"],
        **proof,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    starter = commands.add_parser(
        "new", help="Create an App in a new folder without overwriting anything"
    )
    starter.add_argument("directory", type=Path)
    starter.add_argument("--id", dest="app_id", help="Default: the folder name")
    starter.add_argument("--title", help="Manifest title (not the on-watch menu label)")
    starter.add_argument("--template", choices=APP_TEMPLATES, default="blank")
    manifest = commands.add_parser(
        "validate", help="Check an App manifest and entry file without building"
    )
    manifest.add_argument("app", type=Path)
    manifest.add_argument(
        "--target",
        choices=tuple(sorted(TARGETS)),
        help="Also require a schema 2 App to declare this firmware target",
    )
    host = commands.add_parser("preview", help="Build and open the Windows preview")
    host.add_argument("app", type=Path)
    host.add_argument("--cxx", help="Optional compiler executable for Ninja")
    host.add_argument("--headless", type=Path, metavar="BMP")
    host.add_argument("--frames", type=int, help="Number of headless frames")
    host.add_argument("--step-ms", type=int, help="Clock advance per headless frame")
    host.add_argument("--clock-ms", type=int, help="Initial deterministic clock")
    host.add_argument("--action", action="append", default=[], help="Input EVENT[@MS]; repeatable")
    scenario = commands.add_parser("test", help="Assert a deterministic preview's bitmap SHA-256")
    scenario.add_argument("app", type=Path)
    scenario.add_argument("scenario", type=Path)
    scenario.add_argument("--cxx", help="Optional compiler executable for Ninja")
    target = commands.add_parser(
        "build", help="Build target firmware and write an artifact receipt"
    )
    target.add_argument("app", type=Path, nargs="?")
    target.add_argument("--bw16-product", action="store_true", help="Build BW16 without an SDK App")
    target.add_argument("--a7-product", action="store_true", help="Build A7 without an SDK App")
    target.add_argument(
        "--target",
        choices=(RECOVERY_TARGET, A7_TARGET, BW16_TARGET, TARGET),
        required=True,
        help="stm32-watch-a7 supports only an enrolled A7 watch; stm32-watch uses v1 recovery",
    )
    target.add_argument("--sdk", type=Path, help="BW16 AmebaD SDK root override")
    target.add_argument("--tools", type=Path, help="BW16 stock ameba_d_tools directory override")
    target.add_argument(
        "--arduboy30",
        action="append",
        default=None,
        help="BW16 catalogue id to include, or 'all' for every verified port (repeatable)",
    )
    layout = commands.add_parser(
        "check-layout", help="Audit an STM32 ELF offline; exit 2 on a known overlap"
    )
    layout.add_argument("elf", type=Path)
    dfu = commands.add_parser(
        "prepare-dfu", help="Export a checked raw BIN offline; never opens a device"
    )
    dfu.add_argument("elf", type=Path)
    dfu.add_argument("output", type=Path)
    readback = commands.add_parser(
        "check-readback",
        help="Audit raw dumps offline; exit 0 pass, 1 input error, 2 fail, 3 inconclusive",
    )
    readback.add_argument("elf", type=Path)
    readback.add_argument("before", type=Path, help="Exact raw dump captured before programming")
    readback.add_argument("after", type=Path, help="Exact raw dump captured after programming")
    swd = commands.add_parser("flash", help="Verify a build; only --execute permits a write")
    swd.add_argument("artifact", type=Path)
    swd.add_argument("--execute", action="store_true")
    swd.add_argument("--probe", help="Selected ST-LINK serial number; required for writing")
    swd.add_argument(
        "--installed-layout-sha256",
        help="Trusted SHA-256 of installed STM32 pages 0–119 for legacy SWD or v1 recovery",
    )
    swd.add_argument("--programmer", help="Optional full path to STM32_Programmer_CLI")
    entry = swd.add_mutually_exclusive_group()
    entry.add_argument("--port", help="Application CDC port for STM32 recovery or BW16 bridge")
    entry.add_argument("--from-rom-dfu", action="store_true", help="Use already-enumerated ROM DFU")
    swd.add_argument("--serial", help="Exact Crabit USB serial for recovery or BW16 bridge")
    swd.add_argument("--sha256", help="Pinned ELF SHA-256 for resident recovery")
    swd.add_argument("--boot-bin", type=Path, help="Pinned installed resident boot BIN")
    swd.add_argument("--boot-sha256", help="Full SHA-256 of the resident BIN")
    swd.add_argument("--output", type=Path, help="New recovery evidence directory or A7 JSONL file")
    swd.add_argument("--a7-enrollment", type=Path, help="Independently pinned A7 device enrollment")
    swd.add_argument("--a7-enrollment-sha256", help="Full SHA-256 of the trusted A7 enrollment")
    a7_protocol = swd.add_mutually_exclusive_group()
    a7_protocol.add_argument(
        "--a7-protocol", action="store_true", help="Enter DFU from A7 protocol 1 CDC"
    )
    a7_protocol.add_argument(
        "--a7-protocol-probe", action="store_true", help="Read A7 protocol without entering DFU"
    )
    bw16 = swd.add_argument_group("BW16 guarded write options")
    bw16.add_argument("--bw16-flashloader", type=Path, help="Path to the pinned RAM flashloader")
    bw16.add_argument("--bw16-fast", action="store_true", help="Require a 921600 RAM preflight before writing")
    for member in ("main", "extension", "loader"):
        bw16.add_argument(f"--expect-{member}-sha256", help=f"Pinned SHA-256 of BW16 {member}")
    bw16.add_argument("--retire-ota2", action="store_true", help="Acknowledge no OTA2 A/B fallback")
    bw16.add_argument("--receipt", type=Path, help="New JSONL receipt for a BW16 write")
    bw16.add_argument(
        "--legacy-unmanaged-ble",
        action="store_true",
        help=(
            "BW16 --execute only: explicitly skip the managed pre-flash BLE stop "
            "for old firmware; forwarded to the existing writer guard"
        ),
    )
    proof = commands.add_parser("verify-app", help="Run one live SDK App verification")
    proof.add_argument("artifact", type=Path)
    proof.add_argument("--serial", required=True, help="Exact Crabit USB serial")
    proof.add_argument("--port", required=True, help="Application CDC port")
    proof.add_argument("--dashboard", action="store_true", help="Require Dashboard sensor proof")
    args = parser.parse_args(argv)
    try:
        result = {
            "new": new_app,
            "validate": validate,
            "preview": preview,
            "test": test_app,
            "build": build,
            "flash": flash,
            "verify-app": verify_app,
            "check-layout": check_layout,
            "prepare-dfu": prepare_dfu,
            "check-readback": check_readback,
        }[args.command](args)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    if args.command == "check-readback":
        verdict = result["verdict"]
        print(json.dumps({"ok": verdict == "pass", **result}))
        return READBACK_EXIT_CODES[verdict]
    if args.command == "verify-app":
        verified = result["app_verified"]
        print(json.dumps({"ok": verified, **result}))
        return 0 if verified else 2
    blocked = args.command == "check-layout" and bool(result["layout"]["overlaps"])
    print(json.dumps({"ok": not blocked, **result}))
    return 2 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
