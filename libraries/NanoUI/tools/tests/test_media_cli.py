import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nanoui_tools import media_cli
from nanoui_tools.config import load_config
from nanoui_tools.media import export_media

try:
    import cv2
except ImportError:
    cv2 = None


def decode_packed(packed, width, height):
    """Independent bit decoder so previews are checked against the actual bytes."""
    values = [0] * (width * height)
    for page in range((height + 7) // 8):
        for x in range(width):
            byte = packed[page * width + x]
            for bit in range(8):
                y = page * 8 + bit
                if y < height and byte & (1 << bit):
                    values[y * width + x] = 255
    return values


class MediaCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "App").mkdir()
        self.config_path = self.root / "nanoui-assets.json"
        self.config_path.write_text(
            json.dumps({"app_dirs": ["App"], "output_dir": "generated"}),
            encoding="utf-8",
        )

    def options(self, **changes):
        values = {
            "input_path": self.root / "input.png",
            "width": 8,
            "height": 6,
            "threshold": 128,
            "dither": False,
        }
        values.update(changes)
        return media_cli.MediaOptions(**values)

    def write_image(self, name="input.png", size=(8, 6)):
        image = Image.new("RGB", size)
        pixels = image.load()
        for x in range(size[0]):
            for y in range(size[1]):
                value = (x * 31 + y * 17) % 256
                pixels[x, y] = (value, value, value)
        path = self.root / name
        image.save(path)
        return path

    def write_gif(self, name="animation.gif", frames=5, size=(4, 4)):
        images = []
        for index in range(frames):
            image = Image.new("RGB", size, (index * 40, index * 40, index * 40))
            image.paste((255, 255, 255), (index % 2, 0, index % 2 + 1, size[1]))
            images.append(image)
        path = self.root / name
        images[0].save(
            path,
            save_all=True,
            append_images=images[1:],
            duration=100,
            loop=0,
        )
        return path

    def test_static_preview_matches_packed_bytes(self):
        path = self.write_image(size=(5, 4))
        options = self.options(input_path=path, width=5, height=4)
        prepared = media_cli.prepare_media(options)
        report = media_cli.execute(options)
        preview = Image.open(report["preview"]["path"]).convert("L")
        self.assertEqual(preview.size, (5, 4))
        self.assertEqual(
            list(preview.getdata()),
            decode_packed(prepared.packed_frames[0], 5, 4),
        )
        self.assertEqual(report["mode"], "preview")
        self.assertEqual(report["frames"], 1)
        self.assertEqual(report["bytes"], 12 + len(prepared.packed_frames[0]))
        self.assertEqual(report["preview"]["indices"], [0])

    def test_preview_does_not_write_project(self):
        config = load_config(self.config_path)
        export_media(config, "existing", 2, 8, 10, [b"\x01\x00"])
        output_dir = config.output_cpp.parent
        before = {path.name: path.read_bytes() for path in output_dir.iterdir()}
        path = self.write_image()
        report = media_cli.execute(self.options(input_path=path), config)
        after = {path.name: path.read_bytes() for path in output_dir.iterdir()}
        self.assertEqual(before, after)
        self.assertEqual(report["mode"], "preview")
        self.assertFalse(report["export"]["written"])
        self.assertFalse(Path(report["preview"]["path"]).is_relative_to(self.root))
        self.assertFalse(config.output_cpp.with_suffix(".cpp.bak").exists())

    def test_export_preserves_existing_assets_and_font_blocks(self):
        config = load_config(self.config_path)
        export_media(config, "existing", 1, 8, 10, [b"\x01"])
        config.output_cpp.write_text(
            config.output_cpp.read_text(encoding="utf-8")
            + "\n// === CHINESE FONT DATA ===\nconst int kept_font = 1;\n",
            encoding="utf-8",
        )
        config.output_h.write_text(
            config.output_h.read_text(encoding="utf-8").replace(
                "#endif\n",
                "// === FONT ENGINE STRUCTURES ===\n" "const int kept_font_h = 2;\n#endif\n",
            ),
            encoding="utf-8",
        )
        path = self.write_image()
        report = media_cli.execute(
            self.options(input_path=path, name="new_media", export=True), config
        )
        cpp = config.output_cpp.read_text(encoding="utf-8")
        header = config.output_h.read_text(encoding="utf-8")
        self.assertIn("asset_existing[]", cpp)
        self.assertIn("asset_new_media[]", cpp)
        self.assertIn("kept_font", cpp)
        self.assertIn("asset_existing", header)
        self.assertIn("asset_new_media", header)
        self.assertIn("kept_font_h", header)
        self.assertTrue(report["export"]["written"])
        self.assertEqual(report["export"]["bytes"], report["bytes"])
        self.assertEqual(report["export"]["cpp"], str(config.output_cpp))
        self.assertEqual(report["export"]["header"], str(config.output_h))
        self.assertTrue(config.output_cpp.with_suffix(".cpp.bak").exists())
        self.assertTrue(config.output_h.with_suffix(".h.bak").exists())

    def test_cover_and_contain_fit_modes(self):
        path = self.root / "white.png"
        Image.new("RGB", (8, 8), (255, 255, 255)).save(path)
        cover = media_cli.execute(self.options(input_path=path, width=4, height=4, fit="cover"))
        self.assertEqual(set(Image.open(cover["preview"]["path"]).convert("L").getdata()), {255})
        contain = media_cli.execute(self.options(input_path=path, width=4, height=8, fit="contain"))
        preview = Image.open(contain["preview"]["path"]).convert("L")
        self.assertEqual(
            [preview.getpixel((0, y)) for y in range(8)],
            [0, 0, 255, 255, 255, 255, 0, 0],
        )

    def test_crop_fit_invert_and_threshold(self):
        path = self.root / "half.png"
        image = Image.new("RGB", (8, 8), (0, 0, 0))
        image.paste((255, 255, 255), (4, 0, 8, 8))
        image.save(path)
        report = media_cli.execute(
            self.options(
                input_path=path,
                width=4,
                height=8,
                crop=(4, 0, 4, 8),
                fit="stretch",
                threshold=128,
            )
        )
        preview = Image.open(report["preview"]["path"]).convert("L")
        self.assertEqual(set(preview.getdata()), {255})

        inverted = media_cli.execute(self.options(input_path=path, width=4, height=8, invert=True))
        self.assertEqual(
            set(Image.open(inverted["preview"]["path"]).convert("L").getdata()),
            {0, 255},
        )

    def test_short_gif_selection_and_contact_sheet_pixels(self):
        path = self.write_gif(frames=5)
        options = self.options(
            input_path=path,
            width=4,
            height=4,
            fps=10,
            preview_frames=3,
            preview_frame=2,
        )
        prepared = media_cli.prepare_media(options)
        report = media_cli.execute(options)
        self.assertEqual(report["input"]["kind"], "gif")
        self.assertEqual(report["frames"], 5)
        self.assertAlmostEqual(report["sampling_fps"], 10.0)
        self.assertEqual(report["selection"], {"start_frame": 0, "end_frame": 4, "step": 1})
        preview = report["preview"]
        self.assertEqual(preview["kind"], "contact_sheet")
        self.assertEqual(preview["indices"], [0, 2, 4])
        self.assertEqual(preview["frames"], 3)
        self.assertEqual(preview["scale"], 1.0)

        sheet = Image.open(preview["path"]).convert("L")
        gap = preview["gap"]
        for position, source_index in enumerate(preview["indices"]):
            packed_index = prepared.selection.indices.index(source_index)
            expected = decode_packed(prepared.packed_frames[packed_index], 4, 4)
            column, row = position % preview["columns"], position // preview["columns"]
            left = column * (4 + gap)
            top = row * (4 + gap)
            cell = sheet.crop((left, top, left + 4, top + 4))
            self.assertEqual(list(cell.getdata()), expected)

        selected = Image.open(preview["selected_frame_path"]).convert("L")
        self.assertEqual(
            list(selected.getdata()),
            decode_packed(prepared.packed_frames[2], 4, 4),
        )
        self.assertEqual(preview["selected_frame_index"], 2)

    def test_gif_time_range_uses_actual_durations(self):
        path = self.write_gif(frames=5)
        report = media_cli.execute(
            self.options(
                input_path=path,
                width=4,
                height=4,
                fps=10,
                start_time=0.1,
                end_time=0.3,
                preview_frames=5,
            )
        )
        self.assertEqual(report["frames"], 3)
        self.assertEqual(report["selection"], {"start_frame": 1, "end_frame": 3, "step": 1})
        self.assertAlmostEqual(report["input"]["duration"], 0.5)

    def test_limits(self):
        path = self.write_image()
        base = self.options(input_path=path)
        invalid = [
            media_cli.MediaOptions(**{**base.__dict__, "width": 0}),
            media_cli.MediaOptions(**{**base.__dict__, "height": 2049}),
            media_cli.MediaOptions(**{**base.__dict__, "fps": 1001}),
            media_cli.MediaOptions(**{**base.__dict__, "threshold": 256}),
            media_cli.MediaOptions(**{**base.__dict__, "background": -1}),
            media_cli.MediaOptions(**{**base.__dict__, "max_frames": 0}),
            media_cli.MediaOptions(**{**base.__dict__, "preview_frames": 25}),
            media_cli.MediaOptions(**{**base.__dict__, "preview_frame": -1}),
            media_cli.MediaOptions(**{**base.__dict__, "crop": (0, 0, 0, 1)}),
            media_cli.MediaOptions(**{**base.__dict__, "crop": (0, 0, 999, 1)}),
            media_cli.MediaOptions(**{**base.__dict__, "name": "../bad"}),
        ]
        for options in invalid:
            with self.subTest(options=options), self.assertRaises(ValueError):
                media_cli.prepare_media(options)

        with self.assertRaisesRegex(ValueError, "max-frames"):
            media_cli.prepare_media(
                self.options(input_path=self.write_gif(), width=4, height=4, max_frames=4)
            )
        with patch.object(media_cli, "MAX_OUTPUT_BYTES", 10):
            with self.assertRaisesRegex(ValueError, "above the"):
                media_cli.prepare_media(base)
        with patch.object(media_cli, "MAX_INPUT_BYTES", 1):
            with self.assertRaisesRegex(ValueError, "byte limit"):
                media_cli.prepare_media(base)
        with patch.object(media_cli, "MAX_SOURCE_PIXELS", 10):
            with self.assertRaisesRegex(ValueError, "pixels"):
                media_cli.prepare_media(base)
        text = self.root / "note.txt"
        text.write_text("not media", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            media_cli.prepare_media(self.options(input_path=text))

    def test_cli_outputs_json_and_options(self):
        path = self.write_image()
        preview_dir = self.root / "previews"
        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "media_builder.py"),
                "--input",
                str(path),
                "--width",
                "5",
                "--height",
                "4",
                "--threshold",
                "100",
                "--preview-dir",
                str(preview_dir),
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual((report["width"], report["height"]), (5, 4))
        self.assertEqual(report["render"]["threshold"], 100)
        self.assertFalse(report["render"]["dither"])
        self.assertTrue(Path(report["preview"]["path"]).is_file())
        self.assertFalse((self.root / "generated").exists())

    @unittest.skipUnless(cv2 is not None, "opencv-python not installed")
    def test_short_video_sampling_when_opencv_is_available(self):
        path = self.root / "clip.avi"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (16, 8))
        if not writer.isOpened():
            self.skipTest("OpenCV video writer unavailable")
        import numpy as np

        try:
            for index in range(5):
                writer.write(np.full((8, 16, 3), index * 40, dtype=np.uint8))
        finally:
            writer.release()
        report = media_cli.execute(self.options(input_path=path, width=16, height=8, fps=5))
        self.assertEqual(report["input"]["kind"], "video")
        self.assertEqual(report["frames"], 3)
        self.assertAlmostEqual(report["sampling_fps"], 5.0)


if __name__ == "__main__":
    unittest.main()
