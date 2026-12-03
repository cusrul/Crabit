"""Fail-closed tests for the local app release builder."""

import contextlib
import glob
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from tools.build_app_release import (
    ReleaseError,
    ReleaseOptions,
    _load_layout_manifest,
    collect_windows_release_files,
    find_android_aapt,
    parse_version,
    read_android_apk_version,
    read_windows_exe_version,
    read_windows_layout,
    release,
    run,
    sensitive_path_kind,
    verify_windows_version,
)


def _encode_size(value):
    if value < 254:
        return bytes([value])
    if value <= 0xFFFF:
        return b"\xfe" + value.to_bytes(2, "little")
    return b"\xff" + value.to_bytes(4, "little")


def _encode_message(value):
    if value is None:
        return b"\x00"
    if value is True:
        return b"\x01"
    if value is False:
        return b"\x02"
    if isinstance(value, int):
        return b"\x03" + struct.pack("<i", value)
    if isinstance(value, float):
        return b"\x06" + struct.pack("<d", value)
    if isinstance(value, str):
        encoded = value.encode("utf-8")
        return b"\x07" + _encode_size(len(encoded)) + encoded
    if isinstance(value, list):
        return (
            b"\x0c" + _encode_size(len(value)) + b"".join(_encode_message(item) for item in value)
        )
    if isinstance(value, dict):
        encoded = [b"\x0d", _encode_size(len(value))]
        for key, item in value.items():
            encoded.append(_encode_message(key))
            encoded.append(_encode_message(item))
        return b"".join(encoded)
    raise TypeError(type(value))


class AppReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root / "app"
        self.windows = self.app / "windows"
        (self.windows / "flutter").mkdir(parents=True)
        (self.windows / "CMakeLists.txt").write_text(
            "\n".join(
                [
                    "cmake_minimum_required(VERSION 3.14)",
                    'set(BINARY_NAME "crabit_watch_app")',
                    "install(TARGETS ${BINARY_NAME} RUNTIME DESTINATION x)",
                    'add_subdirectory("../native/nanoui_sim" "nanoui_sim")',
                    "install(TARGETS crabit_nanoui_sim RUNTIME DESTINATION x)",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (self.app / "lib").mkdir(parents=True)
        (self.app / "native" / "nanoui_sim").mkdir(parents=True)
        (self.app / "native" / "nanoui_sim" / "CMakeLists.txt").write_text(
            "add_library(crabit_nanoui_sim SHARED simulator.cpp)\n",
            encoding="utf-8",
        )
        (self.windows / "flutter" / "generated_plugins.cmake").write_text(
            "\n".join(
                [
                    "list(APPEND FLUTTER_PLUGIN_LIST",
                    "  flutter_inappwebview_windows",
                    "  webview_all_windows",
                    ")",
                    "list(APPEND FLUTTER_FFI_PLUGIN_LIST",
                    ")",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.pubspec = self.app / "pubspec.yaml"
        self.pubspec.write_text("name: fixture\nversion: 1.2.3+4\n", encoding="utf-8")
        self.release_dir = self.app / "build" / "windows" / "x64" / "runner" / "Release"
        self._release_file("crabit_watch_app.exe", b"MZ main")
        self._release_file("crabit_nanoui_sim.dll", b"MZ sim")
        self._release_file("flutter_windows.dll", b"runtime")
        self._release_file("flutter_inappwebview_windows_plugin.dll", b"plugin a")
        self._release_file("webview_all_windows_plugin.dll", b"plugin b")
        self._release_file("WebView2Loader.dll", b"loader")
        self._release_file("data/icudtl.dat", b"icu")
        self._release_file("data/app.so", b"aot")

        self.package_root = self.root / "asset_pkg"
        (self.package_root / "assets").mkdir(parents=True)
        (self.package_root / "lib").mkdir(parents=True)
        (self.app / "assets").mkdir(parents=True)
        self.manifest_assets = {
            "assets/icon.png": b"png",
            "packages/asset_pkg/assets/logo.png": b"logo",
            "packages/asset_pkg/only-lib.png": b"fallback",
        }
        (self.app / "assets" / "icon.png").write_bytes(b"png")
        (self.package_root / "assets" / "logo.png").write_bytes(b"logo")
        (self.package_root / "lib" / "only-lib.png").write_bytes(b"fallback")
        self.icon_pkg = self.root / "icon_pkg"
        (self.icon_pkg / "assets").mkdir(parents=True)
        (self.icon_pkg / "assets" / "Icon.ttf").write_bytes(b"icons")
        self.manifest_font_assets = {
            "packages/icon_pkg/assets/Icon.ttf": b"icons",
        }
        self.compiled_shaders = {
            "shaders/ink_sparkle.frag": b"compiled-ink-sparkle",
            "shaders/stretch_effect.frag": b"compiled-stretch-effect",
        }
        self.flutter_root = self.root / "flutter-sdk"
        material_source = (
            self.flutter_root
            / "bin"
            / "cache"
            / "artifacts"
            / "material_fonts"
            / "materialicons-regular.otf"
        )
        material_source.parent.mkdir(parents=True)
        self.materialicons_full = (
            b"OTTO" + "MaterialIcons-Regular".encode("utf-16-be") + b"F" * 4096
        )
        material_source.write_bytes(self.materialicons_full)
        engine_dir = self.flutter_root / "bin" / "cache" / "artifacts" / "engine" / "windows-x64"
        engine_dir.mkdir(parents=True)
        (engine_dir / "impellerc.exe").write_bytes(b"impellerc")
        (engine_dir / "shader_lib").mkdir()
        self.flutter_launcher = self.flutter_root / "bin" / "flutter.bat"
        self.flutter_launcher.parent.mkdir(parents=True, exist_ok=True)
        self.flutter_launcher.write_bytes(b"launcher")
        (self.flutter_root / "bin" / "cache" / "dart-sdk" / "bin").mkdir(parents=True)
        (self.flutter_root / "bin" / "cache" / "dart-sdk" / "bin" / "dart.exe").write_bytes(b"dart")
        (self.flutter_root / "bin" / "cache" / "flutter_tools.snapshot").write_bytes(b"snapshot")
        tools_config = (
            self.flutter_root / "packages" / "flutter_tools" / ".dart_tool" / "package_config.json"
        )
        tools_config.parent.mkdir(parents=True)
        tools_config.write_text('{"configVersion":2,"packages":[]}', encoding="utf-8")
        for shader in ("ink_sparkle.frag", "stretch_effect.frag"):
            source = (
                self.flutter_root
                / "packages"
                / "flutter"
                / "lib"
                / "src"
                / "material"
                / "shaders"
                / shader
            )
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(f"source-{shader}".encode())
        (self.app / ".dart_tool").mkdir(parents=True, exist_ok=True)
        (self.app / ".dart_tool" / "package_config.json").write_text(
            json.dumps(
                {
                    "configVersion": 2,
                    "packages": [
                        {"name": "fixture", "rootUri": "../", "packageUri": "lib/"},
                        {
                            "name": "asset_pkg",
                            "rootUri": "../../asset_pkg/",
                            "packageUri": "lib/",
                        },
                        {
                            "name": "icon_pkg",
                            "rootUri": "../../icon_pkg/",
                            "packageUri": "lib/",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        for relative, data in self.manifest_assets.items():
            self._bundle_asset(relative, data)
        for relative, data in self.manifest_font_assets.items():
            self._bundle_asset(relative, data)
        self._bundle_asset("fonts/MaterialIcons-Regular.otf", self.materialicons_full)
        self._release_file(
            "data/flutter_assets/AssetManifest.bin",
            _encode_message({key: [{"asset": key}] for key in self.manifest_assets}),
        )
        self._release_file(
            "data/flutter_assets/FontManifest.json",
            json.dumps(
                [
                    {
                        "family": "MaterialIcons",
                        "fonts": [{"asset": "fonts/MaterialIcons-Regular.otf"}],
                    },
                    {
                        "family": "packages/icon_pkg/Icon",
                        "fonts": [{"asset": "packages/icon_pkg/assets/Icon.ttf"}],
                    },
                ]
            ).encode(),
        )
        self.native_manifest = json.dumps(
            {"format-version": [1, 0, 0], "native-assets": {}}
        ).encode()
        self._release_file("data/flutter_assets/NativeAssetsManifest.json", self.native_manifest)
        self._release_file("native_assets.json", self.native_manifest)
        self._release_file("data/flutter_assets/NOTICES", b"notices")
        for relative, data in self.compiled_shaders.items():
            self._bundle_asset(relative, data)

        def fake_shader_compile(argv, cwd):
            for argument in argv:
                if argument.startswith("--sl="):
                    output = Path(argument[len("--sl=") :])
                    name = "shaders/" + output.name
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(self.compiled_shaders.get(name, b"unexpected"))
            return subprocess.CompletedProcess(argv, 0, "", "")

        self.shader_patch = mock.patch(
            "tools.build_app_release._compile_shader", side_effect=fake_shader_compile
        )
        self.shader_patch.start()
        self.addCleanup(self.shader_patch.stop)
        self.layout = read_windows_layout(self.app)
        self.layout_manifest = self.root / "layout-manifest.json"
        self.layout_manifest.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "provenance": "manual-sha256",
                    "files": [
                        {
                            "path": "WebView2Loader.dll",
                            "plugin": "webview_all_windows",
                            "sha256": self._hash(self.release_dir / "WebView2Loader.dll"),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.out = self.root / "out"

    def _release_file(self, relative, data):
        destination = self.release_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        return destination

    def _bundle_asset(self, relative, data):
        return self._release_file(f"data/flutter_assets/{relative}", data)

    def _collect(self, directory=None, **overrides):
        values = {
            "name": "1.2.3",
            "code": 4,
            "app": self.app,
            "flutter_root": self.flutter_root,
            "asset_source_roots": (self.package_root, self.icon_pkg),
            "explicit_files": _load_layout_manifest(self.layout_manifest, self.layout),
        }
        values.update(overrides)
        return collect_windows_release_files(
            self.release_dir if directory is None else directory, self.layout, **values
        )

    @staticmethod
    def _hash(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    @staticmethod
    def _version_info(name, code):
        major, minor, patch = (int(part) for part in name.split("-", 1)[0].split("."))
        text = f"{name}+{code}"
        return {
            "FileVersion": text,
            "ProductVersion": text,
            "FileVersionRaw": [major, minor, patch, code],
            "ProductVersionRaw": [major, minor, patch, code],
        }

    def _release(self, **overrides):
        values = {
            "platform": "windows",
            "version": "1.2.3+4",
            "out": self.out,
            "no_build": True,
            "windows_layout_manifest": self.layout_manifest,
            "asset_source_roots": (self.package_root, self.icon_pkg),
        }
        values.update(overrides)
        options = ReleaseOptions(**values)
        result = release(
            options,
            app=self.app,
            pubspec=self.pubspec,
            windows_release=self.release_dir,
            windows_version_reader=lambda exe: self._version_info("1.2.3", 4),
            run_command=self.fail_build,
            flutter_root=self.flutter_root,
        )
        return result

    def fail_build(self, command):
        raise AssertionError(f"unexpected build command: {command}")

    def test_parse_version_accepts_release_forms(self):
        self.assertEqual(parse_version("1.2.3+4"), ("1.2.3", 4))
        self.assertEqual(parse_version("1.2.3"), ("1.2.3", 1))
        self.assertEqual(parse_version("1.2.3-beta.1+7"), ("1.2.3-beta.1", 7))

    def test_parse_version_rejects_traversal_and_bad_builds(self):
        for value in (
            "",
            "../1.2.3",
            "1.2.3+../../x",
            "1.2.3+0",
            "1.2.3+02",
            "1.2.3+4/5",
            "1.2/3+4",
            "1.2.3 4",
            "1.2.3+70000",
            "1.2.3.4",
            "1.2.3-",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ReleaseError):
                    parse_version(value)

    def test_sensitive_paths_cover_nested_profiles_and_hidden_files(self):
        cases = {
            "data/flutter_assets/EBWebView/Default/Local Storage/leveldb/x": "webview-profile",
            "data/flutter_assets/EBWebView/Default/Login Data": "webview-profile",
            "data/flutter_assets/.hidden/.env": "credential-material",
            "data/flutter_assets/.env.local": "credential-material",
            "data/flutter_assets/cache/data.bin": "log-or-cache",
            "data/flutter_assets/db/app.sqlite": "sqlite-database",
            "data/flutter_assets/db/app.db-wal": "sqlite-database",
            "data/flutter_assets/db/app-wal": "sqlite-database",
            "data/flutter_assets/hive/box.hive": "hive-data",
            "data/flutter_assets/logs/run.txt": "log-or-cache",
            "data/flutter_assets/sign/app.pfx": "signing-material",
            "data/flutter_assets/sign/keystore.jks": "signing-material",
            "data/flutter_assets/ble_auth.local.h": "credential-material",
            "data/flutter_assets/User Data/Default/Network/secret-state": "browser-profile",
            "data/flutter_assets/icon.png": None,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(sensitive_path_kind(value), expected)

    def test_derived_layout_allows_only_declared_windows_files(self):
        files = self._collect()
        relatives = {relative for _, relative in files}
        self.assertIn("crabit_watch_app.exe", relatives)
        self.assertIn("crabit_nanoui_sim.dll", relatives)
        self.assertIn("data/flutter_assets/assets/icon.png", relatives)
        self.assertNotIn("version.json", relatives)

    def test_unknown_dll_is_rejected(self):
        self._release_file("injected.dll", b"unreviewed")
        with self.assertRaisesRegex(ReleaseError, "not in the reviewed Windows layout"):
            self._collect()

    def test_missing_generated_plugin_layout_fails_closed(self):
        (self.windows / "flutter" / "generated_plugins.cmake").unlink()
        with self.assertRaisesRegex(ReleaseError, "generated_plugins.cmake is missing"):
            read_windows_layout(self.app)

    def test_unknown_root_executable_is_rejected(self):
        self._release_file("helper.exe", b"unreviewed")
        with self.assertRaisesRegex(ReleaseError, "not in the reviewed Windows layout"):
            self._collect()

    def test_existing_output_content_is_preserved_and_refused(self):
        self.out.mkdir()
        existing = self.out / "user-notes.txt"
        existing.write_text("keep\n", encoding="utf-8")
        with self.assertRaisesRegex(ReleaseError, "already has content"):
            self._release()
        self.assertEqual(existing.read_text(encoding="utf-8"), "keep\n")

    def test_unknown_data_file_is_rejected(self):
        self._release_file("data/session.db", b"unreviewed")
        with self.assertRaisesRegex(ReleaseError, "sensitive sqlite-database path"):
            self._collect()

    def test_profile_content_is_never_opened_or_reported(self):
        secret = "token-value-that-must-not-leak"
        self._release_file("data/flutter_assets/EBWebView/Default/Local State", secret.encode())
        with self.assertRaises(ReleaseError) as caught:
            self._collect()
        message = str(caught.exception)
        self.assertIn("webview-profile", message)
        self.assertNotIn(secret, message)

    def test_assets_not_in_generated_closure_are_rejected(self):
        pollution = {
            "profile.json": b"{}",
            "logs.txt": b"log",
            ".env.local": b"SECRET",
            "google-services.json": b"{}",
            "keystore.jks": b"jks",
            "User Data/Default/Network/secret-state": b"state",
            "native_assets/windows_x64/evil.dll": b"dll",
        }
        for relative, data in pollution.items():
            with self.subTest(relative=relative):
                path = self._bundle_asset(relative, data)
                try:
                    with self.assertRaises(ReleaseError) as caught:
                        self._collect()
                    self.assertIn(relative, str(caught.exception))
                finally:
                    path.unlink()

    def test_asset_bytes_must_match_declared_source(self):
        self._bundle_asset("assets/icon.png", b"tampered")
        with self.assertRaisesRegex(ReleaseError, "not match its declared source"):
            self._collect()

    def test_materialicons_matches_lowercase_sdk_font(self):
        files = self._collect()
        self.assertIn(
            "data/flutter_assets/fonts/MaterialIcons-Regular.otf",
            {relative for _, relative in files},
        )

    def test_materialicons_different_bytes_are_rejected(self):
        tampered = bytearray(self.materialicons_full)
        tampered[-1] ^= 0xFF
        self._bundle_asset("fonts/MaterialIcons-Regular.otf", bytes(tampered))
        with self.assertRaisesRegex(ReleaseError, "does not match the selected Flutter SDK font"):
            self._collect()

    def test_materialicons_fake_sfnt_is_rejected(self):
        fake = b"OTTO" + "MaterialIcons-Regular".encode("utf-16-be") + b"\x00" * 64
        self._bundle_asset("fonts/MaterialIcons-Regular.otf", fake)
        with self.assertRaisesRegex(ReleaseError, "does not match the selected Flutter SDK font"):
            self._collect()

    def test_materialicons_renamed_font_is_rejected(self):
        renamed = b"OTTO" + "Roboto".encode("utf-16-be") + b"F" * 4096
        self._bundle_asset("fonts/MaterialIcons-Regular.otf", renamed)
        with self.assertRaisesRegex(ReleaseError, "does not match the selected Flutter SDK font"):
            self._collect()

    def test_materialicons_oversized_bundle_is_rejected(self):
        with mock.patch("tools.build_app_release.MATERIAL_ICONS_LIMIT", 8):
            with self.assertRaisesRegex(ReleaseError, "MaterialIcons font is oversized"):
                self._collect()

    def test_materialicons_layout_manifest_cannot_override_font(self):
        manifest = self.root / "font-layout.json"
        manifest.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "provenance": "manual-sha256",
                    "files": [
                        {
                            "path": "fonts/MaterialIcons-Regular.otf",
                            "plugin": "webview_all_windows",
                            "sha256": self._hash(
                                self.release_dir
                                / "data/flutter_assets/fonts/MaterialIcons-Regular.otf"
                            ),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ReleaseError, "root file"):
            _load_layout_manifest(manifest, self.layout)

    def test_asset_without_source_is_rejected(self):
        self._bundle_asset("assets/extra.png", b"extra")
        manifest = self.manifest_assets | {"assets/extra.png": b"extra"}
        self._release_file(
            "data/flutter_assets/AssetManifest.bin",
            _encode_message({key: [{"asset": key}] for key in manifest}),
        )
        with self.assertRaisesRegex(ReleaseError, "no verifiable source"):
            self._collect()

    def test_root_native_assets_json_must_match_flutter_assets_manifest(self):
        files = self._collect()
        self.assertIn("native_assets.json", {relative for _, relative in files})

        self._release_file("native_assets.json", b'{"different": true}')
        with self.assertRaisesRegex(ReleaseError, "differs from"):
            self._collect()

    def test_root_native_assets_json_requires_flutter_assets_manifest(self):
        self._release_file("data/flutter_assets/NativeAssetsManifest.json", b"")
        (self.release_dir / "data/flutter_assets/NativeAssetsManifest.json").unlink()
        with self.assertRaisesRegex(ReleaseError, "has no flutter_assets"):
            self._collect()

    def test_empty_native_assets_manifest_without_root_is_accepted(self):
        (self.release_dir / "native_assets.json").unlink()
        files = self._collect()
        relative = {name for _, name in files}
        self.assertNotIn("native_assets.json", relative)
        self.assertIn("data/flutter_assets/NativeAssetsManifest.json", relative)

    def test_missing_root_native_assets_requires_accepted_manifest(self):
        from tools.build_app_release import _validate_root_native_assets

        (self.release_dir / "native_assets.json").unlink()
        self.assertFalse(_validate_root_native_assets(self.release_dir))
        for payload in (
            {"format-version": [1, 0, 0], "native-assets": {}, "extra": 1},
            {"format-version": [True, 0, 0], "native-assets": {}},
            {"format-version": [1, 0, 0], "native-assets": {"windows_x64": {"id": []}}},
        ):
            with self.subTest(payload=payload):
                self._release_file(
                    "data/flutter_assets/NativeAssetsManifest.json",
                    json.dumps(payload).encode(),
                )
                with self.assertRaises(ReleaseError):
                    _validate_root_native_assets(self.release_dir)

    def test_invalid_native_assets_manifest_without_root_is_rejected(self):
        (self.release_dir / "native_assets.json").unlink()
        for payload in (
            {"format-version": [1, 0, 0], "native-assets": {}, "extra": 1},
            {"format-version": [True, 0, 0], "native-assets": {}},
            {"format-version": [2, 0, 0], "native-assets": {}},
            {"format-version": [1, 0, 0], "native-assets": []},
        ):
            with self.subTest(payload=payload):
                self._release_file(
                    "data/flutter_assets/NativeAssetsManifest.json",
                    json.dumps(payload).encode(),
                )
                with self.assertRaises(ReleaseError):
                    self._collect()

    def test_non_empty_native_assets_manifest_without_root_is_rejected(self):
        (self.release_dir / "native_assets.json").unlink()
        held = self.app / "held.dll"
        held.write_bytes(b"dll")
        self.addCleanup(held.unlink)
        self._release_file(
            "data/flutter_assets/NativeAssetsManifest.json",
            json.dumps(
                {
                    "format-version": [1, 0, 0],
                    "native-assets": {"windows_x64": {"pkg:held": [str(held)]}},
                }
            ).encode(),
        )
        with self.assertRaisesRegex(ReleaseError, "non-empty native assets"):
            self._collect()

    def test_native_assets_manifest_structure_and_paths_are_checked(self):
        for payload in (
            {"format-version": [2, 0, 0], "native-assets": {}},
            {
                "format-version": [1, 0, 0],
                "native-assets": {"windows_x64": {"id": [str(self.root / "outside.dll")]}},
            },
            {
                "format-version": [1, 0, 0],
                "native-assets": {"windows_x64": {"id": [str(self.app / "build" / "inside.dll")]}},
            },
        ):
            with self.subTest(payload=payload):
                self._release_file(
                    "data/flutter_assets/NativeAssetsManifest.json",
                    json.dumps(payload).encode(),
                )
                with self.assertRaises(ReleaseError):
                    self._collect()

    def test_explicit_manifest_admits_exact_reviewed_root_dll(self):
        from tools.build_app_release import _load_layout_manifest

        manifest = self.root / "layout.json"
        valid = {
            "schema": 1,
            "provenance": "manual-sha256",
            "files": [
                {
                    "path": "WebView2Loader.dll",
                    "plugin": "webview_all_windows",
                    "sha256": self._hash(self.release_dir / "WebView2Loader.dll"),
                }
            ],
        }
        manifest.write_text(json.dumps(valid), encoding="utf-8")
        explicit = _load_layout_manifest(manifest, self.layout)
        files = self._collect(explicit_files=explicit)
        self.assertIn("WebView2Loader.dll", {relative for _, relative in files})

        valid["files"][0]["sha256"] = "0" * 64
        manifest.write_text(json.dumps(valid), encoding="utf-8")
        explicit = _load_layout_manifest(manifest, self.layout)
        with self.assertRaisesRegex(ReleaseError, "SHA256 mismatch"):
            self._collect(explicit_files=explicit)

        del valid["provenance"]
        manifest.write_text(json.dumps(valid), encoding="utf-8")
        with self.assertRaisesRegex(ReleaseError, "manual-sha256"):
            _load_layout_manifest(manifest, self.layout)

    def test_layout_manifest_path_case_is_normalized(self):
        manifest = self.root / "lowercase-layout.json"
        manifest.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "provenance": "manual-sha256",
                    "files": [
                        {
                            "path": "webview2loader.dll",
                            "plugin": "webview_all_windows",
                            "sha256": self._hash(self.release_dir / "WebView2Loader.dll"),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        explicit = _load_layout_manifest(manifest, self.layout)
        self.assertEqual(set(explicit), {"WebView2Loader.dll"})
        files = self._collect(explicit_files=explicit)
        self.assertIn("WebView2Loader.dll", {relative for _, relative in files})

    def test_manifest_cannot_admit_data_files_or_unknown_plugins(self):
        for entry in (
            {
                "path": "custom.dll",
                "plugin": "webview_all_windows",
                "sha256": "0" * 64,
            },
            {
                "path": "WebView2Loader.dll",
                "owner": "native-assets",
                "sha256": "0" * 64,
            },
            {
                "path": "WebView2Loader.dll",
                "plugin": "not_declared",
                "sha256": "0" * 64,
            },
            {
                "path": "data/flutter_assets/evil.dll",
                "plugin": "webview_all_windows",
                "sha256": "0" * 64,
            },
        ):
            with self.subTest(entry=entry):
                path = self.root / "bad-layout.json"
                path.write_text(
                    json.dumps(
                        {
                            "schema": 1,
                            "provenance": "manual-sha256",
                            "files": [entry],
                        }
                    ),
                    encoding="utf-8",
                )
                with self.assertRaises(ReleaseError):
                    _load_layout_manifest(path, self.layout)

    def test_reviewed_bundle_name_alone_is_not_accepted(self):
        with self.assertRaisesRegex(ReleaseError, "not in the reviewed Windows layout"):
            self._collect(explicit_files={})

    def test_direct_explicit_files_cannot_bypass_reviewed_bundles(self):
        self._release_file("custom.dll", b"unreviewed")
        with self.assertRaisesRegex(ReleaseError, "without a reviewed bundle source"):
            self._collect(
                explicit_files={"custom.dll": self._hash(self.release_dir / "custom.dll")}
            )

    def test_material_shader_closure_is_exact(self):
        self._bundle_asset("shaders/evil.frag", b"evil")
        with self.assertRaisesRegex(ReleaseError, "not in the generated closure"):
            self._collect()

    def test_material_shader_closure_requires_both_sdk_shaders(self):
        (self.release_dir / "data/flutter_assets/shaders/stretch_effect.frag").unlink()
        with self.assertRaisesRegex(ReleaseError, "shader closure is incomplete"):
            self._collect()

    def test_material_shader_requires_selected_sdk_source(self):
        source = (
            self.flutter_root
            / "packages"
            / "flutter"
            / "lib"
            / "src"
            / "material"
            / "shaders"
            / "ink_sparkle.frag"
        )
        source.unlink()
        with self.assertRaisesRegex(ReleaseError, "material shader source is missing"):
            self._collect()

    def test_material_shader_must_match_compiled_sdk_output(self):
        source = (
            self.flutter_root
            / "packages"
            / "flutter"
            / "lib"
            / "src"
            / "material"
            / "shaders"
            / "ink_sparkle.frag"
        )
        self._bundle_asset("shaders/ink_sparkle.frag", source.read_bytes())
        with self.assertRaisesRegex(ReleaseError, "do not match the selected Flutter SDK"):
            self._collect()

    def test_material_shader_arbitrary_bytes_are_rejected(self):
        self._bundle_asset("shaders/ink_sparkle.frag", b"arbitrary")
        with self.assertRaisesRegex(ReleaseError, "do not match the selected Flutter SDK"):
            self._collect()

    def test_material_shader_compiler_failure_is_refused(self):
        with mock.patch(
            "tools.build_app_release._compile_shader",
            return_value=subprocess.CompletedProcess([], 1, "", ""),
        ):
            with self.assertRaisesRegex(ReleaseError, "shader compilation failed"):
                self._collect()

    def test_material_shader_compiler_timeout_is_refused(self):
        with mock.patch(
            "tools.build_app_release._compile_shader",
            side_effect=subprocess.TimeoutExpired(["impellerc"], 1),
        ):
            with self.assertRaisesRegex(ReleaseError, "shader compilation timed out"):
                self._collect()

    def test_material_shader_compiler_output_is_size_limited(self):
        from tools.build_app_release import SHADER_OUTPUT_LIMIT as limit

        def oversized(argv, cwd):
            for argument in argv:
                if argument.startswith("--sl="):
                    output = Path(argument[len("--sl=") :])
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(b"x" * (limit + 1))
            return subprocess.CompletedProcess(argv, 0, "", "")

        with mock.patch("tools.build_app_release._compile_shader", side_effect=oversized):
            with self.assertRaisesRegex(ReleaseError, "compiled material shader is oversized"):
                self._collect()

    def test_material_shader_tool_missing_is_refused(self):
        (
            self.flutter_root
            / "bin"
            / "cache"
            / "artifacts"
            / "engine"
            / "windows-x64"
            / "impellerc.exe"
        ).unlink()
        with self.assertRaisesRegex(ReleaseError, "shader compiler is missing"):
            self._collect()

    def test_material_shader_tool_link_is_refused(self):
        from tools.build_app_release import (
            _is_link_like as real_is_link,
            _validate_trusted_shaders,
        )

        tool = (
            self.flutter_root
            / "bin"
            / "cache"
            / "artifacts"
            / "engine"
            / "windows-x64"
            / "impellerc.exe"
        )

        def fake_is_link(path):
            if Path(path) == tool:
                return True
            return real_is_link(Path(path))

        with mock.patch("tools.build_app_release._is_link_like", side_effect=fake_is_link):
            with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
                _validate_trusted_shaders(
                    self.release_dir / "data/flutter_assets", self.flutter_root
                )

    def test_material_shader_tool_ancestor_link_is_refused(self):
        from tools.build_app_release import (
            _is_link_like as real_is_link,
            _validate_trusted_shaders,
        )

        engine_dir = self.flutter_root / "bin" / "cache" / "artifacts" / "engine" / "windows-x64"

        def fake_is_link(path):
            if Path(path) == engine_dir:
                return True
            return real_is_link(Path(path))

        with mock.patch("tools.build_app_release._is_link_like", side_effect=fake_is_link):
            with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
                _validate_trusted_shaders(
                    self.release_dir / "data/flutter_assets", self.flutter_root
                )

    def test_material_shader_include_link_is_refused(self):
        from tools.build_app_release import (
            _is_link_like as real_is_link,
            _validate_trusted_shaders,
        )

        shader_lib = (
            self.flutter_root
            / "bin"
            / "cache"
            / "artifacts"
            / "engine"
            / "windows-x64"
            / "shader_lib"
        )
        real_shader_lib = shader_lib.is_dir()

        def fake_is_link(path):
            if Path(path) == shader_lib:
                return True
            return real_is_link(Path(path))

        with mock.patch("tools.build_app_release._is_link_like", side_effect=fake_is_link):
            with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
                _validate_trusted_shaders(
                    self.release_dir / "data/flutter_assets", self.flutter_root
                )
        self.assertTrue(real_shader_lib)

    def test_cmake_install_target_uses_declared_shared_library_type(self):
        self.assertEqual(self.layout.extra_binaries, frozenset({"crabit_nanoui_sim.dll"}))

    def test_installed_static_target_is_rejected(self):
        (self.app / "native" / "nanoui_sim" / "CMakeLists.txt").write_text(
            "add_library(crabit_nanoui_sim STATIC simulator.cpp)\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ReleaseError, "not a Windows runtime"):
            read_windows_layout(self.app)

    def test_package_asset_uses_package_uri_fallback_and_rejects_traversal(self):
        files = self._collect()
        relatives = {relative for _, relative in files}
        self.assertIn("data/flutter_assets/packages/asset_pkg/assets/logo.png", relatives)
        self.assertIn("data/flutter_assets/packages/asset_pkg/only-lib.png", relatives)
        self.assertIn("data/flutter_assets/packages/icon_pkg/assets/Icon.ttf", relatives)
        self._bundle_asset("packages/asset_pkg/../escaped.png", b"escape")
        with self.assertRaises(ReleaseError):
            self._collect()

    def test_package_without_lib_resolves_root_assets(self):
        from tools.build_app_release import _package_roots

        self.assertFalse((self.icon_pkg / "lib").exists())
        roots = _package_roots(
            self.app,
            self.flutter_root,
            asset_source_roots=(self.package_root, self.icon_pkg),
        )
        self.assertIn("icon_pkg", roots)
        self.assertEqual(roots["icon_pkg"].package_uri, self.icon_pkg / "lib")

    def test_package_asset_without_source_is_rejected(self):
        (self.icon_pkg / "assets" / "Icon.ttf").unlink()
        with self.assertRaisesRegex(ReleaseError, "no declared package source"):
            self._collect()

    def test_package_uri_may_not_escape_its_root(self):
        config = self.app / ".dart_tool" / "package_config.json"
        payload = json.loads(config.read_text(encoding="utf-8"))
        payload["packages"][1]["packageUri"] = "../outside/"
        config.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ReleaseError, "packageUri escapes"):
            self._collect()

    def test_broad_or_sensitive_asset_source_roots_are_refused(self):
        from tools.build_app_release import _allowed_source_roots

        fake_home = self.root / "fake-home"
        credentials = fake_home / ".aws" / "credentials"
        credentials.parent.mkdir(parents=True)
        credentials.write_bytes(b"secret")
        with mock.patch("tools.build_app_release._home_directory", return_value=fake_home):
            for root in (fake_home, fake_home / ".aws", Path.home().anchor):
                with self.subTest(root=root):
                    with self.assertRaises(ReleaseError) as caught:
                        _allowed_source_roots(self.app, self.flutter_root, (root,))
                    self.assertNotIn(str(fake_home), str(caught.exception))
                    self.assertNotIn("credentials", str(caught.exception))
            allowed = _allowed_source_roots(self.app, self.flutter_root, (self.package_root,))
            self.assertIn(self.package_root, allowed)

    def test_unc_asset_source_root_is_refused(self):
        from tools.build_app_release import _allowed_source_roots

        with self.assertRaisesRegex(ReleaseError, "unsafe shared or filesystem root"):
            _allowed_source_roots(self.app, self.flutter_root, (Path(r"\\server\share"),))

    def test_pub_cache_pointing_at_home_is_refused(self):
        from tools.build_app_release import _pub_cache_roots

        with mock.patch.dict(os.environ, {"PUB_CACHE": str(Path.home())}):
            with self.assertRaisesRegex(ReleaseError, "too broad"):
                _pub_cache_roots()

    def test_package_source_root_must_be_allowed_or_explicit(self):
        from tools.build_app_release import _package_roots

        with self.assertRaisesRegex(ReleaseError, "outside allowed sources"):
            _package_roots(self.app, self.flutter_root)
        roots = _package_roots(
            self.app,
            self.flutter_root,
            asset_source_roots=(self.package_root, self.icon_pkg),
        )
        self.assertIn("asset_pkg", roots)
        self.assertIn("icon_pkg", roots)

    def test_link_inside_release_is_rejected(self):
        target = self.root / "outside.bin"
        target.write_bytes(b"outside")
        link = self.release_dir / "data" / "flutter_assets" / "linked.bin"
        self._make_link(link, target)
        with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
            self._collect()

    def test_ancestor_link_is_rejected(self):
        link = self.root / "linked-release"
        self._make_link(link, self.release_dir)
        with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
            self._collect(directory=link)

    def test_windows_version_must_match_real_pe_resource(self):
        verify_windows_version(self._version_info("1.2.3", 4), "1.2.3", 4)
        with self.assertRaisesRegex(ReleaseError, "ProductVersion"):
            verify_windows_version(self._version_info("1.2.2", 4), "1.2.3", 4)
        bad = self._version_info("1.2.3", 4)
        bad["FileVersionRaw"] = [1, 2, 3, 5]
        with self.assertRaisesRegex(ReleaseError, "FileVersionRaw"):
            verify_windows_version(bad, "1.2.3", 4)
        with self.assertRaisesRegex(ReleaseError, "ProductVersion"):
            verify_windows_version({}, "1.2.3", 4)

    def test_windows_reader_uses_real_metadata_command(self):
        exe = self.release_dir / "crabit_watch_app.exe"
        shell = self.root / "powershell.exe"
        shell.write_bytes(b"fake")
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            seen["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(self._version_info("1.2.3", 4)),
                stderr="",
            )

        info = read_windows_exe_version(exe, powershell=shell, run=fake_run)
        verify_windows_version(info, "1.2.3", 4)
        self.assertIn("FileVersionInfo", seen["command"][-1])
        self.assertEqual(seen["env"]["CRABIT_PE_VERSION_PATH"], str(exe))

    def test_windows_reader_fails_closed_without_capability(self):
        exe = self.release_dir / "crabit_watch_app.exe"
        with mock.patch("tools.build_app_release.os.name", "posix"):
            with self.assertRaisesRegex(ReleaseError, "requires Windows"):
                read_windows_exe_version(exe)

    def test_windows_reader_reads_real_pe_when_sdk_tools_exist(self):
        rc = self._find_rc()
        csc = self._find_csc()
        if rc is None or csc is None:
            self.skipTest("rc.exe/csc.exe unavailable for a real PE fixture")
        source = self.root / "fixture.rc"
        source.write_text(
            "\n".join(
                [
                    "1 VERSIONINFO",
                    " FILEVERSION 1,2,3,4",
                    " PRODUCTVERSION 1,2,3,4",
                    "BEGIN",
                    ' BLOCK "StringFileInfo"',
                    " BEGIN",
                    '  BLOCK "040904e4"',
                    "  BEGIN",
                    '   VALUE "FileVersion", "1.2.3+4\\0"',
                    '   VALUE "ProductVersion", "1.2.3+4\\0"',
                    "  END",
                    " END",
                    "END",
                ]
            )
            + "\n",
            encoding="ascii",
        )
        resource = self.root / "fixture.res"
        executable = self.root / "fixture.exe"
        code = self.root / "fixture.cs"
        code.write_text("class P { static void Main() {} }\n", encoding="ascii")
        built = subprocess.run(
            [str(rc), "/nologo", f"/fo{resource}", str(source)],
            capture_output=True,
            check=False,
        )
        if built.returncode:
            self.skipTest("rc.exe could not build the PE fixture")
        linked = subprocess.run(
            [
                str(csc),
                "/nologo",
                "/target:exe",
                f"/win32res:{resource}",
                f"/out:{executable}",
                str(code),
            ],
            capture_output=True,
            check=False,
        )
        if linked.returncode:
            self.skipTest("csc.exe could not link the PE fixture")
        verify_windows_version(read_windows_exe_version(executable), "1.2.3", 4)

    def test_android_reader_parses_aapt_badging_and_fails_without_tool(self):
        apk = self.root / "app-release.apk"
        apk.write_bytes(b"apk")
        tool = self.root / "aapt2"
        tool.write_bytes(b"fake")

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="package: name='crabit' versionCode='4' versionName='1.2.3'\n",
                stderr="",
            )

        self.assertEqual(read_android_apk_version(apk, aapt=tool, run=fake_run), ("1.2.3", 4))
        with self.assertRaisesRegex(ReleaseError, "controlled Android SDK"):
            read_android_apk_version(apk, aapt=self.root / "missing", run=fake_run)

    def test_android_apk_and_aapt_ancestor_links_are_rejected(self):
        apk = self.root / "real.apk"
        apk.write_bytes(b"apk")
        linked_apk = self.root / "linked.apk"
        self._make_link(linked_apk, apk)
        tool = self.root / "aapt2"
        tool.write_bytes(b"fake")
        with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
            read_android_apk_version(linked_apk, aapt=tool)
        linked_tool = self.root / "linked-aapt2"
        self._make_link(linked_tool, tool)
        with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
            read_android_apk_version(apk, aapt=linked_tool)

    def test_android_sdk_prefers_stable_over_same_version_rc(self):
        sdk = self.root / "sdk"
        for version in ("35.0.0", "35.0.0-rc3", "34.0.0"):
            directory = sdk / "build-tools" / version
            directory.mkdir(parents=True)
            (directory / "aapt2.exe").write_bytes(b"fake")
        self.assertEqual(
            find_android_aapt([sdk]),
            (sdk / "build-tools" / "35.0.0" / "aapt2.exe").resolve(),
        )

    def test_safe_command_preserves_metacharacters_without_shell(self):
        script = self.root / "echo_args.py"
        script.write_text(
            "import json,sys\n"
            "open(sys.argv[1],'w',encoding='utf-8').write(json.dumps(sys.argv[2:]))\n",
            encoding="utf-8",
        )
        output = self.root / "argv.json"
        marker = self.root / "injected.txt"
        dangerous = [
            "&",
            "|",
            "^",
            "<",
            ">",
            "(",
            ")",
            "%PATH%",
            "!VAR!",
            "quote\"single'",
            "space value",
            "line\nbreak",
            f"redirect>{marker}",
            "https://user:token@example.invalid/app.json?token=SECRET",
        ]
        run([sys.executable, str(script), str(output), *dangerous], cwd=self.root)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), dangerous)
        self.assertFalse(marker.exists())

    def test_flutter_argv_uses_dart_snapshot_and_rejects_missing_cache(self):
        from tools.build_app_release import _flutter_argv

        dangerous = ["a&b", "c|d", "e^f", "<g>", "%PATH%", "!VAR!", 'q"q', "line\nbreak"]
        argv = _flutter_argv(str(self.flutter_launcher), dangerous)
        self.assertEqual(
            argv[0], str(self.flutter_root / "bin" / "cache" / "dart-sdk" / "bin" / "dart.exe")
        )
        self.assertEqual(
            argv[1],
            "--packages="
            + str(
                self.flutter_root
                / "packages"
                / "flutter_tools"
                / ".dart_tool"
                / "package_config.json"
            ),
        )
        self.assertEqual(
            argv[2], str(self.flutter_root / "bin" / "cache" / "flutter_tools.snapshot")
        )
        self.assertEqual(argv[3:], dangerous)
        self.assertNotIn("cmd", [Path(part).name.casefold() for part in argv])

        missing = self.root / "missing-sdk" / "bin" / "flutter.bat"
        missing.parent.mkdir(parents=True)
        missing.write_bytes(b"launcher")
        with self.assertRaisesRegex(ReleaseError, "not bootstrapped"):
            _flutter_argv(str(missing), [])

    def test_flutter_argv_requires_tools_package_config(self):
        from tools.build_app_release import _flutter_argv

        tools_config = (
            self.flutter_root / "packages" / "flutter_tools" / ".dart_tool" / "package_config.json"
        )
        tools_config.unlink()
        with self.assertRaisesRegex(ReleaseError, "not bootstrapped"):
            _flutter_argv(str(self.flutter_launcher), [])

    def test_flutter_argv_rejects_cache_ancestor_link(self):
        from tools.build_app_release import _flutter_argv, _is_link_like as real_is_link

        dart_sdk = self.flutter_root / "bin" / "cache" / "dart-sdk"

        def fake_is_link(path):
            if Path(path) == dart_sdk:
                return True
            return real_is_link(Path(path))

        with mock.patch("tools.build_app_release._is_link_like", side_effect=fake_is_link):
            with self.assertRaisesRegex(ReleaseError, "symlink or reparse"):
                _flutter_argv(str(self.flutter_launcher), [])

    def test_run_large_output_with_invalid_port_url_is_safe(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        script = (
            "import sys;"
            "print('http://example.invalid:99999/path?token=SECRET123');"
            "print('x' * 200000);"
            "print('http://user:token@example.invalid:70000/asset', file=sys.stderr);"
            "print('token=SECRET123', file=sys.stderr)"
        )
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            run([sys.executable, "-c", script])
        combined = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn("SECRET123", combined)
        self.assertNotIn("token@", combined)
        self.assertNotIn("example.invalid", combined)
        self.assertIn("<redacted-url>", combined)
        self.assertIn("x" * 1000, combined)

    def test_invalid_url_options_are_refused_without_leaking_values(self):
        from tools.build_app_release import _validate_url_option

        for value in (
            "https:///app.json",
            "https://example.invalid:99999/app.json",
            "https://example.invalid:0/app.json",
            "https://user:token@example.invalid/app.json",
            "https://example.invalid/app.json#frag",
            "https://example.invalid/app.json?token=SECRET",
            "https://example.invalid/app%ZZ.json",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ReleaseError) as caught:
                    _validate_url_option(value, "--manifest-url")
                self.assertNotIn("token", str(caught.exception))
                self.assertNotIn("SECRET", str(caught.exception))
        for value in (
            "https://example.invalid/base?token=SECRET",
            "https://example.invalid/base#frag",
            "https://example.invalid/base%ZZ",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ReleaseError) as caught:
                    _validate_url_option(value, "--base-url")
                self.assertNotIn("SECRET", str(caught.exception))

    def test_run_redacts_set_cookie_headers(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        script = (
            "import sys;"
            "print('Set-Cookie: session=SECRET123; HttpOnly');"
            "print('set-cookie: other=SECRET456', file=sys.stderr)"
        )
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            run([sys.executable, "-c", script])
        combined = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn("SECRET123", combined)
        self.assertNotIn("SECRET456", combined)
        self.assertIn("<redacted>", combined)

    def test_run_replaces_unencodable_output_instead_of_failing(self):
        buffer = io.BytesIO()
        target = io.TextIOWrapper(buffer, encoding="ascii", errors="strict")
        with contextlib.redirect_stdout(target):
            run([sys.executable, "-c", "print('caf\\u00e9')"])
        target.flush()
        text = buffer.getvalue().decode("ascii")
        self.assertIn("caf", text)

    def test_run_bounds_blocked_pipe_relay(self):
        import threading
        import time

        class BlockingStream:
            def __init__(self):
                self.release = threading.Event()

            def __iter__(self):
                return self

            def __next__(self):
                self.release.wait()
                raise StopIteration

            def close(self):
                pass

        class FakeProcess:
            def __init__(self):
                self.stdout = BlockingStream()
                self.stderr = BlockingStream()

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        start = time.monotonic()
        with mock.patch("tools.build_app_release.subprocess.Popen", return_value=FakeProcess()):
            with mock.patch("tools.build_app_release.PUMP_JOIN_SECONDS", 0.2):
                with self.assertRaisesRegex(ReleaseError, "could not safely relay child output"):
                    run([sys.executable, "-c", "pass"])
        self.assertLess(time.monotonic() - start, 3)

    def test_run_grandchild_holding_pipe_does_not_hang(self):
        import time

        script = (
            "import subprocess,sys;"
            "subprocess.Popen([sys.executable,'-c','import time; time.sleep(2)']);"
            "sys.exit(0)"
        )
        start = time.monotonic()
        with (
            mock.patch("tools.build_app_release.PUMP_JOIN_SECONDS", 0.2),
            mock.patch("tools.build_app_release.CHILD_WAIT_SECONDS", 0.2),
        ):
            try:
                run([sys.executable, "-c", script])
            except ReleaseError:
                pass
        self.assertLess(time.monotonic() - start, 3)

    def test_run_failure_does_not_echo_arguments_or_urls(self):
        secret = "https://user:token@example.invalid/app.json?token=SECRET123"
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaises(ReleaseError) as caught:
                run([sys.executable, "-c", "import sys; sys.exit(3)", secret])
        combined = str(caught.exception) + stdout.getvalue() + stderr.getvalue()
        self.assertNotIn("SECRET123", combined)
        self.assertNotIn("token@", combined)
        self.assertNotIn(secret, combined)

    def test_run_redacts_child_url_and_token_output(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        script = (
            "import sys;"
            "print('https://user:token@example.invalid/app.json?token=SECRET123');"
            "print('token=SECRET123', file=sys.stderr)"
        )
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            run([sys.executable, "-c", script])
        combined = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn("SECRET123", combined)
        self.assertNotIn("token@", combined)
        self.assertIn("<redacted>", combined)

    def test_manifest_url_credentials_and_query_are_refused_safely(self):
        with self.assertRaisesRegex(ReleaseError, "must not contain credentials") as caught:
            self._release(manifest_url="https://user:token@example.invalid/app.json")
        self.assertNotIn("token@", str(caught.exception))
        with self.assertRaisesRegex(ReleaseError, "must not contain a query") as caught:
            self._release(manifest_url="https://example.invalid/app.json?token=SECRET123")
        self.assertNotIn("SECRET123", str(caught.exception))

    def test_no_build_packages_existing_release_without_rewriting_version_json(self):
        version_json = self.release_dir / "version.json"
        original = b'{"versionName": "1.2.3", "versionCode": 4}\n'
        version_json.write_bytes(original)
        result = self._release()
        self.assertEqual(version_json.read_bytes(), original)
        self.assertEqual(result["versionName"], "1.2.3")
        self.assertEqual(result["versionCode"], 4)
        manifest = json.loads((self.out / "app-update.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["versionName"], "1.2.3")
        self.assertEqual(manifest["versionCode"], 4)
        zip_path = self.out / "crabit-windows-1.2.3.zip"
        self.assertTrue(zip_path.is_file())
        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
            self.assertEqual(
                json.loads(archive.read("version.json")),
                {"versionName": "1.2.3", "versionCode": 4},
            )
        self.assertNotIn("EBWebView/Default/Login Data", names)
        self.assertIn("native_assets.json", names)
        self.assertEqual(manifest["windows"]["sha256"], self._hash(zip_path))

    def test_no_build_packages_real_flutter_layout_without_root_native_assets(self):
        (self.release_dir / "native_assets.json").unlink()
        result = self._release()
        self.assertEqual(result["versionName"], "1.2.3")
        zip_path = self.out / "crabit-windows-1.2.3.zip"
        self.assertTrue(zip_path.is_file())
        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
        self.assertNotIn("native_assets.json", names)
        self.assertIn("data/flutter_assets/NativeAssetsManifest.json", names)

    def test_no_build_does_not_create_version_json_in_source(self):
        self.assertFalse((self.release_dir / "version.json").exists())
        self._release()
        self.assertFalse((self.release_dir / "version.json").exists())

    def test_existing_mismatched_version_json_refuses_before_output(self):
        version_json = self.release_dir / "version.json"
        original = b'{"versionName": "0.9.0", "versionCode": 1}\n'
        version_json.write_bytes(original)
        with self.assertRaisesRegex(ReleaseError, "refusing to overwrite"):
            self._release()
        self.assertEqual(version_json.read_bytes(), original)
        self.assertFalse(self.out.exists())
        self.assertFalse((self.out.parent / "app-update.json").exists())

    def test_wrong_binary_version_leaves_no_manifest_or_partial_output(self):
        options = ReleaseOptions(platform="windows", version="1.2.3+4", out=self.out, no_build=True)
        with self.assertRaisesRegex(ReleaseError, "ProductVersion"):
            release(
                options,
                app=self.app,
                pubspec=self.pubspec,
                windows_release=self.release_dir,
                windows_version_reader=lambda exe: self._version_info("1.2.2", 4),
                run_command=self.fail_build,
                flutter_root=self.flutter_root,
            )
        self.assertFalse(self.out.exists())
        self.assertFalse((self.out.parent / "app-update.json").exists())

    def test_android_version_mismatch_leaves_no_output(self):
        apk = self.root / "app-release.apk"
        apk.write_bytes(b"apk")
        options = ReleaseOptions(platform="android", version="1.2.3+4", out=self.out, no_build=True)
        with self.assertRaisesRegex(ReleaseError, "APK version metadata"):
            release(
                options,
                app=self.app,
                pubspec=self.pubspec,
                android_apk=apk,
                android_version_reader=lambda path: ("1.2.2", 4),
                run_command=self.fail_build,
            )
        self.assertFalse(self.out.exists())

    def test_normal_build_is_verified_and_packaged(self):
        apk = self.root / "app-release.apk"
        apk.write_bytes(b"apk")
        commands = []
        options = ReleaseOptions(
            platform="android",
            version="1.2.3+4",
            out=self.out,
            no_build=False,
            flutter=str(self.flutter_launcher),
        )
        release(
            options,
            app=self.app,
            pubspec=self.pubspec,
            android_apk=apk,
            android_version_reader=lambda path: ("1.2.3", 4),
            run_command=commands.append,
        )
        self.assertEqual(len(commands), 1)
        self.assertEqual(
            commands[0][0],
            str(self.flutter_root / "bin" / "cache" / "dart-sdk" / "bin" / "dart.exe"),
        )
        self.assertIn("apk", commands[0])
        self.assertIn("--build-name=1.2.3", commands[0])
        self.assertTrue((self.out / "crabit-android-1.2.3.apk").is_file())
        self.assertTrue((self.out / "app-update.json").is_file())

    def test_version_path_injection_never_creates_output(self):
        options = ReleaseOptions(
            platform="windows", version="../../escape+4", out=self.out, no_build=True
        )
        with self.assertRaises(ReleaseError):
            release(
                options,
                app=self.app,
                pubspec=self.pubspec,
                windows_release=self.release_dir,
                windows_version_reader=lambda exe: self._version_info("1.2.3", 4),
                run_command=self.fail_build,
                flutter_root=self.flutter_root,
            )
        self.assertFalse(self.out.exists())

    def test_output_cannot_overlap_release_input(self):
        options = ReleaseOptions(
            platform="windows",
            version="1.2.3+4",
            out=self.release_dir / "nested",
            no_build=True,
        )
        with self.assertRaisesRegex(ReleaseError, "overlaps"):
            release(
                options,
                app=self.app,
                pubspec=self.pubspec,
                windows_release=self.release_dir,
                windows_version_reader=lambda exe: self._version_info("1.2.3", 4),
                run_command=self.fail_build,
                flutter_root=self.flutter_root,
            )

    def test_staging_cleanup_failure_is_reported(self):
        with (
            mock.patch(
                "tools.build_app_release.write_windows_version",
                side_effect=ReleaseError("forced failure"),
            ),
            mock.patch(
                "tools.build_app_release.shutil.rmtree",
                side_effect=OSError("locked"),
            ),
        ):
            with self.assertRaisesRegex(ReleaseError, "staging cleanup is incomplete") as caught:
                self._release()
        message = str(caught.exception)
        self.assertIn(".staging-", message)
        self.assertIn("forced failure", message)
        self.assertIn("locked", message)
        self.assertFalse(self.out.exists())

    def _find_rc(self):
        bases = [
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
        ]
        candidates = []
        for base in filter(None, bases):
            candidates.extend(
                glob.glob(str(Path(base) / "Windows Kits" / "10" / "bin" / "*" / "x64" / "rc.exe"))
            )
        return Path(sorted(candidates)[-1]) if candidates else None

    def _find_csc(self):
        windir = Path(os.environ.get("WINDIR", "C:/Windows"))
        candidate = windir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        return candidate if candidate.is_file() else None

    def _make_link(self, link, target):
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
            return
        except (OSError, NotImplementedError):
            pass
        if os.name == "nt":
            result = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                capture_output=True,
            )
            if result.returncode == 0:
                return
        self.skipTest("cannot create a symlink or junction in this environment")


if __name__ == "__main__":
    unittest.main()
