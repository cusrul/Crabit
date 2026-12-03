#!/usr/bin/env python3
"""Build the Crabit app release artifacts and a small update manifest.

This script does not upload anything. It builds the Android APK and/or the
Windows portable ZIP, verifies the real binary version, hashes the artifacts,
and writes ``app-update.json`` next to them. Upload those files to a GitHub
Release (or any HTTPS host) and point the app's ``CRABIT_APP_UPDATE_URL`` at
the manifest.

Examples:
    python tools/build_app_release.py --platform both --version 1.1.0+2
    python tools/build_app_release.py --platform android --no-build
    python tools/build_app_release.py --platform both \
        --manifest-url http://192.168.1.20:8765/app-update.json --allow-http

Android version metadata is read from the APK with aapt/aapt2 from a
controlled Android SDK. Windows version metadata is read from the real PE
version resource. ``--no-build`` packages existing builds but never rewrites
the version stamped into them.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname
import zipfile

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps" / "mobile"
PUBSPEC = APP / "pubspec.yaml"
ANDROID_APK = APP / "build" / "app" / "outputs" / "flutter-apk" / "app-release.apk"
WINDOWS_RELEASE = APP / "build" / "windows" / "x64" / "runner" / "Release"

VERSION_NAME_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?$")
BUILD_NUMBER_RE = re.compile(r"^[1-9][0-9]{0,4}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
URL_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}://[^\s'\"<>]+")
SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]{0,64}(?:token|secret|password|authorization|"
    r"api[_-]?key|signature)[A-Za-z0-9_.-]{0,64})\s*[:=]\s*([^\s&,;]+)"
)
AUTH_HEADER_PATTERN = re.compile(r"(?i)\b(authorization\s*:\s*)(?:bearer|basic)?\s*\S+")
SET_COOKIE_PATTERN = re.compile(r"(?i)\b(set-cookie\s*:\s*)[^\r\n]*")
BAD_PERCENT_PATTERN = re.compile(r"%(?![0-9A-Fa-f]{2})")
CHILD_POLL_SECONDS = 0.2
CHILD_WAIT_SECONDS = 5
PUMP_JOIN_SECONDS = 5
PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
TARGET_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
PE_PATH_ENV = "CRABIT_PE_VERSION_PATH"
PE_VERSION_SCRIPT = (
    "$v=[System.Diagnostics.FileVersionInfo]::GetVersionInfo($env:" + PE_PATH_ENV + ");"
    "[pscustomobject]@{"
    "FileVersion=$v.FileVersion;"
    "ProductVersion=$v.ProductVersion;"
    "FileVersionRaw=@($v.FileVersionRaw.Major,$v.FileVersionRaw.Minor,"
    "$v.FileVersionRaw.Build,$v.FileVersionRaw.Revision);"
    "ProductVersionRaw=@($v.ProductVersionRaw.Major,$v.ProductVersionRaw.Minor,"
    "$v.ProductVersionRaw.Build,$v.ProductVersionRaw.Revision)"
    "}|ConvertTo-Json -Compress"
)
FLUTTER_RUNTIME_DLL = "flutter_windows.dll"
WINDOWS_REQUIRED_DATA = ("data/icudtl.dat", "data/app.so")
WINDOWS_ASSET_ROOT = "data/flutter_assets"
WINDOWS_MANIFEST_FILES = {
    "AssetManifest.bin",
    "AssetManifest.bin.json",
    "AssetManifest.json",
    "FontManifest.json",
    "NativeAssetsManifest.json",
    "NOTICES",
    "NOTICES.Z",
}
TRUSTED_SDK_SHADERS = {
    "shaders/ink_sparkle.frag",
    "shaders/stretch_effect.frag",
}
MATERIAL_SHADER_SOURCE_DIR = ("packages", "flutter", "lib", "src", "material", "shaders")
MATERIAL_ICONS_ASSET = "fonts/MaterialIcons-Regular.otf"
MATERIAL_ICONS_SOURCE_NAME = "materialicons-regular.otf"
IMPELLERC_RELATIVE = (
    "bin",
    "cache",
    "artifacts",
    "engine",
    "windows-x64",
    "impellerc.exe",
)
SHADER_LIB_DIRNAME = "shader_lib"
SHADER_INPUT_LIMIT = 4 * 1024 * 1024
SHADER_OUTPUT_LIMIT = 4 * 1024 * 1024
MATERIAL_ICONS_LIMIT = 8 * 1024 * 1024
SHADER_COMPILE_TIMEOUT_SECONDS = 120
SOURCE_ROOT_SENSITIVE_NAMES = {
    ".aws",
    ".ssh",
    ".gnupg",
    ".kube",
    ".docker",
    "credentials",
    "secrets",
}
WINDOWS_ROOT_NATIVE_MANIFEST = "native_assets.json"
NATIVE_ASSETS_TARGETS = {"windows_x64"}
REVIEWED_PLUGIN_BUNDLED_DLLS = {
    "flutter_inappwebview_windows": ("WebView2Loader.dll",),
    "webview_all_windows": ("WebView2Loader.dll",),
}
SENSITIVE_DIR_NAMES = {
    "ebwebview": "webview-profile",
    "webview2": "webview-profile",
    "user data": "browser-profile",
    "hive": "hive-data",
    "logs": "log-or-cache",
    "log": "log-or-cache",
    "crashpad": "log-or-cache",
    "cache": "log-or-cache",
    "caches": "log-or-cache",
    "dumps": "log-or-cache",
}
SENSITIVE_FILE_NAMES = {
    "login data": "browser-profile",
    "local state": "browser-profile",
    "cookies": "browser-profile",
    "cookies-journal": "browser-profile",
    "web data": "browser-profile",
    "history": "browser-profile",
    "preferences": "browser-profile",
    "auth.json": "credential-material",
    "credentials.json": "credential-material",
    "tokens.json": "credential-material",
    "token.json": "credential-material",
    "google-services.json": "credential-material",
    "id_rsa": "credential-material",
    "id_ed25519": "credential-material",
}
SENSITIVE_SUFFIXES = {
    ".sqlite": "sqlite-database",
    ".sqlite3": "sqlite-database",
    ".db": "sqlite-database",
    ".db-wal": "sqlite-database",
    ".db-shm": "sqlite-database",
    "-wal": "sqlite-database",
    "-shm": "sqlite-database",
    ".hive": "hive-data",
    ".log": "log-or-cache",
    ".dmp": "log-or-cache",
    ".etl": "log-or-cache",
    ".wer": "log-or-cache",
    ".jks": "signing-material",
    ".keystore": "signing-material",
    ".pfx": "signing-material",
    ".p12": "signing-material",
    ".p7b": "signing-material",
    ".p7s": "signing-material",
    ".sig": "signing-material",
    ".key": "signing-material",
    ".pem": "signing-material",
}


class ReleaseError(ValueError):
    pass


@dataclass(frozen=True)
class WindowsLayout:
    main_exe: str
    extra_binaries: frozenset[str]
    plugins: frozenset[str]
    plugin_dlls: frozenset[str]
    runtime_dlls: frozenset[str]
    reviewed_bundled_dlls: frozenset[str]
    bundled_dlls_by_plugin: tuple[tuple[str, tuple[str, ...]], ...]


@dataclass(frozen=True)
class PackageSource:
    name: str
    root: Path
    package_uri: Path


@dataclass(frozen=True)
class ReleaseOptions:
    platform: str = "both"
    version: str | None = None
    notes: str = ""
    out: Path | None = None
    manifest_url: str | None = None
    base_url: str = ""
    target: str = "lib/main.dart"
    no_build: bool = False
    allow_http: bool = False
    flutter: str = "flutter"
    windows_layout_manifest: Path | None = None
    asset_source_roots: tuple[Path, ...] = ()


def parse_version(text):
    """Return ``(name, code)`` from ``1.2.3+4`` or ``1.2.3``."""
    if not isinstance(text, str):
        raise ReleaseError(f"invalid version: {text!r}")
    value = text.strip()
    if not value or any(ch.isspace() for ch in value):
        raise ReleaseError(f"invalid version: {text!r}")
    if "+" in value:
        name, build = value.split("+", 1)
        if not BUILD_NUMBER_RE.fullmatch(build):
            raise ReleaseError(f"invalid build number: {text!r}")
        code = int(build)
    else:
        name = value
        code = 1
    if not VERSION_NAME_RE.fullmatch(name):
        raise ReleaseError(f"invalid version name: {text!r}")
    numeric = [int(part) for part in name.split("-", 1)[0].split(".")]
    if any(part > 65535 for part in numeric) or code > 65535:
        raise ReleaseError(f"version exceeds Windows numeric limits: {text!r}")
    return name, code


def pubspec_version(path=PUBSPEC):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("version:"):
            return parse_version(line.split(":", 1)[1])
    raise ReleaseError(f"{Path(path).name} has no version")


def _is_link_like(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError as exc:
        raise ReleaseError(f"cannot inspect path: {path}: {exc.strerror or 'error'}") from exc
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(attributes & reparse)


def _assert_no_link_ancestors(path: Path, *, include_self: bool = True) -> None:
    absolute = Path(os.path.abspath(path))
    cursor = Path(absolute.anchor)
    parts = absolute.parts[1:]
    if not include_self and parts:
        parts = parts[:-1]
    for part in parts:
        cursor = cursor / part
        if os.path.lexists(cursor) and _is_link_like(cursor):
            raise ReleaseError(f"symlink or reparse path is not allowed: {cursor}")


def sensitive_path_kind(relative: str) -> str | None:
    parts = PurePosixPath(relative.replace("\\", "/")).parts
    for part in parts[:-1]:
        kind = SENSITIVE_DIR_NAMES.get(part.casefold())
        if kind:
            return kind
    name = parts[-1].casefold() if parts else ""
    if name in SENSITIVE_FILE_NAMES:
        return SENSITIVE_FILE_NAMES[name]
    if name == ".env" or name.startswith((".env.", ".env-")):
        return "credential-material"
    if name.startswith("ble_auth") and ".h" in name and name != "ble_auth.local.example.h":
        return "credential-material"
    for suffix, kind in SENSITIVE_SUFFIXES.items():
        if name.endswith(suffix):
            return kind
    return None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseError(f"cannot read {path}: {exc.strerror or 'error'}") from exc


def _cmake_list(text: str, variable: str) -> list[str]:
    match = re.search(r"list\(\s*APPEND\s+" + re.escape(variable) + r"\s+(.*?)\)", text, re.S)
    if not match:
        return []
    body = "\n".join(line.split("#", 1)[0] for line in match.group(1).splitlines())
    return re.findall(r"[A-Za-z0-9_.-]+", body)


def _reachable_cmake_files(app: Path) -> list[Path]:
    start = Path(app) / "windows" / "CMakeLists.txt"
    files: list[Path] = []
    seen = set()
    stack = [start]
    while stack:
        current = stack.pop()
        key = os.path.normcase(os.path.abspath(current))
        if key in seen:
            continue
        seen.add(key)
        if not current.is_file():
            continue
        files.append(current)
        text = _read_text(current)
        for match in re.finditer(r'add_subdirectory\s*\(\s*"?([^"\s)]+)"?', text):
            value = match.group(1)
            if "$" in value:
                continue
            candidate = Path(os.path.abspath(current.parent / value))
            if candidate.is_dir():
                candidate = candidate / "CMakeLists.txt"
            if _is_within(candidate, app):
                stack.append(candidate)
    return files


def _cmake_target_types(cmake_files: list[Path]) -> dict[str, str]:
    types: dict[str, str] = {}
    for path in cmake_files:
        text = _read_text(path)
        for match in re.finditer(
            r"add_(library|executable)\s*\(\s*([A-Za-z0-9_.-]+)(.*?)\)",
            text,
            re.S,
        ):
            kind, name, body = match.groups()
            if kind == "executable":
                target_type = "exe"
            else:
                type_match = re.match(r"\s*(SHARED|MODULE|STATIC|INTERFACE|OBJECT)\b", body, re.I)
                target_type = type_match.group(1).casefold() if type_match else "static"
            if name in types and types[name] != target_type:
                raise ReleaseError(f"conflicting CMake target type for {name}")
            types[name] = target_type
    return types


def _install_targets(cmake_files: list[Path]) -> list[str]:
    targets: list[str] = []
    stop_words = {
        "RUNTIME",
        "LIBRARY",
        "ARCHIVE",
        "OBJECTS",
        "INCLUDES",
        "EXPORT",
        "FILE_SET",
        "PERMISSIONS",
        "CONFIGURATIONS",
        "COMPONENT",
        "NAMELINK_COMPONENT",
        "OPTIONAL",
        "EXCLUDE_FROM_ALL",
        "NAMELINK_ONLY",
        "NAMELINK_SKIP",
        "DESTINATION",
    }
    for path in cmake_files:
        text = _read_text(path)
        for body in re.findall(r"install\(\s*TARGETS\s+([^)]*)\)", text, re.S):
            for token in body.split():
                if token in stop_words:
                    break
                if token.startswith("$"):
                    continue
                if not TARGET_NAME_RE.fullmatch(token):
                    raise ReleaseError(f"unsafe CMake install target: {token!r}")
                targets.append(token)
    return targets


def read_windows_layout(app=APP) -> WindowsLayout:
    app = Path(app)
    windows = app / "windows"
    cmake = _read_text(windows / "CMakeLists.txt")
    match = re.search(r'set\(\s*BINARY_NAME\s+"?([A-Za-z0-9_.-]+)"?\s*\)', cmake)
    if not match:
        raise ReleaseError("windows/CMakeLists.txt does not declare BINARY_NAME")
    binary = match.group(1)
    if not TARGET_NAME_RE.fullmatch(binary):
        raise ReleaseError(f"unsafe BINARY_NAME: {binary!r}")
    cmake_files = _reachable_cmake_files(app)
    target_types = _cmake_target_types(cmake_files)
    extra_binaries = set()
    for target in _install_targets(cmake_files):
        if target == binary:
            continue
        target_type = target_types.get(target)
        if target_type is None:
            raise ReleaseError(f"installed CMake target has no declared type: {target}")
        if target_type == "exe":
            extra_binaries.add(f"{target}.exe")
        elif target_type in {"shared", "module"}:
            extra_binaries.add(f"{target}.dll")
        else:
            raise ReleaseError(f"installed CMake target is not a Windows runtime: {target}")
    plugins_file = windows / "flutter" / "generated_plugins.cmake"
    if not plugins_file.is_file():
        raise ReleaseError(
            "windows/flutter/generated_plugins.cmake is missing; cannot derive the "
            "reviewed Windows plugin layout"
        )
    plugins_text = _read_text(plugins_file)
    plugins = _cmake_list(plugins_text, "FLUTTER_PLUGIN_LIST")
    ffi_plugins = _cmake_list(plugins_text, "FLUTTER_FFI_PLUGIN_LIST")
    for plugin in [*plugins, *ffi_plugins]:
        if not PLUGIN_NAME_RE.fullmatch(plugin):
            raise ReleaseError(f"unsafe plugin name in generated layout: {plugin!r}")
    plugin_dlls = {f"{plugin}_plugin.dll" for plugin in plugins}
    bundled: dict[str, tuple[str, ...]] = {}
    for plugin in [*plugins, *ffi_plugins]:
        reviewed = REVIEWED_PLUGIN_BUNDLED_DLLS.get(plugin, ())
        if reviewed:
            bundled[plugin] = tuple(reviewed)
    reviewed_dlls = {dll for values in bundled.values() for dll in values}
    return WindowsLayout(
        main_exe=f"{binary}.exe",
        extra_binaries=frozenset(extra_binaries),
        plugins=frozenset([*plugins, *ffi_plugins]),
        plugin_dlls=frozenset(plugin_dlls),
        runtime_dlls=frozenset({FLUTTER_RUNTIME_DLL}),
        reviewed_bundled_dlls=frozenset(reviewed_dlls),
        bundled_dlls_by_plugin=tuple(sorted(bundled.items())),
    )


def _load_layout_manifest(path: Path, layout: WindowsLayout) -> dict[str, str]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"cannot read Windows layout manifest: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        raise ReleaseError("Windows layout manifest must use schema 1")
    if payload.get("provenance") != "manual-sha256":
        raise ReleaseError(
            "Windows layout manifest must declare provenance=manual-sha256; "
            "it is a manual SHA256 declaration, not build provenance"
        )
    items = payload.get("files")
    if not isinstance(items, list):
        raise ReleaseError("Windows layout manifest must contain a files array")
    allowed: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ReleaseError("Windows layout manifest entries must be objects")
        value = item.get("path")
        if not isinstance(value, str) or not value:
            raise ReleaseError("Windows layout manifest entry has no path")
        relative = PurePosixPath(value.replace("\\", "/"))
        if relative.is_absolute() or len(relative.parts) != 1 or ".." in relative.parts:
            raise ReleaseError(f"Windows layout manifest path must be a root file: {value}")
        if relative.suffix.casefold() != ".dll":
            raise ReleaseError(f"Windows layout manifest only admits root DLLs: {value}")
        owner = item.get("plugin")
        if not isinstance(owner, str) or owner not in layout.plugins:
            raise ReleaseError(
                f"Windows layout manifest DLL is not tied to a declared plugin: {value}"
            )
        reviewed = {
            dll: dll.casefold()
            for plugin, dlls in layout.bundled_dlls_by_plugin
            if plugin == owner
            for dll in dlls
        }
        canonical = next(
            (dll for dll, folded in reviewed.items() if folded == relative.name.casefold()),
            None,
        )
        if canonical is None:
            raise ReleaseError(
                f"Windows layout manifest DLL is not a reviewed bundle for {owner}: {value}"
            )
        digest = item.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest.lower()):
            raise ReleaseError(f"Windows layout manifest entry needs a SHA256: {value}")
        if canonical.casefold() in {existing.casefold() for existing in allowed}:
            raise ReleaseError(f"duplicate Windows layout manifest path: {value}")
        allowed[canonical] = digest.lower()
    return allowed


def _digest_file(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _read_size(data: bytes, offset: int) -> tuple[int, int]:
    if offset >= len(data):
        raise ReleaseError("AssetManifest.bin is truncated")
    first = data[offset]
    offset += 1
    if first < 254:
        return first, offset
    width = 2 if first == 254 else 4
    if offset + width > len(data):
        raise ReleaseError("AssetManifest.bin is truncated")
    return int.from_bytes(data[offset : offset + width], "little"), offset + width


def _decode_message_value(data: bytes, offset: int, depth: int = 0):
    if depth > 32 or offset >= len(data):
        raise ReleaseError("AssetManifest.bin is malformed")
    kind = data[offset]
    offset += 1
    if kind in (0, 1, 2):
        return {0: None, 1: True, 2: False}[kind], offset
    if kind == 3:
        if offset + 4 > len(data):
            raise ReleaseError("AssetManifest.bin is truncated")
        return int.from_bytes(data[offset : offset + 4], "little", signed=True), offset + 4
    if kind == 4:
        if offset + 8 > len(data):
            raise ReleaseError("AssetManifest.bin is truncated")
        return int.from_bytes(data[offset : offset + 8], "little", signed=True), offset + 8
    if kind == 6:
        if offset + 8 > len(data):
            raise ReleaseError("AssetManifest.bin is truncated")
        return struct.unpack_from("<d", data, offset)[0], offset + 8
    if kind == 7:
        length, offset = _read_size(data, offset)
        if offset + length > len(data):
            raise ReleaseError("AssetManifest.bin is truncated")
        try:
            return data[offset : offset + length].decode("utf-8"), offset + length
        except UnicodeDecodeError as exc:
            raise ReleaseError("AssetManifest.bin contains invalid UTF-8") from exc
    if kind == 12:
        length, offset = _read_size(data, offset)
        if length > 1_000_000:
            raise ReleaseError("AssetManifest.bin is oversized")
        values = []
        for _ in range(length):
            value, offset = _decode_message_value(data, offset, depth + 1)
            values.append(value)
        return values, offset
    if kind == 13:
        length, offset = _read_size(data, offset)
        if length > 1_000_000:
            raise ReleaseError("AssetManifest.bin is oversized")
        values = {}
        for _ in range(length):
            key, offset = _decode_message_value(data, offset, depth + 1)
            value, offset = _decode_message_value(data, offset, depth + 1)
            if not isinstance(key, str):
                raise ReleaseError("AssetManifest.bin map keys must be strings")
            values[key] = value
        return values, offset
    raise ReleaseError(f"AssetManifest.bin uses unsupported value type {kind}")


def _manifest_assets_from_bin(path: Path) -> set[str]:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ReleaseError("cannot read AssetManifest.bin") from exc
    if len(data) > 8 * 1024 * 1024:
        raise ReleaseError("AssetManifest.bin is oversized")
    payload, offset = _decode_message_value(data, 0)
    if offset != len(data) or not isinstance(payload, dict):
        raise ReleaseError("AssetManifest.bin must contain one map")
    assets: set[str] = set()
    for key, variants in payload.items():
        assets.add(_safe_asset_path(key))
        if not isinstance(variants, list) or not variants:
            raise ReleaseError(f"AssetManifest.bin entry has no variants: {key}")
        for variant in variants:
            if not isinstance(variant, dict) or not isinstance(variant.get("asset"), str):
                raise ReleaseError(f"AssetManifest.bin entry has no asset path: {key}")
            assets.add(_safe_asset_path(variant["asset"]))
    return assets


def _manifest_assets_from_json(path: Path) -> set[str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"cannot read {path.name}") from exc
    if not isinstance(payload, dict):
        raise ReleaseError(f"{path.name} must contain an object")
    assets: set[str] = set()
    for key, variants in payload.items():
        assets.add(_safe_asset_path(key))
        if not isinstance(variants, list):
            raise ReleaseError(f"{path.name} entry has no variants: {key}")
        for variant in variants:
            if not isinstance(variant, str):
                raise ReleaseError(f"{path.name} entry has an invalid variant: {key}")
            assets.add(_safe_asset_path(variant))
    return assets


def _safe_asset_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ReleaseError("asset manifest contains an unsafe path")
    if value.startswith("/") or ":" in value.split("/", 1)[0]:
        raise ReleaseError(f"asset manifest contains an absolute path: {value}")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ReleaseError(f"asset manifest contains an unsafe path: {value}")
    return "/".join(parts)


def _resolve_config_uri(base: Path, value: str) -> Path:
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return Path(os.path.abspath(value))
    parsed = urlsplit(value)
    if parsed.scheme == "file":
        path = url2pathname(unquote(parsed.path))
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path = f"//{parsed.netloc}{path}"
        return Path(os.path.abspath(path))
    if parsed.scheme:
        raise ReleaseError(f"unsupported package root URI scheme: {parsed.scheme}")
    if os.path.isabs(value):
        return Path(os.path.abspath(value))
    return Path(os.path.abspath(base / value))


def _is_unc_path(path: Path) -> bool:
    text = str(path)
    return text.startswith(("\\\\", "//"))


def _home_directory() -> Path:
    return Path.home()


def _broad_source_roots() -> list[Path]:
    values = [
        _home_directory(),
        Path(_home_directory().anchor),
    ]
    for name in (
        "SystemDrive",
        "USERPROFILE",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramData",
        "PUBLIC",
        "TEMP",
        "TMP",
        "windir",
        "SystemRoot",
    ):
        value = os.environ.get(name)
        if value:
            candidate = value + os.sep if name == "SystemDrive" else value
            values.append(Path(os.path.abspath(candidate)))
    return values


def _checked_source_root(root: Path, *, label: str, require_dir: bool) -> Path:
    absolute = Path(os.path.abspath(root))
    if _is_unc_path(absolute) or absolute == Path(absolute.anchor):
        raise ReleaseError(f"{label} is an unsafe shared or filesystem root")
    if any(part.casefold() in SOURCE_ROOT_SENSITIVE_NAMES for part in absolute.parts[1:]):
        raise ReleaseError(f"{label} is inside a sensitive shared location")
    for broad in _broad_source_roots():
        if absolute == broad or absolute in broad.parents:
            raise ReleaseError(f"{label} is too broad to be an asset source")
    if require_dir and not absolute.is_dir():
        raise ReleaseError(f"{label} is not a directory")
    return absolute


def _pub_cache_roots() -> list[Path]:
    roots = []
    configured = os.environ.get("PUB_CACHE")
    if configured:
        roots.append(_checked_source_root(Path(configured), label="PUB_CACHE", require_dir=True))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidate = Path(local) / "Pub" / "Cache"
        if candidate.is_dir():
            roots.append(
                _checked_source_root(candidate, label="the default Pub cache", require_dir=True)
            )
    home = _home_directory()
    if str(home):
        candidate = home / ".pub-cache"
        if candidate.is_dir():
            roots.append(
                _checked_source_root(candidate, label="the home Pub cache", require_dir=True)
            )
    unique = []
    seen = set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _allowed_source_roots(
    app: Path, flutter_root: Path | None, extra_roots: tuple[Path, ...]
) -> list[Path]:
    roots = [
        _checked_source_root(Path(app), label="the app root", require_dir=True),
        *(
            _checked_source_root(Path(root), label="--asset-source-root", require_dir=True)
            for root in extra_roots
        ),
        *_pub_cache_roots(),
    ]
    if flutter_root is not None:
        roots.append(
            _checked_source_root(Path(flutter_root), label="the Flutter SDK", require_dir=True)
        )
    unique = []
    seen = set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _package_roots(
    app: Path,
    flutter_root: Path | None,
    *,
    asset_source_roots: tuple[Path, ...] = (),
) -> dict[str, PackageSource]:
    config = Path(app) / ".dart_tool" / "package_config.json"
    if not config.is_file():
        raise ReleaseError(
            "asset closure verification requires .dart_tool/package_config.json; "
            "run 'flutter pub get'"
        )
    try:
        payload = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReleaseError("cannot read .dart_tool/package_config.json") from exc
    packages = payload.get("packages") if isinstance(payload, dict) else None
    if not isinstance(packages, list):
        raise ReleaseError("package_config.json has no packages array")
    allowed = _allowed_source_roots(Path(app), flutter_root, asset_source_roots)
    roots: dict[str, PackageSource] = {}
    for package in packages:
        if not isinstance(package, dict):
            raise ReleaseError("package_config.json contains an invalid package")
        name = package.get("name")
        root_uri = package.get("rootUri")
        package_uri_value = package.get("packageUri", "lib/")
        if (
            not isinstance(name, str)
            or not isinstance(root_uri, str)
            or not isinstance(package_uri_value, str)
        ):
            raise ReleaseError("package_config.json package has no name/rootUri/packageUri")
        root = _resolve_config_uri(config.parent, root_uri)
        if _is_unc_path(root) or not any(_is_within(root, base) for base in allowed):
            raise ReleaseError(f"package source root is outside allowed sources: {name}")
        _assert_no_link_ancestors(root)
        if not root.is_dir():
            raise ReleaseError(f"package root is missing for {name}")
        package_uri = _resolve_config_uri(root, package_uri_value)
        if not _is_within(package_uri, root):
            raise ReleaseError(f"packageUri escapes its package root: {name}")
        _assert_no_link_ancestors(package_uri)
        roots[name] = PackageSource(name=name, root=root, package_uri=package_uri)
    return roots


def _materialicons_source(flutter_root: Path) -> Path:
    base = Path(flutter_root) / "bin" / "cache" / "artifacts" / "material_fonts"
    _assert_no_link_ancestors(base)
    if not base.is_dir() or _is_link_like(base):
        raise ReleaseError("Flutter SDK material font directory is missing")
    matches = [
        entry
        for entry in base.iterdir()
        if entry.name.casefold() == MATERIAL_ICONS_SOURCE_NAME and entry.is_file()
    ]
    if len(matches) != 1:
        raise ReleaseError("Flutter SDK MaterialIcons font is missing or ambiguous")
    source = matches[0]
    _assert_no_link_ancestors(source)
    if _is_link_like(source):
        raise ReleaseError("Flutter SDK MaterialIcons font is a link")
    return source


def _asset_source(
    asset: str,
    app: Path,
    packages: dict[str, PackageSource],
    flutter_root: Path | None,
) -> Path:
    if asset == MATERIAL_ICONS_ASSET:
        if flutter_root is None:
            raise ReleaseError(
                "cannot bind MaterialIcons to the Flutter SDK; pass --flutter or build with it"
            )
        return _materialicons_source(Path(flutter_root))
    if asset.startswith("packages/"):
        parts = asset.split("/")
        if len(parts) < 3 or parts[1] not in packages:
            raise ReleaseError(f"asset has no declared package source: {asset}")
        package = packages[parts[1]]
        for base in (package.root, package.package_uri):
            candidate = base.joinpath(*parts[2:])
            _assert_no_link_ancestors(candidate)
            if candidate.is_file() and not _is_link_like(candidate):
                return candidate
        raise ReleaseError(f"asset has no declared package source: {asset}")
    candidate = Path(app).joinpath(*asset.split("/"))
    _assert_no_link_ancestors(candidate)
    return candidate


def _compile_shader(argv: list[str], cwd: Path):
    return subprocess.run(
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=SHADER_COMPILE_TIMEOUT_SECONDS,
    )


def _validate_trusted_shaders(
    directory: Path,
    flutter_root: Path | None,
    *,
    compile_shader=None,
) -> set[str]:
    present = {name for name in TRUSTED_SDK_SHADERS if (directory / name).is_file()}
    if not present:
        return set()
    if present != TRUSTED_SDK_SHADERS:
        raise ReleaseError(
            "Flutter SDK material shader closure is incomplete: "
            + ", ".join(sorted(TRUSTED_SDK_SHADERS))
        )
    if flutter_root is None:
        raise ReleaseError(
            "cannot verify Flutter SDK material shaders; pass --flutter or build with it"
        )
    root = Path(flutter_root)
    tool = root.joinpath(*IMPELLERC_RELATIVE)
    _assert_no_link_ancestors(tool)
    if not tool.is_file() or _is_link_like(tool):
        raise ReleaseError(
            "Flutter SDK shader compiler is missing; run 'flutter doctor' once "
            "with the selected --flutter SDK"
        )
    shader_lib = tool.parent / SHADER_LIB_DIRNAME
    _assert_no_link_ancestors(shader_lib)
    if not shader_lib.is_dir() or _is_link_like(shader_lib):
        raise ReleaseError("Flutter SDK shader library directory is missing")
    source_dir = root.joinpath(*MATERIAL_SHADER_SOURCE_DIR)
    _assert_no_link_ancestors(source_dir)
    if not source_dir.is_dir() or _is_link_like(source_dir):
        raise ReleaseError("Flutter SDK material shader directory is missing")
    compiler = compile_shader or _compile_shader
    temporary = tempfile.mkdtemp(prefix="crabit-shaders-")
    try:
        output_dir = Path(temporary) / "shaders"
        output_dir.mkdir()
        for name in sorted(present):
            filename = name.split("/")[-1]
            source = source_dir / filename
            _assert_no_link_ancestors(source)
            if not source.is_file() or _is_link_like(source):
                raise ReleaseError(f"Flutter SDK material shader source is missing: {name}")
            bundled = Path(directory) / name
            try:
                if bundled.stat().st_size > SHADER_INPUT_LIMIT:
                    raise ReleaseError(f"material shader is oversized: {name}")
            except OSError as exc:
                raise ReleaseError(f"cannot inspect material shader: {name}") from exc
            output = output_dir / filename
            spirv = Path(str(output) + ".spirv")
            argv = [
                str(tool),
                "--sksl",
                "--runtime-stage-gles",
                "--runtime-stage-gles3",
                "--runtime-stage-vulkan",
                "--iplr",
                f"--sl={output}",
                f"--spirv={spirv}",
                f"--input={source}",
                "--input-type=frag",
                f"--include={source_dir}",
                f"--include={shader_lib}",
            ]
            try:
                result = compiler(argv, Path(temporary))
            except subprocess.TimeoutExpired:
                raise ReleaseError(f"Flutter SDK shader compilation timed out: {name}") from None
            except OSError:
                raise ReleaseError(f"Flutter SDK shader compiler could not start: {name}") from None
            if getattr(result, "returncode", 1) != 0:
                raise ReleaseError(f"Flutter SDK shader compilation failed: {name}")
            if not output.is_file() or _is_link_like(output):
                raise ReleaseError(f"Flutter SDK shader compiler produced no output: {name}")
            try:
                if output.stat().st_size > SHADER_OUTPUT_LIMIT:
                    raise ReleaseError(f"compiled material shader is oversized: {name}")
                if output.read_bytes() != bundled.read_bytes():
                    raise ReleaseError(
                        "material shader bytes do not match the selected Flutter SDK: " + name
                    )
            except OSError as exc:
                raise ReleaseError(f"cannot compare material shader: {name}") from exc
    finally:
        try:
            shutil.rmtree(temporary, ignore_errors=True)
        except OSError:
            pass
    return present


def _validate_root_native_assets(directory: Path) -> bool:
    root = Path(directory) / WINDOWS_ROOT_NATIVE_MANIFEST
    asset = Path(directory) / WINDOWS_ASSET_ROOT / "NativeAssetsManifest.json"
    if os.path.lexists(root):
        if not root.is_file() or _is_link_like(root):
            raise ReleaseError("root native_assets.json is not a plain file")
        if not asset.is_file():
            raise ReleaseError(
                "root native_assets.json has no flutter_assets/NativeAssetsManifest.json"
            )
        if root.read_bytes() != asset.read_bytes():
            raise ReleaseError(
                "root native_assets.json differs from flutter_assets/NativeAssetsManifest.json"
            )
        return True
    if asset.is_file():
        assets = _read_native_assets_manifest(asset)
        if any(entries for entries in assets.values()):
            raise ReleaseError(
                "flutter_assets/NativeAssetsManifest.json has no matching root native_assets.json"
            )
    return False


def _read_native_assets_manifest(path: Path) -> dict[str, object]:
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            raise ReleaseError("NativeAssetsManifest.json is oversized")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReleaseError("cannot read NativeAssetsManifest.json") from exc
    if not isinstance(payload, dict) or set(payload) != {"format-version", "native-assets"}:
        raise ReleaseError("NativeAssetsManifest.json has an unexpected structure")
    version = payload["format-version"]
    if (
        not isinstance(version, list)
        or len(version) != 3
        or not all(type(part) is int for part in version)
        or version[0] != 1
    ):
        raise ReleaseError("NativeAssetsManifest.json has an unsupported format version")
    assets = payload["native-assets"]
    if not isinstance(assets, dict):
        raise ReleaseError("NativeAssetsManifest.json native-assets must be an object")
    return assets


def _validate_native_assets_manifest(path: Path, app: Path, packages: dict[str, Path]) -> None:
    assets = _read_native_assets_manifest(path)
    roots = [Path(app), *(package.root for package in packages.values())]
    for target, entries in assets.items():
        if target not in NATIVE_ASSETS_TARGETS or not isinstance(entries, dict):
            raise ReleaseError(f"NativeAssetsManifest.json has an unsupported target: {target}")
        for asset_id, locations in entries.items():
            if (
                not isinstance(asset_id, str)
                or not asset_id
                or len(asset_id) > 512
                or any(ord(ch) < 0x20 for ch in asset_id)
                or not isinstance(locations, list)
            ):
                raise ReleaseError("NativeAssetsManifest.json has an invalid asset entry")
            for location in locations:
                if not isinstance(location, str) or not location:
                    raise ReleaseError("NativeAssetsManifest.json has an invalid asset path")
                if not (
                    location.startswith(("file:", "/")) or re.match(r"^[A-Za-z]:[\\/]", location)
                ):
                    raise ReleaseError("NativeAssetsManifest.json asset paths must be absolute")
                resolved = _resolve_config_uri(path.parent, location)
                if not any(_is_within(resolved, root) for root in roots):
                    raise ReleaseError(
                        f"NativeAssetsManifest.json path is outside declared sources: {location}"
                    )
                if not resolved.is_file():
                    raise ReleaseError(f"NativeAssetsManifest.json path does not exist: {location}")
    if any(entries for entries in assets.values()):
        raise ReleaseError(
            "non-empty native assets are not supported by the local release packager"
        )


def _is_within(path: Path, root: Path) -> bool:
    try:
        Path(os.path.abspath(path)).relative_to(Path(os.path.abspath(root)))
        return True
    except ValueError:
        return False


def _verify_asset_closure(
    directory: Path,
    app: Path,
    flutter_root: Path | None,
    *,
    asset_source_roots: tuple[Path, ...] = (),
) -> set[str]:
    if not directory.is_dir() or _is_link_like(directory):
        raise ReleaseError(f"Flutter asset directory is missing: {directory}")
    actual = {path.relative_to(directory).as_posix() for path in _walk_regular_files(directory)}
    for relative in sorted(actual):
        kind = sensitive_path_kind(relative)
        if kind:
            raise ReleaseError(f"sensitive {kind} path is not distributable: {relative}")

    manifest_sets: list[set[str]] = []
    bin_path = directory / "AssetManifest.bin"
    if bin_path.is_file():
        manifest_sets.append(_manifest_assets_from_bin(bin_path))
    json_path = directory / "AssetManifest.json"
    if json_path.is_file():
        manifest_sets.append(_manifest_assets_from_json(json_path))
    bin_json_path = directory / "AssetManifest.bin.json"
    if bin_json_path.is_file():
        manifest_sets.append(_manifest_assets_from_json(bin_json_path))
    if not manifest_sets:
        raise ReleaseError("Flutter asset closure has no AssetManifest")
    if any(values != manifest_sets[0] for values in manifest_sets[1:]):
        raise ReleaseError("Flutter asset manifests disagree")

    font_assets: set[str] = set()
    font_path = directory / "FontManifest.json"
    if font_path.is_file():
        try:
            fonts = json.loads(font_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ReleaseError("cannot read FontManifest.json") from exc
        if not isinstance(fonts, list):
            raise ReleaseError("FontManifest.json must contain a list")
        for family in fonts:
            if not isinstance(family, dict) or not isinstance(family.get("fonts"), list):
                raise ReleaseError("FontManifest.json contains an invalid family")
            for font in family["fonts"]:
                if not isinstance(font, dict) or not isinstance(font.get("asset"), str):
                    raise ReleaseError("FontManifest.json contains an invalid font")
                font_assets.add(_safe_asset_path(font["asset"]))

    native_path = directory / "NativeAssetsManifest.json"
    packages = _package_roots(
        Path(app),
        flutter_root,
        asset_source_roots=asset_source_roots,
    )
    if native_path.is_file():
        _validate_native_assets_manifest(native_path, Path(app), packages)
    trusted_shaders = _validate_trusted_shaders(directory, flutter_root)

    declared = manifest_sets[0] | font_assets
    allowed_generated = WINDOWS_MANIFEST_FILES | trusted_shaders
    missing = sorted(declared - actual)
    extra = sorted(actual - declared - allowed_generated)
    if missing:
        raise ReleaseError(
            "Flutter asset closure is missing declared files: " + ", ".join(missing[:5])
        )
    if extra:
        raise ReleaseError("Flutter asset is not in the generated closure: " + ", ".join(extra[:5]))

    for asset in sorted(declared):
        source = _asset_source(asset, Path(app), packages, flutter_root)
        if not source.is_file() or _is_link_like(source):
            raise ReleaseError(f"asset has no verifiable source: {asset}")
        bundled = directory.joinpath(*asset.split("/"))
        if asset == MATERIAL_ICONS_ASSET:
            try:
                if bundled.stat().st_size > MATERIAL_ICONS_LIMIT:
                    raise ReleaseError("MaterialIcons font is oversized")
            except OSError as exc:
                raise ReleaseError("cannot inspect MaterialIcons font") from exc
            if _digest_file(source) != _digest_file(bundled):
                raise ReleaseError(
                    "MaterialIcons does not match the selected Flutter SDK font; "
                    "tree-shaken fonts are not supported"
                )
        elif _digest_file(source) != _digest_file(bundled):
            raise ReleaseError(f"asset bytes do not match its declared source: {asset}")
    return actual


def _walk_regular_files(directory: Path) -> list[Path]:
    _assert_no_link_ancestors(directory)
    if not directory.is_dir() or _is_link_like(directory):
        raise ReleaseError(f"Windows release folder is not a plain directory: {directory}")
    files: list[Path] = []
    stack = [directory]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            raise ReleaseError(
                f"cannot list Windows release folder: {exc.strerror or 'error'}"
            ) from exc
        for entry in entries:
            path = Path(entry.path)
            relative = path.relative_to(directory).as_posix()
            if _is_link_like(path):
                raise ReleaseError(f"symlink or reparse entry is not distributable: {relative}")
            if entry.is_dir(follow_symlinks=False):
                stack.append(path)
            elif entry.is_file(follow_symlinks=False):
                files.append(path)
            else:
                raise ReleaseError(f"unsupported file type in Windows release: {relative}")
    return files


def _validate_existing_version_json(directory: Path, name: str, code: int) -> None:
    path = directory / "version.json"
    if not path.exists():
        return
    if _is_link_like(path) or not path.is_file():
        raise ReleaseError("existing version.json is not a plain file")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReleaseError("existing version.json is unreadable; refusing to overwrite") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("versionName") != name
        or payload.get("versionCode") != code
    ):
        raise ReleaseError(
            "existing version.json does not match the requested version; refusing to overwrite"
        )


def collect_windows_release_files(
    directory: Path,
    layout: WindowsLayout,
    *,
    name: str,
    code: int,
    app: Path,
    flutter_root: Path | None = None,
    explicit_files: dict[str, str] | None = None,
    asset_source_roots: tuple[Path, ...] = (),
) -> list[tuple[Path, str]]:
    explicit = explicit_files or {}
    unreviewed = sorted(set(explicit) - set(layout.reviewed_bundled_dlls))
    if unreviewed:
        raise ReleaseError(
            "Windows layout manifest names a DLL without a reviewed bundle source: "
            + ", ".join(unreviewed[:5])
        )
    _validate_existing_version_json(directory, name, code)
    asset_closure = _verify_asset_closure(
        Path(directory) / WINDOWS_ASSET_ROOT,
        Path(app),
        flutter_root,
        asset_source_roots=asset_source_roots,
    )
    root_native = _validate_root_native_assets(Path(directory))
    found: dict[str, Path] = {}
    for path in _walk_regular_files(directory):
        relative = path.relative_to(directory).as_posix()
        if relative == "version.json":
            continue
        kind = sensitive_path_kind(relative)
        if kind:
            raise ReleaseError(f"sensitive {kind} path is not distributable: {relative}")
        asset_prefix = WINDOWS_ASSET_ROOT + "/"
        asset = relative[len(asset_prefix) :] if relative.startswith(asset_prefix) else None
        allowed = (
            relative == layout.main_exe
            or relative in layout.extra_binaries
            or relative in layout.plugin_dlls
            or relative in layout.runtime_dlls
            or relative in WINDOWS_REQUIRED_DATA
            or (relative == WINDOWS_ROOT_NATIVE_MANIFEST and root_native)
            or asset in asset_closure
            or relative in explicit
        )
        if not allowed:
            raise ReleaseError(f"file is not in the reviewed Windows layout: {relative}")
        if relative in explicit and _digest_file(path) != explicit[relative]:
            raise ReleaseError(f"Windows layout manifest SHA256 mismatch: {relative}")
        found[relative] = path
    required = {
        layout.main_exe,
        FLUTTER_RUNTIME_DLL,
        *WINDOWS_REQUIRED_DATA,
        *layout.plugin_dlls,
        *layout.extra_binaries,
        *explicit,
    }
    missing = sorted(required - found.keys())
    if missing:
        raise ReleaseError("Windows release is missing required files: " + ", ".join(missing))
    if not any(key.startswith(WINDOWS_ASSET_ROOT + "/") for key in found):
        raise ReleaseError(f"Windows release has no {WINDOWS_ASSET_ROOT} asset closure")
    return [(found[key], key) for key in sorted(found)]


def _numeric_version(name: str) -> tuple[int, int, int]:
    parts = name.split("-", 1)[0].split(".")
    return int(parts[0]), int(parts[1]), int(parts[2])


def _version_tuple(value, label: str) -> tuple[int, int, int, int]:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(isinstance(item, int) and 0 <= item <= 65535 for item in value)
    ):
        raise ReleaseError(f"PE {label} is not a four-part numeric version")
    return tuple(value)  # type: ignore[return-value]


def verify_windows_version(info: dict, name: str, code: int) -> None:
    if not isinstance(info, dict):
        raise ReleaseError("PE version reader returned no metadata")
    expected_text = f"{name}+{code}"
    major, minor, patch = _numeric_version(name)
    expected_raw = (major, minor, patch, code)
    product = info.get("ProductVersion")
    file_version = info.get("FileVersion")
    dotted = f"{major}.{minor}.{patch}.{code}"
    if product != expected_text:
        raise ReleaseError(
            f"PE ProductVersion {product!r} does not match requested {expected_text!r}"
        )
    if file_version not in {expected_text, dotted}:
        raise ReleaseError(
            f"PE FileVersion {file_version!r} does not match requested {expected_text!r}"
        )
    if _version_tuple(info.get("ProductVersionRaw"), "ProductVersionRaw") != expected_raw:
        raise ReleaseError("PE ProductVersionRaw does not match the requested version")
    if _version_tuple(info.get("FileVersionRaw"), "FileVersionRaw") != expected_raw:
        raise ReleaseError("PE FileVersionRaw does not match the requested version")


def _sdk_roots(sdk_roots=None) -> list[Path]:
    if sdk_roots is not None:
        return [Path(root) for root in sdk_roots]
    roots = []
    for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_SDK"):
        value = os.environ.get(variable)
        if value:
            roots.append(Path(value))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Android" / "Sdk")
    roots.append(Path.home() / "Android" / "Sdk")
    roots.append(Path.home() / "Library" / "Android" / "sdk")
    unique = []
    seen = set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _build_tools_key(name: str) -> tuple[int, ...]:
    lowered = name.casefold()
    base = re.split(r"[-+]", lowered, maxsplit=1)[0]
    numbers = tuple(int(part) for part in re.findall(r"[0-9]+", base))
    stable = 0 if re.search(r"(alpha|beta|rc|pre|dev)", lowered) else 1
    return (*numbers, stable)


def find_android_aapt(sdk_roots=None) -> Path | None:
    candidates: list[Path] = []
    for root in _sdk_roots(sdk_roots):
        build_tools = root / "build-tools"
        if not build_tools.is_dir():
            continue
        try:
            versions = sorted(
                (entry for entry in build_tools.iterdir() if entry.is_dir()),
                key=lambda entry: _build_tools_key(entry.name),
                reverse=True,
            )
        except OSError:
            continue
        for version in versions:
            for filename in ("aapt2.exe", "aapt2", "aapt.exe", "aapt"):
                candidate = version / filename
                if candidate.is_file():
                    candidates.append(candidate)
    return candidates[0] if candidates else None


def read_android_apk_version(apk: Path, *, aapt: Path | None = None, run=subprocess.run):
    apk = Path(apk)
    _assert_no_link_ancestors(apk)
    if not apk.is_file() or _is_link_like(apk):
        raise ReleaseError(f"Android APK is not a plain file: {apk}")
    tool = Path(aapt) if aapt is not None else find_android_aapt()
    if tool is None or not Path(tool).is_file():
        raise ReleaseError(
            "Android version verification needs aapt2/aapt from a controlled Android SDK; "
            "set ANDROID_HOME/ANDROID_SDK_ROOT or install build-tools"
        )
    _assert_no_link_ancestors(tool)
    if _is_link_like(tool):
        raise ReleaseError("aapt must not be a symlink or reparse path")
    try:
        result = run(
            [str(tool), "dump", "badging", str(apk)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReleaseError("could not run aapt to read APK metadata") from exc
    if result.returncode:
        raise ReleaseError("aapt failed to read APK metadata")
    package_line = next(
        (line for line in (result.stdout or "").splitlines() if line.startswith("package:")),
        None,
    )
    if package_line is None:
        raise ReleaseError("APK metadata has no package line")
    name_match = re.search(r"versionName=['\"]([^'\"]+)['\"]", package_line)
    code_match = re.search(r"versionCode=['\"]?([0-9]+)", package_line)
    if not name_match or not code_match:
        raise ReleaseError("APK metadata has no versionName/versionCode")
    return name_match.group(1), int(code_match.group(1))


def read_windows_exe_version(exe: Path, *, powershell: Path | None = None, run=subprocess.run):
    if os.name != "nt":
        raise ReleaseError("Windows PE version verification requires Windows")
    exe = Path(exe)
    if not exe.is_file() or _is_link_like(exe):
        raise ReleaseError(f"Windows executable is not a plain file: {exe}")
    shell = Path(powershell) if powershell is not None else None
    if shell is None:
        found = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        shell = Path(found) if found else None
    if shell is None or not shell.is_file():
        raise ReleaseError("Windows PE version verification requires PowerShell")
    environment = os.environ.copy()
    environment[PE_PATH_ENV] = str(exe)
    try:
        result = run(
            [
                str(shell),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                PE_VERSION_SCRIPT,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReleaseError("could not run the Windows PE version reader") from exc
    if result.returncode:
        raise ReleaseError("Windows PE version reader failed")
    try:
        payload = json.loads(result.stdout or "")
    except json.JSONDecodeError as exc:
        raise ReleaseError("Windows PE version reader returned invalid metadata") from exc
    if not isinstance(payload, dict):
        raise ReleaseError("Windows PE version reader returned invalid metadata")
    return payload


def write_windows_version(directory: Path, name: str, code: int) -> None:
    payload = {"versionName": name, "versionCode": code}
    (Path(directory) / "version.json").write_text(
        json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _resolve_flutter_executable(executable: str) -> Path:
    candidate = Path(executable)
    if candidate.is_file():
        path = candidate
    else:
        found = shutil.which(str(executable))
        if not found:
            raise ReleaseError("Flutter executable not found; pass --flutter")
        path = Path(found)
    _assert_no_link_ancestors(path)
    if _is_link_like(path):
        raise ReleaseError("Flutter launcher must not be a symlink or reparse path")
    return path


def _resolve_flutter_root(executable: str) -> Path:
    launcher = _resolve_flutter_executable(executable)
    if launcher.parent.name.casefold() != "bin":
        raise ReleaseError("--flutter must point at the SDK bin/flutter launcher")
    return launcher.parent.parent


def _flutter_argv(executable: str, args: list[str]) -> list[str]:
    root = _resolve_flutter_root(executable)
    names = ("dart.exe",) if os.name == "nt" else ("dart",)
    dart = root / "bin" / "cache" / "dart-sdk" / "bin" / names[0]
    snapshot = root / "bin" / "cache" / "flutter_tools.snapshot"
    packages = root / "packages" / "flutter_tools" / ".dart_tool" / "package_config.json"
    for path in (dart, snapshot, packages):
        _assert_no_link_ancestors(path)
        if not path.is_file() or _is_link_like(path):
            raise ReleaseError(
                "Flutter SDK cache is not bootstrapped; run 'flutter doctor' once "
                "with the selected --flutter SDK"
            )
    return [str(dart), f"--packages={packages}", str(snapshot), *args]


def _command_label(command: list[str]) -> str:
    return Path(command[0]).name if command else "<empty>"


def _redact_text(text: str) -> str:
    text = SET_COOKIE_PATTERN.sub(lambda match: match.group(1) + "<redacted>", text)
    text = URL_PATTERN.sub("<redacted-url>", text)
    text = AUTH_HEADER_PATTERN.sub(lambda match: match.group(1) + "<redacted>", text)
    return SECRET_ASSIGNMENT_PATTERN.sub(lambda match: match.group(1) + "=<redacted>", text)


def _write_safely(text: str, target) -> bool:
    try:
        print(text, end="", file=target, flush=True)
        return True
    except UnicodeEncodeError:
        encoding = getattr(target, "encoding", None) or "utf-8"
        try:
            replacement = text.encode(encoding, "replace").decode(encoding, "replace")
            print(replacement, end="", file=target, flush=True)
            return True
        except (OSError, UnicodeError, ValueError):
            return False
    except (OSError, ValueError):
        return False


def _pump_output(stream, target, errors) -> None:
    try:
        for line in stream:
            if not _write_safely(_redact_text(line), target):
                errors.append("OutputRelayError")
                break
    except Exception:
        errors.append("StreamError")
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _stop_process(process):
    pid = getattr(process, "pid", None)
    running = getattr(process, "poll", lambda: None)() is None
    if os.name == "nt" and pid and running:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=CHILD_WAIT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    for action in (process.terminate, process.kill):
        try:
            action()
        except OSError:
            pass
        try:
            return process.wait(timeout=CHILD_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            continue
    try:
        return process.wait(timeout=CHILD_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        return None


def run(args, *, cwd=APP):
    command = [str(part) for part in args]
    print("+", _command_label(command), "(arguments redacted)")
    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise ReleaseError(
            f"cannot start {_command_label(command)}: {exc.strerror or 'error'}"
        ) from exc
    errors: list[str] = []
    threads = [
        threading.Thread(
            target=_pump_output, args=(process.stdout, sys.stdout, errors), daemon=True
        ),
        threading.Thread(
            target=_pump_output, args=(process.stderr, sys.stderr, errors), daemon=True
        ),
    ]
    for thread in threads:
        thread.start()
    stopped = False
    while True:
        try:
            returncode = process.wait(timeout=CHILD_POLL_SECONDS)
            break
        except subprocess.TimeoutExpired:
            if not errors:
                continue
            returncode = _stop_process(process)
            stopped = True
            break
    relay_failed = False
    for thread in threads:
        thread.join(timeout=PUMP_JOIN_SECONDS)
    if any(thread.is_alive() for thread in threads):
        relay_failed = True
        _stop_process(process)
        for thread in threads:
            thread.join(timeout=PUMP_JOIN_SECONDS)
    if any(thread.is_alive() for thread in threads):
        relay_failed = True
    if stopped and returncode is None:
        raise ReleaseError("could not safely stop or relay child output")
    if relay_failed or errors:
        raise ReleaseError("could not safely relay child output")
    if returncode:
        raise ReleaseError(f"{_command_label(command)} failed with exit code {returncode}")


def digest(path):
    return _digest_file(Path(path))


def asset_url(base, filename):
    return f"{base.rstrip('/')}/{filename}" if base else filename


def _validate_url_option(value: str | None, label: str) -> None:
    if value is None or value == "":
        return
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ReleaseError(f"{label} contains control characters")
    if BAD_PERCENT_PATTERN.search(value):
        raise ReleaseError(f"{label} contains invalid percent encoding")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ReleaseError(f"{label} has an invalid host or port") from exc
    if parsed.scheme not in ("http", "https"):
        raise ReleaseError(f"{label} must use http or https")
    if not host:
        raise ReleaseError(f"{label} must include a host")
    if port is not None and not 1 <= port <= 65535:
        raise ReleaseError(f"{label} has an invalid port")
    if parsed.username is not None or parsed.password is not None:
        raise ReleaseError(f"{label} must not contain credentials")
    if parsed.query:
        raise ReleaseError(f"{label} must not contain a query")
    if parsed.fragment:
        raise ReleaseError(f"{label} must not contain a fragment")


def _validate_output(out: Path, *, app: Path, windows_release: Path) -> None:
    out = Path(os.path.abspath(out))
    app = Path(os.path.abspath(app))
    release = Path(os.path.abspath(windows_release))
    if out == out.anchor or out == app:
        raise ReleaseError(f"output directory is unsafe: {out}")
    if os.path.lexists(out) and _is_link_like(out):
        raise ReleaseError(f"output directory cannot be a symlink or reparse point: {out}")
    if out in app.parents or out in release.parents:
        raise ReleaseError(f"output directory would contain source/build inputs: {out}")
    if out == release or release in out.parents or out in release.parents:
        raise ReleaseError(f"output directory overlaps the Windows release input: {out}")
    try:
        out.relative_to(app / "build")
    except ValueError:
        if out in (app, *app.parents) or app in out.parents:
            raise ReleaseError(
                f"output directory is inside the app source but outside build/: {out}"
            )
    _assert_no_link_ancestors(out.parent)


def _prepare_staging(out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    _assert_no_link_ancestors(out.parent)
    if os.path.lexists(out):
        if _is_link_like(out) or not out.is_dir():
            raise ReleaseError(f"output path exists and is not a plain directory: {out}")
        if any(out.iterdir()):
            raise ReleaseError(f"output directory already has content; remove it explicitly: {out}")
        out.rmdir()
    return Path(tempfile.mkdtemp(prefix=f".{out.name}.staging-", dir=str(out.parent)))


def _zip_directory(directory: Path, destination: Path, expected: set[str]) -> None:
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in sorted(expected):
            archive.write(directory / relative, relative)
    with zipfile.ZipFile(destination, "r") as archive:
        if set(archive.namelist()) != expected or archive.testzip() is not None:
            raise ReleaseError("packaged Windows ZIP does not match the verified file set")


def release(
    options: ReleaseOptions,
    *,
    app=APP,
    pubspec=PUBSPEC,
    android_apk=ANDROID_APK,
    windows_release=WINDOWS_RELEASE,
    run_command=run,
    android_version_reader=read_android_apk_version,
    windows_version_reader=read_windows_exe_version,
    flutter_root=None,
) -> dict:
    _validate_url_option(options.manifest_url, "--manifest-url")
    _validate_url_option(options.base_url, "--base-url")
    if options.version:
        name, code = parse_version(options.version)
    else:
        name, code = pubspec_version(pubspec)
    if options.out:
        out = Path(options.out)
    else:
        out = Path(app) / "build" / "app-release" / f"{name}+{code}"
    out = Path(os.path.abspath(out))
    _validate_output(out, app=Path(app), windows_release=Path(windows_release))
    if os.path.lexists(out):
        if _is_link_like(out) or not out.is_dir():
            raise ReleaseError(f"output path exists and is not a plain directory: {out}")
        if any(out.iterdir()):
            raise ReleaseError(f"output directory already has content; remove it explicitly: {out}")
    if options.manifest_url is None:
        print(
            "warning: --manifest-url was not set; the built app will not check "
            "for updates until it is built with one",
            file=sys.stderr,
        )

    defines = [
        f"--dart-define=CRABIT_APP_VERSION_NAME={name}",
        f"--dart-define=CRABIT_APP_VERSION_CODE={code}",
    ]
    if options.manifest_url:
        defines.append(f"--dart-define=CRABIT_APP_UPDATE_URL={options.manifest_url}")
    if options.allow_http:
        defines.append("--dart-define=CRABIT_APP_UPDATE_ALLOW_HTTP=true")

    if options.platform in ("android", "both") and not options.no_build:
        run_command(
            _flutter_argv(
                options.flutter,
                [
                    "build",
                    "apk",
                    "--release",
                    f"--build-name={name}",
                    f"--build-number={code}",
                    *defines,
                ],
            )
        )
    if options.platform in ("windows", "both") and not options.no_build:
        run_command(
            _flutter_argv(
                options.flutter,
                [
                    "build",
                    "windows",
                    "--release",
                    "-t",
                    options.target,
                    f"--build-name={name}",
                    f"--build-number={code}",
                    *defines,
                ],
            )
        )

    android_source = None
    if options.platform in ("android", "both"):
        android_source = Path(android_apk)
        actual_name, actual_code = android_version_reader(android_source)
        if (actual_name, actual_code) != (name, code):
            raise ReleaseError(
                "APK version metadata does not match the requested version: "
                f"requested {name}+{code}, APK {actual_name}+{actual_code}"
            )

    windows_layout = None
    windows_files: list[tuple[Path, str]] = []
    if options.platform in ("windows", "both"):
        windows_layout = read_windows_layout(app)
        main_exe = Path(windows_release) / windows_layout.main_exe
        info = windows_version_reader(main_exe)
        verify_windows_version(info, name, code)
        explicit = {}
        if options.windows_layout_manifest is not None:
            explicit = _load_layout_manifest(options.windows_layout_manifest, windows_layout)
            print(
                "note: --windows-layout-manifest entries are manual SHA256 "
                "declarations, not build provenance",
                file=sys.stderr,
            )
        if options.asset_source_roots:
            print(
                "note: additional asset source roots are caller-declared and "
                "are not build provenance",
                file=sys.stderr,
            )
        if flutter_root is None:
            try:
                flutter_root = _resolve_flutter_root(options.flutter)
            except ReleaseError:
                flutter_root = None
        windows_files = collect_windows_release_files(
            Path(windows_release),
            windows_layout,
            name=name,
            code=code,
            app=Path(app),
            flutter_root=Path(flutter_root) if flutter_root is not None else None,
            explicit_files=explicit,
            asset_source_roots=options.asset_source_roots,
        )

    stage = _prepare_staging(out)
    android_out = None
    windows_out = None
    try:
        if android_source is not None:
            android_out = stage / f"crabit-android-{name}.apk"
            shutil.copy2(android_source, android_out)

        if windows_layout is not None:
            for source, relative in windows_files:
                destination = stage / Path(*PurePosixPath(relative).parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
            write_windows_version(stage, name, code)
            expected = {relative for _, relative in windows_files} | {"version.json"}
            windows_out = stage / f"crabit-windows-{name}.zip"
            _zip_directory(stage, windows_out, expected)

        manifest = {
            "schema": 1,
            "versionCode": code,
            "versionName": name,
            "notes": options.notes,
        }
        if android_out is not None:
            manifest["android"] = {
                "url": asset_url(options.base_url, android_out.name),
                "sha256": digest(android_out),
                "size": android_out.stat().st_size,
                "kind": "apk",
            }
        if windows_out is not None:
            manifest["windows"] = {
                "url": asset_url(options.base_url, windows_out.name),
                "sha256": digest(windows_out),
                "size": windows_out.stat().st_size,
                "kind": "zip",
            }
        manifest_path = stage / "app-update.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(stage, out)
    except Exception as exc:
        try:
            shutil.rmtree(stage)
        except OSError as cleanup:
            original = _redact_text(str(exc))[:240]
            cleanup_reason = _redact_text(cleanup.strerror or str(cleanup))[:240]
            raise ReleaseError(
                f"release failed ({type(exc).__name__}: {original}); staging cleanup "
                f"is incomplete ({type(cleanup).__name__}: {cleanup_reason}); "
                f"inspect and remove {stage}"
            ) from cleanup
        raise

    manifest_path = out / "app-update.json"
    print()
    print(f"output: {out}")
    for path in (android_out, windows_out):
        if path is not None:
            final = out / path.name
            print(f"  {final.name}  {final.stat().st_size} bytes  {digest(final)}")
    print(f"  {manifest_path.name}")
    print()
    if options.manifest_url is None:
        print("Set --manifest-url to the HTTPS URL where you will host the manifest.")
    else:
        print("manifest: configured (redacted)")
    return manifest


def _options(argv=None) -> ReleaseOptions:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--platform",
        choices=("android", "windows", "both"),
        default="both",
    )
    parser.add_argument("--version", default=None, help="x.y.z+build (default: pubspec)")
    parser.add_argument("--notes", default="", help="release notes shown in the app")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="output folder (default: build/app-release/<version>)",
    )
    parser.add_argument(
        "--manifest-url",
        default=None,
        help="compiled into the app as CRABIT_APP_UPDATE_URL",
    )
    parser.add_argument(
        "--base-url",
        default="",
        help="prefix for artifact URLs; empty writes relative filenames",
    )
    parser.add_argument(
        "--target",
        default="lib/main.dart",
        help="Flutter Windows entry point (default: lib/main.dart)",
    )
    parser.add_argument("--no-build", action="store_true", help="package existing builds")
    parser.add_argument(
        "--allow-http",
        action="store_true",
        help="allow an HTTP manifest/artifact for local-LAN testing",
    )
    parser.add_argument(
        "--flutter",
        default=shutil.which("flutter") or "flutter",
        help="flutter executable",
    )
    parser.add_argument(
        "--windows-layout-manifest",
        type=Path,
        default=None,
        help="manual SHA256 declaration for reviewed plugin bundle DLLs",
    )
    parser.add_argument(
        "--asset-source-root",
        type=Path,
        action="append",
        default=[],
        help="additional reviewed package asset source root (repeatable)",
    )
    args = parser.parse_args(argv)
    return ReleaseOptions(
        platform=args.platform,
        version=args.version,
        notes=args.notes,
        out=args.out,
        manifest_url=args.manifest_url,
        base_url=args.base_url,
        target=args.target,
        no_build=args.no_build,
        allow_http=args.allow_http,
        flutter=args.flutter,
        windows_layout_manifest=args.windows_layout_manifest,
        asset_source_roots=tuple(args.asset_source_root),
    )


def main(argv=None):
    release(_options(argv))


if __name__ == "__main__":
    try:
        main()
    except ReleaseError as exc:
        raise SystemExit(f"app release refused: {exc}")
