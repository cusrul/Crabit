"""A7 bench CubeProgrammer command sequence, tested through an injected caller.

The caller binds every invocation to the same USB serial, chip and location.
This module neither connects to USB nor exposes a CLI. The command bounds are
host-side; they cannot independently attest to proprietary USB dispatch.

The App erase and program ranges are derived from the exact 8-byte aligned
payload, so any supported image within App pages 9-116 is accepted. The
trusted layout gate re-derives the same transaction independently before the
sequence starts and before every write phase.
"""

import hashlib

from . import crabit_boot_record as boot
from . import crabit_stm32_layout_gate as gate

STORE = gate.BASE + 120 * gate.PAGE
SETTINGS = gate.BASE + 127 * gate.PAGE
FLASH_END = gate.BASE + 128 * gate.PAGE


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _transaction(payload):
    """Return (size, program_end, erase_end) for one supported App payload."""
    if type(payload) is not bytes:
        raise ValueError("A7 payload must be exact bytes")
    size = len(payload)
    if not 8 <= size <= gate.APP_CAPACITY or size % 8:
        raise ValueError(
            "A7 payload must be 8-byte aligned and occupy App pages 9-116 "
            f"(8..{gate.APP_CAPACITY} bytes)"
        )
    program_end = gate.APP + size
    erase_end = (program_end + gate.PAGE - 1) & -gate.PAGE
    if not program_end <= erase_end <= gate.IDENTITY:
        raise ValueError("rounded A7 App operations leave the guarded partition")
    return size, program_end, erase_end


def _steps(program_end, erase_end):
    commit = (gate.COMMIT, gate.APP)
    return (
        gate.Step("invalidate", commit, commit),
        gate.Step("app", (gate.APP, erase_end), (gate.APP, program_end)),
        gate.Step("commit", commit, commit),
    )


def recover(invoke, staging, *, payload, payload_sha256, device, enrollment, verify_layout=True):
    """Run each exact command once; any exception or wrong byte stops the sequence.

    ``verify_layout=False`` is the A7 protocol-handoff path: the live
    application already answered protocol 1, which only the A7 build exposes,
    so the installed resident and identity page are not re-proved. The
    transaction geometry, byte-exact App/commit readbacks and the
    Store/Settings invariants still apply, and any failure still stops the
    sequence without GO.
    """
    size, program_end, erase_end = _transaction(payload)
    if _sha(payload) != payload_sha256:
        raise ValueError("A7 payload does not match its pin")
    if enrollment.layout is not gate.Layout.A7:
        raise ValueError("Cube recovery only supports an already enrolled A7 layout")
    steps = _steps(program_end, erase_end)
    commit = boot.commit_page(boot.encode(payload))
    first_page = (gate.APP - gate.BASE) // gate.PAGE
    last_page = (erase_end - gate.BASE) // gate.PAGE - 1
    app_bytes = erase_end - gate.APP

    def read(label, start, end):
        path = staging / f"{label}.bin"
        if path.exists():
            raise ValueError(f"stale readback path: {label}")
        invoke("-u", f"0x{start:08X}", f"0x{end - start:X}", str(path))
        data = path.read_bytes()
        if len(data) != end - start:
            raise ValueError(f"short {label} readback")
        return data

    def check_layout(label):
        reads = tuple(
            gate.Read(device, start, read(f"{label}-{i}", start, end))
            for i, (start, end) in enumerate(gate.READ_RANGES)
        )
        gate.admit(enrollment, device, reads, gate.Layout.A7, size, steps)

    def system(label):
        return (
            _sha(read(f"{label}-store", STORE, SETTINGS)),
            _sha(read(f"{label}-settings", SETTINGS, FLASH_END)),
        )

    def download(name, start, data):
        path = staging / f"{name}.bin"
        with path.open("xb") as out:
            out.write(data)
        invoke("--skipErase", "-d", str(path), f"0x{start:08X}", "-v")

    if verify_layout:
        check_layout("before")
    before = system("before")
    invoke("-e", "8")
    if read("invalid-commit", gate.COMMIT, gate.APP) != b"\xff" * gate.PAGE:
        raise ValueError("commit page is not fully erased")
    invoke("-e", f"[{first_page}", f"{last_page}]")
    download("app-input", gate.APP, payload)
    if read("app-readback", gate.APP, erase_end) != payload.ljust(app_bytes, b"\xff"):
        raise ValueError("App or erased tail readback mismatch; commit not sent")
    if verify_layout:
        check_layout("before-commit")
    if system("before-commit") != before:
        raise ValueError("Store or Settings changed; commit not sent")
    download("commit-input", gate.COMMIT, commit)
    if read("commit-readback", gate.COMMIT, gate.APP) != commit:
        raise ValueError("final commit readback mismatch")
    if verify_layout:
        check_layout("after")
    if system("after") != before:
        raise ValueError("Store or Settings changed")
    return {
        "app_sha256": payload_sha256,
        "commit_page_sha256": _sha(commit),
        "store_sha256": before[0],
        "settings_sha256": before[1],
    }
