"""Initialize and freeze one local Crabit SDK workshop draft.

``init`` creates a new draft from Timer or a selected local SDK App and never
replaces an existing path. ``freeze`` validates one flat App folder and then
uses the existing ``sdk/container/local_app.py`` snapshot implementation.

Both commands print one JSON object on stdout.  Expected failures print one
short line on stderr and exit nonzero.  The caller owns quiescence: do not edit
a draft while freezing it.  The existing freeze step re-hashes the source and
the frozen copy is validated again here.
"""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile


ROOT = Path(__file__).resolve().parents[2]
TIMER_TEMPLATE = ROOT / "sdk" / "examples" / "timer"
TIMER_HEADERS = ("app.h", "timer_model.h")
REQUIRED_FILES = frozenset({"app.json", "app.h"})
PRIVATE_SUFFIXES = (".h", ".hpp")
# The A7 build's CLI target still declares the published STM32 firmware
# contract; see MANIFEST_TARGETS in tools/crabit_sdk.py.
A7_MANIFEST_TARGET = "stm32-watch"

# First-slice Apps are flat source folders.  Bound the work before hashing or
# copying, while leaving room for generated image headers.
MAX_FILES = 32
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_NAME_LENGTH = 255

SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }
)
REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _load_local_module(name, path):
    """Load one repository helper by path, including when this file is a script."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load workshop dependency: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


local_app = _load_local_module(
    "crabit_workshop_local_app", ROOT / "sdk" / "container" / "local_app.py"
)
sdk_manifest = _load_local_module(
    "crabit_workshop_manifest", ROOT / "tools" / "crabit_sdk_manifest.py"
)


class WorkshopError(ValueError):
    """A user-facing workshop failure."""


def _check_safe_name(name, label="App file name"):
    """Reject names that are not one portable, Windows-safe path component."""
    if not isinstance(name, str) or not name:
        raise WorkshopError(f"{label} is empty")
    if name in {".", ".."} or "/" in name or "\\" in name:
        raise WorkshopError(f"{label} must be a plain file name: {name!r}")
    if len(name) > MAX_NAME_LENGTH:
        raise WorkshopError(f"{label} is longer than {MAX_NAME_LENGTH} characters: {name!r}")
    if name[-1] in ". ":
        raise WorkshopError(f"{label} has a trailing dot or space: {name!r}")
    if not SAFE_NAME.fullmatch(name):
        raise WorkshopError(f"{label} has unsafe characters: {name!r}")
    if name.split(".", 1)[0].upper() in WINDOWS_RESERVED:
        raise WorkshopError(f"{label} is reserved on Windows: {name!r}")


def _check_member_names(names):
    """Allow only app.json, app.h and flat private .h/.hpp headers."""
    seen = {}
    for name in names:
        _check_safe_name(name)
        if name not in REQUIRED_FILES and not name.endswith(PRIVATE_SUFFIXES):
            raise WorkshopError(
                f"Only app.json, app.h and private .h/.hpp headers are allowed: {name}"
            )
        folded = name.casefold()
        if folded in seen:
            raise WorkshopError(
                "App folder has a case-insensitive duplicate name: "
                f"{seen[folded]!r} and {name!r}"
            )
        seen[folded] = name
    missing = sorted(REQUIRED_FILES - set(names))
    if missing:
        raise WorkshopError(f"App folder must contain {' and '.join(missing)}")


def _is_linked(info):
    """Recognise symbolic links, Windows reparse points and junctions."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & REPARSE_POINT
    )


def _load_manifest(directory):
    """Run the one App validator for both the preview and the A7 contract."""
    try:
        preview = sdk_manifest.load_app(directory, preview=True)
        a7 = sdk_manifest.load_app(directory, target=A7_MANIFEST_TARGET)
    except (OSError, ValueError) as error:
        raise WorkshopError(f"Invalid App manifest: {error}") from error
    if (
        preview.directory != a7.directory
        or preview.app_id != a7.app_id
        or preview.title != a7.title
        or preview.schema_version != a7.schema_version
    ):
        raise WorkshopError("App manifest changed between preview and A7 validation")
    return preview


