"""Firmware release manifest for the App Workshop.

One GitHub Release carries one product version.  The release body is prose;
``manifest.json`` is the only machine-readable description of the artifacts in
that version.  The workshop never infers a target, write range or pairing from
a file name: it selects artifacts from this manifest and then hands the file to
the existing guarded CLI, which re-checks the ELF layout and the device.

The format is deliberately small.  Schema 1 covers three kinds of artifact:

* ``app``    one A7 app-window update, written with ``scheme: "a7"``
* ``full``   one full STM32 image written over SWD from the flash base
* ``bw16-*`` one main/extension/report triple plus its build inputs,
  written as a pair

Future flash mechanisms (a8, a9, ...) are new ``scheme`` values plus new
artifact roles; the validator rejects anything it does not understand instead
of guessing.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any


SCHEMA = 1
MANIFEST_NAME = "manifest.json"

# Roles the workshop can write today.  ``preview`` is read-only and optional.
WRITABLE_ROLES = frozenset({"app", "full", "bw16-main", "bw16-extension"})
READ_ONLY_ROLES = frozenset({"bw16-report", "bw16-inputs", "preview"})
ARTIFACT_ROLES = WRITABLE_ROLES | READ_ONLY_ROLES

# Targets come from tools/crabit_sdk.py; keep this list explicit so a typo in a
# release cannot silently become a new target.
TARGETS = frozenset(
    {
        "stm32-watch-a7",
        "stm32-watch",
        "stm32l432cb-swd",
        "bw16-experience",
    }
)

SCHEME = re.compile(r"[a-z][a-z0-9-]{0,31}")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
APP_ID = re.compile(r"[a-z][a-z0-9_-]{0,47}")
FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}")
HEX_ADDRESS = re.compile(r"0x[0-9A-Fa-f]{1,8}")
PAIR_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
SOURCE_COMMIT = re.compile(r"[0-9a-f]{7,64}")
RELEASE_COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
SOURCE_TAG = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]{0,127}")

REQUIRED_PRESERVES = frozenset({"boot", "identity", "kv", "store", "settings"})
APP_WRITES = frozenset({"app", "commit"})
PAIR_ROLES = {
    "bw16-main": "main",
    "bw16-extension": "extension",
    "bw16-report": "report",
    "bw16-inputs": "inputs",
}
PAIR_MEMBERS = frozenset(PAIR_ROLES.values())


class ManifestError(ValueError):
    """A manifest that must not be used for a write."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def _text(value: Any, field: str, pattern: re.Pattern[str] | None = None,
          *, max_length: int = 64) -> str:
    _require(isinstance(value, str) and 0 < len(value) <= max_length,
             f"{field} must be a non-empty string of at most {max_length} characters")
    if pattern is not None:
        _require(bool(pattern.fullmatch(value)), f"{field} has an invalid format")
    return value


