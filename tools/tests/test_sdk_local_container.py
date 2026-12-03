import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from tools import crabit_sdk as sdk


ROOT = Path(__file__).resolve().parents[2]
CONTAINER = ROOT / "sdk" / "container"
SPEC = importlib.util.spec_from_file_location(
    "crabit_container_build_a7", CONTAINER / "build_a7.py"
)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)

BW16_SPEC = importlib.util.spec_from_file_location(
    "crabit_container_build_bw16", CONTAINER / "build_bw16.py"
)
bw16_runner = importlib.util.module_from_spec(BW16_SPEC)
BW16_SPEC.loader.exec_module(bw16_runner)


FAKE_CLI = textwrap.dedent(
    r"""
    import json
    import os
    from pathlib import Path
    import sys

    args = sys.argv[1:]
    mode = os.environ.get("FAKE_MODE", "ok")
    trace = os.environ.get("FAKE_TRACE")

    def note(line):
        if trace:
            with open(trace, "a", encoding="utf-8") as stream:
                stream.write(line + "\n")

    if args[0] == "build":
        note("build " + args[1])
        if mode == "fail":
            print(json.dumps({"ok": False, "error": "synthetic build failure"}))
            raise SystemExit(1)
        root = Path(os.environ["CRABIT_SDK_BUILD_ROOT"])
        assert Path(os.environ["TMPDIR"]) == root
        out = root / "fake" / "out"
        out.mkdir(parents=True)
        elf = out / "crabit_st_a7_update.elf"
        elf.write_bytes(b"FAKE-ELF")
        artifact = out / "artifact.json"
        spec = {
            "schema_version": 1,
            "target": "stm32-watch-a7",
            "app_id": "timer",
            "elf": elf.name,
            "sha256": "a" * 64,
            "build_id": "b" * 32,
        }
        artifact.write_text(json.dumps(spec), encoding="utf-8")
        emitted = str(artifact)
        if mode == "escape":
            outside = Path(os.environ["FAKE_OUTSIDE"])
            outside.mkdir(parents=True, exist_ok=True)
            (outside / "artifact.json").write_text(json.dumps(spec), encoding="utf-8")
            emitted = str(outside / "artifact.json")
        print(json.dumps({**spec, "ok": True, "artifact": emitted, "elf": str(elf)}))
    else:
        artifact = Path(args[1])
        assert artifact.parent.name.startswith(".crabit-a7-")
        assert not (artifact.parent.parent / artifact.name).exists()
        assert not (artifact.parent.parent / "crabit_st_a7_update.elf").exists()
        assert (artifact.parent / "crabit_st_a7_update.elf").read_bytes() == b"FAKE-ELF"
        note("flash staged pair")
        spec = json.loads(artifact.read_text(encoding="utf-8"))
        if mode == "verify-fail":
            print(json.dumps({"ok": False, "error": "synthetic verification failure"}))
            raise SystemExit(1)
        print(
            json.dumps(
                {
                    **spec,
                    "ok": True,
                    "written": False,
                    "app_verified": False,
                    "layout": {
                        "a7_sdk_update": True,
                        "layout": "stm32-a7-three-page-v3",
                        "payload_bytes": 8,
                        "capacity_bytes": 221184,
                        "spare_raw_bytes": 221176,
                    },
                }
            )
        )
    """
).lstrip()


class BuildRootTest(unittest.TestCase):
    def test_unset_build_root_preserves_checkout_output(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRABIT_SDK_BUILD_ROOT", None)
            out = sdk.output_dir(Path("/apps/timer"), "timer", sdk.A7_TARGET)
        identity = hashlib.sha256(str(Path("/apps/timer")).encode("utf-8")).hexdigest()[:12]
        self.assertEqual(
            out, sdk.ROOT / "build" / "crabit-sdk" / f"timer-{identity}" / sdk.A7_TARGET
        )

    def test_absolute_build_root_redirects_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"CRABIT_SDK_BUILD_ROOT": tmp}):
                out = sdk.output_dir(Path("/apps/timer"), "timer", sdk.A7_TARGET)
            identity = hashlib.sha256(str(Path("/apps/timer")).encode("utf-8")).hexdigest()[:12]
            self.assertEqual(out, Path(tmp) / f"timer-{identity}" / sdk.A7_TARGET)

    def test_relative_build_root_is_rejected(self):
        with patch.dict(os.environ, {"CRABIT_SDK_BUILD_ROOT": "relative/work"}):
            with self.assertRaisesRegex(ValueError, "must be an absolute path"):
                sdk.output_dir(Path("/apps/timer"), "timer", sdk.A7_TARGET)


class ContainerRunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source"
        (self.source / "tools").mkdir(parents=True)
        (self.source / "tools" / "crabit_sdk.py").write_text(FAKE_CLI, encoding="utf-8")
        self.app = self.root / "app"
        self.app.mkdir()
        (self.app / "app.json").write_text('{"schema_version": 1, "id": "timer"}', encoding="utf-8")
        (self.app / "app.h").write_text("inline void app();\n", encoding="utf-8")
        self.export = self.root / "export"
        self.export.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self.trace = self.root / "trace.txt"

    def run_builder(self):
        with patch.dict(
            os.environ,
            {"FAKE_TRACE": str(self.trace), "FAKE_MODE": "ok"},
            clear=False,
        ):
            return runner.build(
                self.app,
                self.export,
                source_root=self.source,
                work_root=self.work,
            )

    def test_exports_and_verifies_the_checked_pair(self):
        result = self.run_builder()
        self.assertTrue(result["ok"])
        self.assertEqual(result["target"], "stm32-watch-a7")
        self.assertEqual(result["app_id"], "timer")
        self.assertEqual(result["sha256"], "a" * 64)
        self.assertFalse(result["written"])
        self.assertEqual(
            sorted(path.name for path in self.export.iterdir()),
            ["artifact.json", "crabit_st_a7_update.elf"],
        )
        self.assertEqual(
            (self.export / "crabit_st_a7_update.elf").read_bytes(),
            b"FAKE-ELF",
        )
        artifact = json.loads((self.export / "artifact.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["build_id"], "b" * 32)
        lines = self.trace.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[0].startswith("build "))
        self.assertEqual(lines[1], "flash staged pair")
        self.assertEqual(list(self.work.iterdir()), [])

    def test_failed_manifest_publication_cleans_up_published_elf(self):
        replace = Path.replace

        def fail_manifest(path, target):
            if path.name == "artifact.json":
                self.assertTrue((self.export / runner.ELF_NAME).is_file())
                raise OSError("synthetic publication failure")
            return replace(path, target)

        with patch.object(Path, "replace", fail_manifest):
            with self.assertRaisesRegex(OSError, "synthetic publication failure"):
                self.run_builder()
        self.assertEqual(list(self.export.iterdir()), [])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_non_empty_export_is_refused_before_build(self):
        existing = self.export / "old.bin"
        existing.write_bytes(b"old")
        with self.assertRaisesRegex(runner.BuildError, "must be empty"):
            self.run_builder()
        self.assertEqual(existing.read_bytes(), b"old")
        self.assertFalse(self.trace.exists())
        self.assertEqual(sorted(path.name for path in self.export.iterdir()), ["old.bin"])

    def test_missing_app_is_rejected(self):
        with self.assertRaisesRegex(runner.BuildError, "App folder is not a directory"):
            runner.build(
                self.root / "missing",
                self.export,
                source_root=self.source,
                work_root=self.work,
            )

    def test_failed_build_leaves_export_empty_and_removes_work(self):
        with patch.dict(
            os.environ,
            {"FAKE_TRACE": str(self.trace), "FAKE_MODE": "fail"},
            clear=False,
        ):
            with self.assertRaisesRegex(runner.BuildError, "synthetic build failure"):
                runner.build(
                    self.app,
                    self.export,
                    source_root=self.source,
                    work_root=self.work,
                )
        self.assertEqual(list(self.export.iterdir()), [])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_failed_export_verification_removes_copied_files(self):
        with patch.dict(
            os.environ,
            {"FAKE_TRACE": str(self.trace), "FAKE_MODE": "verify-fail"},
            clear=False,
        ):
            with self.assertRaisesRegex(runner.BuildError, "synthetic verification failure"):
                runner.build(
                    self.app,
                    self.export,
                    source_root=self.source,
                    work_root=self.work,
                )
        self.assertEqual(list(self.export.iterdir()), [])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_artifact_outside_work_directory_is_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        with patch.dict(
            os.environ,
            {
                "FAKE_TRACE": str(self.trace),
                "FAKE_MODE": "escape",
                "FAKE_OUTSIDE": str(outside),
            },
            clear=False,
        ):
            with self.assertRaisesRegex(runner.BuildError, "escapes the work directory"):
                runner.build(
                    self.app,
                    self.export,
                    source_root=self.source,
                    work_root=self.work,
                )
        self.assertEqual(list(self.export.iterdir()), [])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_main_prints_one_json_result(self):
        output = io.StringIO()
        with patch.dict(
            os.environ,
            {"FAKE_TRACE": str(self.trace), "FAKE_MODE": "ok"},
            clear=False,
        ):
            with redirect_stdout(output):
                status = runner.main(
                    [
                        "--app",
                        str(self.app),
                        "--export",
                        str(self.export),
                        "--source-root",
                        str(self.source),
                        "--work-root",
                        str(self.work),
                    ]
                )
        self.assertEqual(status, 0)
        result = json.loads(output.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["app_id"], "timer")


class Bw16ContainerRunnerTest(unittest.TestCase):
    def test_failed_cli_reads_compiler_log_before_work_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "build"
            logs.mkdir()
            (logs / "compile.log").write_text(
                'app.h:17: error: missing_api\n17 | password = "private-value";\n',
                encoding="utf-8",
            )
            result = type("Result", (), {
                "returncode": 1,
                "stdout": '{"ok": false, "error": "BW16 split build failed"}',
                "stderr": "Command failed (exit 1); inspect /work/gone/compile.log",
            })()
            with patch.object(bw16_runner.subprocess, "run", return_value=result):
                with self.assertRaises(bw16_runner.BuildError) as caught:
                    bw16_runner._run_cli(root, ["build"], root)
            self.assertIn("missing_api", str(caught.exception))
            self.assertNotIn("private-value", str(caught.exception))

    def test_cli_forwards_only_explicit_catalogue_selection(self):
        for selection in ([], ["--arduboy30", "all"]):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                app, export, work = (root / name for name in ("app", "export", "work"))
                for directory in (app, export, work):
                    directory.mkdir()
                output = io.StringIO()
                with (
                    patch.object(
                        bw16_runner,
                        "_run_cli",
                        side_effect=bw16_runner.BuildError("stop before SDK invocation"),
                    ) as run_cli,
                    redirect_stdout(output),
                ):
                    status = bw16_runner.main(
                        [
                            "--app",
                            str(app),
                            "--export",
                            str(export),
                            "--source-root",
                            str(root),
                            "--work-root",
                            str(work),
                            *selection,
                        ]
                    )
                self.assertEqual(status, 1)
                self.assertEqual(
                    json.loads(output.getvalue())["error"], "stop before SDK invocation"
                )
                run_cli.assert_called_once()
                source, command, _ = run_cli.call_args.args
                self.assertEqual(source, root)
                self.assertEqual(
                    command, ["build", str(app), "--target", bw16_runner.TARGET, *selection]
                )


class ContainerFilesTest(unittest.TestCase):
    def test_dockerfile_uses_the_pinned_official_linux_toolchain(self):
        text = (CONTAINER / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM ubuntu:", text)
        self.assertIn(
            "https://developer.arm.com/-/media/Files/downloads/gnu-rm/10.3-2021.10/",
            text,
        )
        self.assertIn(
            "97dbb4f019ad1650b732faffcc881689cedc14e2b7ee863d390e0a41ef16c9a3",
            text,
        )
        self.assertIn("ADD --checksum=sha256:", text)
        self.assertIn("arm-none-eabi-gcc --version", text)
        self.assertIn("USER crabit", text)

    def test_dockerfile_copies_the_build_closure_and_never_the_context_root(self):
        text = (CONTAINER / "Dockerfile").read_text(encoding="utf-8")
        copies = "\n".join(line for line in text.splitlines() if line.startswith("COPY "))
        for required in (
            "firmware/shared",
            "firmware/stm32",
            "firmware/rtl8720dn/NanoUI",
            "libraries/NanoUI",
            "libraries/BW16_BLE_Spam",
            "sdk/cmake",
            "sdk/include",
            "sdk/internal",
            "tools/crabit_sdk.py",
            "tools/crabit_sdk_manifest.py",
            "tools/build_bw16_split_games.py",
            "tools/build_diagnostics.py",
            "tools/bw16_split_app_registry.json",
            "tools/check_bw16_image.py",
            "sdk/container/build_bw16.py",
            "tools/inspect_stm32_a7_offline.py",
        ):
            self.assertIn(required, copies)
        self.assertNotIn("COPY . ", copies)
        self.assertNotIn("sdk/examples/timer", copies)

    def test_smoke_workflow_is_read_only_and_has_no_runtime_network(self):
        readme = (CONTAINER / "README.md").read_text(encoding="utf-8")
        self.assertIn("--network none", readme)
        self.assertIn("--read-only", readme)
        self.assertIn("dst=/src/app,readonly", readme)
        self.assertIn("dst=/export", readme)
        self.assertIn("CRABIT_SDK_BUILD_ROOT", readme)
        entrypoint = (CONTAINER / "entrypoint.sh").read_bytes()
        self.assertTrue(entrypoint.startswith(b"#!/bin/sh\n"))
        self.assertNotIn(b"\r", entrypoint)
        self.assertIn(b"exec python3 /opt/crabit/sdk/container/build_a7.py", entrypoint)
        self.assertIn(b"exec python3 /opt/crabit/sdk/container/build_bw16.py", entrypoint)
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("sdk/container/entrypoint.sh text eol=lf", attributes.splitlines())

    def test_dockerignore_excludes_unrelated_large_or_untrusted_trees(self):
        text = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        for excluded in ("apps/", "docs/", "firmware/stm32/Core/NanoUI/assets/fonts/"):
            self.assertIn(excluded, text)
        self.assertNotIn("\nsdk/examples/\n", text)


if __name__ == "__main__":
    unittest.main()
