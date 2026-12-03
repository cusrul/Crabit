"""Strict deterministic scenario for the Crabit SDK preview bitmap check.

A scenario pins the whole headless run that produced a bitmap: the frame count,
initial clock, per-frame step, input actions and the SHA-256 of the expected
24-bit BMP.  ``check_bitmap`` recomputes the digest and fails when it differs,
so an SDK app's rendered output becomes testable without a window, compiler or
watch.

JSON shape (``schema_version`` 1)::

    {
      "schema_version": 1,
      "frames": 12,
      "step_ms": 100,
      "clock_ms": 0,
      "actions": [{"event": "DOWN", "at_ms": 300}],
      "expected_bmp_sha256": "<64 hexadecimal characters>"
    }

Only ``schema_version``, ``frames`` and ``expected_bmp_sha256`` are required.
``step_ms`` (100), ``clock_ms`` (0) and ``actions`` (empty) default to the
preview's own defaults.  Unknown members are ignored, matching ``app.json``;
known members are type- and range-checked, so booleans, floats, numeric
strings and out-of-range values are rejected.

Action timestamps follow ``crabit_sdk_preview --action EVENT@MS``: they are
sorted stably by ``at_ms`` and must be due by the last rendered frame, which is
``clock_ms + (frames - 1) * step_ms``.  The scenario is trusted local test
data, not a sandbox; this module validates and hashes only, it never builds or
runs the preview.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re


SCHEMA_VERSION = 1

# The preview renders at most this many frames in one deterministic run; ten
# thousand frames at the minimum step is already far beyond a UI test.
MAX_FRAMES = 10000
MAX_STEP_MS = 3600000
MAX_UINT32 = 0xFFFFFFFF

# Same names, case and order as ``parseEvent`` in ``sdk/preview/main.cpp``.
EVENTS = ("UP", "DOWN", "LEFT", "RIGHT", "OK", "BACK", "OK_LONG")

_SHA256_PATTERN = re.compile(r"[0-9a-fA-F]{64}")
_DEFAULT_STEP_MS = 100
_DEFAULT_CLOCK_MS = 0


class ScenarioError(ValueError):
    """A scenario file or bitmap that the deterministic runner must reject."""


@dataclass(frozen=True)
class Action:
    """One queued input event; ``str(action)`` is the preview's CLI spelling."""

    event: str
    at_ms: int

    def __str__(self):
        return f"{self.event}@{self.at_ms}"


@dataclass(frozen=True)
class Scenario:
    """One validated deterministic preview run."""

    frames: int
    step_ms: int
    clock_ms: int
    actions: tuple
    expected_bmp_sha256: str


def load_scenario(path):
    """Read and validate one scenario file, returning a ``Scenario``."""
    scenario_path = Path(path)
    try:
        text = scenario_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ScenarioError(f"scenario does not exist: {scenario_path}") from None
    except UnicodeDecodeError:
        raise ScenarioError(f"scenario is not UTF-8 text: {scenario_path}") from None
    except OSError as exc:
        raise ScenarioError(f"scenario is not readable: {scenario_path} ({exc})") from None

    try:
        spec = json.loads(text, object_pairs_hook=_unique_members)
    except ScenarioError as exc:
        raise ScenarioError(f"{scenario_path}: {exc}") from None
    except ValueError as exc:
        raise ScenarioError(f"scenario is not valid JSON: {scenario_path} ({exc})") from None

    try:
        return _validate(spec)
    except ScenarioError as exc:
        raise ScenarioError(f"{scenario_path}: {exc}") from None


def check_bitmap(path, scenario):
    """Return the bitmap's lowercase SHA-256, or raise ``ValueError``.

    The bitmap is only read.  A digest mismatch raises ``ValueError`` naming
    both hashes; an unreadable bitmap also raises ``ValueError`` so callers
    need one exception type for a failed check.
    """
    expected = _expected_sha256(scenario)
    bitmap = Path(path)
    digest = hashlib.sha256()
    try:
        with bitmap.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ValueError(f"bitmap is not readable: {bitmap} ({exc})") from None
    actual = digest.hexdigest()
    if actual != expected:
        raise ValueError(
            f"bitmap SHA-256 mismatch for {bitmap}: expected {expected}, actual {actual}"
        )
    return actual


