"""Persist validated App Workshop builds in a dedicated Docker volume.

The public CLI is safe to call from the Windows workshop through WSL:

    python3 -B sdk/workshop/version_store.py session [--source WSL_PATH]
    python3 -B sdk/workshop/version_store.py publish IMAGE SOURCE
    python3 -B sdk/workshop/version_store.py list IMAGE
    python3 -B sdk/workshop/version_store.py restore IMAGE ID DEST
    python3 -B sdk/workshop/version_store.py bundle IMAGE ID

``session`` creates a WSL-native session folder containing a ``draft`` made by
``workspace.py init``.  The other commands use one Docker named volume owned by
the current WSL user.  A short-lived archive helper runs the exact local SDK
image with no network, no devices, a read-only root and only this script
mounted from the checkout.  The helper validates the frozen snapshot, A7
artifact, receipt, digests, IDs, provenance and size bounds before an immutable
version is published.  ``restore`` returns only the validated snapshot for
history preview; ``bundle`` is the sole export transfer for an explicit
write/verify.

The volume contains only a fixed layout and fixed file names.  Receipt paths are
retained as provenance of the original build and are never followed or
rewritten.  No command flashes, writes a watch, builds firmware or opens a
network service.

Product history uses ``crabit-sdk-workshop-versions-<wsl uid>``.  An isolated
smoke test may opt into a separate volume with
``CRABIT_VERSION_STORE_TEST_VOLUME=crabit-sdk-workshop-versions-test-<unique>``;
no other volume name is accepted.
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone


STORE_MOUNT = "/store"
SOURCE_MOUNT = "/source"
DEST_MOUNT = "/dest"
HELPER_PATH = "/opt/crabit-version-store.py"
STORE_FORMAT = b"crabit-sdk-workshop-version-store\n1\n"

DEFAULT_VOLUME_PREFIX = "crabit-sdk-workshop-versions-"
TEST_VOLUME_PREFIX = "crabit-sdk-workshop-versions-test-"
TEST_VOLUME_NAME = re.compile(r"crabit-sdk-workshop-versions-test-[a-z0-9][a-z0-9_.-]{0,63}\Z")
VOLUME_NAME = re.compile(r"crabit-sdk-workshop-versions-(?:test-)?[a-z0-9][a-z0-9_.-]{0,63}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
VERSION_ID = re.compile(r"[0-9a-f]{32}\Z")
APP_ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")
BUILD_ID = re.compile(r"[0-9a-f]{32}\Z")

SOURCE_ENTRIES = frozenset({"snapshot", "export", "build-receipt.json"})
STORED_ENTRIES = SOURCE_ENTRIES | {"record.json"}
APP_FILES = frozenset({"app.json", "app.h"})
PRIVATE_SUFFIXES = (".h", ".hpp")
A7_TARGET = "stm32-watch-a7"
A7_LAYOUT = "stm32-a7-three-page-v3"
ARTIFACT_NAME = "artifact.json"
ELF_NAME = "crabit_st_a7_update.elf"
SNAPSHOT_NAME = "snapshot.json"
RECEIPT_NAME = "build-receipt.json"
RECORD_NAME = "record.json"

# The frozen App is already bounded by workspace.py; repeat the same limits so
# the archive never trusts a volume or a hand-made source folder.
MAX_APP_FILES = 32
MAX_APP_FILE_BYTES = 256 * 1024
MAX_APP_TOTAL_BYTES = 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
MAX_ELF_BYTES = 16 * 1024 * 1024
MAX_NAME_LENGTH = 255
MAX_PATH_LENGTH = 4096
MAX_CAPACITY_BYTES = 64 * 1024 * 1024
STM32_FACE_ID = "workshop-stm32-face"
STM32_FACE_MAX_ENTRIES = 2048
STM32_FACE_MAX_BYTES = 24 * 1024 * 1024
# The frozen build sources are the draft's firmware/ and libraries/ trees with
# the pinned image's vendor and asset directories pruned.
MAX_SOURCE_FILE_BYTES = 16 * 1024 * 1024
MAX_SOURCE_TOTAL_BYTES = 64 * 1024 * 1024

RECORD_KEYS = (
    "id",
    "app_id",
    "app_sha256",
    "sdk_image_id",
    "build_id",
    "built_at",
    "elf_sha256",
    "artifact_sha256",
    "receipt_sha256",
    "payload_bytes",
    "capacity_bytes",
    "spare_raw_bytes",
)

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

ROOT_INIT = r"""
import os
import sys
uid = int(sys.argv[1])
gid = int(sys.argv[2])
root = "/store"
os.makedirs(root, mode=0o700, exist_ok=True)
versions = os.path.join(root, "versions")
os.makedirs(versions, mode=0o700, exist_ok=True)
pending = os.path.join(root, "format.tmp")
with open(pending, "wb") as stream:
    stream.write(b"crabit-sdk-workshop-version-store\n1\n")
    stream.flush()
    os.fsync(stream.fileno())
os.replace(pending, os.path.join(root, "format"))
os.chmod(root, 0o700)
os.chmod(versions, 0o700)
os.chmod(os.path.join(root, "format"), 0o600)
for path in (versions, os.path.join(root, "format"), root):
    os.chown(path, uid, gid)