def _integer(value: Any, field: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    _require(isinstance(value, int) and not isinstance(value, bool),
             f"{field} must be an integer")
    _require(value >= minimum, f"{field} must be >= {minimum}")
    if maximum is not None:
        _require(value <= maximum, f"{field} must be <= {maximum}")
    return value


def _object(value: Any, field: str, *, required: bool = True) -> dict[str, Any]:
    if value is None and not required:
        return {}
    _require(isinstance(value, dict), f"{field} must be an object")
    return value


def _validate_write(artifact: dict[str, Any], role: str, index: int) -> None:
    write = _object(artifact.get("write"), f"artifacts[{index}].write")
    scheme = _text(write.get("scheme"), f"artifacts[{index}].write.scheme", SCHEME)
    if role == "app":
        _require(scheme == "a7",
                 f"artifacts[{index}] app updates must declare write.scheme=a7")
        writes = write.get("writes")
        _require(isinstance(writes, list) and set(writes) == APP_WRITES,
                 f"artifacts[{index}].write.writes must be exactly "
                 f"{sorted(APP_WRITES)}")
        preserves = write.get("preserves")
        _require(isinstance(preserves, list) and set(preserves) == REQUIRED_PRESERVES,
                 f"artifacts[{index}].write.preserves must be exactly "
                 f"{sorted(REQUIRED_PRESERVES)}")
    elif role == "full":
        _require(scheme == "swd",
                 f"artifacts[{index}] full images must declare write.scheme=swd")
        address = _text(write.get("address"), f"artifacts[{index}].write.address",
                        HEX_ADDRESS, max_length=10)
        _require(address.lower() == "0x08000000",
                 f"artifacts[{index}].write.address must be 0x08000000")
    else:
        _require(scheme == "bw16-pair",
                 f"artifacts[{index}] BW16 artifacts must declare "
                 f"write.scheme=bw16-pair")
        address = _text(write.get("address"), f"artifacts[{index}].write.address",
                        HEX_ADDRESS, max_length=10)
        length = _integer(write.get("length"), f"artifacts[{index}].write.length",
                          minimum=1, maximum=0x1000000)
        if role == "bw16-main":
            _require(address.lower() == "0x08006000",
                     f"artifacts[{index}].write.address must be 0x08006000 for main")
        elif role == "bw16-extension":
            _require(address.lower() == "0x08107000",
                     f"artifacts[{index}].write.address must be 0x08107000 for extension")
        _require(length > 0, f"artifacts[{index}].write.length must be positive")


def parse_timestamp(value: Any, field: str = "published_at") -> datetime:
    """Accept one ISO 8601 timestamp only with an explicit UTC offset."""
    _require(isinstance(value, str) and value != "",
             f"{field} must be a non-empty string")
    normalized = value[:-1] + "+00:00" if value[-1] in ("Z", "z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise ManifestError(
            f"{field} must be an ISO 8601 timestamp with a valid calendar date"
        ) from error
    _require(parsed.tzinfo is not None and parsed.utcoffset() is not None,
             f"{field} must include a UTC offset or Z")
    return parsed


def _validate_source(manifest: dict[str, Any], *, require_source: bool) -> None:
    source = _object(manifest.get("source", {}), "source", required=False)
    if require_source:
        _require(bool(source),
                 "source must declare a full commit and sdk image")
    if source:
        if "commit" in source:
            commit = source["commit"]
            _require(isinstance(commit, str) and SOURCE_COMMIT.fullmatch(commit),
                     "source.commit must be 7-64 lowercase hex characters")
        if "sdk_image" in source:
            image = source["sdk_image"]
            _require(isinstance(image, str) and IMAGE_ID.fullmatch(image),
                     "source.sdk_image must be a sha256: image ID")
        if "tag" in source:
            _text(source["tag"], "source.tag", SOURCE_TAG, max_length=128)
    if require_source:
        _require(isinstance(source.get("commit"), str)
                 and RELEASE_COMMIT.fullmatch(source["commit"]),
                 "source.commit must be a full 40-character lowercase hex commit")
        _require(isinstance(source.get("sdk_image"), str)
                 and IMAGE_ID.fullmatch(source["sdk_image"]),
                 "source.sdk_image must be a sha256: image ID")


def validate_manifest(data: Any, *, require_source: bool = False) -> dict[str, Any]:
    """Validate one release manifest and return it unchanged.

    The function is strict on purpose: an unexpected role, target, file name or
    write range stops the whole release instead of being ignored.  Additive
    fields are allowed, so a later schema-1 release may carry more metadata.
    ``require_source`` additionally demands the declared commit and image; it
    checks that the declaration is complete, not that it is true.
    """
    manifest = _object(data, "manifest")
    _require(manifest.get("schema") == SCHEMA,
             f"manifest.schema must be {SCHEMA}")
    _text(manifest.get("version"), "version", VERSION)
    _text(manifest.get("channel"), "channel", SCHEME, max_length=16)
    _text(manifest.get("layout"), "layout", SCHEME, max_length=64)
    _integer(manifest.get("layout_id"), "layout_id", minimum=1, maximum=0xFFFFFFFF)
    _text(manifest.get("flash_scheme"), "flash_scheme", SCHEME)

    published = manifest.get("published_at")
    if published is None:
        _require(not require_source,
                 "published_at is required when source is validated strictly")
    else:
        parse_timestamp(published)

    _validate_source(manifest, require_source=require_source)

    artifacts = manifest.get("artifacts")
    _require(isinstance(artifacts, list) and artifacts, "artifacts must be a non-empty list")

    seen_files: set[str] = set()
    pairs: dict[str, dict[str, str]] = {}
    for index, raw in enumerate(artifacts):
        artifact = _object(raw, f"artifacts[{index}]")
        role = artifact.get("role")
        _require(role in ARTIFACT_ROLES,
                 f"artifacts[{index}].role must be one of {sorted(ARTIFACT_ROLES)}")
        target = artifact.get("target")
        _require(target in TARGETS,
                 f"artifacts[{index}].target must be one of {sorted(TARGETS)}")
        raw_name = artifact.get("file")
        _require(isinstance(raw_name, str) and 0 < len(raw_name) <= 200,
                 f"artifacts[{index}].file must be a non-empty string")
        _require(Path(raw_name).name == raw_name,
                 f"artifacts[{index}].file must be a bare file name")
        name = _text(raw_name, f"artifacts[{index}].file", FILE_NAME, max_length=200)
        _require(name not in seen_files,
                 f"artifacts[{index}].file duplicates another artifact: {name}")
        seen_files.add(name)
        _text(artifact.get("sha256"), f"artifacts[{index}].sha256", SHA256, max_length=64)
        _integer(artifact.get("bytes"), f"artifacts[{index}].bytes", minimum=1)

        if role == "app":
            app = _object(artifact.get("app"), f"artifacts[{index}].app")
            _text(app.get("id"), f"artifacts[{index}].app.id", APP_ID, max_length=48)
            _text(artifact.get("build_id"), f"artifacts[{index}].build_id",
                  re.compile(r"[0-9a-f]{32}"), max_length=32)
            _require(target == "stm32-watch-a7",
                     f"artifacts[{index}] app updates target stm32-watch-a7")
        if role in {"app", "full", "bw16-main", "bw16-extension"}:
            _validate_write(artifact, role, index)
        if role in PAIR_ROLES:
            pair = _text(artifact.get("pair"), f"artifacts[{index}].pair", PAIR_ID,
                         max_length=32)
            pair_roles = pairs.setdefault(pair, {})
            _require(PAIR_ROLES[role] not in pair_roles,
                     f"pair {pair} has more than one {PAIR_ROLES[role]} artifact")
            pair_roles[PAIR_ROLES[role]] = name
        if role == "full":
            _require(artifact.get("pair") is None,
                     f"artifacts[{index}] full images cannot belong to a pair")
        if role == "bw16-inputs":
            _require(target == "bw16-experience",
                     f"artifacts[{index}] bw16 inputs target bw16-experience")

        compat = _object(artifact.get("compat", {}), f"artifacts[{index}].compat",
                         required=False)
        if compat.get("layout_id") is not None:
            _require(compat["layout_id"] == manifest["layout_id"],
                     f"artifacts[{index}].compat.layout_id must match manifest.layout_id")

    for pair, roles in pairs.items():
        _require(set(roles) == PAIR_MEMBERS,
                 f"pair {pair} must contain exactly "
                 f"{sorted(PAIR_MEMBERS)}")

    # The BW16 writer also runs the pinned Realtek RAM loader. A release that
    # ships BW16 images must name the loader it was built against, otherwise
    # the workshop cannot tell whether the local tool directory still matches.
    if pairs:
        bw16 = _object(manifest.get("bw16"), "bw16")
        _text(bw16.get("flashloader_sha256"), "bw16.flashloader_sha256",
              SHA256, max_length=64)

    return manifest


def load_manifest(path: str | Path, *, require_source: bool = False) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as stream:
        return validate_manifest(json.load(stream), require_source=require_source)


def artifact_url(repo: str, tag: str, file_name: str) -> str:
    """Return the immutable release-download URL for one asset.

    ``repo`` is ``owner/name``; ``tag`` is the release tag (not the version).
    """
    _require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) is not None,
             "repo must be owner/name")
    _text(tag, "tag", max_length=128)
    _text(file_name, "file_name", FILE_NAME, max_length=200)
    return f"https://github.com/{repo}/releases/download/{tag}/{file_name}"