def action_arguments(scenario):
    """Return ``EVENT@MS`` strings for ``crabit_sdk_preview --action``."""
    actions = _actions_of(scenario)
    arguments = []
    for action in actions:
        if not isinstance(action, Action):
            raise ValueError(f"scenario action must be an Action, not {type(action).__name__}")
        arguments.append(str(action))
    return arguments


def _unique_members(pairs):
    members = {}
    for name, value in pairs:
        if name in members:
            raise ScenarioError(f"duplicate JSON member {name!r}")
        members[name] = value
    return members


def _validate(spec):
    if not isinstance(spec, dict):
        raise ScenarioError("scenario must be a JSON object")
    if type(spec.get("schema_version")) is not int or spec["schema_version"] != SCHEMA_VERSION:
        raise ScenarioError(f"scenario must use schema_version {SCHEMA_VERSION}")

    frames = _integer(spec, "frames", required=True, minimum=1, maximum=MAX_FRAMES)
    step_ms = _integer(spec, "step_ms", default=_DEFAULT_STEP_MS, minimum=1, maximum=MAX_STEP_MS)
    clock_ms = _integer(spec, "clock_ms", default=_DEFAULT_CLOCK_MS, minimum=0, maximum=MAX_UINT32)

    # The preview computes clock_ms + frame * step_ms in a uint32_t.
    last_ms = clock_ms + (frames - 1) * step_ms
    if last_ms > MAX_UINT32:
        raise ScenarioError(
            f"scenario clock reaches {last_ms} ms, beyond the preview's 32-bit clock"
        )

    actions = tuple(sorted(_parse_actions(spec.get("actions", [])), key=lambda a: a.at_ms))
    for action in actions:
        if action.at_ms > last_ms:
            raise ScenarioError(
                f"scenario action {action} is scheduled after the last frame at {last_ms} ms"
            )

    return Scenario(
        frames=frames,
        step_ms=step_ms,
        clock_ms=clock_ms,
        actions=actions,
        expected_bmp_sha256=_parse_sha256(spec),
    )


def _parse_actions(value):
    if not isinstance(value, list):
        raise ScenarioError("scenario actions must be an array")
    names = ", ".join(EVENTS)
    actions = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ScenarioError(f"scenario actions[{index}] must be an object")
        event = item.get("event")
        if not isinstance(event, str) or event not in EVENTS:
            raise ScenarioError(f"scenario actions[{index}] event must be one of {names}")
        at_ms = _integer(item, "at_ms", label=f"actions[{index}] at_ms", required=True)
        actions.append(Action(event, at_ms))
    return actions


def _parse_sha256(spec):
    value = spec.get("expected_bmp_sha256")
    if not isinstance(value, str) or not _SHA256_PATTERN.fullmatch(value):
        raise ScenarioError(
            "scenario expected_bmp_sha256 is required and must be 64 hexadecimal characters"
        )
    return value.lower()


def _integer(members, key, label=None, minimum=0, maximum=MAX_UINT32, required=False, default=None):
    label = key if label is None else label
    if key not in members:
        if required:
            raise ScenarioError(f"scenario {label} is required")
        return default
    value = members[key]
    if type(value) is not int:
        raise ScenarioError(f"scenario {label} must be an integer")
    if not minimum <= value <= maximum:
        raise ScenarioError(f"scenario {label} must be between {minimum} and {maximum}")
    return value


def _actions_of(scenario):
    if isinstance(scenario, Mapping):
        actions = scenario.get("actions")
    else:
        actions = getattr(scenario, "actions", None)
    if not isinstance(actions, (list, tuple)):
        raise ValueError("scenario must provide an actions list or tuple")
    return actions


def _expected_sha256(scenario):
    if isinstance(scenario, Mapping):
        value = scenario.get("expected_bmp_sha256")
    else:
        value = getattr(scenario, "expected_bmp_sha256", None)
    if not isinstance(value, str) or not _SHA256_PATTERN.fullmatch(value):
        raise ValueError("scenario must provide a 64-hexadecimal-character expected_bmp_sha256")
    return value.lower()
