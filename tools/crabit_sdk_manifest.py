"""The single Crabit App SDK app-folder validator.

``tools/crabit_sdk.py`` uses it for the ``validate`` command,
``sdk/cmake/CrabitSdkApp.cmake`` runs this file with Python 3 at configure time,
and ``tools/build_bw16_split_games.py`` imports it.  One implementation therefore
decides whether the CLI, the Windows preview, the opt-in STM32 firmware build and
the BW16 builder accept a folder.

Schema 1 is the original v0.1 manifest and stays unchanged: unknown members are
ignored and no target, SDK API or capability is declared.  Schema 2 is an
explicit opt-in revision that declares the SDK API version, the target firmware
contract version per target and the capabilities the App needs.

Run directly, it prints one JSON object for CMake:

    {"app_id": "...", "title": "...", "directory": "..."}

Plus ``schema_version`` and, for schema 2, ``sdk_api``, ``targets`` and
``requires``.  Errors go to stderr as a single line and exit with status 1.
A Crabit App is trusted native source; this validates a manifest, not a sandbox.
"""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
from typing import Optional, Tuple


# The schema ``new`` writes.  Schema 1 stays accepted for compatibility.
SCHEMA_VERSION = 1
SCHEMA_VERSIONS = (1, 2)
HEADER_NAME = "app.h"
# Same expression as sdk/app.schema.json and sdk/CONTRACT.md.
APP_ID_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,47}")

# The public SDK API this tree provides.  Keep in sync with the
# CRABIT_SDK_VERSION_MAJOR/MINOR macros in sdk/include/crabit/sdk.h; the host
# tests assert that they agree.
SDK_API_VERSION = "0.1"
SDK_API_PATTERN = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
# Target firmware contracts use plain integers so they cannot be confused with
# the SDK API version or the manifest schema version.
FIRMWARE_CONTRACT_PATTERN = re.compile(r"(0|[1-9][0-9]*)")
CAPABILITY_PATTERN = re.compile(r"[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)*")


@dataclass(frozen=True)
class Target:
    """One published target firmware contract and the capabilities it provides."""

    name: str
    contract_version: str
    capabilities: frozenset


# Only implemented capabilities are listed.  App storage (KV) and protected
# hardware access are not published capabilities, so a manifest that requires
# one of them is rejected as unknown instead of being silently accepted.
CAPABILITIES = frozenset(
    {
        "clock",  # crabit/sdk.h nowMs()
        "input",  # NanoUI input events through the target's existing port
        "phone.read",  # crabit/phone.h read-only companion/weather view
        "sensors.read",  # crabit/sensors.h read-only latest samples
        "ui",  # NanoUI widget subset and rendering
    }
)

TARGETS = {
    "bw16-experience": Target("bw16-experience", "1", frozenset({"clock", "input", "ui"})),
    "stm32-watch": Target(
        "stm32-watch",
        "1",
        frozenset({"clock", "input", "phone.read", "sensors.read", "ui"}),
    ),
}
# The Windows preview compiles the same App source with host sensor and phone
# fixtures.  It provides every published capability; it is not a manifest target
# because it is a host milestone, not a shipping firmware contract.
PREVIEW_CAPABILITIES = frozenset({"clock", "input", "phone.read", "sensors.read", "ui"})


class ManifestError(ValueError):
    """A folder that the CLI, the preview and firmware builds must all reject."""


@dataclass(frozen=True)
class App:
    """One validated App folder.

    ``targets`` holds the declared ``(target, firmware_contract)`` pairs for
    schema 2 and is empty for schema 1.  ``requires`` is the declared capability
    set, also empty for schema 1 (which declares none).
    """

    directory: Path
    app_id: str
    title: str
    schema_version: int = SCHEMA_VERSION
    sdk_api: Optional[str] = None
    targets: Tuple[Tuple[str, str], ...] = ()
    requires: Tuple[str, ...] = ()


def _token_list(items):
    return ", ".join(sorted(items))


def _check_sdk_api(value):
    """Accept a major.minor token this tree can build and run."""
    if not isinstance(value, str) or not SDK_API_PATTERN.fullmatch(value):
        raise ManifestError('app.json sdk_api must be a major.minor string such as "0.1"')
    app_major, app_minor = (int(part) for part in value.split("."))
    host_major, host_minor = (int(part) for part in SDK_API_VERSION.split("."))
    if app_major != host_major:
        raise ManifestError(
            f'Schema 2 App sdk_api "{value}" is incompatible with SDK API '
            f"{SDK_API_VERSION}: major versions must match"
        )
    if app_minor > host_minor:
        raise ManifestError(
            f'Schema 2 App sdk_api "{value}" requires a newer SDK API than {SDK_API_VERSION}'
        )


def _check_requires(spec):
    requires = spec.get("requires", [])
    if not isinstance(requires, list) or not all(isinstance(name, str) for name in requires):
        raise ManifestError("app.json requires must be an array of capability strings")
    if len(set(requires)) != len(requires):
        duplicate = next(name for name in requires if requires.count(name) > 1)
        raise ManifestError(f'app.json requires lists "{duplicate}" more than once')
    for name in requires:
        if not CAPABILITY_PATTERN.fullmatch(name) or name not in CAPABILITIES:
            raise ManifestError(
                f'app.json requires unknown capability "{name}"; supported: '
                f"{_token_list(CAPABILITIES)}"
            )
    return tuple(requires)


