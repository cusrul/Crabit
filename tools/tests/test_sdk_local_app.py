import io
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sdk.container import local_app


class LocalAppTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.app = self.root / "draft"
        self.app.mkdir()
        (self.app / "app.json").write_text("{}", encoding="utf-8")
        self.entry = self.app / "app.h"
        self.entry.write_bytes(b"version A\n")
        self.snapshot = self.root / "snapshot"
        self.image = "sha256:" + "a" * 64

    def _publish_a7(self, export):
        def publish(command, **kwargs):
            (export / "crabit_st_a7_update.elf").write_bytes(b"FAKE-ELF")
            (export / "artifact.json").write_text("{}", encoding="utf-8")
            return subprocess.CompletedProcess(
                [], 0, json.dumps({"ok": True, "written": False})
            )

        return publish

    def _publish_bw16(self, export, **extra):
        def publish(command, **kwargs):
            (export / "stock-pack").mkdir(exist_ok=True)
            (export / "stock-pack" / "km0_km4_image2.bin").write_bytes(b"MAIN")
            (export / "games-extension.bin").write_bytes(b"EXTENSION")
            (export / "report.json").write_text("{}", encoding="utf-8")
            (export / "sketch-inputs.json").write_text("{}", encoding="utf-8")
            (export / "artifact.json").write_text("{}", encoding="utf-8")
            return subprocess.CompletedProcess(
                [],
                0,
                json.dumps(
                    {"ok": True, "written": False, "target": "bw16-experience", **extra}
                ),
            )

        return publish

    def test_original_edits_do_not_change_the_frozen_version(self):
        first = local_app.freeze(self.app, self.snapshot, self.image)
        self.entry.write_bytes(b"version B\n")
        self.assertEqual(local_app.verify(self.snapshot), first)
        self.assertEqual((self.snapshot / "app" / "app.h").read_bytes(), b"version A\n")
        second = local_app.freeze(self.app, self.root / "second", self.image)
        self.assertNotEqual(first["app_sha256"], second["app_sha256"])

    def test_modified_snapshot_refused_before_docker(self):
        local_app.freeze(self.app, self.snapshot, self.image)
        (self.snapshot / "app" / "app.h").write_bytes(b"changed")
        with patch.object(local_app.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "Snapshot source changed"):
                local_app.docker_run(self.snapshot)
            run.assert_not_called()

    def test_overwrite_and_mutable_tags_are_refused(self):
        with self.assertRaisesRegex(ValueError, "not a tag"):
            local_app.freeze(self.app, self.snapshot, "crabit-sdk-a7:local")
        self.assertFalse(self.snapshot.exists())
        original = local_app.freeze(self.app, self.snapshot, self.image)
        with self.assertRaises(FileExistsError):
            local_app.freeze(self.app, self.snapshot, self.image)
        self.assertEqual(local_app.verify(self.snapshot), original)

    def test_link_outside_app_is_not_followed(self):
        external = self.root / "external.h"
        external.write_bytes(b"outside")
        try:
            (self.app / "external.h").symlink_to(external)
        except OSError:
            self.skipTest("Host cannot create symbolic links")
        with self.assertRaisesRegex(ValueError, "links or reparse points"):
            local_app.freeze(self.app, self.snapshot, self.image)
        self.assertFalse(self.snapshot.exists())

    def test_preview_and_build_share_an_offline_mount_and_image(self):
        identity = local_app.freeze(self.app, self.snapshot, self.image)
        self.entry.write_bytes(b"edited")
        export = self.root / "export"
        export.mkdir()
        preview_receipt, build_receipt = io.StringIO(), io.StringIO()
        with (
            patch.object(local_app.subprocess, "run") as run,
            redirect_stderr(preview_receipt),
            redirect_stdout(build_receipt),
        ):
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertEqual(local_app.docker_run(self.snapshot), 0)
            preview = run.call_args.args[0]
            run.side_effect = self._publish_a7(export)
            self.assertEqual(local_app.docker_run(self.snapshot, export=export), 0)
            build = run.call_args.args[0]
        common = [
            "--pull=never",
            "--read-only",
            f"type=bind,src={self.snapshot / 'app'},dst=/src/app,readonly",
        ]
        for command in (preview, build):
            for flag in common:
                self.assertIn(flag, command)
            self.assertEqual(command[command.index("--network") + 1], "none")
            self.assertNotIn("-t", command)
        self.assertEqual(preview[-3:], ["-i", self.image, "preview"])
        self.assertIn("/work:rw,size=768m,mode=1777,exec", preview)
        self.assertIn("/work:rw,size=768m,mode=1777", build)
        self.assertFalse(any("dst=/export" in part for part in preview))
        self.assertEqual(build[-2:], [self.image, "build-a7"])
        self.assertEqual(json.loads(preview_receipt.getvalue()), identity)
        self.assertEqual(json.loads(build_receipt.getvalue())["app_sha256"], identity["app_sha256"])

    def test_stm32_face_snapshot_keeps_the_face_action(self):
        (self.app / "app_clock.h").write_bytes(b"clock")
        (self.app / "launcher.h").write_bytes(b"launcher")
        local_app.freeze(self.app, self.snapshot, self.image)
        export = self.root / "export"
        export.mkdir()
        with (
            patch.object(local_app.subprocess, "run") as run,
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertEqual(local_app.docker_run(self.snapshot), 0)
            preview = run.call_args.args[0]
            run.side_effect = self._publish_bw16(export, app_id="timer")
            with self.assertRaisesRegex(ValueError, "did not produce clean product firmware"):
                local_app.docker_run(
                    self.snapshot, action="build-bw16", export=export,
                )
            self.assertFalse((export / "build-receipt.json").exists())
            clean_export = self.root / "clean-export"
            clean_export.mkdir()
            run.side_effect = self._publish_bw16(clean_export, app_id="bw16-product", sdk_app=False)
            self.assertEqual(
                local_app.docker_run(
                    self.snapshot,
                    action="build-bw16",
                    export=clean_export,
                ),
                0,
            )
            bw16 = run.call_args.args[0]
        self.assertEqual(preview[-1], "preview-stm32-face")
        self.assertEqual(bw16[-2:], [self.image, "build-bw16-stm32-face"])
        self.assertIn("/work:rw,size=2g,mode=1777,exec", bw16)

    def test_bw16_build_runs_the_packer_from_a_larger_exec_workdir(self):
        identity = local_app.freeze(self.app, self.snapshot, self.image)
        export = self.root / "export"
        export.mkdir()
        receipt = io.StringIO()
        with (
            patch.object(local_app.subprocess, "run") as run,
            redirect_stdout(receipt),
        ):
            run.side_effect = self._publish_bw16(
                export, app_sha256=identity["app_sha256"]
            )
            self.assertEqual(
                local_app.docker_run(self.snapshot, action="build-bw16", export=export),
                0,
            )
            command = run.call_args.args[0]
        self.assertIn("/work:rw,size=2g,mode=1777,exec", command)
        self.assertEqual(command[-2:], [self.image, "build-bw16"])
        self.assertIn(f"type=bind,src={self.snapshot / 'app'},dst=/src/app,readonly", command)
        self.assertEqual(json.loads(receipt.getvalue())["target"], "bw16-experience")

    def test_a7_build_writes_a_wrapper_receipt(self):
        identity = local_app.freeze(self.app, self.snapshot, self.image)
        export = self.root / "export"
        export.mkdir()
        with (
            patch.object(local_app.subprocess, "run") as run,
            redirect_stdout(io.StringIO()),
        ):
            run.side_effect = self._publish_a7(export)
            self.assertEqual(local_app.docker_run(self.snapshot, export=export), 0)
        receipt = json.loads(
            (export / "build-receipt.json").read_text(encoding="utf-8")
        )
        self.assertEqual(receipt["schema_version"], 1)
        self.assertEqual(receipt["action"], "build-a7")
        self.assertEqual(receipt["target"], "stm32-watch-a7")
        self.assertEqual(receipt["app_sha256"], identity["app_sha256"])
        self.assertEqual(receipt["sdk_image_id"], self.image)
        self.assertNotIn("sources_sha256", receipt)
        self.assertEqual(
            set(receipt["members"]),
            {"artifact.json", "crabit_st_a7_update.elf"},
        )
        for name, digest in receipt["members"].items():
            self.assertEqual(
                digest, hashlib.sha256((export / name).read_bytes()).hexdigest()
            )

    def test_bw16_build_writes_a_pair_receipt(self):
        identity = local_app.freeze(self.app, self.snapshot, self.image)
        export = self.root / "export"
        export.mkdir()
        with (
            patch.object(local_app.subprocess, "run") as run,
            redirect_stdout(io.StringIO()),
        ):
            run.side_effect = self._publish_bw16(export)
            self.assertEqual(
                local_app.docker_run(self.snapshot, action="build-bw16", export=export),
                0,
            )
        receipt = json.loads(
            (export / "build-receipt.json").read_text(encoding="utf-8")
        )
        self.assertEqual(receipt["action"], "build-bw16")
        self.assertEqual(receipt["target"], "bw16-experience")
        self.assertEqual(receipt["app_sha256"], identity["app_sha256"])
        self.assertEqual(
            set(receipt["members"]),
            {
                "artifact.json",
                "stock-pack/km0_km4_image2.bin",
                "games-extension.bin",
                "report.json",
                "sketch-inputs.json",
            },
        )

    def test_preview_writes_no_receipt(self):
        local_app.freeze(self.app, self.snapshot, self.image)
        with (
            patch.object(local_app.subprocess, "run") as run,
            redirect_stderr(io.StringIO()),
        ):
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertEqual(local_app.docker_run(self.snapshot), 0)
        self.assertEqual(list(self.root.rglob("build-receipt.json")), [])

    def test_a_failed_build_writes_no_receipt(self):
        local_app.freeze(self.app, self.snapshot, self.image)
        export = self.root / "export"
        export.mkdir()
        with patch.object(local_app.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "synthetic failure")
            self.assertEqual(
                local_app.docker_run(self.snapshot, export=export), 1
            )
        self.assertFalse((export / "build-receipt.json").exists())

    def test_a_receipt_write_failure_does_not_report_success(self):
        local_app.freeze(self.app, self.snapshot, self.image)
        export = self.root / "export"
        export.mkdir()
        output = io.StringIO()
        with (
            patch.object(local_app.subprocess, "run") as run,
            patch.object(
                local_app,
                "write_build_receipt",
                side_effect=OSError("synthetic receipt failure"),
            ),
            redirect_stdout(output),
        ):
            run.side_effect = self._publish_a7(export)
            with self.assertRaisesRegex(OSError, "synthetic receipt failure"):
                local_app.docker_run(self.snapshot, export=export)
        self.assertFalse((export / "build-receipt.json").exists())
        self.assertEqual(output.getvalue(), "")

    def test_sources_digest_is_recorded_when_present(self):
        export = self.root / "export"
        export.mkdir()
        (export / "artifact.json").write_text("{}", encoding="utf-8")
        (export / "crabit_st_a7_update.elf").write_bytes(b"ELF")
        path = local_app.write_build_receipt(
            export,
            action="build-a7",
            app_sha256="a" * 64,
            sdk_image_id=self.image,
            sources_sha256="c" * 64,
        )
        receipt = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(receipt["sources_sha256"], "c" * 64)

    def test_a_symlinked_export_member_is_refused(self):
        export = self.root / "export"
        export.mkdir()
        (export / "artifact.json").write_text("{}", encoding="utf-8")
        target = export / "real.elf"
        target.write_bytes(b"ELF")
        try:
            (export / "crabit_st_a7_update.elf").symlink_to(target)
        except OSError:
            self.skipTest("Host cannot create symbolic links")
        with self.assertRaisesRegex(ValueError, "not a regular file"):
            local_app.write_build_receipt(
                export,
                action="build-a7",
                app_sha256="a" * 64,
                sdk_image_id=self.image,
            )

    def _receipt_export(self):
        export = self.root / "export"
        export.mkdir()
        (export / "artifact.json").write_text("{}", encoding="utf-8")
        (export / "crabit_st_a7_update.elf").write_bytes(b"ELF")
        return export

    def _write_receipt(self, export):
        return local_app.write_build_receipt(
            export,
            action="build-a7",
            app_sha256="a" * 64,
            sdk_image_id=self.image,
        )

    def test_a_preset_receipt_temp_file_is_left_alone(self):
        export = self._receipt_export()
        preset = export / "build-receipt.json.tmp"
        preset.write_bytes(b"preset")
        path = self._write_receipt(export)
        self.assertEqual(preset.read_bytes(), b"preset")
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["action"], "build-a7"
        )

    def test_a_symlinked_receipt_temp_does_not_truncate_its_target(self):
        export = self._receipt_export()
        sentinel = self.root / "sentinel.txt"
        sentinel.write_bytes(b"OUTSIDE-SENTINEL")
        preset = export / "build-receipt.json.tmp"
        try:
            preset.symlink_to(sentinel)
        except OSError:
            self.skipTest("Host cannot create symbolic links")
        self._write_receipt(export)
        self.assertEqual(sentinel.read_bytes(), b"OUTSIDE-SENTINEL")
        self.assertTrue(preset.is_symlink())

    def test_a_hardlinked_receipt_temp_does_not_truncate_its_target(self):
        export = self._receipt_export()
        sentinel = self.root / "sentinel.txt"
        sentinel.write_bytes(b"OUTSIDE-SENTINEL")
        preset = export / "build-receipt.json.tmp"
        try:
            os.link(sentinel, preset)
        except OSError:
            self.skipTest("Host cannot create hard links")
        self._write_receipt(export)
        self.assertEqual(sentinel.read_bytes(), b"OUTSIDE-SENTINEL")
        self.assertTrue(preset.exists())

    def test_a_failed_replace_cleans_only_the_wrapper_temp(self):
        export = self._receipt_export()
        preset = export / "build-receipt.json.tmp"
        preset.write_bytes(b"preset")
        with patch.object(
            local_app.os, "replace", side_effect=OSError("synthetic replace failure")
        ):
            with self.assertRaisesRegex(OSError, "synthetic replace failure"):
                self._write_receipt(export)
        self.assertFalse((export / "build-receipt.json").exists())
        self.assertEqual(preset.read_bytes(), b"preset")
        self.assertEqual(
            sorted(entry.name for entry in export.iterdir()),
            ["artifact.json", "build-receipt.json.tmp", "crabit_st_a7_update.elf"],
        )

    def test_a_symlinked_final_receipt_replaces_only_the_directory_entry(self):
        export = self._receipt_export()
        sentinel = self.root / "sentinel.txt"
        sentinel.write_bytes(b"OUTSIDE-SENTINEL")
        final = export / "build-receipt.json"
        try:
            final.symlink_to(sentinel)
        except OSError:
            self.skipTest("Host cannot create symbolic links")
        path = self._write_receipt(export)
        self.assertEqual(sentinel.read_bytes(), b"OUTSIDE-SENTINEL")
        self.assertFalse(path.is_symlink())
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["action"], "build-a7"
        )

    def test_a_hardlinked_final_receipt_replaces_only_the_directory_entry(self):
        export = self._receipt_export()
        sentinel = self.root / "sentinel.txt"
        sentinel.write_bytes(b"OUTSIDE-SENTINEL")
        final = export / "build-receipt.json"
        try:
            os.link(sentinel, final)
        except OSError:
            self.skipTest("Host cannot create hard links")
        path = self._write_receipt(export)
        self.assertEqual(sentinel.read_bytes(), b"OUTSIDE-SENTINEL")
        self.assertFalse(os.path.samefile(sentinel, path))
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["action"], "build-a7"
        )


if __name__ == "__main__":
    unittest.main()
