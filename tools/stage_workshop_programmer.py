import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile


SCHEMA = 1
VERSION = "2.22.0"
ROOT = "workshop-programmer"
CLI = "bin/STM32_Programmer_CLI.exe"
ALLOWED_TOP_LEVEL = ("bin", "Data_Base")
DEVICE_DATABASE = "Data_Base"
DEFAULT_INVENTORY = Path(__file__).with_name("workshop_programmer_inventory.json")
BIN_FILES = (
    "STM32_Programmer_CLI.exe",
    "Qt6Core.dll",
    "Qt6Network.dll",
    "Qt6Qml.dll",
    "Qt6SerialPort.dll",
    "Qt6Xml.dll",
    "libcrypto-3-x64.dll",
    "libgcc_s_seh-1.dll",
    "liblzma-5.dll",
    "libminizip.dll",
    "libstdc++-6.dll",
    "libwinpthread-1.dll",
    "libzstd.dll",
)
DATABASE_SUFFIX = ".xml"
DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")
VERSION_PATTERN = re.compile(r"\A\d+\.\d+\.\d+\Z")
RESERVED = re.compile(r"\A(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|\Z)", re.IGNORECASE)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def redirected(path):
    return path.is_symlink() or bool(
        getattr(os.lstat(path), "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
    )


def check_name(name):
    if type(name) is not str or "\\" in name:
        raise ValueError(f"Unsafe programmer inventory path: {name!r}")
    parts = name.split("/")
    if len(parts) < 2 or parts[0] not in ALLOWED_TOP_LEVEL:
        raise ValueError(f"Programmer inventory path is outside the allowlist: {name}")
    for part in parts:
        if (
            not part
            or part in {".", ".."}
            or part.endswith((" ", "."))
            or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
            or RESERVED.match(part)
        ):
            raise ValueError(f"Unsafe programmer inventory path: {name!r}")
    return tuple(parts)


def read_inventory(path=DEFAULT_INVENTORY):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if type(data) is not dict or set(data) != {"schema", "version", "root", "files"}:
        raise ValueError("Programmer inventory has unexpected fields")
    if type(data["schema"]) is not int or data["schema"] != SCHEMA:
        raise ValueError("Unsupported programmer inventory schema")
    if data["root"] != ROOT:
        raise ValueError(f"Programmer inventory root must be {ROOT}")
    if type(data["version"]) is not str or not VERSION_PATTERN.fullmatch(data["version"]):
        raise ValueError("Programmer inventory version must be a full version")
    files = data["files"]
    if type(files) is not dict or not files:
        raise ValueError("Programmer inventory has no files")
    folded = set()
    for name, value in files.items():
        check_name(name)
        if type(value) is not str or not DIGEST.fullmatch(value):
            raise ValueError(f"Programmer inventory digest is invalid: {name}")
        if name.casefold() in folded:
            raise ValueError(f"Programmer inventory path collides: {name}")
        folded.add(name.casefold())
    if CLI not in files:
        raise ValueError(f"Programmer inventory must include {CLI}")
    if not any(name.startswith(DEVICE_DATABASE + "/") for name in files):
        raise ValueError(f"Programmer inventory must include {DEVICE_DATABASE}")
    return files


def verify_tree(root, files):
    root = Path(root)
    if root.name != ROOT:
        raise ValueError(f"Programmer payload must be named {ROOT}")
    if not root.is_dir() or redirected(root):
        raise ValueError(f"Programmer payload is missing: {root}")
    parents = set()
    for name in files:
        parts = name.split("/")
        for depth in range(1, len(parts)):
            parents.add("/".join(parts[:depth]))
    actual = {}
    for entry in root.rglob("*"):
        relative = entry.relative_to(root).as_posix()
        if redirected(entry):
            raise ValueError(f"Redirected programmer payload entry: {relative}")
        if entry.is_dir():
            if relative not in parents:
                raise ValueError(f"Unexpected programmer payload directory: {relative}")
        elif entry.is_file():
            actual[relative] = digest(entry)
        else:
            raise ValueError(f"Unexpected programmer payload entry: {relative}")
    missing = sorted(set(files) - set(actual))
    if missing:
        raise ValueError(f"Missing programmer payload file: {missing[0]}")
    extra = sorted(set(actual) - set(files))
    if extra:
        raise ValueError(f"Unexpected programmer payload file: {extra[0]}")
    changed = sorted(name for name in files if actual[name] != files[name])
    if changed:
        raise ValueError(f"Programmer payload hash mismatch: {changed[0]}")


def stage(source, destination, inventory=DEFAULT_INVENTORY):
    files = read_inventory(inventory)
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    parent = destination.parent.resolve(strict=True)
    destination = parent / destination.name
    if destination.name != ROOT:
        raise ValueError(f"Programmer destination must be named {ROOT}")
    if destination.exists() or destination.is_symlink() or destination.is_relative_to(source):
        raise ValueError("Programmer destination must be a new directory outside the source")
    with tempfile.TemporaryDirectory(prefix=".workshop-programmer-", dir=parent) as scratch:
        output = Path(scratch) / ROOT
        for name in sorted(files):
            entry = source.joinpath(*check_name(name))
            if not entry.is_file() or redirected(entry) or not entry.resolve().is_relative_to(source):
                raise ValueError(f"Missing programmer dependency: {name}")
            if digest(entry) != files[name]:
                raise ValueError(f"Programmer dependency does not match the pin: {name}")
            target = output.joinpath(*check_name(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(entry, target)
        verify_tree(output, files)
        output.rename(destination)
    return destination


def generate(source):
    source = Path(source).resolve(strict=True)
    files = {}
    for name in BIN_FILES:
        entry = source / "bin" / name
        if not entry.is_file() or redirected(entry):
            raise ValueError(f"Missing programmer dependency: bin/{name}")
        files[f"bin/{name}"] = digest(entry)
    for entry in sorted((source / DEVICE_DATABASE).glob(f"*{DATABASE_SUFFIX}")):
        if not entry.is_file() or redirected(entry):
            raise ValueError(f"Invalid programmer dependency: {DEVICE_DATABASE}/{entry.name}")
        files[f"{DEVICE_DATABASE}/{entry.name}"] = digest(entry)
    if not any(name.startswith(DEVICE_DATABASE + "/") for name in files):
        raise ValueError(f"Missing programmer dependency: {DEVICE_DATABASE}")
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "root": ROOT,
        "files": dict(sorted(files.items())),
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("inventory")
    inventory.add_argument("source", type=Path)
    inventory.add_argument("inventory", type=Path)
    stage_command = commands.add_parser("stage")
    stage_command.add_argument("source", type=Path)
    stage_command.add_argument("destination", type=Path)
    stage_command.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
    verify_command = commands.add_parser("verify")
    verify_command.add_argument("directory", type=Path)
    verify_command.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
    args = parser.parse_args(argv)

    if args.command == "inventory":
        args.inventory.write_text(
            json.dumps(generate(args.source), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    elif args.command == "stage":
        stage(args.source, args.destination, args.inventory)
    else:
        verify_tree(args.directory, read_inventory(args.inventory))


if __name__ == "__main__":
    main()
