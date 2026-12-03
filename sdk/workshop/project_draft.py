"""Stage and freeze one STM32 project view for the App Workshop.

This is a host-side, dependency-free helper.  It never runs Docker, builds
firmware, opens a device, or writes to the source repository.

``stage`` reads tracked ordinary files from one explicit local commit.  It
does not copy the working tree, so user edits, untracked files, ignored
secrets and ``.git`` never enter the view.  Submodules, symbolic links and
unusual Git modes fail closed.  The result is:

    STAGE/
      project/     # tracked snapshot at repository paths, writable draft
      stage.json

The whole project view is the draft; a runtime mounts it read-write.  Binary
``assets/`` trees are omitted because the pinned image already carries them.

``freeze`` has two outputs used by one trusted build:

* ``app_real`` - the complete STM32 App subtree, hashed over names, kinds and
  contents (the version-store identity of the App layer);
* ``sources`` - the build-source tree (``firmware/`` and ``libraries/``) with
  the pinned image's vendor SDK and asset trees pruned, plus the ordered
  mount roots that recreate it over the image.

    FREEZE/
      app_real/
      sources/<repository-relative paths>
      freeze.json

Links, hard links, non-regular files, unsafe names and path collisions are
rejected.  The source is scanned and re-hashed around the copy, so edits that
race the freeze fail closed instead of producing a mixed snapshot.

Both commands print one JSON object on stdout.  Expected failures print one
short line on stderr and exit nonzero.  The caller owns quiescence: do not
edit the source while staging or freezing.
"""

from __future__ import annotations

import argparse
from collections import namedtuple
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import unicodedata


APP_REAL_RELATIVE = "firmware/stm32/Core/NanoUI/app_real"
PROJECT_DIR = "project"
STAGE_MANIFEST = "stage.json"
FREEZE_TREE = "app_real"
FREEZE_SOURCES = "sources"
FREEZE_MANIFEST = "freeze.json"

# Build sources come from the draft; tooling, vendor SDK sources and generated
# binary assets stay in the pinned image.  Mounting a draft tree that contains
# an image-only child would shadow the image copy, so those paths are pruned
# instead: the draft's vendor and asset trees remain readable in the session
# but never replace the pinned build inputs.
SOURCE_ROOTS = ("firmware", "libraries")
STARTER_LICENSE_PATHS = ("LICENSE", "LICENSING.md", "LICENSE-EXCEPTIONS.md")
STARTER_PATHS = (
    *SOURCE_ROOTS,
    "sdk/README.md",
    "sdk/app.schema.json",
    "sdk/examples",
    "sdk/include",
    "sdk/templates",
    "project.toml",
    "VERSION",
    *STARTER_LICENSE_PATHS,
    "THIRD_PARTY_NOTICES.md",
)
IMAGE_ONLY_PREFIXES = ("firmware/stm32/Drivers", "firmware/stm32/Middlewares")
ASSET_DIRECTORY = "assets"
SCHEMA_VERSION = 1
KIND_STAGE = "crabit-project-draft"
KIND_FREEZE = "crabit-app-real-freeze"
KIND_SOURCES = "crabit-project-sources-freeze"

STARTER_MANIFEST_KEYS = frozenset(
    {
        "schema_version",
        "kind",
        "commit",
        "tree",
        "project",
        "app",
        "excluded",
    }
)
STARTER_PROJECT_KEYS = frozenset({"relative", "readonly", "sha256", "files", "bytes"})
STARTER_APP_KEYS = frozenset(
    {"relative", "repo_relative", "sha256", "files", "bytes"}
)
STARTER_ENTRIES = frozenset({STAGE_MANIFEST, PROJECT_DIR})
MAX_STARTER_MANIFEST_BYTES = 1024 * 1024
SHA256_HEX = re.compile(r"[0-9a-f]{64}\Z")

# Whole-project snapshot bounds.  The checkout currently totals well under
# these values; the limits exist so a bad revision cannot fill the host disk.
MAX_FILES = 50_000
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 768 * 1024 * 1024
MAX_DEPTH = 64
MAX_PATH_BYTES = 4096
MAX_NAME_BYTES = 255

# The editable App subtree is deliberately smaller than the project view.
MAX_APP_FILES = 4_096
MAX_APP_FILE_BYTES = 32 * 1024 * 1024
MAX_APP_TOTAL_BYTES = 256 * 1024 * 1024
MAX_APP_DEPTH = 32

CHUNK_BYTES = 1024 * 1024
GIT_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "CONIN$",
        "CONOUT$",
        "CLOCK$",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }
)

# Git modes that describe an ordinary file.  Symbolic links (120000),
# submodules (160000) and unknown modes are rejected, not silently skipped.
ORDINARY_GIT_MODES = frozenset({0o100644, 0o100755})

# Private/credential material is omitted from the view even when it was
# accidentally committed.  Names are checked by path component and basename.
PRIVATE_COMPONENTS = frozenset(
    {
        ".git",
        ".ssh",
        ".gnupg",
        ".aws",
        ".azure",
        ".kube",
        ".docker",
        ".direnv",
        "private",
        "secrets",
        ".secrets",
    }
)
PRIVATE_TOP_LEVEL = frozenset({".ai", ".codex"})
PRIVATE_NAMES = frozenset(
    {
        ".env",
        ".envrc",
        ".netrc",
        "_netrc",
        ".npmrc",
        ".pypirc",
        ".pgpass",
        ".my.cnf",
        ".git-credentials",
        ".htpasswd",
        ".gitmodules",
        "credentials",
        "credentials.json",
        "secret",
        "secrets",
        "secrets.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "deployment-evidence.json",
        "rendered.json",
    }
)
PRIVATE_PREFIXES = (
    "id_rsa.",
    "id_dsa.",
    "id_ecdsa.",
    "id_ed25519.",
    "credential.",
    "credentials.",
    "secret.",
    "secrets.",
)
PRIVATE_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".ovpn",
    ".mobileprovision",
    ".ppk",
)
# ``*.local`` and ``*.local.h`` are machine-private.  An explicit
# ``*.local.example.h`` template is not matched and stays visible.
LOCAL_PRIVATE_NAME = re.compile(
    r".+\.local(?:\.(?:h|hpp|c|cc|cpp|py|json|ya?ml|toml|txt|ini|conf))?\Z",
    re.IGNORECASE,
)

# Font, model and media blobs are tracked but not readable source; the pinned
# SDK image already carries them for builds.  Copying them would add hundreds
# of megabytes and about a minute to every workshop window.
VIEW_ASSET_DIRS = ("/assets/fonts/", "/assets/images/", "/assets/models/")
VIEW_ASSET_SUFFIXES = (
    ".bdf", ".bin", ".elf", ".hex", ".glb", ".gltf", ".model", ".obj",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".ttf", ".otf",
    ".woff", ".woff2", ".mp3", ".wav", ".ogg", ".mp4", ".mov", ".zip", ".7z",
    ".gz", ".tar", ".pdf",
)


def _is_view_asset(relative):
    folded = f"/{relative.casefold()}"
    if any(marker in folded for marker in VIEW_ASSET_DIRS):
        return True
    return Path(relative).suffix.casefold() in VIEW_ASSET_SUFFIXES

