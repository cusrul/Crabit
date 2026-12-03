"""Static SDK pre-RC guardrails. These do not measure runtime availability."""

import struct


STM32_RAM = (0x20000000, 0x20010000)
STM32_RAM2 = (0x10000000, 0x10004000)
BW16_KM4_RAM = (0x10005000, 0x1007C000)
BW16_RAM_SECTIONS = (
    ".ram_image2.entry",
    ".ram_image2.text",
    ".ram_image2.data",
    ".ram_image2.bss",
    ".ram_image2.nocache.data",
    ".ram_heap.data",
)
# Regression tripwires for the current layouts and profiles, not final RC
# budgets. Keep them separate from the absolute writable partition boundaries.
STM32_MIN_FLASH = 12 * 1024
STM32_MIN_RAM = 4 * 1024
BW16_MIN_MAIN = 16 * 1024
BW16_MIN_RAM = 8 * 1024


def capacity(used, limit):
    if not 0 <= used <= limit:
        raise ValueError("Static image or RAM span exceeds its region")
    return {"span_bytes": used, "capacity_bytes": limit, "free_bytes": limit - used}


def region(ranges, bounds):
    base, limit = bounds
    end = base
    for start, stop in ranges:
        if start < limit and base < stop:
            if not base <= start < stop <= limit:
                raise ValueError(f"Load range crosses RAM boundary at 0x{base:08x}")
            end = max(end, stop)
    return capacity(end - base, limit - base)


def stm32_ram(elf):
    """Measure linked PT_LOAD VMAs including NOLOAD, after ELF validation."""
    phoff = struct.unpack_from("<I", elf, 28)[0]
    size, count = struct.unpack_from("<HH", elf, 42)
    spans = []
    for i in range(count):
        kind, _, vma, _, _, mem = struct.unpack_from("<6I", elf, phoff + i * size)
        if kind == 1 and mem:
            spans.append((vma, vma + mem))
    return {"main_ram": region(spans, STM32_RAM), "ram2": region(spans, STM32_RAM2)}


def require_headroom(name, report, floor):
    if report["free_bytes"] < floor:
        raise ValueError(
            f"{name} has {report['free_bytes']} B of static headroom, below the "
            f"{floor} B SDK pre-RC guardrail"
        )


def bw16_resources(sections, *, main, extension, main_capacity, extension_capacity):
    """Use section VMAs, not their sum, to account for alignment gaps."""
    ranges = []
    lo, hi = BW16_KM4_RAM
    for name in BW16_RAM_SECTIONS:
        if name not in sections:
            raise ValueError(f"Missing BW16 KM4 RAM section: {name}")
        size, vma, _ = sections[name]
        if not lo <= vma < hi or not 0 <= size <= hi - vma:
            raise ValueError(f"BW16 {name} exceeds the supported KM4 RAM profile")
    for size, vma, _ in sections.values():
        if size:
            ranges.append((vma, vma + size))
    return {
        "main": capacity(main, main_capacity),
        "extension": capacity(extension, extension_capacity),
        "km4_ram": region(ranges, BW16_KM4_RAM),
    }