"""


class StoreError(ValueError):
    """A user-facing archive or session failure."""


class _Docker:
    """Run the fixed archive helper in the exact local SDK image."""

    def __init__(self, image_id, volume, *, uid, gid, docker="docker", code_path=None):
        self.image_id = image_id
        self.volume = volume
        self.uid = uid
        self.gid = gid
        self.docker = docker
        self.code_path = Path(code_path or Path(__file__).resolve())

    def _run(self, arguments, *, timeout):
        command = [self.docker, *arguments]
        try:
            return subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=timeout,
            )
        except FileNotFoundError as error:
            raise StoreError("Docker is not available in WSL") from error
        except subprocess.TimeoutExpired as error:
            raise StoreError("Docker command timed out") from error

    def _success(self, result, label):
        if result.returncode:
            detail = " ".join((result.stderr or result.stdout or "").split())
            raise StoreError(f"{label} failed: {detail[-1000:] or 'no diagnostics'}")

    def _inspect_image(self):
        result = self._run(["image", "inspect", "--format", "{{.Id}}", self.image_id], timeout=60)
        self._success(result, "SDK image check")
        if result.stdout.strip() != self.image_id:
            raise StoreError("The requested SDK image is not the exact local image ID")

    def _volume_exists(self):
        result = self._run(["volume", "inspect", self.volume], timeout=60)
        return result.returncode == 0

    def _create_volume(self):
        result = self._run(["volume", "create", self.volume], timeout=60)
        self._success(result, "Create version volume")

    def _initialize_volume(self):
        command = [
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "CHOWN",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "64",
            "--user",
            "0:0",
            "--mount",
            f"type=volume,src={self.volume},dst={STORE_MOUNT}",
            "--tmpfs",
            "/tmp:rw,size=64m,mode=1777",
            "--entrypoint",
            "python3",
            self.image_id,
            "-B",
            "-c",
            ROOT_INIT,
            str(self.uid),
            str(self.gid),
        ]
        result = self._run(command, timeout=120)
        self._success(result, "Initialize version volume")

    def ensure(self):
        self._inspect_image()
        if not self._volume_exists():
            self._create_volume()
            try:
                self._initialize_volume()
            except BaseException:
                # The volume still has no store marker, so later operations
                # fail closed.  Do not remove a volume another process may use.
                raise

    def _helper_command(self, arguments, *, source=None, destination=None, read_only_store):
        command = [
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "64",
            "--user",
            f"{self.uid}:{self.gid}",
            "--mount",
            f"type=volume,src={self.volume},dst={STORE_MOUNT}"
            + (",readonly" if read_only_store else ""),
            "--tmpfs",
            "/tmp:rw,size=64m,mode=1777",
            "--mount",
            f"type=bind,src={_bind_path(self.code_path)},dst={HELPER_PATH},readonly",
        ]
        if source is not None:
            command += [
                "--mount",
                f"type=bind,src={_bind_path(source)},dst={SOURCE_MOUNT},readonly",
            ]
        if destination is not None:
            command += [
                "--mount",
                f"type=bind,src={_bind_path(destination)},dst={DEST_MOUNT}",
            ]
        command += [
            "--entrypoint",
            "python3",
            self.image_id,
            "-B",
            HELPER_PATH,
            "__archive",
            *arguments,
        ]
        return command

    def run_helper(self, arguments, *, source=None, destination=None, read_only_store):
        result = self._run(
            self._helper_command(
                arguments,
                source=source,
                destination=destination,
                read_only_store=read_only_store,
            ),
            timeout=300,
        )
        self._success(result, "Version archive")
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        if len(lines) != 1:
            raise StoreError("Version archive returned an unexpected result")
        try:
            return json.loads(lines[0])
        except json.JSONDecodeError as error:
            raise StoreError("Version archive returned invalid JSON") from error


def _short_error(error):
    return " ".join(str(error).split())[:1000] or "operation failed"


def _bind_path(value):
    text = str(value)
    if any(character in text for character in ',\r\n"'):
        raise StoreError("Archive paths cannot contain commas, quotes or newlines")
    return text


def _wsl_absolute(value, label):
    """Return one normalized absolute WSL path without following it."""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise StoreError(f"{label} must be a non-empty absolute WSL path")
    if "\\" in value or len(value) > MAX_PATH_LENGTH:
        raise StoreError(f"{label} must be a plain absolute WSL path")
    if value.startswith("//"):
        raise StoreError(f"{label} must not be a network-style path")
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts:
        raise StoreError(f"{label} must be an absolute WSL path without '..'")
    normalized = str(path)
    if normalized in {"/", ""}:
        raise StoreError(f"{label} must not be the filesystem root")
    return normalized


def _is_wsl_native(value):
    """Reject DrvFS and Windows paths used for drafts or restored stages."""
    if not isinstance(value, str) or "\\" in value or "\x00" in value:
        return False
    if value.startswith("//"):
        return False
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts:
        return False
    parts = [part for part in path.parts if part != "/"]
    return bool(parts) and parts[0] != "mnt"


def _check_safe_name(name, label):
    if not isinstance(name, str) or not name:
        raise StoreError(f"{label} is empty")
    if name in {".", ".."} or "/" in name or "\\" in name:
        raise StoreError(f"{label} must be a plain file name: {name!r}")
    if len(name) > MAX_NAME_LENGTH:
        raise StoreError(f"{label} is longer than {MAX_NAME_LENGTH} characters")
    if name[-1] in ". ":
        raise StoreError(f"{label} has a trailing dot or space: {name!r}")
    if not SAFE_NAME.fullmatch(name):
        raise StoreError(f"{label} has unsafe characters: {name!r}")
    if name.split(".", 1)[0].upper() in WINDOWS_RESERVED:
        raise StoreError(f"{label} is reserved on Windows: {name!r}")


def _is_linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & REPARSE_POINT
    )


def _check_directory(path, label):
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise StoreError(f"{label} does not exist: {path}") from None
    except OSError as error:
        raise StoreError(f"{label} cannot be read: {path} ({error})") from error
    if _is_linked(info):
        raise StoreError(f"{label} must not be a link or reparse point: {path}")
    if not stat.S_ISDIR(info.st_mode):
        raise StoreError(f"{label} is not a folder: {path}")
    return info


def _read_file(path, label, maximum):
    """Read one bounded regular file without following links or hard links."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise StoreError(f"{label} is missing: {path}") from None
    except OSError as error:
        raise StoreError(f"{label} cannot be read: {path} ({error})") from error
    if _is_linked(info) or not stat.S_ISREG(info.st_mode):
        raise StoreError(f"{label} must be a regular file: {path}")
    if info.st_nlink != 1:
        raise StoreError(f"{label} must not be a hard link: {path}")
    if info.st_size > maximum:
        raise StoreError(f"{label} exceeds {maximum} bytes: {path}")
    try:
        with path.open("rb") as stream:
            data = stream.read(maximum + 1)
    except OSError as error:
        raise StoreError(f"{label} cannot be read: {path} ({error})") from error
    if len(data) > maximum:
        raise StoreError(f"{label} exceeds {maximum} bytes: {path}")
    return data, info


