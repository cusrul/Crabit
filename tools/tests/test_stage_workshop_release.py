import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import stage_workshop_release as release


class ReleaseStageTest(unittest.TestCase):
    def test_archive_rejects_unsafe_entries(self):
        for names in (["../escape"], ["CON.txt"], ["a\\b"], ["x", "X"], ["A/x", "a/y"], ["a", "a/b"]):
            with self.subTest(names=names), TemporaryDirectory() as scratch:
                root = Path(scratch)
                archive = root / "a.tar"
                with tarfile.open(archive, "w") as tar:
                    for name in names:
                        entry = tarfile.TarInfo(name)
                        entry.size = 1
                        tar.addfile(entry, io.BytesIO(b"x"))
                dest = root / "out"
                dest.mkdir()
                with self.assertRaises(ValueError):
                    release.extract_archive(archive, dest)
                self.assertEqual(list(dest.iterdir()), [])

    def test_archive_rejects_links(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "a.tar"
            with tarfile.open(archive, "w") as tar:
                entry = tarfile.TarInfo("link")
                entry.type = tarfile.SYMTYPE
                entry.linkname = "../outside"
                tar.addfile(entry)
            with self.assertRaises(ValueError):
                release.extract_archive(archive, root)

    def test_one_commit_supplies_both_outputs_not_worktree(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            repo = root / "repo"
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
            git("init")
            git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                "commit", "--allow-empty", "-m", "initial")
            (repo / "input").write_text("reviewed", encoding="utf-8")
            git("add", "input")
            git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "input")
            revision = git("rev-parse", "HEAD")
            (repo / "input").write_text("dirty", encoding="utf-8")
            (repo / "private").write_text("untracked", encoding="utf-8")

            def stage(source, destination):
                self.assertFalse((source / "private").exists())
                destination.mkdir()
                (destination / "input").write_bytes((source / "input").read_bytes())

            def starter(source, commit, destination):
                self.assertEqual((source, commit), (repo, revision))
                destination.mkdir()
                (destination / "stage.json").write_text(json.dumps({"commit": revision}))
                (destination / "input").write_text("draft")

            with (
                patch.object(release, "stage_host", stage),
                patch.object(release, "stage_sdk_context", stage),
                patch.object(release, "stage_starter", starter),
            ):
                release.stage_release(repo, revision, root / "release")
            manifest = json.loads((root / "release/manifest.json").read_text())
            self.assertEqual(manifest["commit"], revision)
            self.assertEqual(len(manifest["sha256"]), 4)
            for output in ("workshop-runtime", "sdk-build-context"):
                self.assertEqual((root / "release" / output / "input").read_text(), "reviewed")
            release.verify_release(root / "release", revision)
            bundle = root / "bundle"
            staged = root / "release"
            runtime = bundle / "workshop-runtime"
            shutil.copytree(staged / "workshop-runtime", runtime)
            shutil.copytree(staged / "sdk-build-context", runtime / "sdk-build-context")
            shutil.copytree(staged / "workshop-starter", runtime / "workshop-starter")
            (runtime / "python").mkdir()
            (runtime / "python/python.exe").touch()
            release.verify_bundle(staged, revision, bundle)
            (runtime / "workshop-starter/input").write_text("tampered")
            with self.assertRaisesRegex(ValueError, "starter differs"):
                release.verify_bundle(staged, revision, bundle)
            (root / "release/workshop-runtime/extra").write_text("unexpected")
            with self.assertRaises(ValueError):
                release.verify_release(root / "release", revision)
            with self.assertRaises(ValueError):
                release.stage_release(repo, revision[:8], root / "bad")


if __name__ == "__main__":
    unittest.main()
