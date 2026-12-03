"""Judge ten sequential BW16 Reflex software-input session receipts.

One cycle is one existing ``tools/crabit_debug.py exercise-bw16`` session on a
development watch whose STM32 build enables ``CRABIT_SDK_CDC_INPUT``.  Every
cycle must prove, from a fresh capture baseline, a correlated STM32 UI request,
BW16 acceptance of software CDC logical keys, panel frames that changed and
later returned to a frame already rendered, and a confirmed STM32 display
restore.  Cycles are evaluated in order; the first failure ends the evidence
set and nothing is retried.

Artifact binding comes only from an operator-supplied pin file: the pinned
BW16 main/extension hashes, the guarded write receipt and that receipt's hash,
and, for a live run, the pinned STM32 CDC bench ELF with its deploy result and
flash receipt.  The pin is cross-checked against those records, and the ELF
itself must contain the ``CRABIT:SDK:BW16`` and ``CRABIT:SDK:KEY`` literals that
only ``CRABIT_SDK_CDC_INPUT`` compiles.  This module never opens a device, so
every result reports ``on_device_hash_readback: false``; it does not claim the
pinned images are what is installed right now, nor that a physical button was
pressed.  An offline set without the STM32 binding stays ``partial``; it is
never counted as passed.

Only ``UI_FRAME`` records form the frame proof.  Later non-frame BW16 telemetry
(such as ``MEMH``/``MEMS`` classified as ``MSG_OTHER``) is accepted after the
last frame; ``report.last.bw16`` must still equal the actual last BW16 record.
The first cycle baseline must not precede the bound deploy runtime's
``closed_seq``.

Minimal pin (all paths are relative to the pin file unless absolute)::

    {
      "schema_version": 1,
      "serial": "208F398D4834",
      "cycle_count": 10,
      "keys": ["DOWN", "DOWN", "DOWN", "DOWN", "OK", "OK", "OK", "BACK"],
      "key_interval_ms": 900,
      "artifacts": {"main_sha256": "<64 hex>", "extension_sha256": "<64 hex>"},
      "stm32": {
        "elf": "bench/crabit_st_app_offset.elf",
        "elf_sha256": "<64 hex>",
        "deploy_result": "deploy/result.json",
        "deploy_result_sha256": "<64 hex>",
        "flash_receipt": "deploy/flash.jsonl",
        "flash_receipt_sha256": "<64 hex>"
      },
      "write_receipt": "bw16-write.jsonl",
      "write_receipt_sha256": "<64 hex>"
    }

``stm32`` is optional only for offline ``check``; live ``run`` requires it.
``app`` and ``input`` are optional; ``input`` must be the software CDC value.

``run`` is an explicit opt-in development mode that delegates each cycle to the
reviewed adjacent ``crabit_debug.py``.  It adds no device path, timing, power,
reset or flashing behaviour.  Each delegated process has a host timeout derived
from ``--seconds`` (``2 * seconds + 30``); a timeout, nonzero exit or malformed
transcript stops the set without retrying.  ``check`` is offline preparation and
needs no hardware.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import crabit_deploy as deploy
else:
    import crabit_deploy as deploy

SCHEMA_VERSION = 1
KIND = "bw16_reflex_software_input_cycles"
DEFAULT_CYCLES = 10
MAX_CYCLES = 10
BW16_KEYS = ("UP", "DOWN", "OK", "BACK")
KEY_LIMIT = 16
KEY_INTERVAL_MS = (300, 1000)
MAX_UINT32 = 0xFFFFFFFF
ACCEPTED_STATUS = "keys_queued_and_frames_returned"
INPUT_SOURCE = "usb_cdc_logical_keys"
SHA256 = re.compile(r"[0-9a-f]{64}")
NONCE = re.compile(r"[0-9a-f]{8}")
SERIAL = re.compile(r"[0-9A-F]{12}")
EVENT_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,31}")
DIGEST = re.compile(r"[0-9a-f]{8}")
STM32_MARKERS = (b"CRABIT:SDK:BW16", b"CRABIT:SDK:KEY")
DEBUG_TOOL = Path(__file__).resolve().with_name("crabit_debug.py")

LIMITATIONS = (
    "Software CDC logical keys do not prove a physical button press, a physical "
    "escape or board-side failure recovery.",
    "No device hash was read back; binding is the operator pin and the guarded "
    "write and deploy receipts it names.",
    "A boot epoch or device serial alone cannot prove which artifacts are "
    "installed now; only the pinned receipts and matching offline hashes bind "
    "the tested identity.",
    "The normal-mode proof and display restore are host-observed CDC records, "
    "not an OLED readback or a panel photograph.",
    "A returned frame digest matches a frame already rendered earlier in the "
    "same session; it does not identify which screen (launcher or otherwise) "
    "was redrawn.",
    "Waveform capture, measured power state and heap high-water evidence are "
    "separate results and are not established by these session receipts.",
    "UART error records are reported as observations, not reclassified; the "
    "session did not retry, reset or change timing.",
    "A6 physical acceptance remains unclaimed; this is development evidence only.",
)


def delegated_timeout(seconds):
    """Host budget for one delegated session: capture window plus I/O overhead."""
    return int(seconds * 2 + 30)


def _text(value):
    """Normalize captured text; malformed or absent output must not abort a run."""
    if value is None:
        return "<unavailable>"
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    return repr(value)


def _write_cli_log(path, argv, returncode, stdout, stderr):
    """Write the delegated transcript; return a log-write error instead of raising."""
    try:
        Path(path).write_text(
            f"$ {' '.join(argv)}\n"
            f"exit={returncode}\n"
            f"--- stdout ---\n{_text(stdout)}"
            f"--- stderr ---\n{_text(stderr)}",
            encoding="utf-8",
        )
    except OSError as exc:
        return str(exc)
    return None


class CycleError(ValueError):
    """One receipt or pin violates the evidence contract."""


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json_object(path, label):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise CycleError(f"{label} is missing or unreadable: {exc}") from exc
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CycleError(f"{label} is not JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise CycleError(f"{label} must be a JSON object")
    return value


def require_full_hash(value, label):
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise CycleError(f"{label} must be a full lowercase SHA-256")
    return value


def pin_path(parent, value, label):
    if not isinstance(value, str) or not value:
        raise CycleError(f"cycle pin must name {label}")
    resolved = Path(value)
    if not resolved.is_absolute():
        resolved = parent / resolved
    return str(resolved.resolve())


def read_pin(path):
    """Load the operator pin: artifact pair, write receipt and expected keys."""
    path = Path(path).resolve()
    data = read_json_object(path, "cycle pin")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise CycleError("cycle pin has an unsupported schema_version")
    serial_value = data.get("serial")
    if not isinstance(serial_value, str) or not SERIAL.fullmatch(serial_value):
        raise CycleError("cycle pin serial must be 12 uppercase hexadecimal characters")
    cycle_count = data.get("cycle_count", DEFAULT_CYCLES)
    if type(cycle_count) is not int or not 1 <= cycle_count <= MAX_CYCLES:
        raise CycleError("cycle pin cycle_count must be an integer in 1..10")
    keys = data.get("keys")
    if (
        not isinstance(keys, list)
        or not keys
        or len(keys) > KEY_LIMIT
        or any(not isinstance(key, str) or key not in BW16_KEYS for key in keys)
    ):
        raise CycleError(f"cycle pin keys must be 1..{KEY_LIMIT} BW16 logical keys")
    interval = data.get("key_interval_ms")
    if type(interval) is not int or not KEY_INTERVAL_MS[0] <= interval <= KEY_INTERVAL_MS[1]:
        raise CycleError(
            f"cycle pin key_interval_ms must be {KEY_INTERVAL_MS[0]}..{KEY_INTERVAL_MS[1]}"
        )
    if "input" in data and data["input"] != INPUT_SOURCE:
        raise CycleError(f"cycle pin input must be {INPUT_SOURCE}")
    artifacts = data.get("artifacts")
    if not isinstance(artifacts, dict):
        raise CycleError("cycle pin artifacts must be an object")
    main_sha256 = require_full_hash(artifacts.get("main_sha256"), "pin main_sha256")
    extension_sha256 = require_full_hash(artifacts.get("extension_sha256"), "pin extension_sha256")
    if main_sha256 == extension_sha256:
        raise CycleError("pin main and extension hashes must differ")
    receipt_name = data.get("write_receipt")
    if not isinstance(receipt_name, str) or not receipt_name:
        raise CycleError("cycle pin must name the operator write receipt")
    receipt = Path(receipt_name)
    if not receipt.is_absolute():
        receipt = path.parent / receipt
    receipt_sha256 = require_full_hash(data.get("write_receipt_sha256"), "pin write_receipt_sha256")
    stm32 = data.get("stm32")
    if stm32 is not None:
        if not isinstance(stm32, dict):
            raise CycleError("cycle pin stm32 must be an object")
        stm32 = {
            "elf": pin_path(path.parent, stm32.get("elf"), "the STM32 bench ELF"),
            "elf_sha256": require_full_hash(stm32.get("elf_sha256"), "pin stm32 elf_sha256"),
            "deploy_result": pin_path(
                path.parent, stm32.get("deploy_result"), "the STM32 deploy result"
            ),
            "deploy_result_sha256": require_full_hash(
                stm32.get("deploy_result_sha256"), "pin stm32 deploy_result_sha256"
            ),
            "flash_receipt": pin_path(
                path.parent, stm32.get("flash_receipt"), "the STM32 flash receipt"
            ),
            "flash_receipt_sha256": require_full_hash(
                stm32.get("flash_receipt_sha256"), "pin stm32 flash_receipt_sha256"
            ),
        }
    app = data.get("app")
    if app is not None:
        if not isinstance(app, dict):
            raise CycleError("cycle pin app must be an object")
        for member in ("id", "label"):
            value = app.get(member)
            if value is not None and (
                not isinstance(value, str) or not 1 <= len(value) <= 32 or not value.isprintable()
            ):
                raise CycleError(f"cycle pin app.{member} must be 1..32 printable characters")
    return {
        "path": str(path),
        "sha256": sha256_file(path),
        "serial": serial_value,
        "cycle_count": cycle_count,
        "keys": list(keys),
        "key_interval_ms": interval,
        "input": INPUT_SOURCE,
        "artifacts": {
            "main_sha256": main_sha256,
            "extension_sha256": extension_sha256,
        },
        "app": dict(app) if app is not None else {},
        "stm32": stm32,
        "write_receipt": str(receipt.resolve()),
        "write_receipt_sha256": receipt_sha256,
    }


def read_write_receipt(pin):
    """Cross-check the operator write receipt against the pin; never contact a device."""
    path = Path(pin["write_receipt"])
    digest = sha256_file(path)
    if digest != pin["write_receipt_sha256"]:
        raise CycleError("write receipt SHA-256 does not match the pin")
    records = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise CycleError(f"write receipt is unreadable: {exc}") from exc
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CycleError(f"write receipt line {number} is not JSON: {exc}") from exc
        if not isinstance(record, dict) or type(record.get("schema")) is not int:
            raise CycleError(f"write receipt line {number} is not a schema-tagged record")
        if record["schema"] != 1:
            raise CycleError("write receipt has an unsupported schema")
        records.append(record)
    if len(records) != 2:
        raise CycleError("write receipt must contain exactly one start and one finish record")
    start, finish = records
    if start.get("event") != "start" or finish.get("event") != "finish":
        raise CycleError("write receipt records are not a start followed by a finish")
    if start.get("serial") != pin["serial"]:
        raise CycleError("write receipt serial does not match the pin")
    if start.get("main_sha256") != pin["artifacts"]["main_sha256"]:
        raise CycleError("write receipt main SHA-256 does not match the pin")
    if start.get("extension_sha256") != pin["artifacts"]["extension_sha256"]:
        raise CycleError("write receipt extension SHA-256 does not match the pin")
    if finish.get("status") != "pass":
        raise CycleError("write receipt finish status is not pass")
    if finish.get("checksums_verified") is not True:
        raise CycleError("write receipt does not report verified image checksums")
    if finish.get("failed_phase") is not None:
        raise CycleError("write receipt names a failed phase")
    return {
        "path": str(path),
        "sha256": digest,
        "serial": start["serial"],
        "usb_location": start.get("usb_location"),
        "port": start.get("port"),
        "main_sha256": start["main_sha256"],
        "extension_sha256": start["extension_sha256"],
        "loader_sha256": start.get("loader_sha256"),
        "ota2_retirement_acknowledged": start.get("ota2_retirement_acknowledged") is True,
        "checksums_verified": True,
        "normal_boot": finish.get("normal_boot"),
        "elapsed_seconds": finish.get("elapsed_seconds"),
    }


def _read_stage_lines(path, label):
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise CycleError(f"{label} is unreadable: {exc}") from exc
    records = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CycleError(f"{label} line {number} is not JSON: {exc}") from exc
        if not isinstance(record, dict) or not isinstance(record.get("stage"), str):
            raise CycleError(f"{label} line {number} is not a stage record")
        records.append(record)
    if not records:
        raise CycleError(f"{label} is empty")
    return records


def read_stm32_binding(pin):
    """Bind the live path to the pinned CDC bench ELF and its deploy evidence."""
    binding = pin.get("stm32")
    if binding is None:
        raise CycleError("pin has no STM32 CDC bench binding")
    elf = Path(binding["elf"])
    digest = sha256_file(elf)
    if digest != binding["elf_sha256"]:
        raise CycleError("STM32 bench ELF SHA-256 does not match the pin")
    try:
        image = elf.read_bytes()
    except OSError as exc:
        raise CycleError(f"STM32 bench ELF is unreadable: {exc}") from exc
    if not image.startswith(b"\x7fELF"):
        raise CycleError("STM32 bench ELF does not start with an ELF header")
    missing = [marker.decode("ascii") for marker in STM32_MARKERS if marker not in image]
    if missing:
        raise CycleError(
            "STM32 bench ELF lacks the CDC exercise command markers: " + ", ".join(missing)
        )

    deploy_path = Path(binding["deploy_result"])
    deploy_sha256 = sha256_file(deploy_path)
    if deploy_sha256 != binding["deploy_result_sha256"]:
        raise CycleError("STM32 deploy result SHA-256 does not match the pin")
    spec = read_json_object(deploy_path, "STM32 deploy result")
    if type(spec.get("schema_version")) is not int or spec["schema_version"] != 1:
        raise CycleError("STM32 deploy result has an unsupported schema_version")
    if spec.get("operation") != "crabit-deploy":
        raise CycleError("STM32 deploy result is not a crabit-deploy record")
    if spec.get("serial") != pin["serial"]:
        raise CycleError("STM32 deploy result serial does not match the pin")
    if spec.get("status") != "passed":
        raise CycleError("STM32 deploy result status is not passed")
    elf_spec = spec.get("elf")
    if not isinstance(elf_spec, dict) or elf_spec.get("sha256") != binding["elf_sha256"]:
        raise CycleError("STM32 deploy result ELF does not match the pinned bench ELF")
    if spec.get("entry") != "application_cdc":
        raise CycleError("STM32 deploy result did not use the application CDC entry")
    recovery = spec.get("recovery")
    flash = spec.get("flash")
    runtime = spec.get("runtime")
    if (
        not isinstance(recovery, dict)
        or not isinstance(flash, dict)
        or not isinstance(runtime, dict)
    ):
        raise CycleError("STM32 deploy result lacks recovery, flash or runtime evidence")
    if recovery.get("migrate") is not False or flash.get("migrate") is not False:
        raise CycleError("STM32 deploy result is not an ordinary non-migrating update")
    if flash.get("status") != "passed":
        raise CycleError("STM32 flash stage is not passed")
    if flash.get("handoff") != "completed":
        raise CycleError("STM32 deploy result did not complete the handoff")
    if flash.get("entry") != "application_cdc":
        raise CycleError("STM32 flash stage entry is not application_cdc")
    if flash.get("terminal_stage") != "application_cdc_returned":
        raise CycleError("STM32 deploy result did not return through application CDC")
    expected_device = rf"USB\VID_0483&PID_DF11\{pin['serial']}"
    if flash.get("rom_dfu_device") != expected_device:
        raise CycleError("STM32 ROM DFU instance does not match the pin serial")
    boot_sha256 = require_full_hash(recovery.get("boot_sha256"), "STM32 recovery boot_sha256")
    payload_sha256 = require_full_hash(
        recovery.get("payload_sha256"), "STM32 recovery payload_sha256"
    )
    app_bytes = _integer(recovery.get("app_bytes"), "STM32 recovery app_bytes", 1)
    app_crc = recovery.get("app_crc")
    if not isinstance(app_crc, str) or not re.fullmatch(r"0x[0-9A-Fa-f]{1,8}", app_crc):
        raise CycleError("STM32 recovery app_crc is invalid")
    for member, value in (
        ("payload_sha256", payload_sha256),
        ("boot_sha256", boot_sha256),
        ("app_bytes", app_bytes),
        ("app_crc", app_crc),
    ):
        if flash.get(member) != value:
            raise CycleError(f"STM32 deploy result disagrees on recovery {member}")
    if runtime.get("status") != "verified":
        raise CycleError("STM32 deploy-time UI verification is not verified")
    if runtime.get("normal_mode") != "cdc_break_verified":
        raise CycleError("STM32 deploy-time UI verification lacks a normal-mode proof")
    if runtime.get("restore_confirmed") is not True:
        raise CycleError("STM32 deploy-time UI verification lacks display restore")
    deploy_confirmed = _integer(
        runtime.get("confirmed_seq"), "STM32 deploy runtime confirmed_seq", 1
    )
    deploy_closed = _integer(runtime.get("closed_seq"), "STM32 deploy runtime closed_seq", 2)
    if deploy_closed <= deploy_confirmed:
        raise CycleError("STM32 deploy runtime close does not follow its claim")

    receipt = Path(binding["flash_receipt"])
    receipt_sha256 = sha256_file(receipt)
    if receipt_sha256 != binding["flash_receipt_sha256"]:
        raise CycleError("STM32 flash receipt SHA-256 does not match the pin")
    declared = Path(str(flash.get("receipt") or ""))
    if not declared.is_absolute():
        declared = deploy_path.parent / declared
    if declared.resolve() != receipt.resolve():
        raise CycleError("STM32 deploy result names a different flash receipt")
    rows = _read_stage_lines(receipt, "STM32 flash receipt")
    stages = [row["stage"] for row in rows]
    stopped = next((row for row in rows if row["stage"] in ("stopped", "failed", "error")), None)
    if stopped is not None:
        raise CycleError(
            "STM32 flash receipt records a stopped stage: "
            + str(stopped.get("reason") or "no reason recorded")
        )
    if stages != list(deploy.RECOVERY_STAGES):
        raise CycleError("STM32 flash receipt stage sequence is not the ordinary recovery sequence")
    planned = rows[0]
    if type(planned.get("schema_version")) is not int or planned["schema_version"] != 1:
        raise CycleError("STM32 flash receipt plan has an unsupported schema_version")
    if planned.get("serial") != pin["serial"]:
        raise CycleError("STM32 flash receipt serial does not match the pin")
    if planned.get("elf_sha256") != binding["elf_sha256"]:
        raise CycleError("STM32 flash receipt ELF does not match the pinned bench ELF")
    if (
        require_full_hash(planned.get("payload_sha256"), "STM32 flash receipt payload_sha256")
        != payload_sha256
    ):
        raise CycleError("STM32 flash receipt disagrees on payload_sha256")
    if (
        require_full_hash(planned.get("boot_sha256"), "STM32 flash receipt boot_sha256")
        != boot_sha256
    ):
        raise CycleError("STM32 flash receipt disagrees on boot_sha256")
    if _integer(planned.get("app_bytes"), "STM32 flash receipt app_bytes", 1) != app_bytes:
        raise CycleError("STM32 flash receipt disagrees on app_bytes")
    if planned.get("app_crc") != app_crc:
        raise CycleError("STM32 flash receipt disagrees on app_crc")
    if planned.get("migrate") is not False:
        raise CycleError("STM32 flash receipt is not an ordinary non-migrating update")
    record_sha256 = require_full_hash(
        planned.get("record_sha256"), "STM32 flash receipt record_sha256"
    )
    if (
        require_full_hash(flash.get("record_sha256"), "STM32 deploy result record_sha256")
        != record_sha256
    ):
        raise CycleError("STM32 deploy result disagrees on the record SHA-256")

    def single_stage(name, label):
        found = [row for row in rows if row["stage"] == name]
        if len(found) != 1:
            raise CycleError(f"STM32 flash receipt lacks one {label} stage")
        return found[0]

    matched = single_stage("rom_dfu_matched", "ROM DFU match")
    if matched.get("device") != expected_device:
        raise CycleError("STM32 flash receipt ROM DFU instance does not match the pin serial")
    boot_stage = single_stage("boot_verified", "boot verification")
    if boot_stage.get("sha256") != boot_sha256:
        raise CycleError("STM32 flash receipt does not verify the pinned resident boot")
    app_stage = single_stage("app_readback_verified", "application readback")
    if app_stage.get("payload_sha256") != payload_sha256:
        raise CycleError("STM32 flash receipt does not verify the pinned payload readback")
    commit_stage = single_stage("commit_readback_verified", "commit readback")
    if commit_stage.get("record_sha256") != record_sha256:
        raise CycleError("STM32 flash receipt does not verify the pinned commit readback")
    single_stage("go_confirmed", "go confirmation")
    return {
        "status": "verified",
        "serial": pin["serial"],
        "elf": {
            "path": str(elf),
            "sha256": digest,
            "cdc_markers": [marker.decode("ascii") for marker in STM32_MARKERS],
        },
        "cdc_input_compiled": True,
        "deploy_result": {"path": str(deploy_path), "sha256": deploy_sha256},
        "flash_receipt": {
            "path": str(receipt),
            "sha256": receipt_sha256,
            "terminal_stage": "application_cdc_returned",
        },
        "entry": "application_cdc",
        "recovery": {
            "boot_sha256": boot_sha256,
            "payload_sha256": payload_sha256,
            "app_bytes": app_bytes,
            "app_crc": app_crc,
            "migrate": False,
        },
        "recovery_verified": True,
        "deploy_runtime": {
            "status": "verified",
            "normal_mode": runtime["normal_mode"],
            "session": runtime.get("session"),
            "confirmed_seq": deploy_confirmed,
            "closed_seq": deploy_closed,
            "restore_confirmed": True,
        },
    }


def _integer(value, label, low=0, high=MAX_UINT32):
    if type(value) is not int or not low <= value <= high:
        raise CycleError(f"{label} is not an integer in {low}..{high}")
    return value


def _record_fields(value):
    if not isinstance(value, dict):
        raise CycleError("diagnostic record must be a JSON object")
    for member in ("seq", "observed_ms", "session_or_request", "a", "b"):
        _integer(value.get(member), f"diagnostic {member}")
    if value.get("source") not in ("stm32", "bw16"):
        raise CycleError("diagnostic source must be stm32 or bw16")
    if not isinstance(value.get("event"), str) or not EVENT_NAME.fullmatch(value["event"]):
        raise CycleError("diagnostic event name is invalid")
    return {
        "seq": value["seq"],
        "source": value["source"],
        "observed_ms": value["observed_ms"],
        "session_or_request": value["session_or_request"],
        "event": value["event"],
        "a": value["a"],
        "b": value["b"],
    }


def read_events(path, report, ui, frames, session):
    """Read the complete raw capture and prove it matches the report."""
    try:
        lines = Path(path).read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise CycleError(f"events.jsonl is unreadable: {exc}") from exc
    if not lines:
        raise CycleError("events.jsonl is empty")
    records = []
    for number, line in enumerate(lines, 1):
        if not line:
            raise CycleError(f"events.jsonl line {number} is blank")
        try:
            record = _record_fields(json.loads(line))
        except json.JSONDecodeError as exc:
            raise CycleError(f"events.jsonl line {number} is not JSON: {exc}") from exc
        records.append(record)
    expected = ui["baseline_seq"] + 1
    for record in records:
        if record["seq"] != expected:
            raise CycleError(
                f"events.jsonl is not consecutive from the baseline at seq {record['seq']}"
            )
        expected += 1
    if report.get("events") != len(records):
        raise CycleError("report event count does not match events.jsonl")
    prior_tick = ui["baseline_tick"]
    for record in records:
        if record["observed_ms"] < prior_tick:
            raise CycleError("STM32 observation clock moved backwards in events.jsonl")
        prior_tick = record["observed_ms"]
    stm32 = [record for record in records if record["source"] == "stm32"]
    bw16 = [record for record in records if record["source"] == "bw16"]
    if not stm32 or not bw16:
        raise CycleError("events.jsonl lacks one of the two diagnostic sources")
    if report.get("last", {}).get("stm32") != stm32[-1]:
        raise CycleError("report last stm32 record does not match events.jsonl")
    if report.get("last", {}).get("bw16") != bw16[-1]:
        raise CycleError("report last bw16 record does not match events.jsonl")
    if any(record["event"] == "FAILED" for record in records):
        raise CycleError("events.jsonl records a FAILED stage")

    nonce_value = int(ui["nonce"], 16)
    requests = [
        record
        for record in stm32
        if record["event"] == "UI_DIAG_REQUEST" and record["a"] == nonce_value
    ]
    if len(requests) != 1:
        raise CycleError("events.jsonl lacks exactly one correlated UI_DIAG_REQUEST")
    if requests[0]["session_or_request"] != session or requests[0]["b"] != 1:
        raise CycleError("UI_DIAG_REQUEST did not allocate and queue the stated session")
    claims = [
        record
        for record in stm32
        if record["event"] == "UI_CLAIM_CONFIRMED"
        and record["session_or_request"] == session
        and record["b"] == 0
    ]
    if len(claims) != 1 or claims[0]["seq"] != ui["confirmed_seq"]:
        raise CycleError("events.jsonl lacks exactly one matched UI_CLAIM_CONFIRMED")
    closed = [
        record
        for record in stm32
        if record["event"] == "UI_DIAG_CLOSED"
        and record["a"] == nonce_value
        and record["session_or_request"] == session
    ]
    if len(closed) != 1 or closed[0]["b"] != 1:
        raise CycleError("events.jsonl lacks one confirmed UI_DIAG_CLOSED")
    if closed[0]["seq"] != ui["closed_seq"] or stm32[-1] != closed[0]:
        raise CycleError("the last stm32 record is not this session's confirmed close")

    observed_frames = [
        {"seq": record["seq"], "observed_ms": record["observed_ms"], "digest": f"{record['b']:08x}"}
        for record in bw16
        if record["event"] == "UI_FRAME"
    ]
    if observed_frames != frames:
        raise CycleError("report frames do not match the UI_FRAME records in events.jsonl")
    for frame in observed_frames:
        if not ui["confirmed_seq"] < frame["seq"] <= ui["closed_seq"]:
            raise CycleError("a UI_FRAME record falls outside the claimed session")
    uart_errors = sum(1 for record in records if record["event"] == "UART_ERROR")
    return {"records": len(records), "bw16_records": len(bw16), "uart_errors": uart_errors}


def read_session(directory, pin, previous=None):
    """Validate one cycle receipt directory; freshness depends on its predecessor."""
    directory = Path(directory).resolve()
    if not directory.is_dir():
        raise CycleError("session directory does not exist")
    report_path = directory / "report.json"
    events_path = directory / "events.jsonl"
    report = read_json_object(report_path, "session report")
    if report.get("serial") != pin["serial"]:
        raise CycleError("session serial does not match the pin")
    if report.get("normal_mode") != "cdc_break_verified":
        raise CycleError("session lacks a fresh normal-mode proof")
    missing = report.get("history_missing")
    if type(missing) is not int or missing != 0:
        raise CycleError("session history has missing records")
    if report.get("status") != ACCEPTED_STATUS:
        raise CycleError(f"session status is not {ACCEPTED_STATUS}")
    if report.get("bw16_event_observed") is not True:
        raise CycleError("session did not observe a BW16 record")
    ui = report.get("ui")
    if not isinstance(ui, dict):
        raise CycleError("session report has no ui object")
    if ui.get("input_source") != INPUT_SOURCE:
        raise CycleError(f"session input_source is not {INPUT_SOURCE}")
    if ui.get("start_reply") != "QUEUED":
        raise CycleError("session UI start was not accepted")
    if ui.get("keys_queued") != pin["keys"]:
        raise CycleError("session queued keys do not match the pin")
    if ui.get("key_interval_ms") != pin["key_interval_ms"]:
        raise CycleError("session key interval does not match the pin")
    nonce = ui.get("nonce")
    if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
        raise CycleError("session nonce is invalid")
    baseline_seq = _integer(ui.get("baseline_seq"), "session baseline_seq")
    baseline_tick = _integer(ui.get("baseline_tick"), "session baseline_tick")
    drained = _integer(ui.get("drained"), "session drained")
    if drained > baseline_seq:
        raise CycleError("session drained count exceeds the baseline")
    confirmed_seq = _integer(ui.get("confirmed_seq"), "session confirmed_seq", 1)
    closed_seq = _integer(ui.get("closed_seq"), "session closed_seq", 1)
    session = _integer(ui.get("session"), "session id", 0x8000, 0xFFFF)
    if not baseline_seq < confirmed_seq < closed_seq:
        raise CycleError("session stage sequence is not increasing")
    if ui.get("restore_confirmed") is not True:
        raise CycleError("session did not confirm STM32 display restore")

    frames = ui.get("frames")
    if not isinstance(frames, list) or not frames:
        raise CycleError("session reported no BW16 frames")
    checked = []
    for frame in frames:
        if not isinstance(frame, dict):
            raise CycleError("session frame entry is not an object")
        seq = _integer(frame.get("seq"), "frame seq", 1)
        tick = _integer(frame.get("observed_ms"), "frame observed_ms")
        digest = frame.get("digest")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise CycleError("session frame digest is invalid")
        if not confirmed_seq < seq <= closed_seq:
            raise CycleError("session frame falls outside the claimed session")
        if checked and (seq <= checked[-1]["seq"] or tick < checked[-1]["observed_ms"]):
            raise CycleError("session frames are not ordered")
        checked.append({"seq": seq, "observed_ms": tick, "digest": digest})
    digests = [frame["digest"] for frame in checked]
    distinct = len(dict.fromkeys(digests))
    if distinct < 3:
        raise CycleError(f"too few distinct BW16 frames: {distinct}")
    if digests[-1] not in digests[:-1]:
        raise CycleError("BW16 did not return to a previously rendered frame")
    if ui.get("frames_distinct") != distinct:
        raise CycleError("session frames_distinct does not match its frames")
    if ui.get("frame_proof") != "returned_to_previous_frame":
        raise CycleError("session frame proof is not a return to a previous frame")
    last_stage = report.get("last_stage", {})
    claim = last_stage.get("stm32") if isinstance(last_stage, dict) else None
    if (
        not isinstance(claim, dict)
        or claim.get("event") != "UI_CLAIM_CONFIRMED"
        or claim.get("session_or_request") != session
        or claim.get("b") != 0
        or claim.get("seq") != confirmed_seq
    ):
        raise CycleError("report last_stage is not this session's matched claim")
    last = report.get("last", {})
    closed = last.get("stm32") if isinstance(last, dict) else None
    if (
        not isinstance(closed, dict)
        or closed.get("event") != "UI_DIAG_CLOSED"
        or closed.get("a") != int(nonce, 16)
        or closed.get("session_or_request") != session
        or closed.get("b") != 1
        or closed.get("seq") != closed_seq
    ):
        raise CycleError("report last record is not this session's confirmed close")
    last_bw16 = last.get("bw16") if isinstance(last, dict) else None
    if not isinstance(last_bw16, dict) or last_bw16.get("source") != "bw16":
        raise CycleError("report last bw16 record is missing or invalid")
    if previous is not None:
        if baseline_seq < previous["closed_seq"]:
            raise CycleError("capture baseline overlaps the previous session")
        if baseline_tick < previous["closed_observed_ms"]:
            raise CycleError("capture baseline is older than the previous session's close")
    evidence = read_events(events_path, report, ui, checked, session)
    counts = report.get("event_counts")
    if not isinstance(counts, dict) or type(counts.get("UART_ERROR", 0)) is not int:
        raise CycleError("session event_counts is invalid")
    if counts.get("UART_ERROR", 0) < 0:
        raise CycleError("session UART error count is invalid")
    if counts.get("UART_ERROR", 0) != evidence["uart_errors"]:
        raise CycleError("session UART error count does not match events.jsonl")
    return {
        "directory": str(directory),
        "report_sha256": sha256_file(report_path),
        "events_sha256": sha256_file(events_path),
        "events": evidence["records"],
        "bw16_records": evidence["bw16_records"],
        "nonce": nonce,
        "session": session,
        "baseline_seq": baseline_seq,
        "baseline_tick": baseline_tick,
        "confirmed_seq": confirmed_seq,
        "closed_seq": closed_seq,
        "closed_observed_ms": closed["observed_ms"],
        "keys_queued": list(ui["keys_queued"]),
        "key_interval_ms": ui["key_interval_ms"],
        "input_source": INPUT_SOURCE,
        "frames": len(checked),
        "frames_distinct": distinct,
        "first_digest": digests[0],
        "last_digest": digests[-1],
        "returned_to_prior_frame": True,
        "prior_frame_identified_as_launcher": False,
        "last_bw16_event": last_bw16["event"],
        "restore_confirmed": True,
        "normal_mode": report["normal_mode"],
        "history_missing": 0,
        "uart_errors_observed": evidence["uart_errors"],
    }


def check_cycles(pin, session_dirs, baseline_floor=None):
    """Evaluate cycles in order; the first failure ends the set."""
    cycles = []
    failure = None
    seen_dirs = set()
    seen_nonces = set()
    seen_sessions = set()
    previous = None
    for index, directory in enumerate(session_dirs, 1):
        try:
            resolved = Path(directory).resolve()
            if resolved in seen_dirs:
                raise CycleError("session directory was already used by an earlier cycle")
            seen_dirs.add(resolved)
            summary = read_session(resolved, pin, previous)
            if index == 1 and baseline_floor is not None:
                if summary["baseline_seq"] < baseline_floor:
                    raise CycleError(
                        "first capture baseline precedes the pinned deploy runtime "
                        f"close seq {baseline_floor}"
                    )
            if summary["nonce"] in seen_nonces:
                raise CycleError("session nonce was already used by an earlier cycle")
            if summary["session"] in seen_sessions:
                raise CycleError("session id was already used by an earlier cycle")
        except CycleError as exc:
            failure = {
                "cycle": index,
                "directory": str(directory),
                "reason": str(exc),
            }
            break
        except OSError as exc:
            failure = {
                "cycle": index,
                "directory": str(directory),
                "reason": f"session evidence unreadable: {exc}",
            }
            break
        seen_nonces.add(summary["nonce"])
        seen_sessions.add(summary["session"])
        summary["cycle"] = index
        cycles.append(summary)
        previous = summary
    return cycles, failure


def result_document(mode, pin, write_receipt, stm32_binding, cycles, failure, *, device_access):
    """One result document; the static limits are part of every outcome."""
    expected = pin["cycle_count"]
    complete = failure is None and write_receipt is not None and len(cycles) == expected
    bound = stm32_binding is not None and stm32_binding.get("status") == "verified"
    accepted = complete and bound and expected == DEFAULT_CYCLES
    document = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "mode": mode,
        "status": "pass" if accepted else ("partial" if complete else "fail"),
        "cycle_count_expected": expected,
        "cycle_count_recorded": len(cycles),
        "pin": {
            "path": pin["path"],
            "sha256": pin["sha256"],
            "serial": pin["serial"],
            "app": pin["app"],
            "keys": pin["keys"],
            "key_interval_ms": pin["key_interval_ms"],
            "input": pin["input"],
            "artifacts": pin["artifacts"],
            "write_receipt_sha256": pin["write_receipt_sha256"],
            "stm32_binding_declared": pin["stm32"] is not None,
        },
        "deploy_runtime_baseline_floor": (
            stm32_binding["deploy_runtime"]["closed_seq"] if bound else None
        ),
        "write_receipt": write_receipt,
        "stm32_binding": stm32_binding,
        "cycles": cycles,
        "failure": failure,
        "claims": {
            "input": "software CDC logical keys; not a physical button press",
            "artifact_binding": (
                "operator-supplied BW16 write receipt and STM32 deploy evidence; "
                "no on-device hash readback"
            ),
            "stm32_cdc_bench_bound": bound,
            "cdc_input_compiled": bool(bound and stm32_binding.get("cdc_input_compiled")),
            "on_device_hash_readback": False,
            "installed_artifacts_proven": False,
            "physical_input": False,
            "physical_escape": False,
            "a6_physical_claim": False,
            "frame_evidence": (
                "last digest equals a frame already rendered earlier in the session; "
                "that frame is not necessarily an identifiable launcher"
            ),
            "waveform_evidence": False,
            "power_state_measured": False,
            "heap_high_water_measured": False,
            "flashing": False,
            "device_access": device_access,
            "retries": 0,
            "resets": 0,
            "timing_changed": False,
        },
        "limitations": list(LIMITATIONS),
    }
    return document


def _write_result(directory, document):
    path = Path(directory) / "result.json"
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def _prepare_output(directory):
    """Fail closed on an existing path: evidence always goes to a fresh directory."""
    directory = Path(directory).resolve()
    if directory.exists():
        raise OSError(f"output directory already exists: {directory}")
    directory.mkdir(parents=True)
    return directory


def check(pin_path, session_dirs, output):
    """Offline: judge operator-collected receipts without opening a device."""
    pin = read_pin(pin_path)
    if len(session_dirs) != pin["cycle_count"]:
        raise CycleError("supply exactly cycle_count session directories")
    output = _prepare_output(output)
    write_receipt = None
    stm32_binding = None
    failure = None
    cycles = []
    try:
        write_receipt = read_write_receipt(pin)
    except (CycleError, OSError) as exc:
        failure = {"cycle": 0, "directory": None, "reason": f"BW16 binding: {exc}"}
    if failure is None and pin["stm32"] is not None:
        try:
            stm32_binding = read_stm32_binding(pin)
        except (CycleError, OSError) as exc:
            failure = {"cycle": 0, "directory": None, "reason": f"STM32 binding: {exc}"}
    if failure is None:
        floor = stm32_binding["deploy_runtime"]["closed_seq"] if stm32_binding else None
        cycles, failure = check_cycles(pin, session_dirs, floor)
    document = result_document(
        "offline_check",
        pin,
        write_receipt,
        stm32_binding,
        cycles,
        failure,
        device_access="none",
    )
    path = _write_result(output, document)
    return document, path


def _partial_cycle(directory, pin, previous):
    """Attach whatever a stopped delegation already wrote, without counting it."""
    path = Path(directory)
    if not (path / "report.json").is_file() or not (path / "events.jsonl").is_file():
        return None
    try:
        return read_session(path, pin, previous)
    except (CycleError, OSError):
        return None


def orchestrate(pin_path, serial, run_dir, seconds):
    """Explicit development mode: delegate every cycle to the reviewed CLI."""
    pin = read_pin(pin_path)
    if not isinstance(serial, str) or not SERIAL.fullmatch(serial):
        raise CycleError("--serial must be exactly 12 uppercase hexadecimal characters")
    if serial != pin["serial"]:
        raise CycleError("--serial does not match the pin")
    if not 0 < seconds <= 600:
        raise CycleError("--seconds must be in (0, 600]")
    if pin["stm32"] is None:
        raise CycleError("live run requires the STM32 CDC bench binding in the pin")
    if not DEBUG_TOOL.is_file():
        raise CycleError(f"reviewed debug CLI is missing: {DEBUG_TOOL}")
    run_dir = _prepare_output(run_dir)
    write_receipt = None
    stm32_binding = None
    failure = None
    cycles = []
    started = 0
    try:
        write_receipt = read_write_receipt(pin)
        stm32_binding = read_stm32_binding(pin)
    except (CycleError, OSError) as exc:
        failure = {"cycle": 0, "directory": None, "reason": f"binding: {exc}"}
    previous = None
    baseline_floor = stm32_binding["deploy_runtime"]["closed_seq"] if stm32_binding else None
    timeout = delegated_timeout(seconds)
    log_errors = []
    if failure is None:
        for index in range(1, pin["cycle_count"] + 1):
            cycle_dir = run_dir / f"cycle-{index:02d}"
            argv = [
                sys.executable,
                str(DEBUG_TOOL),
                "exercise-bw16",
                "--serial",
                serial,
                "--output",
                str(cycle_dir),
                "--seconds",
                str(seconds),
                "--keys",
                *pin["keys"],
                "--key-interval-ms",
                str(pin["key_interval_ms"]),
                "--require-frame-change",
                "--prove-normal-mode",
                "--execute",
            ]
            started = index
            log = run_dir / f"cycle-{index:02d}.cli.log"
            try:
                completed = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                log_error = _write_cli_log(log, argv, "timeout", exc.stdout, exc.stderr)
                if log_error:
                    log_errors.append({"cycle": index, "error": log_error})
                failure = {
                    "cycle": index,
                    "directory": str(cycle_dir),
                    "reason": f"exercise-bw16 timed out after {timeout}s; not retried",
                }
                partial = _partial_cycle(cycle_dir, pin, previous)
                if partial is not None:
                    failure["partial_cycle"] = partial
                break
            except OSError as exc:
                failure = {
                    "cycle": index,
                    "directory": str(cycle_dir),
                    "reason": f"exercise-bw16 could not start: {exc}",
                }
                break
            log_error = _write_cli_log(
                log, argv, completed.returncode, completed.stdout, completed.stderr
            )
            if log_error:
                log_errors.append({"cycle": index, "error": log_error})
            if completed.returncode != 0:
                failure = {
                    "cycle": index,
                    "directory": str(cycle_dir),
                    "reason": f"exercise-bw16 exited {completed.returncode}; not retried",
                }
                partial = _partial_cycle(cycle_dir, pin, previous)
                if partial is not None:
                    failure["partial_cycle"] = partial
                break
            failure_cycle = {
                "cycle": index,
                "directory": str(cycle_dir),
                "reason": None,
            }
            try:
                summary = read_session(cycle_dir, pin, previous)
                if index == 1 and baseline_floor is not None:
                    if summary["baseline_seq"] < baseline_floor:
                        raise CycleError(
                            "first capture baseline precedes the pinned deploy runtime "
                            f"close seq {baseline_floor}"
                        )
                seen_nonces = {cycle["nonce"] for cycle in cycles}
                seen_sessions = {cycle["session"] for cycle in cycles}
                if summary["nonce"] in seen_nonces:
                    raise CycleError("session nonce was already used by an earlier cycle")
                if summary["session"] in seen_sessions:
                    raise CycleError("session id was already used by an earlier cycle")
            except CycleError as exc:
                failure_cycle["reason"] = str(exc)
                failure = failure_cycle
                break
            except OSError as exc:
                failure_cycle["reason"] = f"session evidence unreadable: {exc}"
                failure = failure_cycle
                break
            summary["cycle"] = index
            cycles.append(summary)
            previous = summary
    document = result_document(
        "orchestrated",
        pin,
        write_receipt,
        stm32_binding,
        cycles,
        failure,
        device_access="existing crabit_debug exercise-bw16 CLI only",
    )
    document["orchestration"] = {
        "run_directory": str(run_dir),
        "debug_tool": str(DEBUG_TOOL),
        "serial": serial,
        "seconds": seconds,
        "confirm_development_mode": True,
        "cycles_started": started,
        "subprocess_timeout_seconds": timeout,
        "log_write_errors": log_errors,
        "reused_receipts": False,
    }
    path = _write_result(run_dir, document)
    return document, path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    offline = sub.add_parser(
        "check", help="Validate operator-collected cycle receipts without a device"
    )
    offline.add_argument("--pin", type=Path, required=True, help="Operator cycle pin JSON")
    offline.add_argument("--output", type=Path, required=True, help="New directory for result.json")
    offline.add_argument(
        "sessions", nargs="+", type=Path, help="One receipt directory per cycle, in order"
    )
    live = sub.add_parser(
        "run",
        help="Delegate cycles to the reviewed exercise-bw16 CLI (development opt-in)",
    )
    live.add_argument("--pin", type=Path, required=True, help="Operator cycle pin JSON")
    live.add_argument("--run", type=Path, required=True, help="New run directory")
    live.add_argument("--serial", required=True)
    live.add_argument("--seconds", type=float, default=45.0)
    live.add_argument("--execute", required=True, action="store_true")
    live.add_argument(
        "--confirm-development-mode",
        required=True,
        action="store_true",
        help="Acknowledge a development watch with CDC input enabled and no physical claim",
    )
    args = parser.parse_args(argv)
    try:
        if args.action == "check":
            document, path = check(args.pin, args.sessions, args.output)
        else:
            document, path = orchestrate(
                args.pin,
                args.serial,
                args.run,
                args.seconds,
            )
    except (CycleError, OSError) as exc:
        print(f"Cycle evidence not started: {exc}", file=sys.stderr)
        return 2
    print(
        f"{document['status']}: {document['cycle_count_recorded']}/"
        f"{document['cycle_count_expected']} cycles; {path}"
    )
    if document["failure"]:
        failure = document["failure"]
        print(f"cycle {failure['cycle']}: {failure['reason']}", file=sys.stderr)
    return 0 if document["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
