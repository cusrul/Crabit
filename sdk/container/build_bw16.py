"""Build one trusted App for the BW16 pair in the local image.

The image is immutable: the Realtek AmebaD platform, the Linux AmebaD
toolchain and Arduino CLI live under ``/opt/arduino``, and the firmware
sources live under ``/opt/crabit``.  This entrypoint only reads one App folder
mounted at ``/src/app``, builds into a fresh directory under ``/work`` and
exports the checked pair (main image, extension, report, sketch inputs and
``artifact.json``) to ``/export``.

It does not flash, power or reset the watch, and does not imply hardware
acceptance.  The exported folder is exactly the ``--bw16`` input that
``sdk/workshop/firmware_bundle.py`` already accepts.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from build_diagnostics import diagnostic_text


SOURCE_ROOT = Path("/opt/crabit")
APP_DIR = Path("/src/app")
EXPORT_DIR = Path("/export")
WORK_ROOT = Path("/work")
TARGET = "bw16-experience"
ARTIFACT_NAME = "artifact.json"
MAIN_NAME = "stock-pack/km0_km4_image2.bin"
EXTENSION_NAME = "games-extension.bin"
REPORT_NAME = "report.json"
INPUTS_NAME = "sketch-inputs.json"
EXPORTS = (MAIN_NAME, EXTENSION_NAME, REPORT_NAME, INPUTS_NAME, ARTIFACT_NAME)


class BuildError(RuntimeError):
    """A user-facing container build failure."""


def _checked_directory(path, label):
    path = Path(path)
    if not path.is_dir():
        raise BuildError(f"{label} is not a directory: {path}")
    return path.resolve()


def _checked_empty_directory(path, label):
    path = _checked_directory(path, label)
    if any(path.iterdir()):
        raise BuildError(f"{label} must be empty: {path}")
    return path


def _checked_member(value, root, name):
    if not isinstance(value, str):
        raise BuildError(f"Build output does not name {name}")
    path = Path(value)
    if path.name != Path(name).name:
        raise BuildError(f"Build output has an unexpected {name} path: {path}")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise BuildError(f"Build output is missing {name}: {path}") from exc
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise BuildError(f"Build output escapes the work directory: {path}") from exc
    if not resolved.is_file():
        raise BuildError(f"Build output is not a file: {path}")
    return resolved


def _run_cli(source_root, arguments, work_root):
    command = [
        sys.executable,
        str(source_root / "tools" / "crabit_sdk.py"),
        *arguments,
    ]
    environment = os.environ.copy()
    environment["CRABIT_SDK_BUILD_ROOT"] = str(work_root)
    environment["TMPDIR"] = str(work_root)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    completed = subprocess.run(
        command,
        cwd=source_root,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=False,
    )
    output = completed.stdout.strip()
    if completed.returncode:
        logs = []
        for name in ("compile.log", "packing.log", "range-check.log"):
            for path in sorted(work_root.rglob(name)):
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as stream:
                        logs.append(stream.read(4 * 1024 * 1024))
        detail = diagnostic_text(*logs, completed.stderr, output)
        raise BuildError(
            f"crabit_sdk.py {arguments[0]} failed with status "
            f"{completed.returncode}:\n{detail or 'no compiler diagnostics returned'}"
        )
    try:
        return json.loads(output.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise BuildError(
            f"crabit_sdk.py {arguments[0]} did not return one JSON result: {output[-4000:]}"
        ) from exc


def _digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def _build(app_dir, work_root, source_root, arduboy30=()):
    command = ["build", "--bw16-product" if app_dir is None else str(app_dir), "--target", TARGET]
    for game in arduboy30:
        command.extend(("--arduboy30", game))
    result = _run_cli(source_root, command, work_root)
    if (
        result.get("ok") is not True
        or result.get("target") != TARGET
        or result.get("hardware") != "NOT TESTED"
        or result.get("flashable") is not False
    ):
        raise BuildError(f"Unexpected BW16 build result: {result}")
    artifact = _checked_member(result.get("artifact"), work_root, ARTIFACT_NAME)
    main = Path(result.get("main", {}).get("path", ""))
    main = (artifact.parent / main).resolve()
    extension = artifact.parent / EXTENSION_NAME
    report = artifact.parent / REPORT_NAME
    inputs = artifact.parent / INPUTS_NAME
    if not main.is_relative_to(work_root):
        raise BuildError(f"BW16 main image escapes the work directory: {main}")
    for path in (main, extension, report, inputs):
        if not path.is_file() or not path.stat().st_size:
            raise BuildError(f"BW16 build output is missing: {path}")
    spec = json.loads(artifact.read_text(encoding="utf-8"))
    if (
        spec.get("target") != TARGET
        or spec.get("hardware") != "NOT TESTED"
        or spec.get("flashable") is not False
        or spec.get("main", {}).get("path") != MAIN_NAME
        or spec.get("extension", {}).get("path") != EXTENSION_NAME
        or spec.get("report", {}).get("path") != REPORT_NAME
        or spec.get("sketch_manifest", {}).get("path") != INPUTS_NAME
    ):
        raise BuildError(f"BW16 artifact.json does not describe this pair: {artifact}")
    for name, path in (
        ("main", main),
        ("extension", extension),
        ("report", report),
        ("sketch_manifest", inputs),
    ):
        if spec.get(name, {}).get("sha256") != _digest(path):
            raise BuildError(f"BW16 {name} does not match artifact.json")
    report_data = json.loads(report.read_text(encoding="utf-8"))
    if (
        report_data.get("status") != "PASS"
        or report_data.get("hardware") != "NOT TESTED"
        or report_data.get("flashable") is not False
        or report_data.get("original_sdk_archive_unchanged") is not True
    ):
        raise BuildError("BW16 build report did not pass its own checks")
    return result, artifact


def _verify(artifact, work_root, source_root, *, expected):
    result = _run_cli(source_root, ["flash", str(artifact)], work_root)
    if (
        result.get("ok") is not True
        or result.get("written") is not False
        or result.get("app_verified") is not False
        or result.get("target") != TARGET
        or result.get("app_id") != expected.get("app_id")
        or result.get("main", {}).get("sha256") != expected.get("main", {}).get("sha256")
        or result.get("extension", {}).get("sha256")
        != expected.get("extension", {}).get("sha256")
    ):
        raise BuildError(f"Exported BW16 artifact failed offline verification: {result}")
    return result


def build(
    app_dir,
    export_dir,
    *,
    source_root=SOURCE_ROOT,
    work_root=WORK_ROOT,
    arduboy30=(),
):
    app = _checked_directory(app_dir, "App folder") if app_dir is not None else None
    export = _checked_empty_directory(export_dir, "Export folder")
    work_parent = _checked_directory(work_root, "Work folder")
    work = Path(tempfile.mkdtemp(prefix="crabit-bw16-", dir=work_parent))
    staged_targets = []
    try:
        result, artifact = _build(app, work, source_root, arduboy30)
        verified = _verify(artifact, work, source_root, expected=result)
        with tempfile.TemporaryDirectory(prefix=".crabit-bw16-", dir=export) as staging:
            staging = Path(staging)
            for name in EXPORTS:
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(artifact.parent / name, target)
            # Publish last-to-first: artifact.json only appears once every
            # member it names is already in place.
            for name in (*EXPORTS[1:], EXPORTS[0]):
                staged = staging / name
                destination = export / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                staged.replace(destination)
                staged_targets.append(destination)
        return {
            "ok": True,
            "target": TARGET,
            "app_id": result["app_id"],
            "sdk_app": app is not None,
            "hardware": "NOT TESTED",
            "main_sha256": verified["main"]["sha256"],
            "extension_sha256": verified["extension"]["sha256"],
            "report_sha256": verified["report"]["sha256"],
            "inputs_sha256": verified["sketch_manifest"]["sha256"],
            "artifact": str(export / ARTIFACT_NAME),
            "folder": str(export),
            "written": False,
            "app_verified": False,
        }
    except BaseException:
        for path in staged_targets:
            path.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--app", type=Path, default=APP_DIR)
    selection.add_argument("--product", action="store_true")
    parser.add_argument("--export", type=Path, default=EXPORT_DIR)
    parser.add_argument(
        "--arduboy30",
        action="append",
        help="Catalogue id to include, or 'all' for every verified port (repeatable)",
    )
    parser.add_argument("--source-root", type=Path, default=SOURCE_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--work-root", type=Path, default=WORK_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        result = build(
            None if args.product else args.app,
            args.export,
            source_root=args.source_root.resolve(),
            work_root=args.work_root.resolve(),
            arduboy30=tuple(args.arduboy30 or ()),
        )
    except (BuildError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