def _check_targets(spec):
    targets = spec.get("targets")
    if not isinstance(targets, dict) or not targets:
        raise ManifestError("app.json schema_version 2 requires a non-empty targets object")
    declared = []
    for name, contract in targets.items():
        if name not in TARGETS:
            raise ManifestError(
                f'app.json targets names unknown target "{name}"; known targets: '
                f"{_token_list(TARGETS)}"
            )
        if not isinstance(contract, str) or not FIRMWARE_CONTRACT_PATTERN.fullmatch(contract):
            raise ManifestError(
                f'app.json target "{name}" firmware contract must be an integer '
                'string such as "1"'
            )
        expected = TARGETS[name].contract_version
        if contract != expected:
            raise ManifestError(
                f'Schema 2 App target "{name}" declares firmware contract '
                f'"{contract}", but this build provides contract "{expected}"'
            )
        declared.append((name, contract))
    # Sorted for deterministic reports and error text.
    return tuple(sorted(declared))


def _check_target_capabilities(targets, requires):
    for name, _ in targets:
        missing = sorted(set(requires) - TARGETS[name].capabilities)
        if missing:
            raise ManifestError(
                f'Target "{name}" does not provide required capability '
                f'"{missing[0]}" (provides: {_token_list(TARGETS[name].capabilities)})'
            )


def load_app(directory, *, target=None, preview=False):
    """Validate one App folder and return its canonical directory, id and title.

    ``target`` selects a published firmware target and requires a schema 2 App
    to declare it.  ``preview`` checks the App's declared capabilities against
    the Windows preview instead.  Schema 1 folders carry no declarations and are
    accepted by both, matching the v0.1 contract.
    """
    if target is not None and preview:
        raise ManifestError("A folder cannot be validated for a target and preview at once")
    try:
        folder = Path(directory).resolve(strict=True)
    except OSError:
        raise ManifestError(
            f"App folder does not exist or is not accessible: {directory}"
        ) from None
    manifest = folder / "app.json"
    try:
        # A UTF-8 BOM is tolerated because CMake's JSON reader accepted it before
        # both build and CLI used this validator.
        text = manifest.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ManifestError(f"App is missing app.json: {manifest}") from None
    except OSError as exc:
        raise ManifestError(f"app.json is not readable: {manifest} ({exc})") from None
    try:
        spec = json.loads(text)
    except ValueError as exc:
        # Comments and trailing commas are rejected here,
        # so a manifest cannot build in CMake while failing the CLI.
        raise ManifestError(f"app.json is not valid JSON: {exc}") from None

    schema_version = spec.get("schema_version") if isinstance(spec, dict) else None
    if type(schema_version) is not int or schema_version not in SCHEMA_VERSIONS:
        raise ManifestError(
            f"app.json must use schema_version {' or '.join(map(str, SCHEMA_VERSIONS))}"
        )
    app_id = spec.get("id")
    if not isinstance(app_id, str) or not APP_ID_PATTERN.fullmatch(app_id):
        raise ManifestError("app.json id must match [a-z][a-z0-9_-]{0,47}")
    # The generated entry includes this fixed header on both targets.
    if spec.get("header", HEADER_NAME) != HEADER_NAME:
        raise ManifestError(f"Every App requires the fixed header '{HEADER_NAME}'")
    for field in ("title", "description"):
        if field not in spec:
            continue
        value = spec[field]
        if not isinstance(value, str):
            raise ManifestError(f"app.json {field} must be a string")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ManifestError(f"app.json {field} must be valid Unicode") from None
    if not (folder / HEADER_NAME).is_file():
        raise ManifestError(f"App must provide {HEADER_NAME}: {folder / HEADER_NAME}")

    sdk_api = None
    targets = ()
    requires = ()
    if schema_version == 2:
        if "sdk_api" not in spec:
            raise ManifestError('app.json schema_version 2 requires sdk_api (major.minor, "0.1")')
        _check_sdk_api(spec["sdk_api"])
        sdk_api = spec["sdk_api"]
        targets = _check_targets(spec)
        requires = _check_requires(spec)
        _check_target_capabilities(targets, requires)

    if target is not None:
        if target not in TARGETS:
            raise ManifestError(
                f'Unknown build target "{target}"; known targets: {_token_list(TARGETS)}'
            )
        if schema_version == 2 and target not in {name for name, _ in targets}:
            raise ManifestError(
                f'Schema 2 App does not support target "{target}"; declared targets: '
                f"{_token_list(name for name, _ in targets)}"
            )

    if preview:
        missing = sorted(set(requires) - PREVIEW_CAPABILITIES)
        if missing:
            raise ManifestError(
                f'The Windows preview does not provide required capability "{missing[0]}"'
            )

    return App(
        folder,
        app_id,
        spec.get("title", app_id),
        schema_version=schema_version,
        sdk_api=sdk_api,
        targets=targets,
        requires=requires,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("app", type=Path, help="app folder containing app.json and app.h")
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument(
        "--target",
        choices=tuple(sorted(TARGETS)),
        help="Require a schema 2 App to declare this target firmware contract",
    )
    selector.add_argument(
        "--preview",
        action="store_true",
        help="Require the Windows preview to provide the declared capabilities",
    )
    args = parser.parse_args(argv)
    try:
        app = load_app(args.app, target=args.target, preview=args.preview)
    except (OSError, ValueError) as exc:
        # CMake turns this one line into a configure error.
        print(" ".join(str(exc).split()), file=sys.stderr)
        return 1
    result = {
        "app_id": app.app_id,
        "title": app.title,
        "directory": app.directory.as_posix(),
        "schema_version": app.schema_version,
    }
    if app.schema_version == 2:
        result["sdk_api"] = app.sdk_api
        result["targets"] = dict(app.targets)
        result["requires"] = list(app.requires)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
