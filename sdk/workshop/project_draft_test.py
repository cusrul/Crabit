"""Tests for the standalone STM32 project-view staging and freeze helper."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parent))
import project_draft as draft  # noqa: E402


def _git(repo, *arguments, input_bytes=None):
    result = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        raise AssertionError(
            f"git {' '.join(arguments)} failed: "
            f"{result.stderr.decode('utf-8', 'replace')}"
        )
    return result


def _write(root, relative, data):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _init_repo(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Project Draft Test")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "core.ignorecase", "false")
    _git(repo, "config", "commit.gpgsign", "false")
    return repo


def _commit(repo, message="fixture"):
    _git(repo, "add", "-A", "-f")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()


def _commit_index(repo, message):
    """Commit the current index without re-adding a possibly changed worktree."""
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()


def _base_repo(root):
    repo = _init_repo(root)
    app = f"{draft.APP_REAL_RELATIVE}/"
    _write(repo, "README.md", b"clean working tree source\n")
    _write(repo, "sdk/README.md", b"sdk documentation\n")
    _write(repo, app + "app_clock.h", b"#pragma once\n// clock\n")
    _write(repo, app + "components/face_view.h", b"#pragma once\n// face\n")
    _write(repo, app + "workshop/my_face/app.h", b"#pragma once\n// app\n")
    _write(repo, app + "workshop/my_face/app.json", b'{"id":"my_face"}\n')
    _write(repo, "firmware/rtl8720dn/NanoUI/ble_auth.local.h", b"device secret\n")
    _write(repo, "firmware/rtl8720dn/NanoUI/ble_auth.local.example.h", b"template\n")
    _write(repo, "firmware/stm32/Core/NanoUI/assets/fonts/bdf/face.bdf", b"STARTCHAR\n")
    _write(repo, ".env", b"TOKEN=secret\n")
    _write(repo, "private/key.pem", b"private key\n")
    _write(repo, "secrets/token.txt", b"secret token\n")
    _write(repo, ".ai/work.md", b"private workflow notes\n")
    _write(repo, ".codex/settings.json", b'{"private":true}\n')
    commit = _commit(repo)
    (repo / "untracked.txt").write_bytes(b"not committed\n")
    return repo, commit


def _app_source(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    source = root / "app_real"
    source.mkdir()
    _write(source, "app_clock.h", b"#pragma once\n// clock\n")
    _write(source, "components/face_view.h", b"#pragma once\n// face\n")
    _write(source, "workshop/my_face/app.h", b"#pragma once\n// app\n")
    _write(source, "workshop/my_face/app.json", b'{"id":"my_face"}\n')
    (source / "empty").mkdir()
    return source


class _DraftTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="crabit-project-draft-test-"))
        self.addCleanup(draft._force_remove, self.root)

    def assertReadOnly(self, path):
        self.assertFalse(
            path.stat().st_mode & stat.S_IWUSR,
            f"expected read-only: {path}",
        )

    def assertOwnerWritable(self, path):
        self.assertTrue(
            path.stat().st_mode & stat.S_IWUSR,
            f"expected owner-writable: {path}",
        )


class StageTests(_DraftTestCase):
    def test_installer_starter_uses_only_selected_committed_paths(self):
        repo, _ = _base_repo(self.root)
        image_only = (
            "firmware/stm32/Drivers/stm32.h",
            "firmware/stm32/Middlewares/rtos.c",
        )
        selected = (
            "docs/internal.md",
            "sdk/README.md",
            *draft.STARTER_LICENSE_PATHS,
            *image_only,
        )
        for relative in selected:
            _write(repo, relative, relative.encode())
        _git(repo, "add", "--", *selected)
        commit = _commit_index(repo, "starter inputs")
        (repo / "sdk/README.md").write_bytes(b"uncommitted change")
        root = self.root / "starter"

        result = draft.stage(repo, root, revision=commit, starter=True)

        project = root / "project"
        self.assertEqual(result["commit"], commit)
        self.assertEqual((project / "sdk/README.md").read_bytes(), b"sdk/README.md")
        for relative in draft.STARTER_LICENSE_PATHS:
            self.assertEqual((project / relative).read_bytes(), relative.encode())
        self.assertFalse((project / "docs").exists())
        for relative in image_only:
            self.assertFalse((project / relative).exists())
            self.assertIn(str(Path(relative).parent.as_posix()), result["excluded"])
        self.assertNotIn(
            "firmware/rtl8720dn/NanoUI/ble_auth.local.h", result["excluded"]
        )
        self.assertIn(
            "firmware/stm32/Core/NanoUI/assets/fonts/bdf/face.bdf",
            result["excluded"],
        )
        draft.init_starter(root, self.root / "editable")

    def test_installer_starter_requires_committed_licenses(self):
        repo, _ = _base_repo(self.root)
        for relative in draft.STARTER_LICENSE_PATHS:
            _write(repo, relative, b"license\n")
        _git(repo, "add", "--", "LICENSE", "LICENSING.md")
        commit = _commit_index(repo, "incomplete license set")
        root = self.root / "starter"

        with self.assertRaisesRegex(
            draft.ProjectDraftError, r"missing committed license files: LICENSE-EXCEPTIONS\.md"
        ):
            draft.stage(repo, root, revision=commit, starter=True)
        self.assertFalse(root.exists())

    def test_installer_starter_requires_a_full_commit_id(self):
        repo, _ = _base_repo(self.root)
        for revision in (None, "HEAD", "abcd123"):
            with self.subTest(revision=revision), self.assertRaisesRegex(
                draft.ProjectDraftError, "full Git commit ID"
            ):
                draft.stage(repo, self.root / "starter", revision=revision, starter=True)

    def test_repository_root_ignores_the_process_working_directory(self):
        repo, _ = _base_repo(self.root)
        linked = self.root / "linked"
        _git(repo, "worktree", "add", "-q", "--detach", str(linked), "HEAD")
        previous = os.getcwd()
        try:
            os.chdir(self.root)
            self.assertEqual(draft._repository_root(linked), linked.resolve())
        finally:
            os.chdir(previous)

    def test_stage_uses_the_commit_and_hides_untracked_and_private_paths(self):
        repo, commit = _base_repo(self.root)
        # Dirty the tracked working tree; staging must still use the commit.
        (repo / "README.md").write_bytes(b"dirty worktree\n")
        (repo / "untracked.txt").write_bytes(b"changed untracked\n")
        stage_root = self.root / "stage"

        result = draft.stage(repo, stage_root)

        self.assertEqual(result["commit"], commit)
        self.assertFalse(result["project_readonly"])
        self.assertEqual(set(path.name for path in stage_root.iterdir()), {
            "project",
            "stage.json",
        })
        project = stage_root / "project"
        writable = project
        self.assertEqual(result["project"], str(project))
        self.assertEqual(result["draft"], str(project))
        self.assertEqual(result["writable"], str(project))
        self.assertEqual(result["writable_relative"], "")

        self.assertEqual(
            (project / "README.md").read_bytes(),
            b"clean working tree source\n",
        )
        self.assertEqual(
            (project / "firmware/rtl8720dn/NanoUI/ble_auth.local.example.h").read_bytes(),
            b"template\n",
        )
        self.assertFalse((project / "untracked.txt").exists())
        self.assertFalse((project / ".env").exists())
        self.assertFalse((project / "private").exists())
        self.assertFalse((project / "secrets").exists())
        self.assertFalse((project / "firmware/rtl8720dn/NanoUI/ble_auth.local.h").exists())
        self.assertFalse((project / ".ai").exists())
        self.assertFalse((project / ".codex").exists())
        self.assertFalse(
            (project / "firmware/stm32/Core/NanoUI/assets/fonts/bdf/face.bdf").exists()
        )
        self.assertFalse(any(path.name == ".git" for path in stage_root.rglob("*")))

        for expected in (
            ".env",
            "private/key.pem",
            "secrets/token.txt",
            "firmware/rtl8720dn/NanoUI/ble_auth.local.h",
            ".ai/work.md",
            ".codex/settings.json",
            "firmware/stm32/Core/NanoUI/assets/fonts/bdf/face.bdf",
        ):
            self.assertIn(expected, result["excluded"])
        self.assertEqual(result["excluded"], sorted(result["excluded"]))
        self.assertEqual(result["project_files"], 7)
        self.assertEqual(result["app_files"], 4)

        # The single project view is the writable draft.
        self.assertOwnerWritable(project)
        self.assertOwnerWritable(project / "README.md")
        self.assertOwnerWritable(project / "firmware" / "stm32")
        self.assertOwnerWritable(writable / "firmware/stm32/Core/NanoUI/app_real/components")
        self.assertOwnerWritable(writable / "firmware/stm32/Core/NanoUI/app_real")
        self.assertOwnerWritable(writable / "firmware/stm32/Core/NanoUI/app_real/app_clock.h")
        self.assertEqual(
            draft.tree_digest(writable / "firmware/stm32/Core/NanoUI/app_real"),
            result["app_sha256"],
        )

        # Any tracked source is editable; the App digest stays the App layer.
        (writable / "sdk/README.md").write_bytes(b"edited outside the App\n")
        self.assertEqual(
            (writable / "sdk/README.md").read_bytes(),
            b"edited outside the App\n",
        )

        manifest = json.loads((stage_root / "stage.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], draft.SCHEMA_VERSION)
        self.assertEqual(manifest["kind"], draft.KIND_STAGE)
        self.assertEqual(manifest["commit"], commit)
        self.assertEqual(manifest["project"]["sha256"], result["project_sha256"])
        self.assertEqual(manifest["project"]["readonly"], False)
        self.assertEqual(manifest["app"]["sha256"], result["app_sha256"])
        self.assertEqual(manifest["excluded"], result["excluded"])

        self.assertNotEqual(draft.tree_digest(project), result["project_sha256"])

    def test_stage_supports_an_explicit_older_revision(self):
        repo, first = _base_repo(self.root)
        app = f"{draft.APP_REAL_RELATIVE}/"
        _write(repo, "README.md", b"second revision\n")
        _write(repo, app + "app_clock.h", b"#pragma once\n// second clock\n")
        second = _commit(repo)

        older_root = self.root / "older"
        older = draft.stage(repo, older_root, revision=first)
        self.assertEqual(older["commit"], first)
        self.assertEqual(
            (older_root / "project" / "README.md").read_bytes(),
            b"clean working tree source\n",
        )
        self.assertIn(
            b"// clock\n",
            (
                older_root
                / "project"
                / Path(draft.APP_REAL_RELATIVE)
                / "app_clock.h"
            ).read_bytes(),
        )

        head_root = self.root / "head"
        head = draft.stage(repo, head_root)
        self.assertEqual(head["commit"], second)
        self.assertEqual(
            (head_root / "project" / "README.md").read_bytes(),
            b"second revision\n",
        )
        self.assertIn(
            b"// second clock\n",
            (
                head_root
                / "project"
                / Path(draft.APP_REAL_RELATIVE)
                / "app_clock.h"
            ).read_bytes(),
        )

    def test_stage_is_deterministic_for_the_same_commit(self):
        repo, _commit_id = _base_repo(self.root)
        first_root = self.root / "first"
        second_root = self.root / "second"

        first = draft.stage(repo, first_root)
        second = draft.stage(repo, second_root)

        self.assertEqual(first["project_sha256"], second["project_sha256"])
        self.assertEqual(first["app_sha256"], second["app_sha256"])
        self.assertEqual(first["commit"], second["commit"])
        self.assertEqual(
            (first_root / "stage.json").read_bytes(),
            (second_root / "stage.json").read_bytes(),
        )

    def test_stage_rejects_special_git_entries(self):
        for kind in ("symlink", "submodule"):
            with self.subTest(kind=kind):
                repo = _init_repo(self.root / kind)
                _write(repo, "README.md", b"base\n")
                _write(repo, f"{draft.APP_REAL_RELATIVE}/app.h", b"app\n")
                base = _commit(repo)
                if kind == "symlink":
                    oid = _git(
                        repo,
                        "hash-object",
                        "-w",
                        "--stdin",
                        input_bytes=b"target\n",
                    ).stdout.decode("ascii").strip()
                    _git(
                        repo,
                        "update-index",
                        "--add",
                        "--cacheinfo",
                        f"120000,{oid},link.h",
                    )
                else:
                    _git(
                        repo,
                        "update-index",
                        "--add",
                        "--cacheinfo",
                        f"160000,{base},vendor/module",
                    )
                _commit_index(repo, kind)
                destination = self.root / f"stage-{kind}"
                with self.assertRaises(draft.ProjectDraftError):
                    draft.stage(repo, destination)
                self.assertFalse(destination.exists())

    def test_stage_rejects_case_collisions(self):
        repo = _init_repo(self.root / "collision")
        _write(repo, f"{draft.APP_REAL_RELATIVE}/app.h", b"app\n")
        _commit(repo)
        first_oid = _git(
            repo, "hash-object", "-w", "--stdin", input_bytes=b"one\n"
        ).stdout.decode("ascii").strip()
        second_oid = _git(
            repo, "hash-object", "-w", "--stdin", input_bytes=b"two\n"
        ).stdout.decode("ascii").strip()
        _git(
            repo,
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{first_oid},Dir/A.h",
        )
        _git(
            repo,
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{second_oid},dir/a.h",
        )
        _commit_index(repo, "collision")
        destination = self.root / "stage-collision"
        with self.assertRaises(draft.ProjectDraftError):
            draft.stage(repo, destination)
        self.assertFalse(destination.exists())

    def test_stage_requires_the_app_subtree(self):
        repo = _init_repo(self.root / "no-app")
        _write(repo, "README.md", b"no app\n")
        _commit(repo)
        destination = self.root / "stage-no-app"
        with self.assertRaises(draft.ProjectDraftError):
            draft.stage(repo, destination)
        self.assertFalse(destination.exists())

    def test_stage_bounds_fail_before_creating_output(self):
        repo, _commit_id = _base_repo(self.root)
        cases = (
            ("MAX_FILE_BYTES", 4),
            ("MAX_APP_FILE_BYTES", 1),
            ("MAX_FILES", 1),
            ("MAX_APP_FILES", 1),
        )
        for name, value in cases:
            with self.subTest(limit=name):
                destination = self.root / f"stage-{name}"
                with mock.patch.object(draft, name, value):
                    with self.assertRaises(draft.ProjectDraftError):
                        draft.stage(repo, destination)
                self.assertFalse(destination.exists())

    def test_stage_rejects_bad_destination_and_revision(self):
        repo, _commit_id = _base_repo(self.root)

        existing = self.root / "existing"
        existing.mkdir()
        marker = existing / "marker.txt"
        marker.write_bytes(b"keep\n")
        with self.assertRaises(draft.ProjectDraftError):
            draft.stage(repo, existing)
        self.assertEqual(marker.read_bytes(), b"keep\n")

        inside = repo / "stage"
        with self.assertRaises(draft.ProjectDraftError):
            draft.stage(repo, inside)
        self.assertFalse(inside.exists())

        for index, revision in enumerate(
            ("not-a-local-ref", "--help", "HEAD:README.md")
        ):
            with self.subTest(revision=revision):
                destination = self.root / f"stage-revision-{index}"
                with self.assertRaises(draft.ProjectDraftError):
                    draft.stage(repo, destination, revision=revision)
                self.assertFalse(destination.exists())

    def test_failed_manifest_write_cleans_the_stage(self):
        repo, _commit_id = _base_repo(self.root)
        destination = self.root / "stage-manifest-failure"
        with mock.patch.object(
            draft,
            "_write_json",
            side_effect=draft.ProjectDraftError("manifest failure"),
        ):
            with self.assertRaises(draft.ProjectDraftError):
                draft.stage(repo, destination)
        self.assertFalse(destination.exists())

    def test_stage_rejects_a_subdirectory_or_missing_repository(self):
        repo, _commit_id = _base_repo(self.root)
        with self.assertRaises(draft.ProjectDraftError):
            draft.stage(repo / "sdk", self.root / "subdirectory-stage")
        self.assertFalse((self.root / "subdirectory-stage").exists())
        with self.assertRaises(draft.ProjectDraftError):
            draft.stage(self.root / "missing-repo", self.root / "missing-stage")
        self.assertFalse((self.root / "missing-stage").exists())


class FreezeTests(_DraftTestCase):
    def test_freeze_produces_an_independent_hashed_tree(self):
        source = _app_source(self.root)
        destination = self.root / "freeze"
        original = {
            path.relative_to(source).as_posix(): path.read_bytes()
            for path in source.rglob("*")
            if path.is_file()
        }

        result = draft.freeze(source, destination)

        self.assertEqual(set(path.name for path in destination.iterdir()), {
            "app_real",
            "freeze.json",
        })
        tree = destination / "app_real"
        self.assertEqual(result["tree"], str(tree))
        self.assertEqual(result["relative_path"], draft.APP_REAL_RELATIVE)
        self.assertEqual(result["files"], len(original))
        self.assertEqual(result["app_sha256"], draft.tree_digest(source))
        self.assertEqual(result["app_sha256"], draft.tree_digest(tree))
        self.assertEqual(result["bytes"], sum(len(data) for data in original.values()))
        self.assertTrue((tree / "empty").is_dir())
        for relative, data in original.items():
            self.assertEqual((tree / relative).read_bytes(), data)
        source_app = source / "app_clock.h"
        frozen_app = tree / "app_clock.h"
        if source_app.stat().st_ino and frozen_app.stat().st_ino:
            self.assertNotEqual(source_app.stat().st_ino, frozen_app.stat().st_ino)

        manifest = json.loads((destination / "freeze.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], draft.SCHEMA_VERSION)
        self.assertEqual(manifest["kind"], draft.KIND_FREEZE)
        self.assertEqual(manifest["relative_path"], draft.APP_REAL_RELATIVE)
        self.assertEqual(manifest["app_sha256"], result["app_sha256"])
        self.assertEqual(manifest["files"], result["files"])
        self.assertEqual(manifest["bytes"], result["bytes"])

        # The output is independent of later source edits.
        (source / "app_clock.h").write_bytes(b"changed source\n")
        self.assertEqual((tree / "app_clock.h").read_bytes(), original["app_clock.h"])
        self.assertEqual(draft.tree_digest(tree), result["app_sha256"])

    def test_freeze_digest_ignores_timestamps_and_creation_order(self):
        source = _app_source(self.root)
        first = self.root / "first"
        second = self.root / "second"
        first_result = draft.freeze(source, first)

        for path in sorted(source.rglob("*")):
            if path.is_file():
                os.utime(path, ns=(1_000_000_000, 1_000_000_000))
        second_result = draft.freeze(source, second)

        self.assertEqual(first_result["app_sha256"], second_result["app_sha256"])
        self.assertEqual(
            (first / "freeze.json").read_bytes(),
            (second / "freeze.json").read_bytes(),
        )

        other = self.root / "other"
        other.mkdir()
        (other / "empty").mkdir()
        # Same names and bytes, created in reverse order.
        for relative, data in sorted(
            (
                (path.relative_to(source).as_posix(), path.read_bytes())
                for path in source.rglob("*")
                if path.is_file()
            ),
            reverse=True,
        ):
            _write(other, relative, data)
        other_result = draft.freeze(other, self.root / "other-freeze")
        self.assertEqual(first_result["app_sha256"], other_result["app_sha256"])

    def test_freeze_rejects_links_hardlinks_and_nonregular_files(self):
        cases = []

        symlink_source = _app_source(self.root / "symlink")
        try:
            os.symlink(
                symlink_source / "app_clock.h",
                symlink_source / "linked.h",
            )
            cases.append(("symlink", symlink_source))
        except OSError:
            pass

        hardlink_source = _app_source(self.root / "hardlink")
        try:
            os.link(
                hardlink_source / "app_clock.h",
                hardlink_source / "hardlinked.h",
            )
            cases.append(("hardlink", hardlink_source))
        except OSError:
            pass

        if hasattr(os, "mkfifo"):
            fifo_source = _app_source(self.root / "fifo")
            try:
                os.mkfifo(fifo_source / "pipe")
                cases.append(("fifo", fifo_source))
            except OSError:
                pass

        if not cases:
            self.skipTest("links and non-regular files are unavailable")
        for name, source in cases:
            with self.subTest(kind=name):
                destination = self.root / f"freeze-{name}"
                with self.assertRaises(draft.ProjectDraftError):
                    draft.freeze(source, destination)
                self.assertFalse(destination.exists())

    def test_freeze_fails_closed_when_the_source_changes(self):
        source = _app_source(self.root)
        destination = self.root / "freeze-race"
        original_copy_tree = draft._copy_tree

        def racing_copy(source_path, destination_path, limits, **kwargs):
            result = original_copy_tree(
                source_path, destination_path, limits, **kwargs
            )
            (Path(source_path) / "app_clock.h").write_bytes(
                b"changed after the copy\n"
            )
            return result

        with mock.patch.object(draft, "_copy_tree", side_effect=racing_copy):
            with self.assertRaises(draft.ProjectDraftError):
                draft.freeze(source, destination)
        self.assertFalse(destination.exists())

    def test_failed_manifest_write_cleans_the_freeze(self):
        source = _app_source(self.root)
        destination = self.root / "freeze-manifest-failure"
        with mock.patch.object(
            draft,
            "_write_json",
            side_effect=draft.ProjectDraftError("manifest failure"),
        ):
            with self.assertRaises(draft.ProjectDraftError):
                draft.freeze(source, destination)
        self.assertFalse(destination.exists())

    def test_freeze_rejects_existing_and_nested_destinations(self):
        source = _app_source(self.root)
        existing = self.root / "existing"
        existing.mkdir()
        marker = existing / "marker"
        marker.write_bytes(b"keep\n")
        with self.assertRaises(draft.ProjectDraftError):
            draft.freeze(source, existing)
        self.assertEqual(marker.read_bytes(), b"keep\n")

        nested = source / "freeze"
        with self.assertRaises(draft.ProjectDraftError):
            draft.freeze(source, nested)
        self.assertFalse(nested.exists())

    def test_tree_digest_accepts_read_only_executable_names(self):
        tree = self.root / "readonly-tree"
        _write(tree, "app.h", b"#pragma once\n")
        _write(tree, "tool.cmd", b"@echo off\n")
        os.chmod(tree / "tool.cmd", 0o444)
        self.assertRegex(draft.tree_digest(tree), r"^[0-9a-f]{64}$")

    def test_freeze_rejects_git_metadata_paths(self):
        for index, relative in enumerate((".git", "nested/.git/config")):
            with self.subTest(relative=relative):
                source = _app_source(self.root / f"git-{index}")
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"git metadata\n")
                destination = self.root / f"freeze-git-{index}"
                with self.assertRaises(draft.ProjectDraftError):
                    draft.freeze(source, destination)
                self.assertFalse(destination.exists())

    def test_freeze_empty_tree_and_bounds(self):
        empty = self.root / "empty-app"
        empty.mkdir()
        result = draft.freeze(empty, self.root / "empty-freeze")
        self.assertEqual(result["files"], 0)
        self.assertEqual(result["bytes"], 0)
        self.assertEqual(result["app_sha256"], draft.tree_digest(empty))

        source = _app_source(self.root / "bounds")
        for name, value in (("MAX_APP_FILE_BYTES", 1), ("MAX_APP_FILES", 1)):
            with self.subTest(limit=name):
                destination = self.root / f"freeze-{name}"
                with mock.patch.object(draft, name, value):
                    with self.assertRaises(draft.ProjectDraftError):
                        draft.freeze(source, destination)
                self.assertFalse(destination.exists())

    def test_name_and_collision_checks(self):
        for unsafe in (
            "",
            ".",
            "..",
            "../escape",
            "a/../b",
            "/absolute",
            "C:/drive",
            "a\\b",
            "a//b",
            "a/",
            "con",
            "nested/aux.txt",
            "bad.",
            "bad ",
            "bad\x01name",
            "bad:name",
            "nested/.git/config",
            ".git",
        ):
            with self.subTest(path=unsafe):
                with self.assertRaises(draft.ProjectDraftError):
                    draft._check_relative_path(unsafe, "Test path")
        draft._check_relative_path("firmware/stm32/Core/NanoUI/app_real/app.h", "Test path")
        for first, second in (("A.h", "a.h"), ("Dir/A.h", "dir/a.h")):
            with self.assertRaises(draft.ProjectDraftError):
                draft._check_collisions([first, second], "Test tree")
        draft._check_collisions(["a.h", "b.h"], "Test tree")
        self.assertTrue(draft._is_private_path(".env"))
        self.assertTrue(draft._is_private_path("firmware/rtl8720dn/NanoUI/ble_auth.local.h"))
        self.assertFalse(
            draft._is_private_path(
                "firmware/rtl8720dn/NanoUI/ble_auth.local.example.h"
            )
        )
        self.assertFalse(
            draft._is_private_path("firmware/stm32/Core/NanoUI/app_real/app_clock.h")
        )


class SourceFreezeTests(_DraftTestCase):
    def _project(self):
        project = self.root / "project"
        _write(project, "firmware/shared/watch_face.h", b"// faces\n")
        _write(project, "firmware/stm32/Core/NanoUI/app_real/app_clock.h", b"// clock\n")
        _write(project, "firmware/stm32/Core/NanoUI/src/font_engine.cpp", b"// font\n")
        _write(
            project,
            "firmware/stm32/Core/NanoUI/assets/generated/fonts.cpp",
            b"// generated\n",
        )
        _write(project, "firmware/stm32/Drivers/CMSIS/x.h", b"// vendor\n")
        _write(project, "firmware/stm32/Middlewares/ST/y.h", b"// vendor\n")
        _write(project, "firmware/stm32/STM32L432KBUx_FLASH.ld", b"MEMORY {}\n")
        _write(project, "libraries/NanoUI/src/NanoUI.h", b"// nanoui\n")
        _write(project, "libraries/NanoUI/assets/fonts/bdf/x.bdf", b"STARTCHAR\n")
        _write(project, "apps/mobile/pubspec.yaml", b"name: mobile\n")
        return project

    def test_sources_prune_image_only_trees_and_keep_settled_roots(self):
        project = self._project()
        result = draft.freeze_sources(project, self.root / "freeze")
        roots = result["roots"]
        self.assertEqual(roots, sorted(roots))
        for expected in (
            "firmware/shared",
            "firmware/stm32/Core/NanoUI/app_real",
            "firmware/stm32/Core/NanoUI/src",
            "firmware/stm32/STM32L432KBUx_FLASH.ld",
            "libraries/NanoUI/src",
        ):
            self.assertIn(expected, roots)
        for excluded in ("firmware/stm32/Drivers", "firmware/stm32/Middlewares"):
            self.assertNotIn(excluded, roots)
        self.assertFalse(any("/assets" in root for root in roots))
        self.assertFalse(any(root.startswith("apps/") for root in roots))

        tree = self.root / "freeze" / "sources"
        self.assertTrue((tree / "firmware/shared/watch_face.h").is_file())
        self.assertTrue((tree / "firmware/stm32/STM32L432KBUx_FLASH.ld").is_file())
        self.assertFalse((tree / "firmware/stm32/Drivers").exists())
        self.assertFalse((tree / "firmware/stm32/Core/NanoUI/assets").exists())
        self.assertEqual(
            result["sources_sha256"],
            draft._roots_digest(tree, roots, draft._source_limits()),
        )

        # A later edit changes the build-source digest the receipt records.
        (project / "firmware/shared/watch_face.h").write_bytes(b"// edited\n")
        self.assertNotEqual(
            result["sources_sha256"],
            draft._roots_digest(project, roots, draft._source_limits()),
        )

    def test_sources_freeze_is_independent_of_the_draft(self):
        project = self._project()
        result = draft.freeze_sources(project, self.root / "freeze")
        (project / "firmware/shared/watch_face.h").write_bytes(b"// edited\n")
        frozen = self.root / "freeze" / "sources" / "firmware/shared/watch_face.h"
        self.assertEqual(frozen.read_bytes(), b"// faces\n")
        self.assertEqual(
            result["sources_sha256"],
            draft._roots_digest(
                self.root / "freeze" / "sources",
                result["roots"],
                draft._source_limits(),
            ),
        )

    def test_sources_freeze_rejects_links(self):
        project = self._project()
        target = self.root / "outside.h"
        target.write_bytes(b"// outside\n")
        link = project / "firmware/shared/linked.h"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("links are unavailable")
        with self.assertRaises(draft.ProjectDraftError):
            draft.freeze_sources(project, self.root / "freeze")


class CliTests(_DraftTestCase):
    def test_cli_stage_and_freeze_emit_json(self):
        repo, commit = _base_repo(self.root)
        stage_root = self.root / "cli-stage"
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                draft.main(["stage", str(repo), str(stage_root)]),
                0,
            )
        staged = json.loads(output.getvalue())
        self.assertTrue(staged["ok"])
        self.assertEqual(staged["commit"], commit)
        self.assertEqual(staged["action"], "stage")

        freeze_root = self.root / "cli-freeze"
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                draft.main(
                    ["freeze", staged["app"], str(freeze_root)]
                ),
                0,
            )
        frozen = json.loads(output.getvalue())
        self.assertTrue(frozen["ok"])
        self.assertEqual(frozen["action"], "freeze")
        self.assertEqual(frozen["app_sha256"], staged["app_sha256"])

    def test_cli_reports_short_errors_without_tracebacks(self):
        error = io.StringIO()
        destination = self.root / "missing-stage"
        with redirect_stderr(error):
            self.assertEqual(
                draft.main(
                    ["stage", str(self.root / "missing-repo"), str(destination)]
                ),
                1,
            )
        self.assertIn("Crabit project draft:", error.getvalue())
        self.assertNotIn("Traceback", error.getvalue())
        self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