def _validate_app(directory, label):
    """Validate one flat App folder, including its manifest and bounded sizes."""
    directory = Path(directory)
    try:
        root_info = directory.lstat()
    except FileNotFoundError:
        raise WorkshopError(f"{label} does not exist: {directory}") from None
    if _is_linked(root_info):
        raise WorkshopError(f"{label} must not be a link or reparse point: {directory}")
    if not stat.S_ISDIR(root_info.st_mode):
        raise WorkshopError(f"{label} is not a folder: {directory}")

    try:
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError as error:
        raise WorkshopError(f"{label} cannot be read: {directory} ({error})") from error
    if len(entries) > MAX_FILES:
        raise WorkshopError(f"{label} contains more than {MAX_FILES} files")

    files = []
    total_bytes = 0
    for entry in entries:
        info = entry.lstat()
        if _is_linked(info):
            raise WorkshopError(f"{label} contains a link or reparse point: {entry.name}")
        if not stat.S_ISREG(info.st_mode):
            raise WorkshopError(f"{label} contains a non-regular file: {entry.name}")
        if info.st_nlink != 1:
            raise WorkshopError(f"{label} contains a hard link: {entry.name}")
        if info.st_size > MAX_FILE_BYTES:
            raise WorkshopError(f"{label} file exceeds {MAX_FILE_BYTES} bytes: {entry.name}")
        total_bytes += info.st_size
        if total_bytes > MAX_TOTAL_BYTES:
            raise WorkshopError(f"{label} totals more than {MAX_TOTAL_BYTES} bytes")
        files.append(entry.name)
    _check_member_names(files)

    app = _load_manifest(directory)
    return {"files": tuple(sorted(files)), "total_bytes": total_bytes, "app": app}


