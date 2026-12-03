from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import stage_workshop_host as host


class StageWorkshopHostTest(unittest.TestCase):
    def test_staged_scripts_can_load_the_keyboard_vocabulary(self):
        source = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as scratch:
            destination = Path(scratch) / "runtime"
            host.stage_host(source, destination)
            subprocess.run(
                [sys.executable, "-E", "-B", "-c",
                 "import scripts; scripts.validate_script_body('WIN\\nF12\\nKP_ENTER')"],
                cwd=destination / "sdk/workshop",
                check=True,
            )

    def test_allowlist_omits_internal_docs_and_caches(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            source = root / "source"
            selected = ("sdk/workshop/backend.py", "sdk/preview/frame.cpp")
            for path in (
                *selected,
                "sdk/preview/__pycache__/stale.pyc",
                "sdk/preview/.env",
                "docs/nanoui/internal.md",
                "sdk/workshop/backend_test.py",
            ):
                entry = source / path
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.write_bytes(path.encode())
            destination = root / "runtime"
            with patch.object(host, "PATHS", (selected[0], "sdk/preview")):
                host.stage_host(source, destination)
            self.assertEqual(
                {
                    p.relative_to(destination).as_posix()
                    for p in destination.rglob("*")
                    if p.is_file()
                },
                set(selected),
            )
            self.assertEqual((destination / selected[0]).read_bytes(), selected[0].encode())

    def test_missing_required_input_leaves_no_destination(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            source = root / "source"
            source.mkdir()
            with patch.object(host, "PATHS", ("missing",)), self.assertRaises(ValueError):
                host.stage_host(source, root / "runtime")
            self.assertFalse((root / "runtime").exists())
