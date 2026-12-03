"""Collect one development-only STM32 App runtime proof over normal-mode CDC."""

import re
import secrets
import time

if __package__:
    from . import crabit_cdc, crabit_debug
else:
    import crabit_cdc
    import crabit_debug


SENSOR_FIELDS = {
    "accel": ("x", "y", "z"),
    "pressure": ("pa",),
    "temperature": ("mc",),
}
SENSOR_STATUS = ("not_supported", "no_sample", "valid", "stale", "fault")
MEMORY_FIELDS = dict.fromkeys(
    ("ui_free", "ui_largest", "rtos_free", "rtos_min", "stack_min"),
    r"0|[1-9][0-9]{0,9}",
)
UI_MIN_FIELD = {"ui_min": MEMORY_FIELDS["ui_free"]}


def cleanup_reason(reader, prefix, app_id, build_id, deadline):
    """Read the existing session's terminal failure, without sending any commands."""
    deadline = min(deadline, time.monotonic() + 1.5)
    terminal = (
        rf"step=done result=fail app={re.escape(app_id)} build={re.escape(build_id)}"
        r" elapsed=[0-9]{1,10} reason=([a-z_]{1,32})"
    )
    try:
        # Only the root and done records can follow an early exit.
        for _ in range(2):
            reply = reader.read_reply(prefix, deadline)
            if reply is None:
                break
            if match := re.fullmatch(terminal, reply.decode("ascii", errors="replace")):
                return f"; firmware reason={match[1]}"
    except OSError:
        # A disconnected port must not hide the original proof mismatch.
        pass
    return ""


def read_proof(reader, nonce, app_id, build_id, *, dashboard=False):
    """A lost, reordered, stale or failed stage cannot produce a passing report."""
    prefix = b"CRABIT:SDK:PROOF " + nonce + b" "
    exact = {"app": app_id, "build": build_id}
    timer_steps = (
        ("input", {"action": "ok", "pages": "2"}, {}),
        (
            "update",
            {"samples": "4", "changes": "3"},
            {"first": r"[0-9a-f]{8}", "last": r"[0-9a-f]{8}"},
        ),
    )
    dashboard_steps = (
        ("frame", {}, {"digest": r"[0-9a-f]{8}"}),
        *(
            (
                name,
                {},
                {
                    "status": r"[0-4]",
                    **dict.fromkeys(("age", "seq", "at"), r"0|[1-9][0-9]{0,9}"),
                    **dict.fromkeys(fields, r"na|0|-?[1-9][0-9]{0,9}"),
                },
            )
            for name, fields in SENSOR_FIELDS.items()
        ),
    )
    steps = (
        ("arm", {**exact, "pages": "1"}, {}),
        (
            "enter",
            {"pages": "2", **({"launch": "DASHBOARD"} if dashboard else {})},
            {} if dashboard else {"launch": r"[!-~]{1,16}"},
        ),
        *(dashboard_steps if dashboard else timer_steps),
        ("exit", {"pages": "1"}, {}),
        ("root", {"pages": "1"}, {"digest": r"[0-9a-f]{8}", "match": r"[01]"}),
        ("done", exact, {"elapsed": r"[1-9][0-9]{0,3}"}),
    )
    deadline = time.monotonic() + 8
    proof = []
    for step, expected, patterns in steps:
        reply = reader.read_reply(prefix, deadline)
        if reply is None:
            raise ValueError(f"SDK App proof timed out waiting for {step}")
        text = reply.decode("ascii", errors="replace")
        fields = {}
        for field in text.split():
            key, sep, value = field.partition("=")
            if not sep or not value or key in fields:
                raise ValueError(f"Malformed SDK App proof: {text}")
            fields[key] = value
        expected = {"step": step, "result": "ok", **expected}
        if step in ("arm", "root") and fields.keys() & (MEMORY_FIELDS.keys() | UI_MIN_FIELD.keys()):
            patterns = {**patterns, **MEMORY_FIELDS}
            if step == "root" and "ui_min" in fields:
                patterns.update(UI_MIN_FIELD)
        if (
            fields.keys() != (expected.keys() | patterns.keys())
            or any(fields[key] != value for key, value in expected.items())
            or any(not re.fullmatch(pattern, fields[key]) for key, pattern in patterns.items())
        ):
            reason = ""
            if step != "exit" and fields.get("step") == "exit":
                reason = cleanup_reason(reader, prefix, app_id, build_id, deadline)
            raise ValueError(f"SDK App proof failed at {step}: {text}{reason}")
        proof.append(fields)
    memory_samples(proof)
    return proof