_Limits = namedtuple("_Limits", "files file_bytes total_bytes depth")
_TreeEntry = namedtuple(
    "_TreeEntry", "relative kind size mode mtime_ns ino dev nlink"
)
_TreeResult = namedtuple(
    "_TreeResult", "digest entries files total_bytes file_shas"
)
_GitFile = namedtuple("_GitFile", "relative oid mode size executable")


class ProjectDraftError(ValueError):
    """A user-facing staging or freeze failure."""


def _project_limits():
    return _Limits(MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, MAX_DEPTH)


def _app_limits():
    return _Limits(
        MAX_APP_FILES,
        MAX_APP_FILE_BYTES,
        MAX_APP_TOTAL_BYTES,
        MAX_APP_DEPTH,
    )


def _source_limits():
    return _Limits(20_000, 8 * 1024 * 1024, 64 * 1024 * 1024, 32)


def _asset_directories(project):
    """Return every ``assets`` folder in the draft, repository-relative.

    The pinned image supplies these trees.  A draft tree that still contained
    one would shadow the image copy when mounted, so they are pruned from the
    build sources and never appear in ``sources``.
    """
    found = []
    for directory, subdirectories, _files in os.walk(project):
        if ASSET_DIRECTORY not in subdirectories:
            continue
        path = Path(directory) / ASSET_DIRECTORY
        found.append(path.relative_to(project).as_posix())
    return sorted(found)


def _blocked_prefixes(project):
    return sorted(set(IMAGE_ONLY_PREFIXES) | set(_asset_directories(project)))


def image_only_prefixes(excluded):
    """Image-only prefixes implied by a stage manifest's excluded paths.

    Asset directories are omitted from the staged view, so the draft tree no
    longer shows where they were.  The exclude list still records them, which
    keeps the build from mounting a parent that would shadow an image asset
    tree.
    """
    prefixes = set(IMAGE_ONLY_PREFIXES)
    for relative in excluded:
        parts = relative.split("/")
        if ASSET_DIRECTORY in parts:
            prefixes.add("/".join(parts[: parts.index(ASSET_DIRECTORY) + 1]))
    return sorted(prefixes)


def _contains_blocked(relative, blocked):
    prefix = relative + "/"
    return any(item.startswith(prefix) for item in blocked)


def _is_blocked(relative, blocked):
    return any(
        relative == item or relative.startswith(item + "/") for item in blocked
    )


def source_roots(project, blocked):
    """Return the mount roots that recreate the build sources over the image.

    A directory is a root when no image-only tree lives beneath it; otherwise
    it is walked so its children can be mounted individually.  A file that
    lives directly under a blocked directory is a root itself.
    """
    project = Path(project)
    roots = []
    pending = list(SOURCE_ROOTS)
    while pending:
        relative = pending.pop()
        if _is_blocked(relative, blocked):
            continue
        path = project.joinpath(*relative.split("/"))
        if path.is_dir():
            if _contains_blocked(relative, blocked):
                pending.extend(
                    f"{relative}/{name}" for name in sorted(os.listdir(path))
                )
            else:
                roots.append(relative)
        elif path.is_file():
            roots.append(relative)
    return sorted(roots)


def _roots_digest(root, roots, limits):
    """Deterministic SHA-256 over the declared roots, names and contents."""
    digest = hashlib.sha256()
    for relative in roots:
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_root_digest(root, relative, limits).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _root_digest(root, relative, limits):
    path = root.joinpath(*relative.split("/"))
    info = _lstat(path, "Freeze root")
    if stat.S_ISDIR(info.st_mode):
        return _hash_tree(path, limits).digest
    _require_regular(info, path, "Freeze root file", limits)
    return _digest_paths({".": _hash_file(path, None, info, limits)})


def _copy_root(project, output, relative, limits):
    """Copy one mount root and return ``(files, bytes)``."""
    path = project.joinpath(*relative.split("/"))
    target = output.joinpath(*relative.split("/"))
    info = _lstat(path, "Freeze root")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ProjectDraftError(
            f"Cannot create snapshot folder {target.parent}: {error}"
        ) from error
    if stat.S_ISDIR(info.st_mode):
        copied = _copy_tree(path, target, limits)
        return copied.files, copied.total_bytes
    _require_regular(info, path, "Freeze root file", limits)
    _copy_file(path, target, info, limits)
    return 1, info.st_size


def freeze_sources(project, destination, blocked=None):
    """Copy the build-source roots into a new independent ``sources/`` tree."""
    project = _resolve_directory(project, "Project draft")
    destination = _destination_path(destination, "Freeze destination")
    limits = _source_limits()
    blocked = sorted(set(blocked or ()) | set(_blocked_prefixes(project)))
    roots = source_roots(project, blocked)
    if not roots:
        raise ProjectDraftError("Project draft has no build sources")
    _reserve_destination(destination, "Freeze destination")
    try:
        output = destination / FREEZE_SOURCES
        os.mkdir(output, 0o700)
        before = _roots_digest(project, roots, limits)
        files = 0
        total_bytes = 0
        for relative in roots:
            copied_files, copied_bytes = _copy_root(project, output, relative, limits)
            files += copied_files
            total_bytes += copied_bytes
        after = _roots_digest(project, roots, limits)
        written = _roots_digest(output, roots, limits)
        if before != after or before != written:
            raise ProjectDraftError(
                "Project draft changed during freeze; freeze again"
            )
        if source_roots(output, blocked) != roots:
            raise ProjectDraftError("Frozen build sources changed while being written")
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND_SOURCES,
            "roots": roots,
            "sha256": written,
            "files": files,
            "bytes": total_bytes,
        }
        _write_json(destination / FREEZE_MANIFEST, manifest)
    except BaseException:
        _force_remove(destination)
        raise

    return {
        "ok": True,
        "action": "freeze-sources",
        "source": str(project),
        "snapshot": str(destination),
        "tree": str(output),
        "roots": roots,
        "sources_sha256": written,
        "files": files,
        "bytes": total_bytes,
        "blocked": blocked,
    }


def _short_error(error):
    return " ".join(str(error).split())[:1000] or "operation failed"


def _check_component(name, label):
    """Reject one unsafe path component before it reaches the filesystem."""
    if not isinstance(name, str) or not name:
        raise ProjectDraftError(f"{label} is empty")
    if name in {".", ".."}:
        raise ProjectDraftError(f"{label} must not be '.' or '..': {name!r}")
    if name.casefold() == ".git":
        raise ProjectDraftError(f"{label} must not be Git metadata: {name!r}")
    if "/" in name or "\\" in name:
        raise ProjectDraftError(f"{label} must be one path component: {name!r}")
    try:
        encoded = name.encode("utf-8")
    except UnicodeEncodeError:
        raise ProjectDraftError(f"{label} is not valid UTF-8: {name!r}") from None
    if len(encoded) > MAX_NAME_BYTES:
        raise ProjectDraftError(
            f"{label} is longer than {MAX_NAME_BYTES} UTF-8 bytes: {name!r}"
        )
    if name[-1] in ". ":
        raise ProjectDraftError(f"{label} has a trailing dot or space: {name!r}")
    if any(
        unicodedata.category(character) in {"Cc", "Cf", "Cs"}
        for character in name
    ):
        raise ProjectDraftError(f"{label} contains a control character: {name!r}")
    if any(character in '<>:"|?*' for character in name):
        raise ProjectDraftError(f"{label} is not portable: {name!r}")
    if name.split(".", 1)[0].upper() in WINDOWS_RESERVED:
        raise ProjectDraftError(f"{label} is reserved on Windows: {name!r}")