def _draft_seed(app_id, source):
    if source is not None:
        source = Path(source)
        info = _validate_app(source, "Source App")
        contents = {}
        total = 0
        for name in info["files"]:
            with (source / name).open("rb") as stream:
                data = stream.read(MAX_FILE_BYTES + 1)
            total += len(data)
            if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                raise WorkshopError("Source App exceeded the draft size limit during copy")
            contents[name] = data
        return info["app"].app_id, contents

    try:
        template = {name: (TIMER_TEMPLATE / name).read_bytes() for name in TIMER_HEADERS}
    except OSError as error:
        raise WorkshopError(f"Timer template is incomplete: {error}") from error
    spec = {
        "schema_version": sdk_manifest.SCHEMA_VERSION,
        "id": app_id,
        "title": app_id,
        "header": "app.h",
    }
    return "timer", {
        "app.json": (json.dumps(spec, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        **template,
    }


def init(draft, source=None):
    """Copy a seed into a new private draft; never open the source for writing."""
    draft = Path(draft)
    app_id = draft.name
    if not sdk_manifest.APP_ID_PATTERN.fullmatch(app_id):
        raise WorkshopError(
            "Draft folder name must be an App ID matching [a-z][a-z0-9_-]{0,47}; "
            "choose another path"
        )
    _check_safe_name(app_id, "App ID")

    template, contents = _draft_seed(app_id, source)
    _check_member_names(list(contents))

    try:
        os.mkdir(draft)
    except FileExistsError:
        raise WorkshopError(f"Draft already exists: {draft}") from None
    except FileNotFoundError:
        raise WorkshopError(f"Draft parent folder does not exist: {draft.parent}") from None
    except OSError as error:
        raise WorkshopError(f"Cannot create draft {draft}: {error}") from error

    targets = []
    try:
        for name, data in contents.items():
            target = draft / name
            with target.open("xb") as stream:
                targets.append(target)
                stream.write(data)
        info = _validate_app(draft, "Draft")
    except BaseException:
        for target in targets:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
        try:
            draft.rmdir()
        except OSError:
            pass
        raise

    return {
        "ok": True,
        "action": "init",
        "draft": str(draft.resolve()),
        "app_id": info["app"].app_id,
        "template": template,
        "files": list(info["files"]),
        "total_bytes": info["total_bytes"],
    }


def freeze(draft, snapshot, sdk_image_id):
    """Validate and snapshot one draft for the existing preview/A7 container.

    The caller supplies quiescence.  This function does not sleep, lock or
    retry; ``local_app.freeze`` re-hashes the source, and the copied App is
    validated again before success is reported.
    """
    draft = Path(draft)
    snapshot = Path(snapshot)
    draft_info = _validate_app(draft, "Draft")

    if not isinstance(sdk_image_id, str) or not local_app.IMAGE_ID.fullmatch(sdk_image_id):
        raise WorkshopError("sdk_image_id must be the full local Docker image ID, not a tag")
    if os.path.lexists(snapshot):
        raise WorkshopError(f"Snapshot already exists: {snapshot}")

    try:
        draft_resolved = draft.resolve(strict=True)
        snapshot_resolved = snapshot.resolve()
    except OSError as error:
        raise WorkshopError(f"Cannot resolve snapshot paths: {error}") from error
    if snapshot_resolved.is_relative_to(draft_resolved):
        raise WorkshopError("Keep the snapshot outside the editable draft folder")
    if not snapshot_resolved.parent.is_dir():
        raise WorkshopError(f"Snapshot parent folder does not exist: {snapshot_resolved.parent}")

    receipt = local_app.freeze(draft_resolved, snapshot_resolved, sdk_image_id)
    try:
        frozen_info = _validate_app(snapshot_resolved / "app", "Frozen snapshot")
        if frozen_info["app"].app_id != draft_info["app"].app_id:
            raise WorkshopError("Frozen snapshot App ID differs from the draft")
        if local_app.verify(snapshot_resolved) != receipt:
            raise WorkshopError("Frozen snapshot metadata changed during validation")
    except BaseException:
        shutil.rmtree(snapshot_resolved)
        raise

    return {
        "ok": True,
        "action": "freeze",
        "draft": str(draft_resolved),
        "snapshot": str(snapshot_resolved),
        "app_id": frozen_info["app"].app_id,
        "title": frozen_info["app"].title,
        "schema_version": frozen_info["app"].schema_version,
        "files": list(frozen_info["files"]),
        "total_bytes": frozen_info["total_bytes"],
        "sdk_image_id": receipt["sdk_image_id"],
        "app_sha256": receipt["app_sha256"],
    }


APP_REAL = Path("firmware/stm32/Core/NanoUI/app_real")


def _project_module():
    return _load_local_module(
        "crabit_workshop_project_draft", ROOT / "sdk" / "workshop" / "project_draft.py"
    )


def project_init(session):
    """Stage the whole writable project draft.

    ``session`` must not exist yet: the helper creates it with the fixed
    ``project/`` and ``stage.json`` layout.
    """
    session = Path(session)
    draft = _project_module()
    starter = ROOT / "workshop-starter"
    if os.path.lexists(starter):
        result = draft.init_starter(starter, session)
    else:
        result = draft.stage(ROOT, session)
    return {**result, "action": "project-init"}


def project_freeze(session, snapshot, sdk_image_id):
    """Freeze one project draft as the STM32 App tree plus its build sources.

    ``app`` is the version-store identity of the App layer; ``sources`` is the
    ``firmware/`` and ``libraries/`` tree the trusted build mounts over the
    pinned image, with image-only vendor and asset trees pruned.
    """
    session = Path(session)
    snapshot = Path(snapshot)
    project = session / "project"
    app_source = project / APP_REAL
    manifest = session / "stage.json"
    if not manifest.is_file() or not (app_source / "app_clock.h").is_file():
        raise WorkshopError("Not a project session; run project-init first")
    if not isinstance(sdk_image_id, str) or not local_app.IMAGE_ID.fullmatch(sdk_image_id):
        raise WorkshopError("sdk_image_id must be the full local Docker image ID, not a tag")
    if os.path.lexists(snapshot):
        raise WorkshopError(f"Snapshot already exists: {snapshot}")
    try:
        snapshot_resolved = snapshot.resolve()
    except OSError as error:
        raise WorkshopError(f"Cannot resolve snapshot paths: {error}") from error
    if snapshot_resolved.is_relative_to(project):
        raise WorkshopError("Keep the snapshot outside the project draft")
    if not snapshot_resolved.parent.is_dir():
        raise WorkshopError(f"Snapshot parent folder does not exist: {snapshot_resolved.parent}")

    module = _project_module()
    before = local_app.face_tree(app_source)
    app_staging = snapshot_resolved.parent / f".freeze-app-{os.getpid()}-{snapshot_resolved.name}"
    sources_staging = snapshot_resolved.parent / f".freeze-src-{os.getpid()}-{snapshot_resolved.name}"
    try:
        staged = json.loads(manifest.read_text(encoding="utf-8"))
        blocked = module.image_only_prefixes(staged.get("excluded", ()))
        module.freeze(app_source, app_staging)
        sources = module.freeze_sources(project, sources_staging, blocked)
        snapshot_resolved.mkdir()
        shutil.move(str(app_staging / "app_real"), str(snapshot_resolved / "app"))
        shutil.move(str(sources_staging / "sources"), str(snapshot_resolved / "sources"))
        after = local_app.face_tree(app_source)
        if before != after or before != local_app.face_digest(snapshot_resolved / "app"):
            raise WorkshopError("Application changed during snapshot; freeze again")
        if module.source_roots(project, sources["blocked"]) != sources["roots"]:
            raise WorkshopError("Build sources changed during snapshot; freeze again")
        receipt = {
            "schema_version": 2,
            "sdk_image_id": sdk_image_id,
            "app_sha256": before,
            "sources_sha256": sources["sources_sha256"],
            "sources": sources["roots"],
        }
        (snapshot_resolved / "snapshot.json").write_text(
            json.dumps(receipt) + "\n", encoding="utf-8"
        )
        if local_app.verify(snapshot_resolved) != receipt:
            raise WorkshopError("Frozen snapshot metadata changed during validation")
    except BaseException:
        shutil.rmtree(app_staging, ignore_errors=True)
        shutil.rmtree(sources_staging, ignore_errors=True)
        shutil.rmtree(snapshot_resolved, ignore_errors=True)
        raise
    shutil.rmtree(app_staging, ignore_errors=True)
    shutil.rmtree(sources_staging, ignore_errors=True)

    return {
        "ok": True,
        "action": "project-freeze",
        "draft": str(project),
        "snapshot": str(snapshot_resolved),
        "app_id": "workshop-stm32-face",
        "schema_version": 2,
        "sdk_image_id": receipt["sdk_image_id"],
        "app_sha256": receipt["app_sha256"],
        "sources_sha256": receipt["sources_sha256"],
        "sources": receipt["sources"],
        "source_files": sources["files"],
        "source_bytes": sources["bytes"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("init", help="Create a new App draft")
    create.add_argument("draft", type=Path, help="new draft folder; must not exist")
    create.add_argument("--source", type=Path, help="flat SDK App to copy instead of Timer")
    snapshot = actions.add_parser("freeze", help="Validate and freeze one draft")
    snapshot.add_argument("draft", type=Path, help="flat App draft to freeze")
    snapshot.add_argument("snapshot", type=Path, help="new snapshot folder; must not exist")
    snapshot.add_argument("sdk_image_id", help="full sha256:<64 hex> local Docker image ID")
    project = actions.add_parser(
        "project-init", help="Create the writable project draft"
    )
    project.add_argument("session", type=Path, help="existing empty session folder")
    project_snapshot = actions.add_parser(
        "project-freeze", help="Freeze the project draft App tree and build sources"
    )
    project_snapshot.add_argument("session", type=Path, help="project session folder")
    project_snapshot.add_argument("snapshot", type=Path, help="new snapshot folder; must not exist")
    project_snapshot.add_argument(
        "sdk_image_id", help="full sha256:<64 hex> local Docker image ID"
    )
    args = parser.parse_args(argv)

    try:
        if args.action == "init":
            result = init(args.draft, args.source)
        elif args.action == "project-init":
            result = project_init(args.session)
        elif args.action == "project-freeze":
            result = project_freeze(args.session, args.snapshot, args.sdk_image_id)
        else:
            result = freeze(args.draft, args.snapshot, args.sdk_image_id)
    except (OSError, ValueError) as error:
        message = " ".join(str(error).split())
        print(f"Crabit SDK workshop: {message}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
