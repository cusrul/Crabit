from pathlib import Path
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stage_workshop_sdk_context import DOCKERFILE, sdk_context_paths, stage_sdk_context


class StageWorkshopSdkContextTest(unittest.TestCase):
    def test_only_dockerfile_inputs_are_copied_verbatim(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            source = root / "source"
            dockerfile = source / DOCKERFILE
            dockerfile.parent.mkdir(parents=True)
            dockerfile.write_text(
                "COPY --from=toolchain /tool /tool\n" "COPY firmware source.txt /opt/crabit/\n",
                encoding="utf-8",
            )
            (source / "firmware").mkdir()
            (source / "firmware/main.c").write_bytes(b"\x00\r\n")
            (source / "source.txt").write_bytes(b"source\n")
            (source / "not-selected.txt").write_bytes(b"private\n")
            destination = root / "context"
            stage_sdk_context(source, destination)
            self.assertEqual(
                {
                    p.relative_to(destination).as_posix()
                    for p in destination.rglob("*")
                    if p.is_file()
                },
                {DOCKERFILE, "firmware/main.c", "source.txt"},
            )
            self.assertEqual((destination / "firmware/main.c").read_bytes(), b"\x00\r\n")
            with self.assertRaises(ValueError):
                stage_sdk_context(source, destination)

    def test_rejects_nonliteral_and_private_copy_inputs(self):
        for name in ("../escape", ".git", "a/.env", "/absolute", "${ARG}", "a/*"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                sdk_context_paths(f"COPY {name} /opt/crabit/")

    def test_omits_firmware_font_inputs_but_keeps_generated_assets(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            source = root / "source"
            dockerfile = source / DOCKERFILE
            dockerfile.parent.mkdir(parents=True)
            dockerfile.write_text("COPY firmware libraries /opt/crabit/\n", encoding="utf-8")
            omitted = (
                "firmware/stm32/Core/NanoUI/assets/fonts/nested/face.bdf",
                "firmware/rtl8720dn/NanoUI/assets/fonts/face.bdf",
            )
            retained = (
                "firmware/stm32/Core/NanoUI/assets/generated/desktop/nanoui_assets.cpp",
                "firmware/rtl8720dn/NanoUI/src/nanoui_assets.cpp",
                "libraries/NanoUI/assets/fonts/SOURCES.md",
            )
            excluded = (
                "firmware/.local/secret",
                "firmware/build/output.bin",
                "firmware/cache/__pycache__/x.pyc",
                "firmware/secret.env",
                "firmware/main.c.bak",
            )
            for path in omitted + retained + excluded:
                entry = source / path
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.write_bytes(b"input")
            destination = root / "context"
            stage_sdk_context(source, destination)
            for path in omitted + excluded:
                self.assertFalse((destination / path).exists())
            for path in retained:
                self.assertEqual((destination / path).read_bytes(), b"input")

            dockerfile.write_text(f"COPY {omitted[0]} /opt/crabit/\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "directly requires omitted raw fonts"):
                stage_sdk_context(source, root / "invalid")
            self.assertFalse((root / "invalid").exists())

    def test_missing_input_does_not_create_destination(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            source = root / "source"
            dockerfile = source / DOCKERFILE
            dockerfile.parent.mkdir(parents=True)
            dockerfile.write_text("COPY missing /opt/crabit/", encoding="utf-8")
            destination = root / "context"
            with self.assertRaises(ValueError):
                stage_sdk_context(source, destination)
            self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