def _check_relative_path(relative, label):
    """Check one repository-relative POSIX path for traversal hazards."""
    if not isinstance(relative, str) or not relative:
        raise ProjectDraftError(f"{label} is empty")
    if relative.startswith("/") or relative.startswith("//"):
        raise ProjectDraftError(f"{label} must be relative: {relative!r}")
    if re.match(r"^[A-Za-z]:", relative):
        raise ProjectDraftError(f"{label} must not contain a drive: {relative!r}")
    try:
        encoded = relative.encode("utf-8")
    except UnicodeEncodeError:
        raise ProjectDraftError(f"{label} is not valid UTF-8: {relative!r}") from None
    if len(encoded) > MAX_PATH_BYTES:
        raise ProjectDraftError(
            f"{label} is longer than {MAX_PATH_BYTES} UTF-8 bytes"
        )
    parts = relative.split("/")
    if len(parts) > MAX_DEPTH + 1:
        raise ProjectDraftError(f"{label} is nested too deeply")
    for part in parts:
        _check_component(part, label)


def _collision_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def _check_collisions(paths, label):
    """Reject names that collide on case-insensitive/normalising filesystems."""
    canonical = {}
    for relative in paths:
        key = "/".join(_collision_key(part) for part in relative.split("/"))
        if key in canonical:
            raise ProjectDraftError(
                f"{label} has colliding paths: {canonical[key]!r} and {relative!r}"
            )
        canonical[key] = relative
    for key in canonical:
        parts = key.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            if prefix in canonical:
                raise ProjectDraftError(
                    f"{label} has a file/folder path collision: "
                    f"{canonical[prefix]!r} and {canonical[key]!r}"
                )


def _is_private_path(relative):
    parts = relative.split("/")
    folded = [part.casefold() for part in parts]
    if any(part in PRIVATE_COMPONENTS for part in folded):
        return True
    if folded[0] in PRIVATE_TOP_LEVEL:
        return True
    name = folded[-1]
    if name in PRIVATE_NAMES:
        return True
    if any(name.startswith(prefix) for prefix in PRIVATE_PREFIXES):
        return True
    if name.endswith(PRIVATE_SUFFIXES):
        return True
    if LOCAL_PRIVATE_NAME.match(name):
        return True
    if name == ".env" or name.startswith(".env.") or name.endswith(".env"):
        return True
    return False


def _is_linked(info):
    """Recognise symbolic links, Windows reparse points and junctions."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & REPARSE_POINT
    )


def _lstat(path, label):
    try:
        return Path(path).lstat()
    except FileNotFoundError:
        raise ProjectDraftError(f"{label} does not exist: {path}") from None
    except OSError as error:
        raise ProjectDraftError(f"{label} cannot be read: {path} ({error})") from error


def _require_directory(info, path, label):
    if _is_linked(info):
        raise ProjectDraftError(f"{label} must not be a link or reparse point: {path}")
    if not stat.S_ISDIR(info.st_mode):
        raise ProjectDraftError(f"{label} is not a folder: {path}")


def _require_regular(info, path, label, limits):
    if _is_linked(info):
        raise ProjectDraftError(f"{label} must not be a link or reparse point: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise ProjectDraftError(f"{label} is not a regular file: {path}")
    if info.st_nlink != 1:
        raise ProjectDraftError(f"{label} must not be a hard link: {path}")
    if info.st_size > limits.file_bytes:
        raise ProjectDraftError(
            f"{label} exceeds {limits.file_bytes} bytes: {path}"
        )


def _same_path(first, second):
    return os.path.normcase(str(first)) == os.path.normcase(str(second))


def _is_within(path, root):
    path_text = os.path.normcase(str(path))
    root_text = os.path.normcase(str(root))
    try:
        return os.path.commonpath([path_text, root_text]) == root_text
    except ValueError:
        return False


def _resolve_directory(value, label):
    """Return one real directory without following a final link."""
    path = Path(value)
    info = _lstat(path, label)
    _require_directory(info, path, label)
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ProjectDraftError(f"{label} cannot be resolved: {path} ({error})") from error
    if not resolved.is_dir():
        raise ProjectDraftError(f"{label} is not a folder: {resolved}")
    return resolved


def _destination_path(value, label, *, forbidden=None):
    """Validate one new output folder without creating it."""
    path = Path(value)
    if not path.is_absolute():
        path = Path.cwd() / path
    name = path.name
    _check_component(name, f"{label} name")
    parent = path.parent
    parent_info = _lstat(parent, f"{label} parent")
    _require_directory(parent_info, parent, f"{label} parent")
    try:
        parent_resolved = parent.resolve(strict=True)
    except OSError as error:
        raise ProjectDraftError(
            f"{label} parent cannot be resolved: {parent} ({error})"
        ) from error
    destination = parent_resolved / name
    if any(character in str(destination) for character in ',\r\n"'):
        raise ProjectDraftError(
            f"{label} path cannot contain commas, quotes or newlines"
        )
    if os.path.lexists(destination):
        raise ProjectDraftError(f"{label} already exists: {destination}")
    if forbidden is not None and _is_within(destination, forbidden):
        raise ProjectDraftError(f"{label} must be outside the source repository")
    return destination


def _reserve_destination(destination, label):
    try:
        os.mkdir(destination, 0o700)
    except FileExistsError:
        raise ProjectDraftError(f"{label} already exists: {destination}") from None
    except FileNotFoundError:
        raise ProjectDraftError(
            f"{label} parent folder does not exist: {destination.parent}"
        ) from None
    except OSError as error:
        raise ProjectDraftError(f"Cannot create {label} {destination}: {error}") from error


def _force_remove(path):
    """Remove a failed output tree, including the read-only staged view."""
    path = Path(path)
    if not os.path.lexists(path):
        return
    if path.is_symlink() or not path.is_dir():
        try:
            path.unlink()
        except OSError:
            pass
        return
    for root, directories, files in os.walk(path, topdown=False, followlinks=False):
        for name in files:
            try:
                os.chmod(Path(root) / name, 0o666)
            except OSError:
                pass
        for name in directories:
            try:
                os.chmod(Path(root) / name, 0o777)
            except OSError:
                pass
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def _write_json(path, value):
    data = (
        json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    ).encode("ascii")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as error:
        raise ProjectDraftError(f"Cannot write {path}: {error}") from error


def _git_environment():
    """Use deterministic local reads without inherited Git control variables."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_")
    }
    environment.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "LC_ALL": "C",
        }
    )
    return environment


def _worktree_git_dir(repo):
    """Resolve a linked worktree's git directory, including a Windows path.

    The Windows Flutter workshop runs Git inside WSL, where a worktree's
    ``.git`` file still names an absolute ``C:/...`` path.  Returning the
    normalized directory keeps object reads working without editing the user's
    repository metadata.
    """
    marker = Path(repo) / ".git"
    try:
        if marker.is_dir():
            return None
        if not marker.is_file():
            return None
        text = marker.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    raw = text[len("gitdir:"):].strip()
    candidate = Path(raw)
    if candidate.is_absolute() and candidate.is_dir():
        return candidate
    matched = re.match(r"^([A-Za-z]):[\\/](.*)$", raw)
    if matched and os.name == "posix":
        converted = Path("/mnt") / matched.group(1).lower() / matched.group(2).replace(
            "\\", "/"
        )
        if converted.is_dir():
            return converted
    return None


