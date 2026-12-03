"""Offline DfuSe request plan; no USB or dispatch API."""

from dataclasses import dataclass
import struct

from . import crabit_boot_record as boot, crabit_stm32_layout_gate as gate


@dataclass(frozen=True)
class Request:
    """One hypothetical DNLOAD; polls and verification are not modeled."""

    phase: str
    block: int
    data: bytes


def _compile(payload, record, maximum):
    commit = boot.commit_page(record)
    for phase, start, data in (
        ("invalidate", gate.COMMIT, bytes(8).ljust(gate.PAGE, b"\xff")),
        ("app", gate.APP, payload + b"\xff" * (-len(payload) % 8)),
        ("commit", gate.COMMIT, commit),
    ):
        for addr in range(start, start + len(data), gate.PAGE):
            yield Request(phase, 0, struct.pack("<BI", 0x41, addr))
        for offset in range(0, len(data), maximum):
            yield Request(phase, 0, struct.pack("<BI", 0x21, start + offset))
            yield Request(phase, 2, data[offset : offset + maximum])


def _effective(requests, maximum):
    """Decode the exact wire bodies; reject implied, noncanonical operations."""
    cursor = 0
    for phase in ("invalidate", "app", "commit"):
        erase = []
        while cursor < len(requests):
            req = requests[cursor]
            if req.phase != phase or req.block != 0 or req.data[:1] != b"\x41":
                break
            if len(req.data) != 5:
                raise ValueError("expected addressed page erase, not a mass erase")
            addr = int.from_bytes(req.data[1:], "little")
            if addr % gate.PAGE or (erase and addr != erase[-1] + gate.PAGE):
                raise ValueError("unordered or unaligned page erase")
            erase.append(addr)
            cursor += 1
        start = end = None
        while cursor < len(requests) and requests[cursor].phase == phase:
            pointer = requests[cursor]
            cursor += 1
            if (
                pointer.block != 0
                or len(pointer.data) != 5
                or pointer.data[0] != 0x21
                or cursor == len(requests)
            ):
                raise ValueError("expected explicit program address")
            addr = int.from_bytes(pointer.data[1:], "little")
            program = requests[cursor]
            cursor += 1
            count = len(program.data)
            if (
                program.phase != phase
                or program.block != 2
                or not 8 <= count <= maximum
                or count % 8
                or addr % 8
                or (end is not None and addr != end)
                or addr // gate.PAGE != (addr + count - 1) // gate.PAGE
            ):
                raise ValueError("noncanonical program request")
            if start is None:
                start = addr
            end = addr + count
        if not erase or start is None:
            raise ValueError("empty erase or program phase")
        yield gate.Step(phase, (erase[0], erase[-1] + gate.PAGE), (start, end))
    if cursor != len(requests):
        raise ValueError("unexpected trailing request")


def preflight(payload, *, maximum, current, reads, enrollment, layout):
    """Check all hypothetical requests before exposing a dry plan; never issue one.

    Artifact/hash checks and the separately qualified ROM handle must precede
    this step. The ROM's real erase granularity is not proven by this plan.
    """
    if (
        type(payload) is not bytes
        or not 8 <= len(payload) <= gate.APP_CAPACITY
        or type(maximum) is not int
        or not 8 <= maximum <= gate.PAGE
        or gate.PAGE % maximum
    ):
        raise ValueError("invalid bounded DFU preflight input")
    requests = tuple(_compile(payload, boot.encode(payload), maximum))
    effective = tuple(_effective(requests, maximum))
    gate.admit(enrollment, current, reads, layout, len(payload), effective)
    return requests, effective