def _exact_entries(directory, expected, label, *, optional=frozenset()):
    _check_directory(directory, label)
    try:
        names = sorted(entry.name for entry in directory.iterdir())
    except OSError as error:
        raise StoreError(f"{label} cannot be read: {directory} ({error})") from error
    if not set(expected) <= set(names) <= set(expected) | set(optional):
        raise StoreError(f"{label} has unexpected members: {directory}")
    return names


def _app_files(app_directory):
    _check_directory(app_directory, "Snapshot App")
    try:
        entries = sorted(app_directory.iterdir(), key=lambda item: item.name)
    except OSError as error:
        raise StoreError(f"Snapshot App cannot be read: {error}") from error
    if len(entries) > MAX_APP_FILES:
        raise StoreError(f"Snapshot App contains more than {MAX_APP_FILES} files")
    files = {}
    total = 0
    folded = set()
    for entry in entries:
        name = entry.name
        _check_safe_name(name, "Snapshot App file name")
        if name not in APP_FILES and not name.endswith(PRIVATE_SUFFIXES):
            raise StoreError(f"Snapshot App has an unexpected file: {name}")
        key = name.casefold()
        if key in folded:
            raise StoreError("Snapshot App has a case-insensitive duplicate name")
        folded.add(key)
        data, info = _read_file(entry, f"Snapshot App file {name}", MAX_APP_FILE_BYTES)
        total += len(data)
        if total > MAX_APP_TOTAL_BYTES:
            raise StoreError(f"Snapshot App totals more than {MAX_APP_TOTAL_BYTES} bytes")
        files[name] = data
    missing = sorted(APP_FILES - set(files))
    if missing:
        raise StoreError(f"Snapshot App must contain {' and '.join(missing)}")
    return files


def _face_tree(root, *, read_contents=True):
    """Checked nested application tree; no build definitions or link aliases."""
    files, directories = {}, {"."}
    digest = hashlib.sha256()
    total = 0
    entries = 0

    def visit(path, name, depth):
        nonlocal total, entries
        entries += 1
        if depth > 16 or entries > STM32_FACE_MAX_ENTRIES or len(name) > MAX_PATH_LENGTH:
            raise StoreError("STM32 application tree exceeds its entry, path or depth limit")
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            _check_directory(path, "STM32 application directory")
            directories.add(name)
            entry = ["dir", name]
        else:
            if Path(name).name.lower() == "cmakelists.txt" or Path(name).suffix.lower() in {
                ".cmake", ".sh", ".py", ".bat", ".cmd", ".ps1", ".mk",
            } or Path(name).name.lower() in {"makefile", "gnumakefile", "build.ninja"}:
                raise StoreError("STM32 application draft cannot supply build scripts")
            data, _ = _read_file(path, "STM32 application file", MAX_APP_FILE_BYTES * 4)
            total += len(data)
            if total > STM32_FACE_MAX_BYTES:
                raise StoreError("STM32 application draft exceeds its byte limit")
            if read_contents:
                files[name] = data
            entry = ["file", name, hashlib.sha256(data).hexdigest()]
        digest.update((json.dumps(entry, separators=(",", ":")) + "\n").encode("ascii"))
        if entry[0] == "dir":
            seen = set()
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                _check_safe_name(child.name, "STM32 application name")
                key = child.name.casefold()
                if key in seen:
                    raise StoreError("STM32 application tree has a case-insensitive duplicate")
                seen.add(key)
                visit(child, child.name if name == "." else f"{name}/{child.name}", depth + 1)

    visit(root, ".", 0)
    if not (root / "app_clock.h").is_file():
        raise StoreError("STM32 application tree must contain app_clock.h")
    return digest.hexdigest(), files, directories


def _app_digest(files):
    """Match sdk/container/local_app.py's flat-App freeze digest exactly."""
    digest = hashlib.sha256()
    digest.update(b'["dir","."]\n')
    for name in sorted(files):
        entry = ["file", name, hashlib.sha256(files[name]).hexdigest()]
        digest.update((json.dumps(entry, separators=(",", ":")) + "\n").encode("ascii"))
    return digest.hexdigest()


def _app_manifest_id(files):
    try:
        spec = json.loads(files["app.json"].decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise StoreError(f"snapshot app.json is invalid: {error}") from error
    if not isinstance(spec, dict):
        raise StoreError("snapshot app.json must be an object")
    if type(spec.get("schema_version")) is not int or spec["schema_version"] not in (1, 2):
        raise StoreError("snapshot app.json has an unsupported schema_version")
    app_id = spec.get("id")
    if not isinstance(app_id, str) or not APP_ID.fullmatch(app_id):
        raise StoreError("snapshot app.json id is invalid")
    if spec.get("header", "app.h") != "app.h":
        raise StoreError("snapshot app.json must use the fixed app.h header")
    for field in ("title", "description"):
        if field in spec and not isinstance(spec[field], str):
            raise StoreError(f"snapshot app.json {field} must be a string")
    return app_id


def _parse_json(data, label):
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise StoreError(f"{label} is not valid JSON: {error}") from error


def _check_digest(value, label):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise StoreError(f"{label} must be a lowercase SHA-256 value")
    return value


def _check_image_id(value):
    if not isinstance(value, str) or not IMAGE_ID.fullmatch(value):
        raise StoreError("SDK image must be the full sha256:<64 hex> local image ID")
    return value


def _check_version_id(value):
    if not isinstance(value, str) or not VERSION_ID.fullmatch(value):
        raise StoreError("Version ID must be exactly 32 lowercase hexadecimal characters")
    return value


def _check_provenance(value, basename, label):
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or "\\" in value
        or any(ord(character) < 0x20 for character in value)
    ):
        raise StoreError(f"{label} is not an absolute WSL build path")
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts:
        raise StoreError(f"{label} is not an absolute WSL build path")
    if path.name != basename or path.parent.name != "export":
        raise StoreError(f"{label} is not the expected fixed export path")
    return path


