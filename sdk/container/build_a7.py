"""Build one trusted App for the STM32 A7 update layout in the local image.

The image is immutable: the SDK and firmware sources live under
``/opt/crabit`` and the fixed ARM 10.3-2021.10 toolchain is installed under
``/opt/arm-none-eabi``.  This entrypoint only reads one App folder mounted at
``/src/app``, builds into a fresh directory under ``/work`` and exports the
checked ``artifact.json`` plus ELF pair to ``/export``.

It is a local developer build for trusted native App source.  It does not
flash, migrate a watch, build BW16 firmware, invoke the network, or imply
hardware acceptance.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


SOURCE_ROOT = Path("/opt/crabit")
APP_DIR = Path("/src/app")
EXPORT_DIR = Path("/export")
WORK_ROOT = Path("/work")
TARGET = "stm32-watch-a7"
ARTIFACT_NAME = "artifact.json"
ELF_NAME = "crabit_st_a7_update.elf"


class BuildError(RuntimeError):
    """A user-facing container build failure."""


def _checked_directory(path, label):
    path = Path(path)
    if not path.is_dir():
        raise BuildError(f"{label} is not a directory: {path}")
    return path.resolve()


def _checked_empty_directory(path, label):
    path = _checked_directory(path, label)
    try:
        next(path.iterdir())
    except StopIteration:
        return path
    raise BuildError(f"{label} must be empty: {path}")


def _checked_member(value, root, name):
    if not isinstance(value, str):
        raise BuildError(f"Build output does not name {name}")
    path = Path(value)
    if path.name != name:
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
    # Keep compiler progress on the container's stderr; stdout carries one JSON
    # result line and must stay parseable.
    completed = subprocess.run(
        command,
        cwd=source_root,
        env=environment,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=False,
    )
    output = completed.stdout.strip()
    if completed.returncode:
        detail = output or "no JSON result"
        raise BuildError(
            f"crabit_sdk.py {arguments[0]} failed with status "
            f"{completed.returncode}: {detail[-4000:]}"
        )
    try:
        return json.loads(output.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise BuildError(
            f"crabit_sdk.py {arguments[0]} did not return one JSON result: {output[-4000:]}"
        ) from exc


def _build(app_dir, work_root, source_root):
    result = _run_cli(
        source_root,
        ["build", "--a7-product" if app_dir is None else str(app_dir), "--target", TARGET],
        work_root,
    )
    if result.get("ok") is not True or result.get("target") != TARGET:
        raise BuildError(f"Unexpected build result: {result}")
    artifact = _checked_member(result.get("artifact"), work_root, ARTIFACT_NAME)
    elf = _checked_member(result.get("elf"), work_root, ELF_NAME)
    if artifact.parent != elf.parent:
        raise BuildError("Build artifact and ELF are not in the same directory")
    return result, artifact, elf


def _verify(artifact, work_root, source_root, *, expected):
    result = _run_cli(source_root, ["flash", str(artifact)], work_root)
    layout = result.get("layout")
    if (
        result.get("ok") is not True
        or result.get("written") is not False
        or result.get("app_verified") is not False
        or result.get("target") != TARGET
        or result.get("app_id") != expected.get("app_id")
        or result.get("build_id") != expected.get("build_id")
        or result.get("sha256") != expected.get("sha256")
        or not isinstance(layout, dict)
        or layout.get("layout") != "stm32-a7-three-page-v3"
        or layout.get("a7_sdk_update") is not True
    ):
        raise BuildError(f"Exported A7 artifact failed offline verification: {result}")
    return layout


def build(app_dir, export_dir, *, source_root=SOURCE_ROOT, work_root=WORK_ROOT):
    app = _checked_directory(app_dir, "App folder") if app_dir is not None else None
    export = _checked_empty_directory(export_dir, "Export folder")
    work_parent = _checked_directory(work_root, "Work folder")
    work = Path(tempfile.mkdtemp(prefix="crabit-a7-", dir=work_parent))
    artifact_target = export / ARTIFACT_NAME
    elf_target = export / ELF_NAME
    exported = []
    try:
        result, artifact, elf = _build(app, work, source_root)
        with tempfile.TemporaryDirectory(prefix=".crabit-a7-", dir=export) as staging:
            staged_artifact = Path(staging) / ARTIFACT_NAME
            staged_elf = Path(staging) / ELF_NAME
            shutil.copyfile(artifact, staged_artifact)
            shutil.copyfile(elf, staged_elf)
            layout = _verify(staged_artifact, work, source_root, expected=result)
            # Hosts consume the manifest. Publish it last so it never names a
            # partially copied or unverified ELF, even if the process is killed.
            for staged, target in ((staged_elf, elf_target), (staged_artifact, artifact_target)):
                staged.replace(target)
                exported.append(target)
        return {
            "ok": True,
            "target": TARGET,
            "app_id": result["app_id"],
            "sdk_app": app is not None,
            "build_id": result["build_id"],
            "sha256": result["sha256"],
            "layout": layout["layout"],
            "payload_bytes": layout.get("payload_bytes"),
            "capacity_bytes": layout.get("capacity_bytes"),
            "spare_raw_bytes": layout.get("spare_raw_bytes"),
            "artifact": str(artifact_target),
            "elf": str(elf_target),
            "written": False,
            "app_verified": False,
        }
    except BaseException:
        for path in exported:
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
    parser.add_argument("--source-root", type=Path, default=SOURCE_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--work-root", type=Path, default=WORK_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        result = build(
            None if args.product else args.app,
            args.export,
            source_root=args.source_root.resolve(),
            work_root=args.work_root.resolve(),
        )
    except (BuildError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