def _git(repo, arguments, *, input_bytes=None, allow_failure=False):
    git_dir = _worktree_git_dir(repo)
    if git_dir is None:
        command = ["git", "-C", str(repo), *arguments]
    else:
        command = [
            "git",
            "--git-dir",
            str(git_dir),
            "--work-tree",
            str(repo),
            *arguments,
        ]
    try:
        result = subprocess.run(
            command,
            cwd=str(repo),
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            env=_git_environment(),
        )
    except FileNotFoundError:
        raise ProjectDraftError("Git is not available") from None
    except OSError as error:
        raise ProjectDraftError(f"Cannot run Git: {error}") from error
    if result.returncode and not allow_failure:
        detail = _short_error(result.stderr.decode("utf-8", "replace"))
        raise ProjectDraftError(f"Git command failed: {detail or result.returncode}")
    return result


def _repository_root(value):
    repo = Path(value)
    _lstat(repo, "Repository")
    try:
        resolved = repo.resolve(strict=True)
    except OSError as error:
        raise ProjectDraftError(f"Repository cannot be resolved: {repo} ({error})") from error
    if not resolved.is_dir():
        raise ProjectDraftError(f"Repository is not a folder: {resolved}")
    top_result = _git(resolved, ["rev-parse", "--show-toplevel"])
    try:
        top_text = top_result.stdout.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ProjectDraftError("Repository path is not valid UTF-8") from None
    if not top_text:
        raise ProjectDraftError("Repository has no work tree root")
    try:
        top = Path(top_text).resolve(strict=True)
    except OSError:
        raise ProjectDraftError("Git reported an unreadable work tree root") from None
    if not _same_path(top, resolved):
        raise ProjectDraftError(
            "Repository must be the work tree root, not a subdirectory or bare repository"
        )
    inside = _git(resolved, ["rev-parse", "--is-inside-work-tree"])
    if inside.stdout.strip() != b"true":
        raise ProjectDraftError("Repository must be a Git work tree")
    return resolved


def _resolve_revision(repo, revision):
    if revision is None:
        revision = "HEAD"
    if not isinstance(revision, str) or not revision:
        raise ProjectDraftError("Revision must be a non-empty local commit")
    if len(revision) > 1024:
        raise ProjectDraftError("Revision is too long")
    if revision.startswith("-") or any(
        ord(character) < 0x20 or character == "\x7f" for character in revision
    ):
        raise ProjectDraftError("Revision is not a plain local commit name")
    result = _git(
        repo,
        ["rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"],
        allow_failure=True,
    )
    if result.returncode:
        raise ProjectDraftError(f"Revision is not a local commit: {revision!r}")
    try:
        commit = result.stdout.decode("ascii").strip()
    except UnicodeDecodeError:
        raise ProjectDraftError("Git returned an invalid commit ID") from None
    if not GIT_OID.fullmatch(commit):
        raise ProjectDraftError("Git returned an invalid commit ID")
    tree_result = _git(repo, ["rev-parse", f"{commit}^{{tree}}"])
    try:
        tree = tree_result.stdout.decode("ascii").strip()
    except UnicodeDecodeError:
        raise ProjectDraftError("Git returned an invalid tree ID") from None
    if not GIT_OID.fullmatch(tree):
        raise ProjectDraftError("Git returned an invalid tree ID")
    return commit, tree


def _parse_ls_tree(raw):
    """Parse ``git ls-tree -r -l -z`` and reject special entries."""
    files = []
    for record in raw.split(b"\0"):
        if not record:
            continue
        metadata, separator, path_bytes = record.partition(b"\t")
        if not separator:
            raise ProjectDraftError("Git returned a malformed tree entry")
        fields = metadata.split()
        if len(fields) != 4:
            raise ProjectDraftError("Git returned a malformed tree entry")
        mode_bytes, type_bytes, oid_bytes, size_bytes = fields
        try:
            mode = int(mode_bytes, 8)
            entry_type = type_bytes.decode("ascii")
            oid = oid_bytes.decode("ascii")
        except (ValueError, UnicodeDecodeError):
            raise ProjectDraftError("Git returned a malformed tree entry") from None
        try:
            relative = path_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise ProjectDraftError("Git returned a non-UTF-8 path") from None
        _check_relative_path(relative, "Tracked path")
        if entry_type == "commit" or mode == 0o160000:
            raise ProjectDraftError(
                f"Git submodules are not exposed by the project view: {relative}"
            )
        if mode == 0o120000 or stat.S_ISLNK(mode):
            raise ProjectDraftError(
                f"Symbolic links are not allowed in the project view: {relative}"
            )
        if entry_type != "blob" or mode not in ORDINARY_GIT_MODES:
            raise ProjectDraftError(
                f"Unsupported tracked entry for the project view: {relative}"
            )
        if not GIT_OID.fullmatch(oid):
            raise ProjectDraftError("Git returned an invalid object ID")
        try:
            size = int(size_bytes)
        except ValueError:
            raise ProjectDraftError(
                f"Git returned an invalid size for {relative}"
            ) from None
        if size < 0:
            raise ProjectDraftError(f"Git returned an invalid size for {relative}")
        files.append(
            _GitFile(
                relative=relative,
                oid=oid,
                mode=mode,
                size=size,
                executable=mode == 0o100755,
            )
        )
    files.sort(key=lambda item: item.relative)
    return files


def _digest_paths(file_shas):
    """Canonical SHA-256 over a path->content-SHA map, including directories.

    One compact ASCII JSON array per line, sorted by repository-relative
    path: ``["dir", path]`` or ``["file", path, sha256]``.  The root is
    ``["dir", "."]``.  Names and kinds are part of the digest; timestamps,
    owners and file modes are not.
    """
    directories = {"."}
    for relative in file_shas:
        parts = relative.split("/")
        for index in range(1, len(parts)):
            directories.add("/".join(parts[:index]))
    lines = [("dir", relative) for relative in directories]
    lines.extend(
        ("file", relative, file_shas[relative]) for relative in file_shas
    )
    lines.sort(key=lambda entry: entry[1])
    digest = hashlib.sha256()
    for line in lines:
        digest.update(
            (json.dumps(line, ensure_ascii=True, separators=(",", ":")) + "\n").encode(
                "ascii"
            )
        )
    return digest.hexdigest()


