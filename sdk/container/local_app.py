"""Freeze and run one trusted App with a pinned local Docker image."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
MANIFEST = "snapshot.json"
STM32_FACE_MOUNT = "/opt/crabit/firmware/stm32/Core/NanoUI/app_real"
BUILD_SCRIPTS = frozenset({"makefile", "gnumakefile", "build.ninja"})
BUILD_SUFFIXES = frozenset({".cmake", ".sh", ".py", ".bat", ".cmd", ".ps1", ".mk"})
MAX_FACE_ENTRIES = 2048
MAX_FACE_FILE_BYTES = 1024 * 1024
MAX_FACE_BYTES = 24 * 1024 * 1024


def face_tree(app, copy_to=None):
    """Hash (and optionally copy) one nested STM32 application tree.

    The standalone version-store helper repeats these rules; keep both copies
    identical.  Build definitions are refused so a draft cannot bring its own
    CMake/shell step into a trusted build.
    """
    digest = hashlib.sha256()
    entries = 0
    total = 0

    def visit(path, relative, dest):
        nonlocal entries, total
        entries += 1
        if entries > MAX_FACE_ENTRIES:
            raise ValueError(f"Application tree exceeds {MAX_FACE_ENTRIES} entries")
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Application tree cannot contain links: {path}")
        name = relative.as_posix()
        if stat.S_ISDIR(info.st_mode):
            entry = ["dir", name]
            if dest is not None:
                dest.mkdir()
        elif stat.S_ISREG(info.st_mode) and name != ".":
            if info.st_nlink != 1:
                raise ValueError(f"Application tree cannot contain hard links: {path}")
            if (
                path.name.lower() in BUILD_SCRIPTS
                or path.suffix.lower() in BUILD_SUFFIXES
                or path.name.lower() == "cmakelists.txt"
            ):
                raise ValueError(f"Application tree cannot supply build scripts: {path}")
            if info.st_size > MAX_FACE_FILE_BYTES:
                raise ValueError(f"Application file is too large: {path}")
            total += info.st_size
            if total > MAX_FACE_BYTES:
                raise ValueError("Application tree is too large")
            content = hashlib.sha256()
            with path.open("rb") as source:
                if dest is None:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        content.update(block)
                else:
                    with dest.open("xb") as target:
                        for block in iter(lambda: source.read(1024 * 1024), b""):
                            content.update(block)
                            target.write(block)
            entry = ["file", name, content.hexdigest()]
        else:
            raise ValueError(f"Application tree contains a special file: {path}")
        digest.update((json.dumps(entry, separators=(",", ":")) + "\n").encode("ascii"))
        if entry[0] == "dir":
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                visit(
                    child,
                    relative / child.name,
                    None if dest is None else dest / child.name,
                )

    visit(app, Path("."), copy_to)
    return digest.hexdigest()


def face_digest(app):
    return face_tree(app)


def app_digest(root, copy_to=None):
    """Hash names, kinds and file contents; optionally copy the same bytes."""
    digest = hashlib.sha256()

    def visit(path, relative, dest):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"App snapshot cannot contain links or reparse points: {path}")
        name = relative.as_posix()
        if stat.S_ISDIR(info.st_mode):
            entry = ["dir", name]
            if dest is not None:
                dest.mkdir()
        elif stat.S_ISREG(info.st_mode) and name != ".":
            content = hashlib.sha256()
            with path.open("rb") as source:
                if dest is None:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        content.update(block)
                else:
                    with dest.open("xb") as target:
                        for block in iter(lambda: source.read(1024 * 1024), b""):
                            content.update(block)
                            target.write(block)
            entry = ["file", name, content.hexdigest()]
        else:
            raise ValueError(f"Expected an App directory with regular files: {path}")
        digest.update((json.dumps(entry, separators=(",", ":")) + "\n").encode("ascii"))
        if entry[0] == "dir":
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                visit(child, relative / child.name, None if dest is None else dest / child.name)

    visit(root, Path("."), copy_to)
    return digest.hexdigest()


def freeze(app, snapshot, image_id):
    if not IMAGE_ID.fullmatch(image_id):
        raise ValueError("Use the full local Docker image ID, not a tag")
    if snapshot.resolve().is_relative_to(app.resolve()):
        raise ValueError("Keep the snapshot outside the editable App directory")
    nested = (app / "app_clock.h").is_file() and (app / "launcher.h").is_file()
    snapshot.mkdir()
    try:
        frozen_app = snapshot / "app"
        hasher = face_tree if nested else app_digest
        source_hash = hasher(app, copy_to=frozen_app)
        if source_hash != hasher(app) or source_hash != hasher(frozen_app):
            raise ValueError("App changed during snapshot; stop editing and freeze again")
        if nested and not (frozen_app / "app_clock.h").is_file():
            raise ValueError("Application snapshot has no app_clock.h")
        if not nested and not (frozen_app / "app.json").is_file():
            raise ValueError("App snapshot has no app.json")
        receipt = {
            "schema_version": 2 if nested else 1,
            "sdk_image_id": image_id,
            "app_sha256": source_hash,
        }
        (snapshot / MANIFEST).write_text(json.dumps(receipt) + "\n", encoding="utf-8")
        return receipt
    except BaseException:
        shutil.rmtree(snapshot)
        raise


def _path_digest(root):
    """Mirror project_draft._digest_paths: directories implied by file paths."""
    root = Path(root)
    file_shas = {}

    def visit(path, relative):
        for child in sorted(path.iterdir(), key=lambda item: item.name):
            name = child.name if relative == "." else f"{relative}/{child.name}"
            info = child.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f"Snapshot build sources contain a link: {name}")
            if stat.S_ISDIR(info.st_mode):
                visit(child, name)
            elif stat.S_ISREG(info.st_mode):
                file_shas[name] = hashlib.sha256(child.read_bytes()).hexdigest()
            else:
                raise ValueError(f"Snapshot build sources contain a special file: {name}")

    visit(root, ".")
    directories = {"."}
    for relative in file_shas:
        parts = relative.split("/")
        for index in range(1, len(parts)):
            directories.add("/".join(parts[:index]))
    lines = [("dir", relative) for relative in directories]
    lines.extend(("file", relative, file_shas[relative]) for relative in file_shas)
    lines.sort(key=lambda entry: entry[1])
    digest = hashlib.sha256()
    for line in lines:
        digest.update(
            (json.dumps(line, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
        )
    return digest.hexdigest()


def _root_digest(root, relative):
    path = root.joinpath(*relative.split("/"))
    if path.is_dir():
        return _path_digest(path)
    data = path.read_bytes()
    lines = [
        ["dir", "."],
        ["file", ".", hashlib.sha256(data).hexdigest()],
    ]
    digest = hashlib.sha256()
    for line in lines:
        digest.update(
            (json.dumps(line, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
        )
    return digest.hexdigest()


def _roots_digest(root, roots):
    """Match project_draft._roots_digest for one frozen source tree."""
    digest = hashlib.sha256()
    for relative in roots:
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_root_digest(root, relative).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def verify(snapshot):
    info = json.loads((snapshot / MANIFEST).read_text(encoding="utf-8"))
    base = {"schema_version", "sdk_image_id", "app_sha256"}
    if not isinstance(info, dict) or not base <= set(info):
        raise ValueError("Invalid snapshot metadata")
    sources = info.get("sources")
    if sources is not None or "sources_sha256" in info:
        if (
            not isinstance(sources, list)
            or not sources
            or any(
                not isinstance(item, str)
                or not item
                or item.startswith("/")
                or ".." in item.split("/")
                or "\\" in item
                for item in sources
            )
            or len(set(sources)) != len(sources)
            or sorted(sources) != sources
            or not isinstance(info.get("sources_sha256"), str)
        ):
            raise ValueError("Invalid snapshot build sources")
    elif set(info) != base:
        raise ValueError("Invalid snapshot metadata")
    if (
        type(info.get("schema_version")) is not int
        or info["schema_version"] not in (1, 2)
        or not isinstance(info.get("sdk_image_id"), str)
        or not IMAGE_ID.fullmatch(info["sdk_image_id"])
    ):
        raise ValueError("Invalid snapshot metadata")
    digest = face_digest if info["schema_version"] == 2 else app_digest
    if digest(snapshot / "app") != info.get("app_sha256"):
        raise ValueError("Snapshot source changed; freeze a fresh snapshot")
    if sources is not None:
        if info["schema_version"] != 2:
            raise ValueError("Build sources need a nested App snapshot")
        tree = snapshot / "sources"
        if not tree.is_dir():
            raise ValueError("Snapshot build sources are missing")
        if _roots_digest(tree, sources) != info["sources_sha256"]:
            raise ValueError("Snapshot build sources changed; freeze a fresh snapshot")
    return info


def bind_mount(source, target, readonly=False):
    source = str(source.resolve())
    if any(character in source for character in ',\r\n"'):
        raise ValueError("Docker bind paths cannot contain commas, quotes or newlines")
    return ["--mount", f"type=bind,src={source},dst={target}" + (",readonly" if readonly else "")]


# Docker Desktop for Windows 28.5 fails a bind mount with EIO when the
# absolute source path has 18 or more components, even though total length is
# not the trigger (a 108-character path fails while a 537-character one with
# fewer components succeeds).  Workshop snapshots live below
# ``version-*/snapshot/sources``, which is deep enough to hit that limit.
MAX_UNSTAGED_PARTS = 16
STAGING_PREFIX = "crabit-mount-"


def mount_too_deep(path):
    return len(Path(path).resolve().parts) > MAX_UNSTAGED_PARTS


def _copy_sources(snapshot, info):
    """Copy frozen build sources under a short path and re-check the digest.

    The copy keeps the container mounts below the Windows path limit without
    touching the snapshot, so ``verify`` still checks the original afterwards.
    """
    staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX))
    try:
        staged = staging / "sources"
        shutil.copytree(snapshot / "sources", staged)
        if _roots_digest(staged, info["sources"]) != info["sources_sha256"]:
            raise ValueError("Staged build sources changed; freeze a fresh snapshot")
        if any(mount_too_deep(staged / relative) for relative in info["sources"]):
            raise ValueError("Build sources are nested too deeply for the container")
        return staging
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


# BW16 stages the whole sketch, copies the stock tools and compiles both
# images, so its tmpfs is larger than the A7 one; both stay bounded.
WORK_SIZES = {"build-a7": "768m", "build-bw16": "2g", "preview": "768m"}

RECEIPT_NAME = "build-receipt.json"
BUILD_TARGETS = {"build-a7": "stm32-watch-a7", "build-bw16": "bw16-experience"}
BUILD_MEMBERS = {
    "build-a7": ("artifact.json", "crabit_st_a7_update.elf"),
    "build-bw16": (
        "artifact.json",
        "stock-pack/km0_km4_image2.bin",
        "games-extension.bin",
        "report.json",
        "sketch-inputs.json",
    ),
}


def _member_sha256(export, relative):
    path = export.joinpath(*relative.split("/"))
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Build export member is missing or not a regular file: {relative}")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(export.resolve()):
        raise ValueError(f"Build export member escapes the export folder: {relative}")
    digest = hashlib.sha256()
    with resolved.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_receipt(export, receipt):
    payload = json.dumps(receipt, indent=2) + "\n"
    descriptor, name = tempfile.mkstemp(
        prefix=RECEIPT_NAME + ".", suffix=".tmp", dir=export
    )
    pending = Path(name)
    try:
        try:
            stream = os.fdopen(descriptor, "w", encoding="utf-8")
        except BaseException:
            os.close(descriptor)
            raise
        with stream:
            stream.write(payload)
            stream.flush()
        os.replace(pending, export / RECEIPT_NAME)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise
    return export / RECEIPT_NAME


def write_build_receipt(export, *, action, app_sha256, sdk_image_id, sources_sha256=None):
    """Record the files this wrapper exported for one successful build."""
    receipt = {
        "schema_version": 1,
        "action": action,
        "target": BUILD_TARGETS[action],
        "app_sha256": app_sha256,
        "sdk_image_id": sdk_image_id,
        "members": {
            relative: _member_sha256(export, relative)
            for relative in BUILD_MEMBERS[action]
        },
    }
    if sources_sha256 is not None:
        receipt["sources_sha256"] = sources_sha256
    return _write_receipt(export, receipt)


def docker_run(snapshot, *, action="build-a7", export=None):
    info = verify(snapshot)
    if action not in WORK_SIZES:
        raise ValueError(f"Unknown container action: {action}")
    command = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        # The BW16 stock packer runs from /work; A7 only writes there.
        f"/work:rw,size={WORK_SIZES[action]},mode=1777"
        + (",exec" if export is None or action == "build-bw16" else ""),
        "--tmpfs",
        "/tmp:rw,size=64m,mode=1777",
    ]
    if sys.platform.startswith("linux"):
        command += ["--user", f"{os.getuid()}:{os.getgid()}"]
    face = info["schema_version"] == 2
    sources = info.get("sources")
    staging = None
    try:
        if sources:
            # The frozen build sources are mounted over the pinned image tree,
            # one mount per root, so the build compiles exactly the frozen
            # draft.  A deep snapshot path is copied to a short staging folder
            # first; the original snapshot stays the verified source of truth.
            mount_root = snapshot / "sources"
            if any(mount_too_deep(mount_root / relative) for relative in sources):
                staging = _copy_sources(snapshot, info)
                mount_root = staging / "sources"
            for relative in sources:
                command += bind_mount(
                    mount_root / relative,
                    "/opt/crabit/" + relative,
                    readonly=True,
                )
        else:
            command += bind_mount(snapshot / "app", STM32_FACE_MOUNT if face else "/src/app", readonly=True)
        flavor = "-stm32-face" if face else ""
        if export is None:
            command += ["-i", info["sdk_image_id"], "preview" + flavor]
            print(json.dumps(info), file=sys.stderr, flush=True)
            return subprocess.run(command, check=False).returncode

        if export.resolve().is_relative_to(snapshot.resolve()):
            raise ValueError("Keep export outside the snapshot")
        if not export.is_dir() or any(export.iterdir()):
            raise ValueError("Create a new empty export directory before building")
        command += bind_mount(export, "/export") + [info["sdk_image_id"], action + flavor]
        result = subprocess.run(command, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        if result.returncode:
            print(result.stdout, file=sys.stderr, end="")
            return result.returncode
        outcome = json.loads(result.stdout)
        if not isinstance(outcome, dict) or outcome.get("ok") is not True:
            raise ValueError(f"Unexpected {action} container result")
        if face:
            product_id = "stm32-product" if action == "build-a7" else "bw16-product"
            if outcome.get("app_id") != product_id or outcome.get("sdk_app") is not False:
                raise ValueError(f"{action} did not produce clean product firmware; use an updated Workshop SDK image")
        if action == "build-a7":
            valid = outcome.get("written") is False
            members = {
                "artifact": str((export / "artifact.json").resolve()),
                "elf": str((export / "crabit_st_a7_update.elf").resolve()),
            }
        else:
            valid = (
                outcome.get("written") is False
                and outcome.get("target") == "bw16-experience"
            )
            members = {
                "artifact": str((export / "artifact.json").resolve()),
                "folder": str(export.resolve()),
                "main": str((export / "stock-pack" / "km0_km4_image2.bin").resolve()),
                "extension": str((export / "games-extension.bin").resolve()),
                "report": str((export / "report.json").resolve()),
                "inputs": str((export / "sketch-inputs.json").resolve()),
            }
        if not valid:
            raise ValueError(f"Unexpected {action} container result")
        if verify(snapshot) != info:
            raise ValueError("Snapshot metadata changed during build; do not use the export")
        receipt = write_build_receipt(
            export,
            action=action,
            app_sha256=info["app_sha256"],
            sdk_image_id=info["sdk_image_id"],
            sources_sha256=info.get("sources_sha256"),
        )
        outcome.update(
            app_sha256=info["app_sha256"],
            sdk_image_id=info["sdk_image_id"],
            build_receipt=str(receipt),
            **members,
        )
        print(json.dumps(outcome))
        return 0
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("freeze")
    create.add_argument("app", type=Path)
    create.add_argument("snapshot", type=Path)
    create.add_argument("image_id")
    for action in ("preview", "build-a7", "build-bw16"):
        command = actions.add_parser(action)
        command.add_argument("snapshot", type=Path)
        if action.startswith("build-"):
            command.add_argument("export", type=Path)
        else:
            # local_bridge.dart always appends --stream to its child command.
            command.add_argument("--stream", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.action == "freeze":
            print(json.dumps(freeze(args.app, args.snapshot, args.image_id)))
            return 0
        return docker_run(
            args.snapshot,
            action=args.action,
            export=getattr(args, "export", None),
        )
    except (OSError, ValueError) as error:
        print(f"Crabit local App: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
