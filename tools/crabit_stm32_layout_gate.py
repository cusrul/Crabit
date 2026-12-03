"""Offline device layout gate. Deliberately has no transport or writer.

A caller supplies a backend object with ``enrollment``, ``current_session()``,
``read(device, start, end)``, ``effective_steps(payload_size)`` and an atomic
``apply(step, expected_session)``. The gate never derives evidence from the
image or the requested ranges and never opens a device itself. Live A7
deployment has no verified backend; only tests inject an in-memory one.
"""

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import re
import struct


BASE = 0x08000000
PAGE = 0x800
COMMIT = BASE + 8 * PAGE
APP = BASE + 9 * PAGE
IDENTITY = BASE + 117 * PAGE
READ_RANGES = ((BASE, COMMIT), (IDENTITY, IDENTITY + PAGE))
APP_CAPACITY = IDENTITY - APP
_MAGIC = b"CRABIT-A7-LAYOUT\0"


class Layout(Enum):
    V1 = "resident-v1"
    A7 = "a7-page117"


@dataclass(frozen=True)
class Device:
    serial: str
    chip_id: str
    # A live transport must issue a fresh opaque session ID after reenums.
    session: str
    mode: str = "rom-dfu"


@dataclass(frozen=True)
class Enrollment:
    serial: str
    chip_id: str
    layout: Layout
    resident_sha256: str
    identity_sha256: str


@dataclass(frozen=True)
class Read:
    device: Device
    address: int
    data: bytes


@dataclass(frozen=True)
class Step:
    phase: str
    erase: tuple[int, int]
    program: tuple[int, int]


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _a7_identity_page(enrollment):
    # Offline format proposal, not a provisioning API. Exact padding, board
    # binding, and partition boundaries are checked as well as the external pin.
    binding = json.dumps(
        [enrollment.serial, enrollment.chip_id], ensure_ascii=True, separators=(",", ":")
    ).encode("ascii")
    body = (
        _MAGIC
        + struct.pack(
            "<7I", 1, 3, APP, IDENTITY, IDENTITY + PAGE, BASE + 120 * PAGE, BASE + 127 * PAGE
        )
        + hashlib.sha256(binding).digest()
        + bytes.fromhex(enrollment.resident_sha256)
    )
    return (body + hashlib.sha256(body).digest()).ljust(PAGE, b"\xff")


def identify(enrollment: Enrollment | None, current: Device, reads: tuple[Read, ...]) -> Layout:
    """Compare current ROM evidence to a trusted, device-specific inventory pin.

    Enrollment is supplied by the maintainer's inventory, never CLI image/plan
    fields or learned from the same read. Blank means nothing without enrollment.
    A transport must acquire and bind the two reads and current session itself.
    """
    if (
        current.mode != "rom-dfu"
        or not current.serial
        or not current.chip_id
        or not current.session
        or enrollment is None
        or (current.serial, current.chip_id) != (enrollment.serial, enrollment.chip_id)
        or not isinstance(enrollment.layout, Layout)
        or not all(
            isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)
            for value in (enrollment.resident_sha256, enrollment.identity_sha256)
        )
        or len(reads) != len(READ_RANGES)
    ):
        raise ValueError("unknown installed layout: identity or enrollment unavailable")
    for read, (start, end), pinned in zip(
        reads, READ_RANGES, (enrollment.resident_sha256, enrollment.identity_sha256)
    ):
        if (
            read.device != current
            or read.address != start
            or type(read.data) is not bytes
            or len(read.data) != end - start
            or _digest(read.data) != pinned
        ):
            raise ValueError("unknown installed layout: ROM evidence did not match enrollment")
    identity = reads[1].data
    if enrollment.layout is Layout.A7 and identity != _a7_identity_page(enrollment):
        raise ValueError("unknown installed layout: invalid A7 identity record")
    if enrollment.layout is Layout.V1 and identity.startswith(_MAGIC):
        raise ValueError("unknown installed layout: A7 marker contradicts v1 enrollment")
    return enrollment.layout