def _walk_tree(root, limits, *, file_handler, digest, destination=None):
    """Walk one tree, optionally creating a copy and hashing file contents."""
    root = Path(root)
    root_info = _lstat(root, "Tree root")
    _require_directory(root_info, root, "Tree root")
    entries = []
    file_shas = {}
    counts = {"files": 0, "bytes": 0}

    def target_for(relative):
        if relative == ".":
            return destination
        return destination.joinpath(*relative.split("/"))

    def visit(path, relative, depth):
        info = _lstat(path, "Tree folder")
        _require_directory(info, path, "Tree folder")
        if depth > limits.depth:
            raise ProjectDraftError(f"Tree is nested deeper than {limits.depth}: {relative}")
        entries.append(
            _TreeEntry(
                relative=relative,
                kind="dir",
                size=0,
                mode=stat.S_IMODE(info.st_mode),
                mtime_ns=info.st_mtime_ns,
                ino=info.st_ino,
                dev=info.st_dev,
                nlink=info.st_nlink,
            )
        )
        if destination is not None:
            target = target_for(relative)
            try:
                target.mkdir()
            except FileExistsError:
                raise ProjectDraftError(
                    f"Copy destination already exists: {target}"
                ) from None
            except OSError as error:
                raise ProjectDraftError(
                    f"Cannot create copy folder {target}: {error}"
                ) from error
        try:
            with os.scandir(path) as directory:
                children = sorted(directory, key=lambda item: item.name)
        except OSError as error:
            raise ProjectDraftError(f"Cannot read folder {path}: {error}") from error
        # Do not traverse a folder that was replaced while it was listed.
        after_scan = _lstat(path, "Tree folder")
        _require_directory(after_scan, path, "Tree folder")
        if (
            after_scan.st_dev != info.st_dev
            or after_scan.st_ino != info.st_ino
        ):
            raise ProjectDraftError(f"Tree folder changed while being read: {relative}")
        seen = {}
        for child in children:
            name = child.name
            _check_component(name, "Tree entry name")
            child_relative = (
                name if relative == "." else f"{relative}/{name}"
            )
            _check_relative_path(child_relative, "Tree path")
            key = _collision_key(name)
            if key in seen:
                raise ProjectDraftError(
                    f"Tree has colliding names: {seen[key]!r} and {name!r}"
                )
            seen[key] = name
            child_path = path / name
            child_info = _lstat(child_path, "Tree entry")
            if _is_linked(child_info):
                raise ProjectDraftError(
                    f"Tree contains a link or reparse point: {child_relative}"
                )
            if stat.S_ISDIR(child_info.st_mode):
                visit(child_path, child_relative, depth + 1)
                continue
            _require_regular(child_info, child_path, "Tree file", limits)
            counts["files"] += 1
            if counts["files"] > limits.files:
                raise ProjectDraftError(
                    f"Tree contains more than {limits.files} files"
                )
            counts["bytes"] += child_info.st_size
            if counts["bytes"] > limits.total_bytes:
                raise ProjectDraftError(
                    f"Tree totals more than {limits.total_bytes} bytes"
                )
            target = target_for(child_relative) if destination is not None else None
            sha256 = file_handler(child_path, target, child_info, limits)
            entries.append(
                _TreeEntry(
                    relative=child_relative,
                    kind="file",
                    size=child_info.st_size,
                    mode=stat.S_IMODE(child_info.st_mode),
                    mtime_ns=child_info.st_mtime_ns,
                    ino=child_info.st_ino,
                    dev=child_info.st_dev,
                    nlink=child_info.st_nlink,
                )
            )
            if digest and sha256 is None:
                raise ProjectDraftError(
                    f"Internal error: no content hash for {child_relative}"
                )
            if sha256 is not None:
                file_shas[child_relative] = sha256

    visit(root, ".", 0)
    digest_value = _digest_paths(file_shas) if digest else None
    return _TreeResult(
        digest=digest_value,
        entries=tuple(entries),
        files=counts["files"],
        total_bytes=counts["bytes"],
        file_shas=file_shas,
    )


def _check_file_only(path, target, info, limits):
    del target, info, limits, path
    return None


def _verify_same_info(expected, actual, path):
    fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_nlink")
    for field in fields:
        if getattr(expected, field) != getattr(actual, field):
            raise ProjectDraftError(
                f"Source changed while being read: {path}"
            )
    # Windows synthesises execute bits from the extension for path stats but
    # not for an open handle's stats, and read-only project files may report
    # 0444 by path and 0555 by handle.  File type is the stable comparison.
    if stat.S_IFMT(expected.st_mode) != stat.S_IFMT(actual.st_mode):
        raise ProjectDraftError(f"Source kind changed while being read: {path}")


def _open_regular(path):
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        return os.open(path, flags)
    except OSError as error:
        raise ProjectDraftError(f"Cannot open source file {path}: {error}") from error


def _hash_file(path, target, info, limits):
    del target
    descriptor = _open_regular(path)
    try:
        actual = os.fstat(descriptor)
        _verify_same_info(info, actual, path)
        _require_regular(actual, path, "Source file", limits)
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            while True:
                block = stream.read(CHUNK_BYTES)
                if not block:
                    break
                total += len(block)
                if total > info.st_size or total > limits.file_bytes:
                    raise ProjectDraftError(f"Source file grew while being read: {path}")
                digest.update(block)
        _verify_same_info(info, os.fstat(descriptor), path)
        if total != info.st_size:
            raise ProjectDraftError(f"Source file changed while being read: {path}")
        _verify_same_info(info, _lstat(path, "Source file"), path)
        return digest.hexdigest()
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _write_all(stream, data):
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise ProjectDraftError("Cannot write the copied App")
        view = view[written:]


def _copy_file(path, target, info, limits):
    if target is None:
        raise ProjectDraftError("Internal error: copy target is missing")
    descriptor = _open_regular(path)
    streams = []
    try:
        actual = os.fstat(descriptor)
        _verify_same_info(info, actual, path)
        _require_regular(actual, path, "Source file", limits)
        try:
            output = target.open("xb")
        except FileExistsError:
            raise ProjectDraftError(f"Copy destination already exists: {target}") from None
        except OSError as error:
            raise ProjectDraftError(f"Cannot create copy {target}: {error}") from error
        streams.append(output)
        digest = hashlib.sha256()
        total = 0
        while True:
            block = os.read(descriptor, CHUNK_BYTES)
            if not block:
                break
            total += len(block)
            if total > info.st_size or total > limits.file_bytes:
                raise ProjectDraftError(f"Source file grew while being copied: {path}")
            digest.update(block)
            _write_all(output, block)
        output.flush()
        _verify_same_info(info, os.fstat(descriptor), path)
        if total != info.st_size:
            raise ProjectDraftError(f"Source file changed while being copied: {path}")
        _verify_same_info(info, _lstat(path, "Source file"), path)
        copied_info = _lstat(target, "Copied file")
        if (
            not stat.S_ISREG(copied_info.st_mode)
            or copied_info.st_nlink != 1
            or copied_info.st_size != total
        ):
            raise ProjectDraftError(f"Copied file is not independent: {target}")
        return digest.hexdigest()
    finally:
        for stream in streams:
            try:
                stream.close()
            except OSError:
                pass
        try:
            os.close(descriptor)
        except OSError:
            pass
        if target is not None and target.exists():
            try:
                os.chmod(
                    target,
                    0o755 if info.st_mode & 0o111 else 0o644,
                )
            except OSError:
                pass


def _scan_tree(root, limits):
    return _walk_tree(
        root,
        limits,
        file_handler=_check_file_only,
        digest=False,
        destination=None,
    )


def _hash_tree(root, limits):
    return _walk_tree(
        root,
        limits,
        file_handler=_hash_file,
        digest=True,
        destination=None,
    )


def _copy_tree(root, destination, limits):
    destination = Path(destination)
    if os.path.lexists(destination):
        raise ProjectDraftError(f"Copy destination already exists: {destination}")
    try:
        return _walk_tree(
            root,
            limits,
            file_handler=_copy_file,
            digest=True,
            destination=destination,
        )
    except BaseException:
        _force_remove(destination)
        raise


def tree_digest(root):
    """Return the canonical SHA-256 of one tree under the project bounds."""
    result = _hash_tree(root, _project_limits())
    return result.digest


def _manifest_limits():
    return _Limits(
        1,
        MAX_STARTER_MANIFEST_BYTES,
        MAX_STARTER_MANIFEST_BYTES,
        0,
    )


