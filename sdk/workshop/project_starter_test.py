"""Tests for creating a writable stage from a shipped workshop starter."""

import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parent))
import project_draft as draft  # noqa: E402
import workspace  # noqa: E402


def _write(root, relative, data):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _measure(root, limits):
    return draft._hash_tree(root, limits)


def _manifest(project):
    project_result = _measure(project, draft._project_limits())
    app_result = _measure(
        project / draft.APP_REAL_RELATIVE, draft._app_limits()
    )
    return {
        "schema_version": draft.SCHEMA_VERSION,
        "kind": draft.KIND_STAGE,
        "commit": "1" * 40,
        "tree": "2" * 40,
        "project": {
            "relative": draft.PROJECT_DIR,
            "readonly": False,
            "sha256": project_result.digest,
            "files": project_result.files,
            "bytes": project_result.total_bytes,
        },
        "app": {
            "relative": f"{draft.PROJECT_DIR}/{draft.APP_REAL_RELATIVE}",
            "repo_relative": draft.APP_REAL_RELATIVE,
            "sha256": app_result.digest,
            "files": app_result.files,
            "bytes": app_result.total_bytes,
        },
        "excluded": ["firmware/stm32/Core/NanoUI/assets/fonts"],
    }


def _write_manifest(starter, manifest):
    (Path(starter) / draft.STAGE_MANIFEST).write_bytes(
        (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    )


class _StarterCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="crabit-starter-test-"))
        self.addCleanup(draft._force_remove, self.root)

    def starter(self, base=None):
        base = self.root if base is None else Path(base)
        starter = base / "workshop-starter"
        project = starter / draft.PROJECT_DIR
        app = project / draft.APP_REAL_RELATIVE
        _write(project, "README.md", b"shipped stage view\n")
        _write(project, "firmware/stm32/Core/NanoUI/src/font_engine.cpp", b"// font\n")
        _write(app, "app_clock.h", b"#pragma once\n// clock\n")
        _write(app, "components/face_view.h", b"#pragma once\n// face\n")
        manifest = _manifest(project)
        _write_manifest(starter, manifest)
        return starter, manifest

    def assertRejected(self, starter, destination):
        with self.assertRaises(draft.ProjectDraftError):
            draft.init_starter(starter, destination)
        self.assertFalse(destination.exists())