def admit(
    enrollment: Enrollment | None,
    current: Device,
    reads: tuple[Read, ...],
    image_layout: Layout,
    payload_size: int,
    effective_steps: tuple[Step, ...],
) -> None:
    """Accept only the exact ordinary update/rollback geometry; never migrate.

    `effective_steps` must describe the final backend operations, including any
    expansion, not a copy of the requested user ranges. This is not an artifact
    verifier or a transport permit; call after separate artifact validation.
    """
    if image_layout is not identify(enrollment, current, reads):
        raise ValueError("image layout does not match installed layout")
    # The new supported path never writes pages 117–119, even on known v1.
    if type(payload_size) is not int or not 8 <= payload_size <= APP_CAPACITY:
        raise ValueError("App payload would leave the guarded partition")
    end = APP + payload_size
    program_end = (end + 7) & -8
    erase_end = (end + PAGE - 1) & -PAGE
    if not end <= program_end <= erase_end <= IDENTITY:
        raise ValueError("rounded App operations leave the guarded partition")
    commit = (COMMIT, APP)
    steps = (
        Step("invalidate", commit, commit),
        Step("app", (APP, erase_end), (APP, program_end)),
        Step("commit", commit, commit),
    )
    if effective_steps != steps:
        raise ValueError("effective write operations differ from the guarded transaction")


@dataclass(frozen=True)
class Proof:
    enrollment: Enrollment
    device: Device
    layout: Layout
    payload_size: int
    steps: tuple[Step, ...]


def prove(backend, image_layout: Layout, payload_size: int, *, serial: str) -> Proof:
    """Take one independently sourced proof before the first mutating request.

    The backend owns enrollment, the current ROM session, the exact bounded
    reads and the operations it would actually issue. The session serial must
    be the selected target; nothing is learned from the image or a caller range.
    """
    if not isinstance(serial, str) or not serial:
        raise ValueError("target serial is unavailable; no write allowed")
    device = backend.current_session()
    if device.serial != serial:
        raise ValueError("ROM serial does not match the selected watch; no write allowed")
    reads = tuple(backend.read(device, start, end) for start, end in READ_RANGES)
    steps = tuple(backend.effective_steps(payload_size))
    admit(backend.enrollment, device, reads, image_layout, payload_size, steps)
    return Proof(backend.enrollment, device, image_layout, payload_size, steps)


def require_prewrite(backend, proof: Proof, *, writes_issued: int, stage: str) -> None:
    """Re-prove the same device/session/evidence before one more write step.

    This runs immediately after the initial proof (before step zero), before
    the final commit write and before every later operation. Once any write was
    issued this can only stop future writes; it never claims a zero total.
    """
    if type(writes_issued) is not int or writes_issued < 0:
        raise ValueError("write count is unavailable; no further write allowed")
    device = backend.current_session()
    if device != proof.device:
        raise ValueError(
            f"ROM session changed before {stage}; "
            + (
                "no write has been issued"
                if writes_issued == 0
                else f"{writes_issued} write(s) were already issued; no further write allowed"
            )
        )
    try:
        reads = tuple(backend.read(device, start, end) for start, end in READ_RANGES)
        steps = tuple(backend.effective_steps(proof.payload_size))
        admit(proof.enrollment, device, reads, proof.layout, proof.payload_size, steps)
    except ValueError as exc:
        raise ValueError(
            f"layout gate stopped before {stage}; "
            + (
                "no write has been issued"
                if writes_issued == 0
                else f"{writes_issued} write(s) were already issued; no further write allowed"
            )
            + f"; {exc}"
        ) from exc


@dataclass(frozen=True)
class Run:
    layout: Layout
    steps: tuple[Step, ...]
    writes: int


def run(backend, proof: Proof) -> Run:
    """Apply the proof's exact steps through an injected, atomic backend.

    ``backend.apply`` receives the expected session so a reenumeration between
    the last read and the write itself cannot be counted as a completed write.
    This module still owns no transport and opens no device.
    """
    for index, step in enumerate(proof.steps):
        backend.before_step(index)
        writes_issued = len(backend.writes)
        require_prewrite(backend, proof, writes_issued=writes_issued, stage=step.phase)
        backend.apply(step, proof.device.session)
        backend.after_step(index)
    return Run(proof.layout, proof.steps, len(backend.writes))
