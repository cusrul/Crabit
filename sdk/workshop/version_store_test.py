"""Tests for the persistent Docker App Workshop version archive."""

import base64
from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parent))
import version_store as store  # noqa: E402


REPO_ROOT = Path(store.__file__).resolve().parents[2]
IMAGE = "sha256:" + "d" * 64
OTHER_IMAGE = "sha256:" + "e" * 64
BUILT_AT = "2026-01-02T03:04:05.123456Z"
BUILT_NS = 1767323045_123456000
PROVENANCE = (
    "/home/wsl/.local/share/crabit/sdk-workshop/sessions/session-aabbccdd/" "version-11223344"
)


def _load_local_app():
    path = REPO_ROOT / "sdk" / "container" / "local_app.py"
    spec = importlib.util.spec_from_file_location("crabit_archive_local_app", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


local_app = _load_local_app()


def _write_app(directory, *, app_id="draft", title="Draft"):
    directory.mkdir(parents=True, exist_ok=True)
    spec = {
        "schema_version": 1,
        "id": app_id,
        "title": title,
        "header": "app.h",
    }
    (directory / "app.json").write_bytes(
        (json.dumps(spec, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    (directory / "app.h").write_bytes(b"#pragma once\nnamespace crabit_app { void build(); }\n")
    (directory / "timer_model.h").write_bytes(b"#pragma once\n")
    return directory


def _version(parent, *, app_id="draft", image=IMAGE, built_ns=BUILT_NS, build_tail="1"):
    unique = secrets.token_hex(4)
    source = parent / f"version-{unique}"
    app = _write_app(source / "snapshot" / "app", app_id=app_id)
    app_sha256 = local_app.app_digest(app)
    snapshot = {
        "schema_version": 1,
        "sdk_image_id": image,
        "app_sha256": app_sha256,
    }
    (source / "snapshot" / "snapshot.json").write_text(
        json.dumps(snapshot) + "\n", encoding="utf-8"
    )
    export = source / "export"
    export.mkdir()
    elf = b"\x7fELF" + (b"A7" * 1000) + build_tail.encode("ascii")
    elf_sha256 = hashlib.sha256(elf).hexdigest()
    build_id = (build_tail * 32)[:32].lower()
    artifact = {
        "schema_version": 1,
        "target": store.A7_TARGET,
        "app_id": app_id,
        "elf": store.ELF_NAME,
        "sha256": elf_sha256,
        "build_id": build_id,
    }
    artifact_bytes = (json.dumps(artifact) + "\n").encode("utf-8")
    (export / store.ARTIFACT_NAME).write_bytes(artifact_bytes)
    (export / store.ELF_NAME).write_bytes(elf)
    receipt = {
        "ok": True,
        "target": store.A7_TARGET,
        "app_id": app_id,
        "build_id": build_id,
        "sha256": elf_sha256,
        "layout": store.A7_LAYOUT,
        "payload_bytes": 100,
        "capacity_bytes": 200,
        "spare_raw_bytes": 100,
        "artifact": f"{PROVENANCE}/export/{store.ARTIFACT_NAME}",
        "elf": f"{PROVENANCE}/export/{store.ELF_NAME}",
        "written": False,
        "app_verified": False,
        "app_sha256": app_sha256,
        "sdk_image_id": image,
    }
    receipt_bytes = (json.dumps(receipt) + "\n").encode("utf-8")
    receipt_path = source / store.RECEIPT_NAME
    receipt_path.write_bytes(receipt_bytes)
    os.utime(receipt_path, ns=(built_ns, built_ns))
    return {
        "source": source,
        "app": app,
        "artifact": artifact_bytes,
        "elf": elf,
        "receipt": receipt_bytes,
        "app_sha256": app_sha256,
        "elf_sha256": elf_sha256,
        "build_id": build_id,
    }


class VersionSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.info = _version(self.parent)

    def test_valid_source_builds_the_full_record(self):
        record = store.validate_version_source(self.info["source"], IMAGE)
        self.assertEqual(set(record), set(store.RECORD_KEYS))
        self.assertEqual(record["id"], "0" * 32)
        self.assertEqual(record["app_id"], "draft")
        self.assertEqual(record["app_sha256"], self.info["app_sha256"])
        self.assertEqual(record["sdk_image_id"], IMAGE)
        self.assertEqual(record["build_id"], self.info["build_id"])
        self.assertEqual(record["built_at"], BUILT_AT)
        self.assertEqual(record["elf_sha256"], self.info["elf_sha256"])
        self.assertEqual(
            record["artifact_sha256"],
            hashlib.sha256(self.info["artifact"]).hexdigest(),
        )
        self.assertEqual(
            record["receipt_sha256"],
            hashlib.sha256(self.info["receipt"]).hexdigest(),
        )
        self.assertEqual(record["payload_bytes"], 100)
        self.assertEqual(record["capacity_bytes"], 200)
        self.assertEqual(record["spare_raw_bytes"], 100)

    def test_app_digest_matches_the_existing_container_freeze(self):
        snapshot = json.loads((self.info["source"] / "snapshot" / "snapshot.json").read_text())
        self.assertEqual(snapshot["app_sha256"], local_app.app_digest(self.info["app"]))

    def test_missing_extra_and_incomplete_members_fail_closed(self):
        (self.info["source"] / store.RECEIPT_NAME).unlink()
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)
        (self.info["source"] / store.RECEIPT_NAME).write_bytes(self.info["receipt"])
        (self.info["source"] / "notes.txt").write_text("extra")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)
        (self.info["source"] / "notes.txt").unlink()
        (self.info["source"] / "export" / "extra.bin").write_bytes(b"x")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)

    def test_a_wrapper_build_receipt_inside_the_export_is_ignored(self):
        export = self.info["source"] / "export"
        (export / store.RECEIPT_NAME).write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "action": "build-a7",
                    "target": store.A7_TARGET,
                    "app_sha256": "a" * 64,
                    "sdk_image_id": IMAGE,
                    "members": {},
                }
            ),
            encoding="utf-8",
        )
        record = store.validate_version_source(self.info["source"], IMAGE)
        self.assertEqual(
            record["artifact_sha256"],
            hashlib.sha256(self.info["artifact"]).hexdigest(),
        )
        self.assertEqual(record["elf_sha256"], self.info["elf_sha256"])

    def test_changed_app_and_mismatched_digests_fail_closed(self):
        with (self.info["app"] / "app.h").open("ab") as stream:
            stream.write(b"// changed\n")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)

    def test_wrong_sdk_image_or_build_id_fails_closed(self):
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], OTHER_IMAGE)
        artifact_path = self.info["source"] / "export" / store.ARTIFACT_NAME
        artifact = json.loads(artifact_path.read_text())
        artifact["build_id"] = "f" * 32
        artifact_path.write_text(json.dumps(artifact) + "\n")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)

    def test_wrong_app_id_or_receipt_flags_fail_closed(self):
        receipt_path = self.info["source"] / store.RECEIPT_NAME
        receipt = json.loads(receipt_path.read_text())
        receipt["written"] = True
        receipt_path.write_text(json.dumps(receipt) + "\n")
        os.utime(receipt_path, ns=(BUILT_NS, BUILT_NS))
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)

    def test_bad_provenance_paths_fail_closed(self):
        receipt_path = self.info["source"] / store.RECEIPT_NAME
        original = json.loads(receipt_path.read_text())
        for field, value in (
            ("artifact", "/home/wsl/version/artifact.json"),
            ("artifact", "relative/export/artifact.json"),
            ("artifact", "/home/wsl/version\\export\\artifact.json"),
            ("elf", "/home/wsl/not-export/elf"),
            ("elf", f"{PROVENANCE}/export/not-the-elf"),
        ):
            receipt = dict(original)
            receipt[field] = value
            receipt_path.write_text(json.dumps(receipt) + "\n")
            with self.assertRaises(store.StoreError, msg=field):
                store.validate_version_source(self.info["source"], IMAGE)

    def test_malformed_artifact_and_sizes_fail_closed(self):
        artifact_path = self.info["source"] / "export" / store.ARTIFACT_NAME
        artifact = json.loads(artifact_path.read_text())
        artifact["extra"] = 1
        artifact_path.write_text(json.dumps(artifact) + "\n")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)

        artifact.pop("extra")
        artifact["schema_version"] = True
        artifact_path.write_text(json.dumps(artifact) + "\n")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)

        artifact["schema_version"] = 1
        artifact_path.write_text(json.dumps(artifact) + "\n")
        receipt_path = self.info["source"] / store.RECEIPT_NAME
        receipt = json.loads(receipt_path.read_text())
        receipt["spare_raw_bytes"] = 1
        receipt_path.write_text(json.dumps(receipt) + "\n")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)

    def test_oversize_elf_fails_before_hashing(self):
        with mock.patch.object(store, "MAX_ELF_BYTES", 100):
            with self.assertRaises(store.StoreError):
                store.validate_version_source(self.info["source"], IMAGE)

    def test_hard_linked_app_file_is_rejected(self):
        original = self.info["app"] / "timer_model.h"
        linked = self.info["app"] / "timer_model_2.h"
        try:
            os.link(original, linked)
        except OSError:
            self.skipTest("hard links are unavailable on this filesystem")
        with self.assertRaises(store.StoreError):
            store.validate_version_source(self.info["source"], IMAGE)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.store_root = self.parent / "store"
        (self.store_root / "versions").mkdir(parents=True)
        (self.store_root / "format").write_bytes(store.STORE_FORMAT)
        self.patches = [
            mock.patch.object(store, "STORE_MOUNT", str(self.store_root)),
            mock.patch.object(store, "SOURCE_MOUNT", str(self.parent / "source")),
            mock.patch.object(store, "DEST_MOUNT", str(self.parent / "destination")),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_publish_list_restore_and_bundle_round_trip(self):
        info = _version(self.parent)
        with mock.patch.object(store, "SOURCE_MOUNT", str(info["source"])):
            record = store._publish_in_archive(IMAGE)
        self.assertEqual(set(record), set(store.RECORD_KEYS))
        self.assertRegex(record["id"], r"^[0-9a-f]{32}$")
        self.assertEqual(record["built_at"], BUILT_AT)
        version = self.store_root / "versions" / record["id"]
        self.assertEqual({entry.name for entry in version.iterdir()}, set(store.STORED_ENTRIES))
        stored_record = json.loads((version / store.RECORD_NAME).read_text())
        self.assertEqual(stored_record, record)

        listed = store._list_in_archive(IMAGE)
        self.assertEqual(listed, {"versions": [record]})
        self.assertEqual(store._list_in_archive(OTHER_IMAGE), {"versions": []})

        destination = self.parent / "destination"
        destination.mkdir()
        self.assertEqual(store._restore_in_archive(IMAGE, record["id"]), record)
        self.assertEqual(sorted(entry.name for entry in destination.iterdir()), ["snapshot"])
        self.assertFalse((destination / "export").exists())
        self.assertFalse((destination / store.RECEIPT_NAME).exists())
        self.assertEqual(
            (destination / "snapshot" / store.SNAPSHOT_NAME).read_bytes(),
            (info["source"] / "snapshot" / store.SNAPSHOT_NAME).read_bytes(),
        )
        for name in ("app.json", "app.h", "timer_model.h"):
            self.assertEqual(
                (destination / "snapshot" / "app" / name).read_bytes(),
                (info["app"] / name).read_bytes(),
            )

        bundle = store._bundle_in_archive(IMAGE, record["id"])
        self.assertEqual(bundle["version"], record)
        self.assertEqual(base64.b64decode(bundle["artifact_b64"]), info["artifact"])
        self.assertEqual(base64.b64decode(bundle["elf_b64"]), info["elf"])

    def test_publish_is_immutable_and_list_is_newest_first(self):
        older = _version(self.parent, built_ns=BUILT_NS, build_tail="a")
        newer = _version(self.parent, built_ns=BUILT_NS + 2_000_000, build_tail="b")
        with mock.patch.object(store, "SOURCE_MOUNT", str(older["source"])):
            first = store._publish_in_archive(IMAGE)
        with mock.patch.object(store, "SOURCE_MOUNT", str(newer["source"])):
            second = store._publish_in_archive(IMAGE)
        self.assertNotEqual(first["id"], second["id"])
        listed = store._list_in_archive(IMAGE)["versions"]
        self.assertEqual([item["id"] for item in listed], [second["id"], first["id"]])
        self.assertEqual(len([entry for entry in (self.store_root / "versions").iterdir()]), 2)

    def test_invalid_publish_leaves_no_archive_entry(self):
        info = _version(self.parent)
        (info["source"] / "export" / "extra.bin").write_bytes(b"x")
        with mock.patch.object(store, "SOURCE_MOUNT", str(info["source"])):
            with self.assertRaises(store.StoreError):
                store._publish_in_archive(IMAGE)
        self.assertEqual(list((self.store_root / "versions").iterdir()), [])

    def test_tampered_record_or_artifact_fails_closed(self):
        info = _version(self.parent)
        with mock.patch.object(store, "SOURCE_MOUNT", str(info["source"])):
            record = store._publish_in_archive(IMAGE)
        version = self.store_root / "versions" / record["id"]
        record_path = version / store.RECORD_NAME
        original = record_path.read_bytes()
        changed = dict(record)
        changed["payload_bytes"] = 99
        changed["spare_raw_bytes"] = 101
        record_path.write_text(json.dumps(changed) + "\n")
        with self.assertRaises(store.StoreError):
            store._list_in_archive(IMAGE)
        record_path.write_bytes(original)

        elf_path = version / "export" / store.ELF_NAME
        elf_path.write_bytes(elf_path.read_bytes() + b"tamper")
        with self.assertRaises(store.StoreError):
            store._load_stored(version, IMAGE, record["id"])
        with self.assertRaises(store.StoreError):
            store._bundle_in_archive(IMAGE, record["id"])

    def test_restore_refuses_non_empty_destination(self):
        info = _version(self.parent)
        with mock.patch.object(store, "SOURCE_MOUNT", str(info["source"])):
            record = store._publish_in_archive(IMAGE)
        destination = self.parent / "destination"
        destination.mkdir()
        (destination / "existing").write_text("x")
        with self.assertRaises(store.StoreError):
            store._restore_in_archive(IMAGE, record["id"])

    def test_staging_leftovers_are_ignored(self):
        info = _version(self.parent)
        with mock.patch.object(store, "SOURCE_MOUNT", str(info["source"])):
            record = store._publish_in_archive(IMAGE)
        (self.store_root / "versions" / ".tmp-leftover").mkdir()
        self.assertEqual(store._list_in_archive(IMAGE), {"versions": [record]})

    def test_unexpected_archive_entry_fails_closed(self):
        info = _version(self.parent)
        with mock.patch.object(store, "SOURCE_MOUNT", str(info["source"])):
            store._publish_in_archive(IMAGE)
        (self.store_root / "versions" / "not-a-version").mkdir()
        with self.assertRaises(store.StoreError):
            store._list_in_archive(IMAGE)

    def test_missing_store_marker_fails_closed(self):
        (self.store_root / "format").unlink()
        with self.assertRaises(store.StoreError):
            store._list_in_archive(IMAGE)


class HelperCommandTests(unittest.TestCase):
    def setUp(self):
        self.image = IMAGE
        self.docker = store._Docker(
            self.image,
            "crabit-sdk-workshop-versions-test-abc",
            uid=1000,
            gid=1000,
            code_path=Path("/repo/sdk/workshop/version_store.py"),
        )

    def test_helper_command_is_hardened_and_separates_mounts(self):
        command = self.docker._helper_command(
            ["publish", self.image],
            source=Path("/home/wsl/session/version"),
            read_only_store=False,
        )
        self.assertEqual(command[:5], ["run", "--rm", "--pull=never", "--network", "none"])
        self.assertIn("--read-only", command)
        self.assertIn("--cap-drop", command)
        self.assertIn("no-new-privileges", command)
        self.assertIn("--entrypoint", command)
        self.assertEqual(command[command.index("--entrypoint") + 1], "python3")
        self.assertEqual(command[-3:], ["__archive", "publish", self.image])
        mounts = [command[index + 1] for index, value in enumerate(command) if value == "--mount"]
        volume = [mount for mount in mounts if "dst=/store" in mount]
        source = [mount for mount in mounts if "dst=/source" in mount]
        code = [mount for mount in mounts if f"dst={store.HELPER_PATH}" in mount]
        self.assertEqual(len(volume), 1)
        self.assertNotIn("readonly", volume[0])
        self.assertEqual(len(source), 1)
        self.assertTrue(source[0].endswith(",readonly"))
        self.assertEqual(len(code), 1)
        self.assertTrue(code[0].endswith(",readonly"))
        self.assertIn(self.image, command)
        self.assertNotIn("--privileged", command)
        self.assertNotIn("--device", command)
        self.assertFalse(any("docker.sock" in value for value in command))

    def test_restore_mounts_the_volume_read_only(self):
        command = self.docker._helper_command(
            ["restore", self.image, "a" * 32],
            destination=Path("/home/wsl/session/restore"),
            read_only_store=True,
        )
        mounts = [command[index + 1] for index, value in enumerate(command) if value == "--mount"]
        volume = [mount for mount in mounts if "dst=/store" in mount][0]
        destination = [mount for mount in mounts if "dst=/dest" in mount][0]
        self.assertTrue(volume.endswith(",readonly"))
        self.assertNotIn("readonly", destination)

    def test_root_shim_has_only_the_volume_mount_and_no_devices(self):
        calls = []

        def capture(arguments, *, timeout):
            calls.append(arguments)
            return subprocess.CompletedProcess(arguments, 0, "", "")

        with mock.patch.object(self.docker, "_run", side_effect=capture):
            self.docker._initialize_volume()
        self.assertEqual(len(calls), 1)
        command = calls[0]
        self.assertEqual(command[0], "run")
        self.assertIn("--read-only", command)
        self.assertIn("--network", command)
        self.assertIn("none", command)
        self.assertIn("--user", command)
        self.assertEqual(command[command.index("--user") + 1], "0:0")
        mounts = [command[index + 1] for index, value in enumerate(command) if value == "--mount"]
        self.assertEqual(len(mounts), 1)
        self.assertIn("dst=/store", mounts[0])
        self.assertNotIn("--device", command)
        self.assertFalse(any("docker.sock" in value for value in command))


class ValidationTests(unittest.TestCase):
    def test_wsl_path_rules(self):
        self.assertTrue(store._is_wsl_native("/home/wsl/session"))
        self.assertTrue(store._is_wsl_native("/tmp/session"))
        self.assertFalse(store._is_wsl_native("/mnt/c/Users/session"))
        self.assertFalse(store._is_wsl_native("relative/session"))
        self.assertFalse(store._is_wsl_native("C:\\Users\\session"))
        self.assertFalse(store._is_wsl_native("/"))
        self.assertEqual(store._wsl_absolute("/home/wsl/a/", "Path"), "/home/wsl/a")
        for value in ("relative", "/home/../mnt/c", "C:\\temp", "/", "//server/share"):
            with self.assertRaises(store.StoreError):
                store._wsl_absolute(value, "Path")

    def test_dedicated_volume_names_and_test_override(self):
        self.assertEqual(store._resolve_volume(None, 1000), "crabit-sdk-workshop-versions-1000")
        with mock.patch.dict(
            os.environ,
            {"CRABIT_VERSION_STORE_TEST_VOLUME": ("crabit-sdk-workshop-versions-test-unit")},
        ):
            self.assertEqual(
                store._resolve_volume(None, 1000),
                "crabit-sdk-workshop-versions-test-unit",
            )
        with mock.patch.dict(
            os.environ,
            {"CRABIT_VERSION_STORE_TEST_VOLUME": "crabit-sdk-workshop-opencode-data"},
        ):
            with self.assertRaises(store.StoreError):
                store._resolve_volume(None, 1000)
        with mock.patch.dict(
            os.environ,
            {"CRABIT_VERSION_STORE_TEST_VOLUME": "crabit-sdk-workshop-versions-test-"},
        ):
            with self.assertRaises(store.StoreError):
                store._resolve_volume(None, 1000)
        with self.assertRaises(store.StoreError):
            store._resolve_volume("vscode", 1000)

    def test_record_and_bundle_validation(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        info = _version(Path(temp.name))
        record = store.validate_version_source(info["source"], IMAGE)
        record["id"] = "b" * 32
        store._check_record(record, IMAGE, record["id"])
        bundle = {
            "version": record,
            "artifact_b64": base64.b64encode(info["artifact"]).decode("ascii"),
            "elf_b64": base64.b64encode(info["elf"]).decode("ascii"),
        }
        self.assertEqual(store._check_bundle(bundle, IMAGE, record["id"]), bundle)
        broken = dict(bundle)
        broken["artifact_b64"] = base64.b64encode(b"other").decode("ascii")
        with self.assertRaises(store.StoreError):
            store._check_bundle(broken, IMAGE, record["id"])
        broken = dict(bundle)
        broken["version"] = dict(record, id="c" * 32)
        with self.assertRaises(store.StoreError):
            store._check_bundle(broken, IMAGE, record["id"])


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "sessions"

    def test_session_creates_an_isolated_timer_draft(self):
        first = Path(store.create_session(root=self.root, require_wsl_native=False))
        second = Path(store.create_session(root=self.root, require_wsl_native=False))
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, self.root.resolve())
        self.assertRegex(first.name, r"^session-")
        self.assertEqual(json.loads((first / "draft" / "app.json").read_text())["id"], "draft")
        self.assertTrue((first / "draft" / "app.h").is_file())
        self.assertTrue((first / "draft" / "timer_model.h").is_file())
        self.assertEqual(sorted(entry.name for entry in first.iterdir()), ["draft"])

    def test_session_copies_the_selected_source_read_only(self):
        source = Path(self.temp.name) / "source"
        _write_app(source, app_id="custom_app", title="Custom")
        source_bytes = {
            name: (source / name).read_bytes() for name in ("app.json", "app.h", "timer_model.h")
        }
        session = Path(store.create_session(source, root=self.root, require_wsl_native=False))
        self.assertEqual(
            json.loads((session / "draft" / "app.json").read_text())["id"],
            "custom_app",
        )
        for name, data in source_bytes.items():
            self.assertEqual((session / "draft" / name).read_bytes(), data)
            self.assertEqual((source / name).read_bytes(), data)
        self.assertEqual(sorted(entry.name for entry in session.iterdir()), ["draft"])

    def test_failed_session_leaves_no_partial_folder(self):
        source = Path(self.temp.name) / "source"
        _write_app(source)
        (source / "README.md").write_text("not part of an App")
        with self.assertRaises(ValueError):
            store.create_session(source, root=self.root, require_wsl_native=False)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_session_refuses_a_drvfs_root(self):
        with self.assertRaises(store.StoreError):
            store.create_session(
                root=Path("/mnt/c/Users/example/sessions"),
                require_wsl_native=True,
            )


class CliTests(unittest.TestCase):
    def _record(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        info = _version(Path(temp.name))
        record = store.validate_version_source(info["source"], IMAGE)
        record["id"] = "a" * 32
        return record

    def test_list_output_and_restore_contract(self):
        output = io.StringIO()
        with mock.patch.object(store, "list_versions", return_value={"versions": []}):
            with redirect_stdout(output):
                self.assertEqual(store.main(["list", IMAGE]), 0)
        self.assertEqual(json.loads(output.getvalue()), {"versions": []})

        record = self._record()
        output = io.StringIO()
        with mock.patch.object(store, "restore", return_value=record) as called:
            with redirect_stdout(output):
                self.assertEqual(
                    store.main(["restore", IMAGE, record["id"], "/home/wsl/stage"]),
                    0,
                )
        self.assertEqual(json.loads(output.getvalue()), record)
        called.assert_called_once_with(IMAGE, record["id"], "/home/wsl/stage")

    def test_publish_and_bundle_output_contract(self):
        record = self._record()
        output = io.StringIO()
        with mock.patch.object(store, "publish", return_value=record) as called:
            with redirect_stdout(output):
                self.assertEqual(store.main(["publish", IMAGE, "/home/wsl/version"]), 0)
        self.assertEqual(json.loads(output.getvalue()), record)
        called.assert_called_once_with(IMAGE, "/home/wsl/version")

        bundle = {
            "version": record,
            "artifact_b64": base64.b64encode(b"{}").decode("ascii"),
            "elf_b64": base64.b64encode(b"elf").decode("ascii"),
        }
        output = io.StringIO()
        with mock.patch.object(store, "bundle", return_value=bundle) as called:
            with redirect_stdout(output):
                self.assertEqual(store.main(["bundle", IMAGE, record["id"]]), 0)
        self.assertEqual(json.loads(output.getvalue()), bundle)
        called.assert_called_once_with(IMAGE, record["id"])

    def test_session_output_and_source_validation(self):
        output = io.StringIO()
        with mock.patch.object(
            store, "create_session", return_value="/home/wsl/sessions/session-a"
        ) as called:
            with redirect_stdout(output):
                self.assertEqual(store.main(["session", "--source", "/home/wsl/app"]), 0)
        self.assertEqual(json.loads(output.getvalue()), {"session": "/home/wsl/sessions/session-a"})
        self.assertEqual(called.call_args.args, (Path("/home/wsl/app"),))
        error = io.StringIO()
        with mock.patch("sys.stderr", error):
            self.assertEqual(store.main(["session", "--source", "relative/app"]), 1)
        self.assertIn("absolute WSL path", error.getvalue())

    def test_errors_are_short_and_exit_nonzero(self):
        error = io.StringIO()
        with mock.patch.object(store, "list_versions", side_effect=store.StoreError("bad archive")):
            with mock.patch("sys.stderr", error):
                self.assertEqual(store.main(["list", IMAGE]), 1)
        self.assertIn("bad archive", error.getvalue())
        self.assertNotIn("Traceback", error.getvalue())


@unittest.skipUnless(
    os.environ.get("CRABIT_VERSION_STORE_TEST_IMAGE")
    and os.environ.get("CRABIT_VERSION_STORE_TEST_VOLUME"),
    "set CRABIT_VERSION_STORE_TEST_IMAGE and CRABIT_VERSION_STORE_TEST_VOLUME",
)
class DockerRoundTripTests(unittest.TestCase):
    """Opt-in real Docker smoke; uses only a dedicated test volume."""

    def test_real_archive_round_trip_and_session(self):
        image = os.environ["CRABIT_VERSION_STORE_TEST_IMAGE"]
        volume = os.environ["CRABIT_VERSION_STORE_TEST_VOLUME"]
        self.assertTrue(volume.startswith(store.TEST_VOLUME_PREFIX))
        self.assertRegex(image, r"^sha256:[0-9a-f]{64}$")
        self.assertIsNotNone(shutil.which("docker"))
        temp = TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        try:
            root = Path(temp.name)
            older = _version(root, image=image, built_ns=BUILT_NS, build_tail="a")
            newer = _version(root, image=image, built_ns=BUILT_NS + 2_000_000, build_tail="b")
            first = store.publish(image, older["source"])
            second = store.publish(image, newer["source"])
            self.assertNotEqual(first["id"], second["id"])
            self.assertEqual(second["elf_sha256"], newer["elf_sha256"])

            rejected = _version(root, image=image, built_ns=BUILT_NS + 3_000_000, build_tail="c")
            (rejected["source"] / "export" / "extra.bin").write_bytes(b"x")
            with self.assertRaises(store.StoreError):
                store.publish(image, rejected["source"])

            listed = store.list_versions(image)
            self.assertEqual(
                [item["id"] for item in listed["versions"]],
                [second["id"], first["id"]],
            )
            destination = root / "restored"
            self.assertEqual(store.restore(image, second["id"], destination), second)
            self.assertEqual(sorted(entry.name for entry in destination.iterdir()), ["snapshot"])
            self.assertFalse((destination / "export").exists())
            bundle = store.bundle(image, second["id"])
            self.assertEqual(base64.b64decode(bundle["artifact_b64"]), newer["artifact"])
            self.assertEqual(base64.b64decode(bundle["elf_b64"]), newer["elf"])

            session = Path(store.create_session(root=root / "sessions", require_wsl_native=True))
            self.assertTrue((session / "draft" / "app.json").is_file())
        finally:
            subprocess.run(
                ["docker", "volume", "rm", "-f", volume],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


if __name__ == "__main__":
    unittest.main()