def _iso_utc(info):
    try:
        seconds, nanoseconds = divmod(info.st_mtime_ns, 1_000_000_000)
        moment = datetime.fromtimestamp(seconds, timezone.utc).replace(
            microsecond=nanoseconds // 1000
        )
    except (OverflowError, OSError, ValueError) as error:
        raise StoreError(f"Build time is outside the supported range: {error}") from error
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_built_at(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise StoreError("built_at must be an ISO UTC timestamp ending in Z")
    try:
        moment = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as error:
        raise StoreError("built_at must be an ISO UTC timestamp") from error
    if moment.tzinfo is None or moment.utcoffset() != timezone.utc.utcoffset(moment):
        raise StoreError("built_at must be an ISO UTC timestamp")
    return moment


def _path_digest(root):
    """Mirror project_draft._digest_paths: directories implied by file paths."""
    file_shas = {}

    def visit(path, relative):
        for child in sorted(path.iterdir(), key=lambda item: item.name):
            name = child.name if relative == "." else f"{relative}/{child.name}"
            info = child.lstat()
            if _is_linked(info):
                raise StoreError("Snapshot build sources contain a link")
            if stat.S_ISDIR(info.st_mode):
                visit(child, name)
            elif stat.S_ISREG(info.st_mode):
                data, _ = _read_file(child, "Snapshot build source", MAX_SOURCE_FILE_BYTES)
                file_shas[name] = hashlib.sha256(data).hexdigest()
            else:
                raise StoreError("Snapshot build sources contain a special file")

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
    data, _ = _read_file(path, "Snapshot build source", MAX_SOURCE_FILE_BYTES)
    digest = hashlib.sha256()
    for line in (
        ["dir", "."],
        ["file", ".", hashlib.sha256(data).hexdigest()],
    ):
        digest.update(
            (json.dumps(line, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
        )
    return digest.hexdigest()


def _roots_digest(root, roots):
    digest = hashlib.sha256()
    for relative in roots:
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_root_digest(root, relative).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _source_files(root, roots):
    """Read the frozen build sources for a later snapshot restore."""
    files, directories = {}, set()
    total = 0

    def visit(path, name):
        nonlocal total
        info = path.lstat()
        if _is_linked(info):
            raise StoreError("Snapshot build sources contain a link")
        if stat.S_ISDIR(info.st_mode):
            directories.add(name)
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                _check_safe_name(child.name, "Snapshot build source name")
                visit(child, child.name if name == "." else f"{name}/{child.name}")
            return
        data, _ = _read_file(path, "Snapshot build source", MAX_SOURCE_FILE_BYTES)
        total += len(data)
        if total > MAX_SOURCE_TOTAL_BYTES:
            raise StoreError("Snapshot build sources exceed their byte limit")
        files[name] = data

    for relative in roots:
        visit(root.joinpath(*relative.split("/")), relative)
    return files, directories


def _check_snapshot(snapshot_directory):
    names = {entry.name for entry in snapshot_directory.iterdir()}
    sources_present = "sources" in names
    expected = {"snapshot.json", "app"}
    if sources_present:
        expected.add("sources")
    _exact_entries(snapshot_directory, expected, "Snapshot folder")
    app_directory = snapshot_directory / "app"
    data, _info = _read_file(snapshot_directory / SNAPSHOT_NAME, "snapshot.json", MAX_JSON_BYTES)
    spec = _parse_json(data, "snapshot.json")
    required = {"schema_version", "sdk_image_id", "app_sha256"}
    if not isinstance(spec, dict) or not required <= set(spec):
        raise StoreError("snapshot.json has an unexpected shape")
    source_roots = spec.get("sources")
    if sources_present or source_roots is not None or "sources_sha256" in spec:
        if (
            set(spec) != required | {"sources_sha256", "sources"}
            or not isinstance(source_roots, list)
            or not source_roots
            or any(
                not isinstance(item, str)
                or not item
                or item.startswith("/")
                or ".." in item.split("/")
                or "\\" in item
                for item in source_roots
            )
            or sorted(source_roots) != source_roots
            or len(set(source_roots)) != len(source_roots)
        ):
            raise StoreError("snapshot.json has invalid build sources")
    elif set(spec) != required:
        raise StoreError("snapshot.json has an unexpected shape")
    schema = spec["schema_version"]
    if type(schema) is not int or schema not in (1, 2):
        raise StoreError("snapshot.json has an unsupported schema_version")
    if schema == 1:
        files = _app_files(app_directory)
        app_id = _app_manifest_id(files)
        digest = _app_digest(files)
        directories = {"."}
    else:
        digest, files, directories = _face_tree(app_directory)
        app_id = STM32_FACE_ID
    image_id = _check_image_id(spec.get("sdk_image_id"))
    recorded_digest = _check_digest(spec.get("app_sha256"), "snapshot app_sha256")
    if recorded_digest != digest:
        raise StoreError("Snapshot App content does not match snapshot.json")
    snapshot = {
        "app_id": app_id,
        "app_sha256": digest,
        "sdk_image_id": image_id,
        "snapshot_json": data,
        "app_files": files,
        "app_directories": directories,
    }
    if source_roots is not None:
        if schema != 2:
            raise StoreError("Snapshot build sources need a nested App snapshot")
        recorded = _check_digest(spec.get("sources_sha256"), "snapshot sources_sha256")
        tree = snapshot_directory / "sources"
        if not tree.is_dir():
            raise StoreError("Snapshot build sources are missing")
        if _roots_digest(tree, source_roots) != recorded:
            raise StoreError("Snapshot build sources do not match snapshot.json")
        source_files, source_directories = _source_files(tree, source_roots)
        snapshot.update(
            sources=source_roots,
            sources_sha256=recorded,
            source_files=source_files,
            source_directories=source_directories,
        )
    return snapshot


def _check_export(export_directory):
    _exact_entries(
        export_directory,
        {ARTIFACT_NAME, ELF_NAME},
        "Export folder",
        optional={RECEIPT_NAME},
    )
    wrapper_receipt = export_directory / RECEIPT_NAME
    if wrapper_receipt.exists() or wrapper_receipt.is_symlink():
        _read_file(wrapper_receipt, RECEIPT_NAME, MAX_JSON_BYTES)
    artifact, _artifact_info = _read_file(
        export_directory / ARTIFACT_NAME, "artifact.json", MAX_JSON_BYTES
    )
    elf, _elf_info = _read_file(export_directory / ELF_NAME, "A7 ELF", MAX_ELF_BYTES)
    spec = _parse_json(artifact, "artifact.json")
    if not isinstance(spec, dict) or set(spec) != {
        "schema_version",
        "target",
        "app_id",
        "elf",
        "sha256",
        "build_id",
    }:
        raise StoreError("artifact.json has an unexpected shape")
    if (
        type(spec.get("schema_version")) is not int
        or spec["schema_version"] != 1
        or spec.get("target") != A7_TARGET
    ):
        raise StoreError("artifact.json has an unsupported target")
    if spec.get("elf") != ELF_NAME:
        raise StoreError("artifact.json must name the fixed A7 ELF")
    app_id = spec.get("app_id")
    if not isinstance(app_id, str) or not APP_ID.fullmatch(app_id):
        raise StoreError("artifact.json app_id is invalid")
    build_id = spec.get("build_id")
    if not isinstance(build_id, str) or not BUILD_ID.fullmatch(build_id):
        raise StoreError("artifact.json build_id is invalid")
    elf_sha256 = _check_digest(spec.get("sha256"), "artifact elf sha256")
    if hashlib.sha256(elf).hexdigest() != elf_sha256:
        raise StoreError("A7 ELF content does not match artifact.json")
    return {
        "artifact": artifact,
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "elf": elf,
        "elf_sha256": elf_sha256,
        "app_id": app_id,
        "build_id": build_id,
    }


def _check_receipt(receipt_data, snapshot, export):
    spec = _parse_json(receipt_data, RECEIPT_NAME)
    if not isinstance(spec, dict):
        raise StoreError("build-receipt.json must be an object")
    if spec.get("ok") is not True or spec.get("written") is not False:
        raise StoreError("build-receipt.json is not a non-writing successful build")
    if spec.get("app_verified") is not False:
        raise StoreError("build-receipt.json reports a device verification")
    if spec.get("target") != A7_TARGET or spec.get("layout") != A7_LAYOUT:
        raise StoreError("build-receipt.json has an unsupported A7 layout")
    if spec.get("sdk_image_id") != snapshot["sdk_image_id"]:
        raise StoreError("build-receipt.json SDK image differs from the snapshot")
    if spec.get("app_sha256") != snapshot["app_sha256"]:
        raise StoreError("build-receipt.json App digest differs from the snapshot")
    app_id = spec.get("app_id")
    if not isinstance(app_id, str) or not APP_ID.fullmatch(app_id):
        raise StoreError("build-receipt.json app_id is invalid")
    if app_id != snapshot["app_id"] or app_id != export["app_id"]:
        raise StoreError("App ID differs between the snapshot, artifact and receipt")
    build_id = spec.get("build_id")
    if not isinstance(build_id, str) or not BUILD_ID.fullmatch(build_id):
        raise StoreError("build-receipt.json build_id is invalid")
    if build_id != export["build_id"]:
        raise StoreError("Build ID differs between the artifact and receipt")
    sha256 = _check_digest(spec.get("sha256"), "build-receipt elf sha256")
    if sha256 != export["elf_sha256"]:
        raise StoreError("ELF digest differs between the artifact and receipt")
    payload = spec.get("payload_bytes")
    capacity = spec.get("capacity_bytes")
    spare = spec.get("spare_raw_bytes")
    if any(type(value) is not int for value in (payload, capacity, spare)):
        raise StoreError("build-receipt.json is missing payload sizes")
    if not (0 < payload <= capacity <= MAX_CAPACITY_BYTES):
        raise StoreError("build-receipt.json payload sizes are out of bounds")
    if spare != capacity - payload:
        raise StoreError("build-receipt.json spare size does not match payload/capacity")
    artifact_path = _check_provenance(
        spec.get("artifact"), ARTIFACT_NAME, "build-receipt artifact path"
    )
    elf_path = _check_provenance(spec.get("elf"), ELF_NAME, "build-receipt ELF path")
    if artifact_path.parent != elf_path.parent:
        raise StoreError("build-receipt export paths are not from the same build")
    return {
        "app_id": app_id,
        "build_id": build_id,
        "elf_sha256": sha256,
        "receipt_sha256": hashlib.sha256(receipt_data).hexdigest(),
        "payload_bytes": payload,
        "capacity_bytes": capacity,
        "spare_raw_bytes": spare,
    }


def _load_core(source, image_id, *, built_at=None):
    version_id = None
    snapshot = _check_snapshot(source / "snapshot")
    export = _check_export(source / "export")
    receipt_data, receipt_info = _read_file(source / RECEIPT_NAME, RECEIPT_NAME, MAX_JSON_BYTES)
    receipt = _check_receipt(receipt_data, snapshot, export)
    if snapshot["sdk_image_id"] != image_id:
        raise StoreError("Snapshot was frozen with a different SDK image")
    if built_at is None:
        built_at = _iso_utc(receipt_info)
    else:
        _parse_built_at(built_at)
    record = {
        "id": version_id,
        "app_id": snapshot["app_id"],
        "app_sha256": snapshot["app_sha256"],
        "sdk_image_id": snapshot["sdk_image_id"],
        "build_id": receipt["build_id"],
        "built_at": built_at,
        "elf_sha256": export["elf_sha256"],
        "artifact_sha256": export["artifact_sha256"],
        "receipt_sha256": receipt["receipt_sha256"],
        "payload_bytes": receipt["payload_bytes"],
        "capacity_bytes": receipt["capacity_bytes"],
        "spare_raw_bytes": receipt["spare_raw_bytes"],
    }
    return {
        "snapshot": snapshot,
        "export": export,
        "receipt": receipt_data,
        "receipt_mtime_ns": receipt_info.st_mtime_ns,
        "record": record,
    }


def _check_record(record, image_id=None, version_id=None):
    if not isinstance(record, dict) or set(record) != set(RECORD_KEYS):
        raise StoreError("Version record has an unexpected shape")
    if version_id is not None and record.get("id") != version_id:
        raise StoreError("Version record ID does not match the request")
    record_id = _check_version_id(record.get("id"))
    app_id = record.get("app_id")
    if not isinstance(app_id, str) or not APP_ID.fullmatch(app_id):
        raise StoreError("Version record app_id is invalid")
    _check_digest(record.get("app_sha256"), "Version record app_sha256")
    image = _check_image_id(record.get("sdk_image_id"))
    if image_id is not None and image != image_id:
        raise StoreError("Version record SDK image does not match the request")
    build_id = record.get("build_id")
    if not isinstance(build_id, str) or not BUILD_ID.fullmatch(build_id):
        raise StoreError("Version record build_id is invalid")
    _parse_built_at(record.get("built_at"))
    for key in ("elf_sha256", "artifact_sha256", "receipt_sha256"):
        _check_digest(record.get(key), f"Version record {key}")
    payload = record.get("payload_bytes")
    capacity = record.get("capacity_bytes")
    spare = record.get("spare_raw_bytes")
    if any(type(value) is not int for value in (payload, capacity, spare)):
        raise StoreError("Version record payload sizes are invalid")
    if not (0 < payload <= capacity <= MAX_CAPACITY_BYTES) or spare != capacity - payload:
        raise StoreError("Version record payload sizes are out of bounds")
    return record_id


def validate_version_source(source, image_id):
    """Validate one publish source folder and return its would-be record."""
    image_id = _check_image_id(image_id)
    source = Path(source)
    _exact_entries(source, SOURCE_ENTRIES, "Version source folder")
    core = _load_core(source, image_id)
    record = dict(core["record"])
    record["id"] = "0" * 32
    _check_record(record, image_id, record["id"])
    return record


def _load_stored(version_directory, image_id, version_id):
    image_id = _check_image_id(image_id)
    version_id = _check_version_id(version_id)
    _exact_entries(version_directory, STORED_ENTRIES, "Version archive entry")
    record_data, _info = _read_file(version_directory / RECORD_NAME, RECORD_NAME, MAX_JSON_BYTES)
    record = _parse_json(record_data, RECORD_NAME)
    _check_record(record, image_id, version_id)
    core = _load_core(version_directory, image_id, built_at=record["built_at"])
    expected = dict(core["record"])
    expected["id"] = version_id
    if expected != record:
        raise StoreError("Version record does not match the archived bytes")
    core["record"] = record
    return core


def _write_file(path, data, mode=0o600, mtime_ns=None):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(path, mode)
    if mtime_ns is not None:
        os.utime(path, ns=(mtime_ns, mtime_ns))


def _write_snapshot(destination, core):
    root = destination / "snapshot"
    root.mkdir(mode=0o700)
    app = root / "app"
    app.mkdir(mode=0o700)
    os.chmod(root, 0o700)
    os.chmod(app, 0o700)
    for name in sorted(core["snapshot"]["app_directories"] - {"."}):
        (app / name).mkdir(mode=0o700)
    for name in sorted(core["snapshot"]["app_files"]):
        _write_file(app / name, core["snapshot"]["app_files"][name])
    if core["snapshot"].get("sources"):
        sources = root / "sources"
        sources.mkdir(mode=0o700)
        os.chmod(sources, 0o700)
        for name in sorted(core["snapshot"]["source_directories"] - {"."}):
            (sources / name).mkdir(parents=True, mode=0o700, exist_ok=True)
        for name in sorted(core["snapshot"]["source_files"]):
            _write_file(sources / name, core["snapshot"]["source_files"][name])
    _write_file(root / SNAPSHOT_NAME, core["snapshot"]["snapshot_json"])


def _publish_in_archive(image_id):
    _require_store()
    source = Path(SOURCE_MOUNT)
    _exact_entries(source, SOURCE_ENTRIES, "Version source folder")
    core = _load_core(source, image_id)
    version_id = secrets.token_hex(16)
    record = dict(core["record"])
    record["id"] = version_id
    _check_record(record, image_id, version_id)

    versions = Path(STORE_MOUNT) / "versions"
    staging = versions / f".tmp-{version_id}-{secrets.token_hex(4)}"
    final = versions / version_id
    staging.mkdir(mode=0o700)
    try:
        _write_snapshot(staging, core)
        export = staging / "export"
        export.mkdir(mode=0o700)
        _write_file(export / ARTIFACT_NAME, core["export"]["artifact"])
        _write_file(export / ELF_NAME, core["export"]["elf"])
        _write_file(
            staging / RECEIPT_NAME,
            core["receipt"],
            mtime_ns=core["receipt_mtime_ns"],
        )
        # Revalidate exactly what will be visible after the rename.
        checked = _load_core(staging, image_id, built_at=record["built_at"])
        expected = dict(checked["record"])
        expected["id"] = version_id
        if expected != record:
            raise StoreError("Version archive changed during publish")
        record_data = (json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n").encode(
            "ascii"
        )
        _write_file(staging / RECORD_NAME, record_data)
        if os.path.lexists(final):
            raise StoreError("Version ID already exists in the archive")
        os.rename(staging, final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return record


def _sorted_records(records):
    return sorted(
        records,
        key=lambda item: (_parse_built_at(item["built_at"]), item["id"]),
        reverse=True,
    )


def _list_in_archive(image_id):
    _require_store()
    versions = Path(STORE_MOUNT) / "versions"
    records = []
    for entry in sorted(versions.iterdir(), key=lambda item: item.name):
        if entry.name.startswith(".tmp-"):
            continue
        version_id = _check_version_id(entry.name)
        _check_directory(entry, "Version archive entry")
        record_data, _info = _read_file(entry / RECORD_NAME, RECORD_NAME, MAX_JSON_BYTES)
        record = _parse_json(record_data, RECORD_NAME)
        _check_record(record, version_id=version_id)
        if record["sdk_image_id"] != image_id:
            continue
        _load_stored(entry, image_id, version_id)
        records.append(record)
    return {"versions": _sorted_records(records)}


def _restore_in_archive(image_id, version_id):
    _require_store()
    version = Path(STORE_MOUNT) / "versions" / version_id
    core = _load_stored(version, image_id, version_id)
    destination = Path(DEST_MOUNT)
    _check_directory(destination, "Restore destination")
    try:
        if any(destination.iterdir()):
            raise StoreError("Restore destination must be empty")
    except OSError as error:
        raise StoreError(f"Restore destination cannot be read: {error}") from error
    _write_snapshot(destination, core)
    return core["record"]


def _bundle_in_archive(image_id, version_id):
    _require_store()
    version = Path(STORE_MOUNT) / "versions" / version_id
    core = _load_stored(version, image_id, version_id)
    return {
        "version": core["record"],
        "artifact_b64": base64.b64encode(core["export"]["artifact"]).decode("ascii"),
        "elf_b64": base64.b64encode(core["export"]["elf"]).decode("ascii"),
    }


def _require_store():
    root = Path(STORE_MOUNT)
    _check_directory(root, "Version store")
    format_data, _info = _read_file(root / "format", "Version store marker", 128)
    if format_data != STORE_FORMAT:
        raise StoreError("Version store marker is missing or invalid")
    _check_directory(root / "versions", "Version store versions folder")


def _archive_main(arguments):
    parser = argparse.ArgumentParser(add_help=False)
    actions = parser.add_subparsers(dest="action", required=True)
    publish = actions.add_parser("publish", add_help=False)
    publish.add_argument("image")
    listing = actions.add_parser("list", add_help=False)
    listing.add_argument("image")
    for name in ("restore", "bundle"):
        command = actions.add_parser(name, add_help=False)
        command.add_argument("image")
        command.add_argument("version_id")
    try:
        args = parser.parse_args(arguments)
        image_id = _check_image_id(args.image)
        if args.action == "publish":
            result = _publish_in_archive(image_id)
        elif args.action == "list":
            result = _list_in_archive(image_id)
        elif args.action == "restore":
            result = _restore_in_archive(image_id, args.version_id)
        else:
            result = _bundle_in_archive(image_id, args.version_id)
    except (OSError, ValueError) as error:
        print(f"Crabit version archive: {_short_error(error)}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0


def _current_ids():
    if not hasattr(os, "getuid"):
        raise StoreError("The version archive requires a Linux WSL environment")
    return os.getuid(), os.getgid()


def _default_volume(uid):
    return f"{DEFAULT_VOLUME_PREFIX}{uid}"


def _resolve_volume(volume, uid):
    if volume is None:
        smoke_volume = os.environ.get("CRABIT_VERSION_STORE_TEST_VOLUME")
        if smoke_volume:
            if not TEST_VOLUME_NAME.fullmatch(smoke_volume):
                raise StoreError(
                    "CRABIT_VERSION_STORE_TEST_VOLUME must be a dedicated "
                    f"{TEST_VOLUME_PREFIX}<unique-suffix> test volume"
                )
            return smoke_volume
        volume = _default_volume(uid)
    if not isinstance(volume, str) or not VOLUME_NAME.fullmatch(volume):
        raise StoreError("Version volume name is not a dedicated Crabit volume")
    return volume


def _docker_for(image_id, *, volume=None, uid=None, gid=None, docker="docker", code_path=None):
    image_id = _check_image_id(image_id)
    if uid is None or gid is None:
        current_uid, current_gid = _current_ids()
        if uid is None:
            uid = current_uid
        if gid is None:
            gid = current_gid
    if type(uid) is not int or type(gid) is not int or uid < 0 or gid < 0:
        raise StoreError("Version archive user IDs are invalid")
    resolved_volume = _resolve_volume(volume, uid)
    store = _Docker(
        image_id,
        resolved_volume,
        uid=uid,
        gid=gid,
        docker=docker,
        code_path=code_path,
    )
    return store


def publish(image_id, source, *, volume=None, uid=None, gid=None, docker="docker"):
    """Validate and immutably publish one complete version source folder."""
    source_text = _wsl_absolute(str(source), "Version source folder")
    source = Path(source_text)
    _check_directory(source, "Version source folder")
    store = _docker_for(image_id, volume=volume, uid=uid, gid=gid, docker=docker)
    store.ensure()
    record = store.run_helper(["publish", image_id], source=source, read_only_store=False)
    _check_record(record, image_id)
    return record


def list_versions(image_id, *, volume=None, uid=None, gid=None, docker="docker"):
    """Return validated records for one exact SDK image, newest first."""
    store = _docker_for(image_id, volume=volume, uid=uid, gid=gid, docker=docker)
    store.ensure()
    result = store.run_helper(["list", image_id], read_only_store=True)
    if not isinstance(result, dict) or set(result) != {"versions"}:
        raise StoreError("Version archive list has an unexpected shape")
    records = result["versions"]
    if not isinstance(records, list):
        raise StoreError("Version archive list is not an array")
    for record in records:
        _check_record(record, image_id)
    return {"versions": _sorted_records(records)}


def _restore_stage(destination):
    destination_text = _wsl_absolute(str(destination), "Restore destination")
    if not _is_wsl_native(destination_text):
        raise StoreError("Restore destination must be a WSL-native path, not DrvFS")
    destination = Path(destination_text)
    if os.path.lexists(destination):
        raise StoreError(f"Restore destination already exists: {destination}")
    parent = destination.parent
    _check_directory(parent, "Restore destination parent")
    if not _is_wsl_native(str(parent.resolve())):
        raise StoreError("Restore destination parent must be WSL-native")
    if len(destination.name) > MAX_NAME_LENGTH:
        raise StoreError("Restore destination name is too long")
    for _attempt in range(20):
        stage = parent / f".restore-{secrets.token_hex(12)}"
        try:
            stage.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return destination, stage
    raise StoreError("Cannot create a private restore staging folder")


def restore(image_id, version_id, destination, *, volume=None, uid=None, gid=None, docker="docker"):
    """Export only the validated snapshot into a new WSL-native stage folder."""
    version_id = _check_version_id(version_id)
    destination, stage = _restore_stage(destination)
    store = _docker_for(image_id, volume=volume, uid=uid, gid=gid, docker=docker)
    try:
        store.ensure()
        record = store.run_helper(
            ["restore", image_id, version_id],
            destination=stage,
            read_only_store=True,
        )
        _check_record(record, image_id, version_id)
        names = sorted(entry.name for entry in stage.iterdir())
        if names != ["snapshot"]:
            raise StoreError("Restore stage has unexpected members")
        restored = _check_snapshot(stage / "snapshot")
        if (
            restored["app_id"] != record["app_id"]
            or restored["app_sha256"] != record["app_sha256"]
            or restored["sdk_image_id"] != record["sdk_image_id"]
        ):
            raise StoreError("Restored snapshot does not match the version record")
        if os.path.lexists(destination):
            raise StoreError(f"Restore destination appeared during restore: {destination}")
        os.rename(stage, destination)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return record


def _check_bundle(result, image_id, version_id):
    if not isinstance(result, dict) or set(result) != {
        "version",
        "artifact_b64",
        "elf_b64",
    }:
        raise StoreError("Version bundle has an unexpected shape")
    record = result["version"]
    _check_record(record, image_id, version_id)
    try:
        artifact = base64.b64decode(result["artifact_b64"], validate=True)
        elf = base64.b64decode(result["elf_b64"], validate=True)
    except (TypeError, ValueError) as error:
        raise StoreError("Version bundle is not valid base64") from error
    if len(artifact) > MAX_JSON_BYTES or len(elf) > MAX_ELF_BYTES:
        raise StoreError("Version bundle exceeds the size limit")
    if hashlib.sha256(artifact).hexdigest() != record["artifact_sha256"]:
        raise StoreError("Bundled artifact digest does not match the record")
    if hashlib.sha256(elf).hexdigest() != record["elf_sha256"]:
        raise StoreError("Bundled ELF digest does not match the record")
    spec = _parse_json(artifact, "bundled artifact.json")
    if not isinstance(spec, dict) or set(spec) != {
        "schema_version",
        "target",
        "app_id",
        "elf",
        "sha256",
        "build_id",
    }:
        raise StoreError("Bundled artifact.json has an unexpected shape")
    if (
        type(spec.get("schema_version")) is not int
        or spec["schema_version"] != 1
        or spec.get("target") != A7_TARGET
        or spec.get("elf") != ELF_NAME
        or spec.get("app_id") != record["app_id"]
        or spec.get("build_id") != record["build_id"]
        or spec.get("sha256") != record["elf_sha256"]
    ):
        raise StoreError("Bundled artifact.json does not match the version record")
    return {
        "version": record,
        "artifact_b64": base64.b64encode(artifact).decode("ascii"),
        "elf_b64": base64.b64encode(elf).decode("ascii"),
    }


def bundle(image_id, version_id, *, volume=None, uid=None, gid=None, docker="docker"):
    """Return one validated record plus the exact artifact and ELF bytes."""
    version_id = _check_version_id(version_id)
    store = _docker_for(image_id, volume=volume, uid=uid, gid=gid, docker=docker)
    store.ensure()
    result = store.run_helper(["bundle", image_id, version_id], read_only_store=True)
    return _check_bundle(result, image_id, version_id)


def default_session_root():
    return Path.home() / ".local" / "share" / "crabit" / "sdk-workshop" / "sessions"


def _load_workspace():
    repo_root = Path(__file__).resolve().parents[2]
    path = repo_root / "sdk" / "workshop" / "workspace.py"
    spec = importlib.util.spec_from_file_location("crabit_workshop_workspace", path)
    if spec is None or spec.loader is None:
        raise StoreError(f"Cannot load workshop workspace helper: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except (OSError, ValueError) as error:
        raise StoreError(f"Cannot load workshop workspace helper: {error}") from error
    return module


def create_session(source=None, *, root=None, require_wsl_native=True, project=False):
    """Create one WSL-native session with an App draft.

    ``project`` sessions hold one writable project draft; the flat Timer-style
    draft is unchanged.
    """
    if root is None:
        root = default_session_root()
        require_wsl_native = True
    else:
        root = Path(root)
    root_text = str(root)
    if require_wsl_native and not _is_wsl_native(root_text):
        raise StoreError("Workshop sessions must live on a WSL-native filesystem")
    try:
        if os.path.lexists(root):
            info = root.lstat()
            if _is_linked(info) or not stat.S_ISDIR(info.st_mode):
                raise StoreError(f"Workshop session root must be a real folder: {root}")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root = root.resolve(strict=True)
        os.chmod(root, 0o700)
    except OSError as error:
        raise StoreError(f"Cannot create the WSL session root: {error}") from error
    if require_wsl_native and not _is_wsl_native(str(root)):
        raise StoreError("Workshop sessions must live on a WSL-native filesystem")
    if project:
        workspace = _load_workspace()
        for _ in range(16):
            candidate = root / f"session-{secrets.token_hex(6)}"
            try:
                workspace.project_init(candidate)
                return str(candidate.resolve())
            except BaseException:
                if os.path.lexists(candidate):
                    continue
                raise
        raise StoreError("Cannot allocate a fresh workshop session folder")
    session = Path(tempfile.mkdtemp(prefix="session-", dir=root))
    try:
        workspace = _load_workspace()
        workspace.init(session / "draft", source)
    except BaseException:
        try:
            session.rmdir()  # Only discard an empty, failed session.
        except OSError:
            pass
        raise
    return str(session.resolve())


def _emit(result):
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["__archive"]:
        return _archive_main(arguments[1:])

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True)
    session = actions.add_parser("session", help="Create a WSL-native draft session")
    session.add_argument("--source", help="flat SDK App to copy instead of Timer")
    session.add_argument(
        "--project",
        action="store_true",
        help="create a writable project draft with the STM32 App and build sources",
    )
    publish_parser = actions.add_parser("publish", help="Publish one complete version")
    publish_parser.add_argument("image", help="full sha256:<64 hex> SDK image ID")
    publish_parser.add_argument("source", help="version folder with snapshot/export/receipt")
    list_parser = actions.add_parser("list", help="List versions for one SDK image")
    list_parser.add_argument("image", help="full sha256:<64 hex> SDK image ID")
    restore_parser = actions.add_parser("restore", help="Restore a snapshot for preview")
    restore_parser.add_argument("image", help="full sha256:<64 hex> SDK image ID")
    restore_parser.add_argument("version_id", help="32 lowercase hex version ID")
    restore_parser.add_argument("destination", help="new absolute WSL-native folder")
    bundle_parser = actions.add_parser("bundle", help="Return record and A7 bytes")
    bundle_parser.add_argument("image", help="full sha256:<64 hex> SDK image ID")
    bundle_parser.add_argument("version_id", help="32 lowercase hex version ID")
    args = parser.parse_args(arguments)

    try:
        if args.action == "session":
            source = None
            if args.source is not None:
                source = Path(_wsl_absolute(args.source, "Session source"))
            _emit({"session": create_session(source, project=args.project)})
        elif args.action == "publish":
            _emit(publish(args.image, args.source))
        elif args.action == "list":
            _emit(list_versions(args.image))
        elif args.action == "restore":
            _emit(restore(args.image, args.version_id, args.destination))
        else:
            _emit(bundle(args.image, args.version_id))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Crabit SDK version store: {_short_error(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
