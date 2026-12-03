"""Nested STM32 application snapshots must validate identically in both places.

The preview/build container (``sdk/container/local_app.py``) and the archive
helper (``sdk/workshop/version_store.py``) each hash the nested application
tree in their own process.  These tests keep the two copies of the rule in
step and cover the schema-2 snapshot the workshop now produces.
"""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "sdk" / "container"))

import local_app  # noqa: E402
import project_draft  # noqa: E402
import version_store  # noqa: E402


def write_tree(root):
    (root / "components").mkdir(parents=True)
    (root / "app_clock.h").write_bytes(b"// edited face\n")
    (root / "launcher.h").write_bytes(b"// edited menu\n")
    (root / "components" / "clock_face_action.h").write_bytes(b"// shared\n")
    return root


def write_snapshot(directory, digest, image_id):
    directory.mkdir()
    app = write_tree(directory / "app")
    manifest = {
        "schema_version": 2,
        "sdk_image_id": image_id,
        "app_sha256": digest,
    }
    (directory / "snapshot.json").write_text(json.dumps(manifest), encoding="utf-8")
    return app


class FaceDigestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.image = "sha256:" + "a" * 64

    def tearDown(self):
        self.temp.cleanup()

    def test_both_implementations_agree_on_nested_trees(self):
        app = write_tree(self.root / "app")
        self.assertEqual(
            local_app.face_digest(app), version_store._face_tree(app)[0]
        )

    def test_digest_changes_with_a_nested_file(self):
        app = write_tree(self.root / "app")
        before = local_app.face_digest(app)
        (app / "components" / "clock_face_action.h").write_bytes(b"// changed\n")
        self.assertNotEqual(before, local_app.face_digest(app))

    def test_copy_and_digest_round_trip(self):
        app = write_tree(self.root / "app")
        copy = self.root / "copy"
        digest = local_app.face_tree(app, copy_to=copy)
        self.assertEqual(digest, local_app.face_digest(copy))
        self.assertTrue((copy / "components" / "clock_face_action.h").is_file())

    def test_freeze_accepts_a_nested_application_tree(self):
        app = write_tree(self.root / "app")
        receipt = local_app.freeze(app, self.root / "snap", self.image)
        self.assertEqual(receipt["schema_version"], 2)
        self.assertEqual(receipt["app_sha256"], local_app.face_digest(app))
        self.assertEqual(
            local_app.verify(self.root / "snap")["app_sha256"],
            receipt["app_sha256"],
        )


class NestedSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.image = "sha256:" + "b" * 64

    def tearDown(self):
        self.temp.cleanup()

    def snapshot(self, name="snapshot"):
        source = write_tree(self.root / "seed")
        digest = local_app.face_digest(source)
        directory = self.root / name
        write_snapshot(directory, digest, self.image)
        return directory, digest

    def test_schema_two_snapshot_is_accepted_by_both_validators(self):
        directory, digest = self.snapshot()
        self.assertEqual(local_app.verify(directory)["app_sha256"], digest)
        core = version_store._check_snapshot(directory)
        self.assertEqual(core["app_sha256"], digest)
        self.assertEqual(core["app_id"], version_store.STM32_FACE_ID)
        self.assertIn("components", core["app_directories"])
        self.assertIn("app_clock.h", core["app_files"])

    def test_nested_snapshot_restore_writes_the_same_tree(self):
        directory, digest = self.snapshot()
        core = version_store._check_snapshot(directory)
        destination = self.root / "restored"
        destination.mkdir()
        version_store._write_snapshot(destination, {"snapshot": core})
        restored = destination / "snapshot"
        self.assertEqual(local_app.face_digest(restored / "app"), digest)
        self.assertEqual(version_store._check_snapshot(restored)["app_sha256"], digest)

    def test_build_scripts_are_refused(self):
        directory, _digest = self.snapshot()
        (directory / "app" / "CMakeLists.txt").write_bytes(b"add_executable(x)\n")
        with self.assertRaises(ValueError):
            local_app.verify(directory)
        with self.assertRaises(version_store.StoreError):
            version_store._check_snapshot(directory)

    def test_links_are_refused(self):
        directory, _digest = self.snapshot()
        link = directory / "app" / "components" / "linked.h"
        try:
            link.symlink_to(directory / "app" / "app_clock.h")
        except OSError:
            self.skipTest("links are unavailable")
        with self.assertRaises(ValueError):
            local_app.verify(directory)

    def test_missing_app_clock_is_refused(self):
        directory, _digest = self.snapshot()
        (directory / "app" / "app_clock.h").unlink()
        with self.assertRaises(version_store.StoreError):
            version_store._check_snapshot(directory)

    def test_unknown_schema_is_refused(self):
        directory, digest = self.snapshot()
        manifest = json.loads((directory / "snapshot.json").read_text(encoding="utf-8"))
        manifest["schema_version"] = 3
        (directory / "snapshot.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(version_store.StoreError):
            version_store._check_snapshot(directory)


class SourceSnapshotTests(unittest.TestCase):
    """The frozen build sources validate identically in both processes."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.image = "sha256:" + "c" * 64

    def tearDown(self):
        self.temp.cleanup()

    def _snapshot(self):
        project = self.root / "project"
        for relative, data in (
            ("firmware/shared/watch_face.h", b"// faces\n"),
            (
                "firmware/stm32/Core/NanoUI/app_real/app_clock.h",
                b"// clock\n",
            ),
            ("firmware/stm32/Core/NanoUI/src/font_engine.cpp", b"// font\n"),
            (
                "firmware/stm32/Core/NanoUI/assets/generated/fonts.cpp",
                b"// generated\n",
            ),
            ("firmware/stm32/Drivers/CMSIS/x.h", b"// vendor\n"),
            ("libraries/NanoUI/src/NanoUI.h", b"// nanoui\n"),
        ):
            path = project.joinpath(*relative.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        frozen = project_draft.freeze_sources(project, self.root / "freeze")
        directory = self.root / "snapshot"
        directory.mkdir()
        (self.root / "freeze" / "sources").rename(directory / "sources")
        app = write_tree(directory / "app")
        manifest = {
            "schema_version": 2,
            "sdk_image_id": self.image,
            "app_sha256": local_app.face_digest(app),
            "sources_sha256": frozen["sources_sha256"],
            "sources": frozen["roots"],
        }
        (directory / "snapshot.json").write_text(json.dumps(manifest), encoding="utf-8")
        return directory, frozen["roots"], frozen["sources_sha256"]

    def test_sources_snapshot_is_accepted_by_both_validators(self):
        directory, roots, digest = self._snapshot()
        self.assertEqual(local_app.verify(directory)["sources_sha256"], digest)
        core = version_store._check_snapshot(directory)
        self.assertEqual(core["sources"], roots)
        self.assertEqual(core["sources_sha256"], digest)
        self.assertIn("firmware/shared/watch_face.h", core["source_files"])
        self.assertNotIn(
            "firmware/stm32/Drivers/CMSIS/x.h", core["source_files"]
        )

    def test_sources_restore_round_trips(self):
        directory, _roots, digest = self._snapshot()
        core = version_store._check_snapshot(directory)
        destination = self.root / "restored"
        destination.mkdir()
        version_store._write_snapshot(destination, {"snapshot": core})
        restored = destination / "snapshot"
        self.assertEqual(local_app.verify(restored)["sources_sha256"], digest)
        self.assertEqual(
            (restored / "sources/firmware/shared/watch_face.h").read_bytes(),
            b"// faces\n",
        )

    def test_changed_build_source_is_refused_by_both_validators(self):
        directory, _roots, _digest = self._snapshot()
        (directory / "sources/firmware/shared/watch_face.h").write_bytes(b"// changed\n")
        with self.assertRaises(ValueError):
            local_app.verify(directory)
        with self.assertRaises(version_store.StoreError):
            version_store._check_snapshot(directory)

    def test_missing_build_source_tree_is_refused(self):
        directory, _roots, _digest = self._snapshot()
        import shutil

        shutil.rmtree(directory / "sources")
        with self.assertRaises(ValueError):
            local_app.verify(directory)
        with self.assertRaises(version_store.StoreError):
            version_store._check_snapshot(directory)


class MountStagingTests(unittest.TestCase):
    """Deep snapshot folders must not reach Docker Desktop's bind-mount limit."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.image = "sha256:" + "d" * 64

    def tearDown(self):
        self.temp.cleanup()

    def _snapshot(self, depth):
        project = self.root / "project"
        source = project / "firmware" / "shared" / "watch_face.h"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"// faces\n")
        frozen = project_draft.freeze_sources(project, self.root / "freeze")
        directory = self.root
        for index in range(depth):
            directory = directory / f"level{index}"
        directory.mkdir(parents=True, exist_ok=True)
        snapshot = directory / "snapshot"
        snapshot.mkdir()
        (self.root / "freeze" / "sources").rename(snapshot / "sources")
        app = write_tree(snapshot / "app")
        manifest = {
            "schema_version": 2,
            "sdk_image_id": self.image,
            "app_sha256": local_app.face_digest(app),
            "sources_sha256": frozen["sources_sha256"],
            "sources": frozen["roots"],
        }
        (snapshot / "snapshot.json").write_text(json.dumps(manifest), encoding="utf-8")
        return snapshot

    def _preview_mounts(self, snapshot):
        captured = []

        class Result:
            returncode = 0

        def run(command, *args, **kwargs):
            captured.append(command)
            return Result()

        with mock.patch.object(local_app.subprocess, "run", run):
            self.assertEqual(local_app.docker_run(snapshot, action="preview"), 0)
        command = captured[0]
        return [
            command[index + 1].split("src=", 1)[1].split(",dst=", 1)[0]
            for index, value in enumerate(command)
            if value == "--mount"
        ]

    def test_deep_snapshot_sources_are_mounted_from_a_short_copy(self):
        snapshot = self._snapshot(depth=10)
        mounts = self._preview_mounts(snapshot)
        self.assertTrue(mounts)
        self.assertTrue(all("crabit-mount-" in str(Path(m)) for m in mounts))
        self.assertTrue(all(len(Path(m).parts) <= 16 for m in mounts))
        self.assertTrue(all(not Path(m).exists() for m in mounts))
        self.assertTrue((snapshot / "sources/firmware/shared/watch_face.h").is_file())
        local_app.verify(snapshot)

    def test_shallow_snapshot_mounts_the_snapshot_directly(self):
        snapshot = self._snapshot(depth=0)
        mounts = self._preview_mounts(snapshot)
        self.assertTrue(mounts)
        self.assertTrue(all("crabit-mount-" not in str(Path(m)) for m in mounts))
        self.assertTrue(
            all(Path(m).is_relative_to(snapshot / "sources") for m in mounts)
        )

    def test_mount_depth_counts_absolute_components(self):
        base = Path(self.root.anchor or "/")
        self.assertFalse(local_app.mount_too_deep(base / Path(*["x"] * 15)))
        self.assertTrue(local_app.mount_too_deep(base / Path(*["x"] * 16)))


if __name__ == "__main__":
    unittest.main()