class InitStarterTests(_StarterCase):
    def test_init_starter_copies_a_validated_writable_view(self):
        starter, manifest = self.starter()
        manifest_bytes = (starter / draft.STAGE_MANIFEST).read_bytes()
        destination = self.root / "session"

        with mock.patch.object(
            draft, "_git", side_effect=AssertionError("Git must not run")
        ):
            result = draft.init_starter(starter, destination)

        self.assertEqual(result["action"], "init-starter")
        self.assertEqual(result["starter"], str(starter.resolve()))
        self.assertEqual(result["root"], str(destination))
        self.assertEqual(result["commit"], manifest["commit"])
        self.assertEqual(result["tree"], manifest["tree"])
        self.assertEqual(result["project"], str(destination / draft.PROJECT_DIR))
        self.assertEqual(result["draft"], result["project"])
        self.assertEqual(result["writable"], result["project"])
        self.assertEqual(result["writable_relative"], "")
        self.assertFalse(result["project_readonly"])
        self.assertEqual(result["excluded"], manifest["excluded"])
        self.assertEqual(
            set(path.name for path in destination.iterdir()),
            {draft.PROJECT_DIR, draft.STAGE_MANIFEST},
        )
        self.assertEqual(
            (destination / draft.STAGE_MANIFEST).read_bytes(), manifest_bytes
        )

        project = destination / draft.PROJECT_DIR
        app = project / draft.APP_REAL_RELATIVE
        self.assertEqual((project / "README.md").read_bytes(), b"shipped stage view\n")
        self.assertEqual(
            (app / "components/face_view.h").read_bytes(),
            b"#pragma once\n// face\n",
        )
        self.assertEqual(result["project_sha256"], draft.tree_digest(project))
        self.assertEqual(result["app_sha256"], draft.tree_digest(app))
        self.assertEqual(result["project_sha256"], manifest["project"]["sha256"])
        self.assertEqual(result["app_sha256"], manifest["app"]["sha256"])
        self.assertEqual(result["app"], str(app))

        self.assertTrue(project.stat().st_mode & stat.S_IWUSR)
        self.assertTrue((project / "README.md").stat().st_mode & stat.S_IWUSR)
        self.assertTrue((app / "app_clock.h").stat().st_mode & stat.S_IWUSR)
        (app / "app_clock.h").write_bytes(b"edited in the draft\n")
        self.assertEqual((app / "app_clock.h").read_bytes(), b"edited in the draft\n")
        self.assertEqual(
            (starter / draft.PROJECT_DIR / draft.APP_REAL_RELATIVE / "app_clock.h").read_bytes(),
            b"#pragma once\n// clock\n",
        )
        self.assertFalse(any(path.name == ".git" for path in destination.rglob("*")))

    def test_init_starter_rejects_malformed_starters(self):
        def tamper_project_sha(starter, manifest):
            manifest["project"]["sha256"] = "0" * 64
            _write_manifest(starter, manifest)

        def tamper_app_sha(starter, manifest):
            manifest["app"]["sha256"] = "0" * 64
            _write_manifest(starter, manifest)

        def wrong_kind(starter, manifest):
            manifest["kind"] = "something-else"
            _write_manifest(starter, manifest)

        def wrong_schema(starter, manifest):
            manifest["schema_version"] = 2
            _write_manifest(starter, manifest)

        def wrong_commit(starter, manifest):
            manifest["commit"] = "not-a-commit"
            _write_manifest(starter, manifest)

        def read_only(starter, manifest):
            manifest["project"]["readonly"] = True
            _write_manifest(starter, manifest)

        def wrong_counts(starter, manifest):
            manifest["project"]["files"] += 1
            _write_manifest(starter, manifest)

        def unsafe_excluded(starter, manifest):
            manifest["excluded"] = ["../escape"]
            _write_manifest(starter, manifest)

        def unsorted_excluded(starter, manifest):
            manifest["excluded"] = ["z/path", "a/path"]
            _write_manifest(starter, manifest)

        def extra_entry(starter, manifest):
            _write(starter, "notes.txt", b"unshipped\n")

        def no_manifest(starter, manifest):
            (starter / draft.STAGE_MANIFEST).unlink()

        def no_clock(starter, manifest):
            (
                starter
                / draft.PROJECT_DIR
                / draft.APP_REAL_RELATIVE
                / "app_clock.h"
            ).unlink()

        def no_app(starter, manifest):
            app = starter / draft.PROJECT_DIR / draft.APP_REAL_RELATIVE
            for path in sorted(app.rglob("*"), reverse=True):
                if path.is_file():
                    path.unlink()
                else:
                    path.rmdir()
            app.rmdir()

        cases = {
            "project-sha": tamper_project_sha,
            "app-sha": tamper_app_sha,
            "kind": wrong_kind,
            "schema": wrong_schema,
            "commit": wrong_commit,
            "read-only": read_only,
            "counts": wrong_counts,
            "unsafe-excluded": unsafe_excluded,
            "unsorted-excluded": unsorted_excluded,
            "extra-entry": extra_entry,
            "no-manifest": no_manifest,
            "no-clock": no_clock,
            "no-app": no_app,
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                starter, manifest = self.starter(self.root / name)
                mutate(starter, manifest)
                self.assertRejected(starter, self.root / f"session-{name}")

    def test_init_starter_never_replaces_an_existing_destination(self):
        starter, _manifest_value = self.starter()
        destination = self.root / "session"
        destination.mkdir()
        marker = destination / "marker.txt"
        marker.write_bytes(b"keep\n")

        with self.assertRaises(draft.ProjectDraftError):
            draft.init_starter(starter, destination)

        self.assertEqual(marker.read_bytes(), b"keep\n")

    def test_init_starter_destination_must_be_outside_the_starter(self):
        starter, _manifest_value = self.starter()
        self.assertRejected(starter, starter / draft.PROJECT_DIR / "copy")

    def test_init_starter_fails_closed_when_the_starter_changes(self):
        starter, _manifest_value = self.starter()
        destination = self.root / "session"
        original_copy_tree = draft._copy_tree
        clock = starter / draft.PROJECT_DIR / draft.APP_REAL_RELATIVE / "app_clock.h"

        def racing_copy(source, target, limits, **kwargs):
            result = original_copy_tree(source, target, limits, **kwargs)
            clock.write_bytes(b"changed shipped starter\n")
            return result

        with mock.patch.object(draft, "_copy_tree", side_effect=racing_copy):
            self.assertRejected(starter, destination)


class WorkspaceProjectInitTests(_StarterCase):
    def test_project_init_prefers_the_shipped_starter(self):
        fake_root = self.root / "root"
        starter, _manifest_value = self.starter(fake_root)
        session = self.root / "session"

        with (
            mock.patch.object(workspace, "ROOT", fake_root),
            mock.patch.object(workspace, "_project_module", return_value=draft),
            mock.patch.object(
                draft, "_git", side_effect=AssertionError("Git must not run")
            ),
        ):
            result = workspace.project_init(session)

        self.assertEqual(result["action"], "project-init")
        self.assertEqual(result["starter"], str(starter.resolve()))
        self.assertTrue((session / draft.STAGE_MANIFEST).is_file())
        self.assertTrue(
            (
                session
                / draft.PROJECT_DIR
                / draft.APP_REAL_RELATIVE
                / "app_clock.h"
            ).is_file()
        )

    def test_project_init_does_not_fall_back_for_a_malformed_starter(self):
        fake_root = self.root / "root"
        starter, _manifest_value = self.starter(fake_root)
        (starter / draft.STAGE_MANIFEST).unlink()
        session = self.root / "session"

        with (
            mock.patch.object(workspace, "ROOT", fake_root),
            mock.patch.object(workspace, "_project_module", return_value=draft),
            mock.patch.object(
                draft, "_git", side_effect=AssertionError("Git must not run")
            ),
        ):
            with self.assertRaises(draft.ProjectDraftError):
                workspace.project_init(session)

        self.assertFalse(session.exists())

    def test_project_init_keeps_the_git_developer_fallback(self):
        fake_root = self.root / "root"
        fake_root.mkdir()
        session = self.root / "session"
        fake = mock.Mock()
        fake.stage.return_value = {"ok": True, "action": "stage"}

        with (
            mock.patch.object(workspace, "ROOT", fake_root),
            mock.patch.object(workspace, "_project_module", return_value=fake),
        ):
            result = workspace.project_init(session)

        fake.init_starter.assert_not_called()
        fake.stage.assert_called_once_with(fake_root, session)
        self.assertEqual(result, {"ok": True, "action": "project-init"})


if __name__ == "__main__":
    unittest.main()