def _read_starter_manifest(starter):
    path = Path(starter) / STAGE_MANIFEST
    limits = _manifest_limits()
    info = _lstat(path, "Starter manifest")
    _require_regular(info, path, "Starter manifest", limits)
    descriptor = _open_regular(path)
    try:
        _verify_same_info(info, os.fstat(descriptor), path)
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(MAX_STARTER_MANIFEST_BYTES + 1)
            trailing = stream.read(1)
        _verify_same_info(info, _lstat(path, "Starter manifest"), path)
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    if len(data) > MAX_STARTER_MANIFEST_BYTES or trailing:
        raise ProjectDraftError("Starter manifest exceeds the allowed size")
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProjectDraftError(
            f"Starter manifest is not valid JSON: {_short_error(error)}"
        ) from None
    if not isinstance(value, dict):
        raise ProjectDraftError("Starter manifest must be one JSON object")
    return value


def _require_manifest_fields(value, expected, label):
    if not isinstance(value, dict):
        raise ProjectDraftError(f"{label} must be one JSON object")
    if set(value) != set(expected):
        raise ProjectDraftError(f"{label} does not match the project stage layout")


def _manifest_count(section, key, label):
    value = section[key]
    if type(value) is not int or value < 0:
        raise ProjectDraftError(f"{label} {key} is invalid")
    return value


def _manifest_sha256(section, label):
    value = section["sha256"]
    if not isinstance(value, str) or not SHA256_HEX.fullmatch(value):
        raise ProjectDraftError(f"{label} sha256 is invalid")
    return value


def _validate_starter_manifest(manifest):
    _require_manifest_fields(manifest, STARTER_MANIFEST_KEYS, "Starter stage.json")
    if (
        type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != SCHEMA_VERSION
        or manifest["kind"] != KIND_STAGE
    ):
        raise ProjectDraftError("Starter stage.json is not a project stage")
    for key in ("commit", "tree"):
        value = manifest[key]
        if not isinstance(value, str) or not GIT_OID.fullmatch(value):
            raise ProjectDraftError(f"Starter stage.json {key} is invalid")

    project = manifest["project"]
    app = manifest["app"]
    _require_manifest_fields(project, STARTER_PROJECT_KEYS, "Starter project section")
    _require_manifest_fields(app, STARTER_APP_KEYS, "Starter App section")
    if project["relative"] != PROJECT_DIR or project["readonly"] is not False:
        raise ProjectDraftError("Starter project section is invalid")
    if (
        app["relative"] != f"{PROJECT_DIR}/{APP_REAL_RELATIVE}"
        or app["repo_relative"] != APP_REAL_RELATIVE
    ):
        raise ProjectDraftError("Starter App section is invalid")
    _manifest_sha256(project, "Starter project section")
    _manifest_sha256(app, "Starter App section")
    _manifest_count(project, "files", "Starter project section")
    _manifest_count(project, "bytes", "Starter project section")
    _manifest_count(app, "files", "Starter App section")
    _manifest_count(app, "bytes", "Starter App section")

    excluded = manifest["excluded"]
    if not isinstance(excluded, list):
        raise ProjectDraftError("Starter excluded paths are invalid")
    seen = set()
    for relative in excluded:
        if not isinstance(relative, str) or relative in seen:
            raise ProjectDraftError("Starter excluded paths are invalid")
        _check_relative_path(relative, "Starter excluded path")
        seen.add(relative)
    if excluded != sorted(excluded):
        raise ProjectDraftError("Starter excluded paths are not sorted")


def _check_starter_tree(result, section, label):
    if (
        result.digest != section["sha256"]
        or result.files != section["files"]
        or result.total_bytes != section["bytes"]
    ):
        raise ProjectDraftError(f"{label} does not match stage.json")


def init_starter(starter, destination):
    """Copy one shipped stage view into a new writable draft."""
    starter = _resolve_directory(starter, "Workshop starter")
    destination = _destination_path(destination, "Stage destination")
    if _is_within(destination, starter):
        raise ProjectDraftError(
            "Stage destination must be outside the workshop starter"
        )
    try:
        entries = {entry.name for entry in starter.iterdir()}
    except OSError as error:
        raise ProjectDraftError(f"Cannot read the workshop starter: {error}") from error
    if entries != STARTER_ENTRIES:
        raise ProjectDraftError(
            "Workshop starter must contain exactly stage.json and project/"
        )

    manifest = _read_starter_manifest(starter)
    _validate_starter_manifest(manifest)
    source_project = _resolve_directory(starter / PROJECT_DIR, "Starter project")
    source_app = _resolve_directory(
        source_project / APP_REAL_RELATIVE, "Starter App"
    )
    clock = source_app / "app_clock.h"
    _require_regular(
        _lstat(clock, "Starter app_clock.h"),
        clock,
        "Starter app_clock.h",
        _app_limits(),
    )
    source = _hash_tree(source_project, _project_limits())
    source_app_tree = _hash_tree(source_app, _app_limits())
    _check_starter_tree(source, manifest["project"], "Workshop starter project")
    _check_starter_tree(source_app_tree, manifest["app"], "Workshop starter App")

    _reserve_destination(destination, "Stage destination")
    try:
        project = destination / PROJECT_DIR
        copied = _copy_tree(source_project, project, _project_limits())
        _check_starter_tree(copied, manifest["project"], "Staged project")
        after = _hash_tree(source_project, _project_limits())
        if (
            after.digest != source.digest
            or after.files != source.files
            or after.total_bytes != source.total_bytes
        ):
            raise ProjectDraftError(
                "Workshop starter changed while being copied; try again"
            )
        written = _hash_tree(project, _project_limits())
        _check_starter_tree(written, manifest["project"], "Staged project")
        written_app = _hash_tree(
            project.joinpath(*_stage_entry_paths(APP_REAL_RELATIVE)),
            _app_limits(),
        )
        _check_starter_tree(written_app, manifest["app"], "Staged App")

        for directory, subdirectories, files in os.walk(
            project, topdown=False, followlinks=False
        ):
            for name in files:
                os.chmod(Path(directory) / name, 0o644)
            for name in subdirectories:
                os.chmod(Path(directory) / name, 0o755)
        os.chmod(project, 0o755)

        _write_json(destination / STAGE_MANIFEST, manifest)
    except BaseException:
        _force_remove(destination)
        raise

    app = project.joinpath(*_stage_entry_paths(APP_REAL_RELATIVE))
    return {
        "ok": True,
        "action": "init-starter",
        "starter": str(starter),
        "root": str(destination),
        "commit": manifest["commit"],
        "tree": manifest["tree"],
        "project": str(project),
        "project_readonly": False,
        "project_sha256": manifest["project"]["sha256"],
        "project_files": manifest["project"]["files"],
        "project_bytes": manifest["project"]["bytes"],
        "draft": str(project),
        "writable": str(project),
        "writable_relative": "",
        "app": str(app),
        "app_sha256": manifest["app"]["sha256"],
        "app_files": manifest["app"]["files"],
        "app_bytes": manifest["app"]["bytes"],
        "excluded": list(manifest["excluded"]),
    }