def select_artifacts(manifest: dict[str, Any], *, role: str | None = None,
                     scheme: str | None = None,
                     target: str | None = None) -> list[dict[str, Any]]:
    """Filter validated artifacts; ordering follows the manifest."""
    result = []
    for artifact in manifest["artifacts"]:
        if role is not None and artifact["role"] != role:
            continue
        if scheme is not None and artifact.get("write", {}).get("scheme") != scheme:
            continue
        if target is not None and artifact["target"] != target:
            continue
        result.append(artifact)
    return result


def pair_artifacts(manifest: dict[str, Any], pair: str) -> dict[str, dict[str, Any]]:
    """Return ``{main, extension, report}`` for one BW16 pair."""
    selected = {}
    for artifact in manifest["artifacts"]:
        if artifact.get("pair") != pair:
            continue
        selected[PAIR_ROLES[artifact["role"]]] = artifact
    _require(set(selected) == PAIR_MEMBERS, f"pair {pair} is incomplete")
    return selected


def verify_file(artifact: dict[str, Any], path: str | Path) -> None:
    """Check size and SHA-256 before a caller may hand the file to the CLI."""
    file_path = Path(path)
    _require(file_path.is_file(), f"missing artifact file: {file_path}")
    size = file_path.stat().st_size
    _require(size == artifact["bytes"],
             f"{file_path.name}: size {size} does not match manifest {artifact['bytes']}")
    digest = hashlib.sha256()
    with file_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    _require(digest.hexdigest() == artifact["sha256"],
             f"{file_path.name}: SHA-256 does not match manifest")


def summary(manifest: dict[str, Any]) -> dict[str, Any]:
    """Small JSON-friendly view for the workshop list and logs."""
    return {
        "version": manifest["version"],
        "channel": manifest["channel"],
        "flash_scheme": manifest["flash_scheme"],
        "layout": manifest["layout"],
        "layout_id": manifest["layout_id"],
        "artifacts": [
            {
                "role": artifact["role"],
                "target": artifact["target"],
                "file": artifact["file"],
                "bytes": artifact["bytes"],
                "scheme": artifact.get("write", {}).get("scheme"),
                "pair": artifact.get("pair"),
            }
            for artifact in manifest["artifacts"]
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate one workshop firmware manifest")
    parser.add_argument("path", type=Path)
    parser.add_argument("--summary", action="store_true", help="print the workshop view")
    parser.add_argument(
        "--require-source",
        action="store_true",
        help="require a complete source declaration and timestamp before publishing",
    )
    args = parser.parse_args(argv)
    try:
        manifest = load_manifest(args.path, require_source=args.require_source)
    except (OSError, json.JSONDecodeError, ManifestError) as exc:
        print(f"manifest rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary(manifest) if args.summary else manifest,
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