def memory_samples(stages):
    """Return paired byte counts; never present missing legacy fields as zero."""
    before, after = stages[0], stages[-2]
    if "ui_free" not in before and "ui_free" not in after:
        return None
    if "ui_free" not in before or "ui_free" not in after:
        raise ValueError("Unpaired SDK App memory snapshots")
    samples = [{key: int(stage[key]) for key in MEMORY_FIELDS} for stage in (before, after)]
    for sample in samples:
        if (
            any(value > 0xFFFFFFFF for value in sample.values())
            or sample["ui_largest"] > sample["ui_free"]
            or sample["rtos_min"] > sample["rtos_free"]
        ):
            raise ValueError(f"Inconsistent SDK App memory snapshot: {sample}")
    if any(samples[1][field] > samples[0][field] for field in ("rtos_min", "stack_min")):
        raise ValueError("SDK App memory low-water marks increased during the session")
    result = {"before": samples[0], "after": samples[1]}
    if "ui_min" in after:
        ui_min = int(after["ui_min"])
        if not 0 <= ui_min <= min(sample["ui_free"] for sample in samples):
            raise ValueError("Inconsistent SDK App session UI pool low-water mark")
        result["ui_session_min"] = ui_min
    return result


def dashboard_samples(stages):
    """Convert validated wire fields to measured units; never fill missing values."""
    samples = {}
    for stage in stages:
        name = stage["step"]
        if name not in SENSOR_FIELDS:
            continue
        status = int(stage["status"])
        age, seq, at = (int(stage[field]) for field in ("age", "seq", "at"))
        values = {
            field: None if stage[field] == "na" else int(stage[field])
            for field in SENSOR_FIELDS[name]
        }
        has_values = all(val is not None for val in values.values())
        if (
            any(val > 0xFFFFFFFF for val in (age, seq, at))
            or any(val is not None and not -(2**31) <= val < 2**31 for val in values.values())
            or (status in (2, 3) and (not seq or not has_values))
            or (status not in (2, 3) and any(val is not None for val in values.values()))
            or (status == 2 and age > 1500)
            or (status == 3 and age <= 1500)
        ):
            raise ValueError(f"Inconsistent Dashboard sensor proof: {stage}")
        values_si = {
            {"x": "x_m_s2", "y": "y_m_s2", "z": "z_m_s2", "pa": "pressure_pa", "mc": "temp_c"}[
                field
            ]: (val / 1000 if val is not None and field != "pa" else val)
            for field, val in values.items()
        }
        samples[name] = {
            "status": SENSOR_STATUS[status],
            "age_ms": age if seq else None,
            "sequence": seq,
            "sampled_at_ms": at if seq else None,
            **values_si,
        }
    return samples


def verify(port, serial_number, app_id, build_id, *, dashboard=False):
    from serial import Serial
    from serial.tools import list_ports

    identity = crabit_debug.select_identity(list_ports.comports(), serial_number)
    if identity[0].upper() != port.upper():
        raise ValueError("Selected COM port does not uniquely match the requested Crabit serial")

    def check_identity():
        if crabit_debug.select_identity(list_ports.comports(), serial_number) != identity:
            raise ValueError("Crabit CDC identity/location changed during SDK verification")

    nonce = secrets.randbelow(0xFFFFFFFF) + 1
    token = f"{nonce:08x}".encode("ascii")
    with Serial(port=None, baudrate=115200, timeout=0.05, write_timeout=1) as conn:
        conn.dtr = conn.rts = False
        conn.port = identity[0]
        conn.open()
        check_identity()
        crabit_cdc.prove_normal_mode(conn)
        check_identity()
        reader = crabit_debug.Reader(conn)
        request = b"CRABIT:SDK:VERIFY:" + build_id.encode("ascii") + b" " + token + b"\n"
        reader.send(request, "Incomplete SDK App verification request")
        ack = reader.read_reply(b"CRABIT:SDK:VERIFY " + token + b" ", time.monotonic() + 2)
        if ack != b"QUEUED":
            raise ValueError(f"SDK App verification was not queued: {ack!r}")
        stages = read_proof(reader, token, app_id, build_id, dashboard=dashboard)
        check_identity()
    samples = dashboard_samples(stages) if dashboard else {}
    sensors_verified = samples.keys() == SENSOR_FIELDS.keys() and all(
        sample["status"] == "valid" for sample in samples.values()
    )
    return {
        "app_verified": sensors_verified if dashboard else True,
        # The firmware verifies depth, owner and a settled frame. A clock or
        # status update can legitimately change the pixels of the same root.
        "root_frame_matches_entry": stages[-2]["match"] == "1",
        "memory_bytes": memory_samples(stages),
        "serial": serial_number.upper(),
        "port": identity[0],
        "location": identity[1],
        "session": token.decode("ascii"),
        "proof_kind": "dashboard_sensor_snapshot" if dashboard else "timer_style_visible_update",
        "input_source": "synthetic_nanoui_back_only" if dashboard else "synthetic_nanoui_event",
        **({"sensor_samples": samples} if dashboard else {}),
        "stages": stages,
    }