class _CatFile:
    """Stream blobs from one ``git cat-file --batch`` process."""

    def __init__(self, repo):
        git_dir = _worktree_git_dir(repo)
        if git_dir is None:
            command = ["git", "-C", str(repo), "cat-file", "--batch"]
        else:
            command = [
                "git",
                "--git-dir",
                str(git_dir),
                "--work-tree",
                str(repo),
                "cat-file",
                "--batch",
            ]
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_git_environment(),
            )
        except FileNotFoundError:
            raise ProjectDraftError("Git is not available") from None
        except OSError as error:
            raise ProjectDraftError(f"Cannot run Git: {error}") from error
        self._finished = False

    def _failure(self, message):
        # The reader may still be waiting for input.  Stop it before raising;
        # finish() handles the normal EOF path and reports stderr there.
        self.abort()
        raise ProjectDraftError(message)

    def read_to(self, oid, expected_size, maximum, sinks):
        try:
            self._process.stdin.write(oid.encode("ascii") + b"\n")
            self._process.stdin.flush()
        except (BrokenPipeError, OSError):
            self._failure("Git blob reader stopped")
        header = self._process.stdout.readline()
        if not header or not header.endswith(b"\n"):
            self._failure("Git blob reader returned no header")
        fields = header[:-1].split(b" ")
        if len(fields) == 2 and fields[1] == b"missing":
            raise ProjectDraftError("A tracked Git blob is missing from the repository")
        if len(fields) != 3:
            self._failure("Git blob reader returned a malformed header")
        got_oid, kind, size_text = fields
        if got_oid.decode("ascii", "replace") != oid:
            raise ProjectDraftError("Git returned the wrong blob")
        if kind != b"blob":
            raise ProjectDraftError("Git returned a non-blob object")
        try:
            size = int(size_text)
        except ValueError:
            self._failure("Git blob reader returned an invalid size")
        if size < 0 or size > maximum or size != expected_size:
            raise ProjectDraftError(
                "Git blob size changed or exceeds the allowed limit"
            )

        streams = []
        try:
            for path, _mode in sinks:
                try:
                    streams.append(path.open("xb"))
                except FileExistsError:
                    raise ProjectDraftError(f"Copy destination already exists: {path}") from None
                except OSError as error:
                    raise ProjectDraftError(f"Cannot create copy {path}: {error}") from error
            digest = hashlib.sha256()
            remaining = size
            while remaining:
                block = self._process.stdout.read(min(CHUNK_BYTES, remaining))
                if not block:
                    raise ProjectDraftError("A tracked Git blob ended early")
                remaining -= len(block)
                digest.update(block)
                for stream in streams:
                    _write_all(stream, block)
            if self._process.stdout.read(1) != b"\n":
                raise ProjectDraftError("A tracked Git blob has an invalid terminator")
        finally:
            for stream in streams:
                try:
                    stream.close()
                except OSError:
                    pass
        for path, mode in sinks:
            try:
                os.chmod(path, mode)
            except OSError as error:
                raise ProjectDraftError(f"Cannot set copy permissions {path}: {error}") from error
        return size, digest.hexdigest()

    def finish(self):
        if self._finished:
            return
        self._finished = True
        try:
            self._process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            return_code = self._process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
            self._close_pipes()
            raise ProjectDraftError("Git blob reader timed out") from None
        detail = ""
        try:
            detail = self._process.stderr.read(4096).decode("utf-8", "replace")
        except (OSError, ValueError):
            pass
        self._close_pipes()
        if return_code:
            detail = _short_error(detail)
            raise ProjectDraftError(
                f"Git blob reader failed: {detail or return_code}"
            )

    def abort(self):
        if self._finished:
            return
        self._finished = True
        try:
            self._process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self._process.kill()
        except OSError:
            pass
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        self._close_pipes()

    def _close_pipes(self):
        for stream in (self._process.stdout, self._process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass


def _stage_entry_paths(relative):
    return relative.split("/")


def stage(repo, destination, revision=None, *, starter=False):
    """Snapshot one trusted commit and stage the writable App subtree copy."""
    if starter and (not isinstance(revision, str) or not GIT_OID.fullmatch(revision)):
        raise ProjectDraftError("Installer starter requires an explicit full Git commit ID")
    repo = _repository_root(repo)
    destination = _destination_path(destination, "Stage destination", forbidden=repo)
    commit, tree = _resolve_revision(repo, revision)
    tree_raw = _git(
        repo,
        [
            "ls-tree",
            "-r",
            "-l",
            "-z",
            "--full-tree",
            commit,
            *(["--", *STARTER_PATHS] if starter else []),
        ],
    ).stdout
    tracked = _parse_ls_tree(tree_raw)

    included = []
    excluded = []
    if starter:
        excluded.extend(IMAGE_ONLY_PREFIXES)
    for entry in tracked:
        if _is_private_path(entry.relative):
            if not starter:
                excluded.append(entry.relative)
        elif starter and any(
            entry.relative == prefix or entry.relative.startswith(prefix + "/")
            for prefix in IMAGE_ONLY_PREFIXES
        ):
            continue
        elif (
            not entry.relative.startswith(APP_REAL_RELATIVE + "/")
            and _is_view_asset(entry.relative)
        ):
            excluded.append(entry.relative)
        else:
            included.append(entry)

    if starter:
        staged_paths = {entry.relative for entry in included}
        missing = [path for path in STARTER_LICENSE_PATHS if path not in staged_paths]
        if missing:
            raise ProjectDraftError(
                "Installer starter is missing committed license files: "
                + ", ".join(missing)
            )

    _check_collisions([entry.relative for entry in included], "Project view")
    if len(included) > MAX_FILES:
        raise ProjectDraftError(f"Project view contains more than {MAX_FILES} files")
    project_total = sum(entry.size for entry in included)
    if project_total > MAX_TOTAL_BYTES:
        raise ProjectDraftError(
            f"Project view totals more than {MAX_TOTAL_BYTES} bytes"
        )
    for entry in included:
        if entry.size > MAX_FILE_BYTES:
            raise ProjectDraftError(
                f"Project file exceeds {MAX_FILE_BYTES} bytes: {entry.relative}"
            )

    app_prefix = APP_REAL_RELATIVE + "/"
    app_prefix_length = len(app_prefix)
    if any(entry.relative == APP_REAL_RELATIVE for entry in included):
        raise ProjectDraftError(f"The App path must be a folder: {APP_REAL_RELATIVE}")
    app_entries = [
        entry for entry in included if entry.relative.startswith(app_prefix)
    ]
    if not app_entries:
        raise ProjectDraftError(
            f"The selected revision has no {APP_REAL_RELATIVE}/ files"
        )
    _check_collisions(
        [entry.relative[app_prefix_length:] for entry in app_entries],
        "App subtree",
    )
    if len(app_entries) > MAX_APP_FILES:
        raise ProjectDraftError(
            f"App subtree contains more than {MAX_APP_FILES} files"
        )
    app_total = sum(entry.size for entry in app_entries)
    if app_total > MAX_APP_TOTAL_BYTES:
        raise ProjectDraftError(
            f"App subtree totals more than {MAX_APP_TOTAL_BYTES} bytes"
        )
    for entry in app_entries:
        if entry.size > MAX_APP_FILE_BYTES:
            raise ProjectDraftError(
                f"App file exceeds {MAX_APP_FILE_BYTES} bytes: {entry.relative}"
            )

    _reserve_destination(destination, "Stage destination")
    try:
        project = destination / PROJECT_DIR
        os.mkdir(project, 0o755)

        project_shas = {}
        app_shas = {}
        reader = _CatFile(repo)
        try:
            for entry in included:
                project_path = project.joinpath(*_stage_entry_paths(entry.relative))
                try:
                    project_path.parent.mkdir(parents=True, exist_ok=True)
                except OSError as error:
                    raise ProjectDraftError(
                        f"Cannot create project folder {project_path.parent}: {error}"
                    ) from error
                size, sha256 = reader.read_to(
                    entry.oid,
                    entry.size,
                    MAX_FILE_BYTES,
                    [(project_path, 0o755 if entry.executable else 0o644)],
                )
                if size != entry.size:
                    raise ProjectDraftError(
                        f"Git blob size changed for {entry.relative}"
                    )
                project_shas[entry.relative] = sha256
                if entry.relative.startswith(app_prefix):
                    app_shas[entry.relative[app_prefix_length:]] = sha256
            reader.finish()
        except BaseException:
            reader.abort()
            raise

        project_sha256 = _digest_paths(project_shas)
        app_sha256 = _digest_paths(app_shas)
        verified_project = _hash_tree(project, _project_limits())
        if (
            verified_project.digest != project_sha256
            or verified_project.files != len(included)
            or verified_project.total_bytes != project_total
        ):
            raise ProjectDraftError("Project view changed while being staged")
        verified = _hash_tree(project.joinpath(*_stage_entry_paths(APP_REAL_RELATIVE)), _app_limits())
        if (
            verified.digest != app_sha256
            or verified.files != len(app_entries)
            or verified.total_bytes != app_total
        ):
            raise ProjectDraftError("Writable App copy changed while being staged")

        # The whole project view is the draft.  Folders and files stay
        # owner-writable so the unprivileged workshop user can edit any
        # tracked source; binary assets are not part of the view at all.
        for directory, subdirectories, files in os.walk(
            project, topdown=False, followlinks=False
        ):
            for name in files:
                os.chmod(Path(directory) / name, 0o644)
            for name in subdirectories:
                os.chmod(Path(directory) / name, 0o755)
        os.chmod(project, 0o755)

        manifest = {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND_STAGE,
            "commit": commit,
            "tree": tree,
            "project": {
                "relative": PROJECT_DIR,
                "readonly": False,
                "sha256": project_sha256,
                "files": len(included),
                "bytes": project_total,
            },
            "app": {
                "relative": f"{PROJECT_DIR}/{APP_REAL_RELATIVE}",
                "repo_relative": APP_REAL_RELATIVE,
                "sha256": app_sha256,
                "files": len(app_entries),
                "bytes": app_total,
            },
            "excluded": sorted(excluded),
        }
        _write_json(destination / STAGE_MANIFEST, manifest)
    except BaseException:
        _force_remove(destination)
        raise

    return {
        "ok": True,
        "action": "stage",
        "root": str(destination),
        "repo": str(repo),
        "commit": commit,
        "tree": tree,
        "project": str(project),
        "project_readonly": False,
        "project_sha256": project_sha256,
        "project_files": len(included),
        "project_bytes": project_total,
        "draft": str(project),
        "writable": str(project),
        "writable_relative": "",
        "app": str(project.joinpath(*_stage_entry_paths(APP_REAL_RELATIVE))),
        "app_sha256": app_sha256,
        "app_files": len(app_entries),
        "app_bytes": app_total,
        "excluded": sorted(excluded),
    }


def freeze(source, destination):
    """Copy and hash one complete App subtree into independent output."""
    source = _resolve_directory(source, "Draft App subtree")
    destination = _destination_path(destination, "Freeze destination")
    if _is_within(destination, source):
        raise ProjectDraftError("Freeze destination must be outside the App subtree")
    limits = _app_limits()

    _reserve_destination(destination, "Freeze destination")
    try:
        tree_root = destination / FREEZE_TREE
        copied = _copy_tree(source, tree_root, limits)
        if copied.digest is None:
            raise ProjectDraftError("Internal error: freeze copy was not hashed")
        after_copy = _scan_tree(source, limits)
        if after_copy.entries != copied.entries:
            raise ProjectDraftError("Draft App changed during freeze; freeze again")
        rehashed = _hash_tree(source, limits)
        if (
            rehashed.digest != copied.digest
            or rehashed.entries != copied.entries
        ):
            raise ProjectDraftError("Draft App changed during freeze; freeze again")
        final_scan = _scan_tree(source, limits)
        if final_scan.entries != copied.entries:
            raise ProjectDraftError("Draft App changed during freeze; freeze again")
        output = _hash_tree(tree_root, limits)
        if (
            output.digest != copied.digest
            or output.files != copied.files
            or output.total_bytes != copied.total_bytes
        ):
            raise ProjectDraftError("Frozen App copy changed while being written")
        # Catch a file that appeared after the content pass but before the
        # manifest is written; the output itself is already an independent copy.
        final_check = _scan_tree(source, limits)
        if final_check.entries != copied.entries:
            raise ProjectDraftError("Draft App changed during freeze; freeze again")

        manifest = {
            "schema_version": SCHEMA_VERSION,
            "kind": KIND_FREEZE,
            "relative_path": APP_REAL_RELATIVE,
            "app_sha256": copied.digest,
            "files": copied.files,
            "bytes": copied.total_bytes,
        }
        _write_json(destination / FREEZE_MANIFEST, manifest)
    except BaseException:
        _force_remove(destination)
        raise

    return {
        "ok": True,
        "action": "freeze",
        "source": str(source),
        "snapshot": str(destination),
        "tree": str(tree_root),
        "relative_path": APP_REAL_RELATIVE,
        "app_sha256": copied.digest,
        "files": copied.files,
        "bytes": copied.total_bytes,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True)
    stage_parser = actions.add_parser("stage", help="Stage a trusted project view")
    stage_parser.add_argument("repo", type=Path, help="trusted Git work tree root")
    stage_parser.add_argument("destination", type=Path, help="new stage folder")
    stage_parser.add_argument(
        "--revision",
        default=None,
        help="local commit to snapshot (default: HEAD)",
    )
    stage_parser.add_argument(
        "--starter", action="store_true", help="include only installer starter paths"
    )
    starter_parser = actions.add_parser(
        "init-starter", help="Create a writable stage from a shipped starter"
    )
    starter_parser.add_argument(
        "starter", type=Path, help="immutable workshop-starter folder"
    )
    starter_parser.add_argument("destination", type=Path, help="new stage folder")
    freeze_parser = actions.add_parser("freeze", help="Freeze one App subtree")
    freeze_parser.add_argument(
        "source",
        type=Path,
        help="writable firmware/stm32/Core/NanoUI/app_real subtree",
    )
    freeze_parser.add_argument(
        "destination", type=Path, help="new freeze folder"
    )
    sources_parser = actions.add_parser(
        "freeze-sources", help="Freeze the build-source tree of a project draft"
    )
    sources_parser.add_argument("source", type=Path, help="writable project draft")
    sources_parser.add_argument("destination", type=Path, help="new freeze folder")
    args = parser.parse_args(argv)

    try:
        if args.action == "stage":
            result = stage(
                args.repo, args.destination, args.revision, starter=args.starter
            )
        elif args.action == "init-starter":
            result = init_starter(args.starter, args.destination)
        elif args.action == "freeze-sources":
            result = freeze_sources(args.source, args.destination)
        else:
            result = freeze(args.source, args.destination)
    except (OSError, ValueError) as error:
        print(f"Crabit project draft: {_short_error(error)}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
