"""Host-only tests for the strict SDK preview scenario and BMP digest check."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(TOOLS.parent))
from tools import crabit_sdk_scenario as scenario  # noqa: E402

HEX64 = "0123456789abcdef" * 4


def valid_spec(**overrides):
    spec = {"schema_version": 1, "frames": 3, "expected_bmp_sha256": "a" * 64}
    spec.update(overrides)
    return spec


class ScenarioFileTest(unittest.TestCase):
    """load_scenario reads one temp file; nothing builds or renders."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, spec, name="scenario.json"):
        path = self.root / name
        path.write_text(json.dumps(spec), encoding="utf-8")
        return path

    def write_text(self, text, name="scenario.json"):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def load(self, spec):
        return scenario.load_scenario(self.write(spec))

    def assert_rejected(self, spec, *fragments):
        path = self.write(spec)
        with self.assertRaises(ValueError) as caught:
            scenario.load_scenario(path)
        message = str(caught.exception)
        for fragment in fragments:
            self.assertIn(fragment, message)
        return message

    def assert_text_rejected(self, text, *fragments):
        path = self.write_text(text)
        with self.assertRaises(ValueError) as caught:
            scenario.load_scenario(path)
        message = str(caught.exception)
        for fragment in fragments:
            self.assertIn(fragment, message)
        return message

    # -- accepted scenarios -------------------------------------------------

    def test_minimal_scenario_uses_preview_defaults(self):
        loaded = self.load(valid_spec())
        self.assertEqual(loaded.frames, 3)
        self.assertEqual(loaded.step_ms, 100)
        self.assertEqual(loaded.clock_ms, 0)
        self.assertEqual(tuple(loaded.actions), ())
        self.assertEqual(loaded.expected_bmp_sha256, "a" * 64)

    def test_full_scenario_records_clock_actions_and_hash(self):
        loaded = self.load(
            valid_spec(
                frames=4,
                step_ms=50,
                clock_ms=1000,
                actions=[
                    {"event": "OK", "at_ms": 1150},
                    {"event": "UP", "at_ms": 1000},
                    {"event": "BACK", "at_ms": 1150},
                ],
                expected_bmp_sha256=HEX64.upper(),
            )
        )
        self.assertEqual((loaded.frames, loaded.step_ms, loaded.clock_ms), (4, 50, 1000))
        self.assertIsInstance(loaded.actions, tuple)
        # Stable sort by at_ms, matching the preview's std::stable_sort: the
        # two 1150 ms actions keep their file order.
        self.assertEqual(
            [(action.event, action.at_ms) for action in loaded.actions],
            [("UP", 1000), ("OK", 1150), ("BACK", 1150)],
        )
        self.assertEqual(str(loaded.actions[0]), "UP@1000")
        # A digest is compared case-insensitively but always reported lowercase.
        self.assertEqual(loaded.expected_bmp_sha256, HEX64)

    def test_action_may_be_due_on_the_last_frame(self):
        loaded = self.load(valid_spec(frames=2, step_ms=100, clock_ms=0))
        self.assertEqual(loaded.frames, 2)
        loaded = self.load(
            valid_spec(
                frames=2,
                step_ms=100,
                clock_ms=0,
                actions=[{"event": "OK", "at_ms": 100}],
            )
        )
        self.assertEqual(loaded.actions[0].at_ms, 100)

    def test_unknown_members_are_ignored(self):
        # Same convention as app.json: later tooling may add metadata.
        loaded = self.load(
            valid_spec(description="ignored", actions=[{"event": "OK", "at_ms": 0, "note": "x"}])
        )
        self.assertEqual(loaded.actions[0].event, "OK")

    def test_utf8_bom_is_tolerated(self):
        path = self.write_text("\ufeff" + json.dumps(valid_spec()))
        self.assertEqual(scenario.load_scenario(path).frames, 3)

    def test_action_arguments_match_the_preview_cli(self):
        loaded = self.load(
            valid_spec(
                frames=4,
                step_ms=100,
                actions=[
                    {"event": "OK_LONG", "at_ms": 300},
                    {"event": "DOWN", "at_ms": 0},
                ],
            )
        )
        self.assertEqual(scenario.action_arguments(loaded), ["DOWN@0", "OK_LONG@300"])

    def test_action_arguments_reject_foreign_items(self):
        with self.assertRaises(ValueError):
            scenario.action_arguments({"actions": ["DOWN@0"]})

    # -- rejected files -----------------------------------------------------

    def test_bad_schema_version_is_rejected(self):
        for value in (0, 2, "1", 1.0, True):
            with self.subTest(schema_version=value):
                self.assert_rejected(valid_spec(schema_version=value), "schema_version")

    def test_missing_schema_version_is_rejected(self):
        spec = valid_spec()
        del spec["schema_version"]
        self.assert_rejected(spec, "schema_version")

    def test_bad_frames_are_rejected(self):
        for value in (0, -1, 1.5, "3", True, scenario.MAX_FRAMES + 1):
            with self.subTest(frames=value):
                self.assert_rejected(valid_spec(frames=value), "frames")
        spec = valid_spec()
        del spec["frames"]
        self.assert_rejected(spec, "frames", "required")

    def test_bad_step_ms_and_clock_ms_are_rejected(self):
        for field, value in (
            ("step_ms", 0),
            ("step_ms", -5),
            ("step_ms", 2.5),
            ("step_ms", "100"),
            ("step_ms", scenario.MAX_STEP_MS + 1),
            ("clock_ms", -1),
            ("clock_ms", 1.5),
            ("clock_ms", "0"),
        ):
            with self.subTest(field=field, value=value):
                self.assert_rejected(valid_spec(**{field: value}), field)

    def test_clock_beyond_uint32_is_rejected(self):
        self.assert_rejected(
            valid_spec(frames=2, step_ms=1, clock_ms=scenario.MAX_UINT32),
            "32-bit clock",
        )

    def test_bad_actions_are_rejected(self):
        for actions in ({"event": "OK", "at_ms": 0}, ["OK@0"], [None], [{}]):
            with self.subTest(actions=actions):
                self.assert_rejected(valid_spec(actions=actions), "actions")

    def test_bad_action_events_are_rejected(self):
        for event in ("SELECT", "ok", "", 1, None):
            with self.subTest(event=event):
                self.assert_rejected(valid_spec(actions=[{"event": event, "at_ms": 0}]), "event")

    def test_bad_action_timestamps_are_rejected(self):
        for at_ms in (None, -1, 1.5, "10", True):
            with self.subTest(at_ms=at_ms):
                self.assert_rejected(
                    valid_spec(actions=[{"event": "OK", "at_ms": at_ms}]),
                    "at_ms",
                )
        self.assert_rejected(valid_spec(actions=[{"event": "OK"}]), "at_ms", "required")

    def test_action_after_last_frame_is_rejected(self):
        # clock_ms 0 + (3 - 1) * 100 = 200 ms is the last rendered frame.
        self.assert_rejected(
            valid_spec(actions=[{"event": "OK", "at_ms": 201}]),
            "OK@201",
            "last frame at 200 ms",
        )

    def test_bad_expected_hash_is_rejected(self):
        for value in (None, "", "a" * 63, "a" * 65, "g" * 64, 123, ["a" * 64]):
            with self.subTest(expected=value):
                self.assert_rejected(valid_spec(expected_bmp_sha256=value), "expected_bmp_sha256")
        spec = valid_spec()
        del spec["expected_bmp_sha256"]
        self.assert_rejected(spec, "expected_bmp_sha256", "required")

    def test_non_object_documents_are_rejected(self):
        for document in ([], "scenario", 1, None):
            with self.subTest(document=document):
                self.assert_rejected(document, "JSON object")

    def test_malformed_json_and_duplicate_members_are_rejected(self):
        self.assert_text_rejected('{"schema_version": 1,', "not valid JSON")
        self.assert_text_rejected("", "not valid JSON")
        duplicate = (
            '{"schema_version": 1, "frames": 3, "frames": 4,'
            ' "expected_bmp_sha256": "' + "a" * 64 + '"}'
        )
        self.assert_text_rejected(duplicate, "duplicate JSON member 'frames'")

    def test_missing_file_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            scenario.load_scenario(self.root / "absent.json")
        self.assertIn("does not exist", str(caught.exception))


class BitmapCheckTest(unittest.TestCase):
    """check_bitmap hashes a real file and names both digests on failure."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        # A few deterministic bytes are enough; the runner never parses the BMP.
        self.bmp = self.root / "preview.bmp"
        self.data = b"BM" + bytes(range(64))
        self.bmp.write_bytes(self.data)
        self.digest = hashlib.sha256(self.data).hexdigest()

    def test_matching_digest_returns_actual_hash(self):
        loaded = scenario.Scenario(3, 100, 0, (), self.digest)
        self.assertEqual(scenario.check_bitmap(self.bmp, loaded), self.digest)
        # Reading does not rewrite the bitmap.
        self.assertEqual(self.bmp.read_bytes(), self.data)

    def test_uppercase_expected_digest_matches(self):
        loaded = scenario.Scenario(3, 100, 0, (), self.digest.upper())
        self.assertEqual(scenario.check_bitmap(self.bmp, loaded), self.digest)

    def test_mismatch_names_expected_and_actual(self):
        other = "b" * 64
        loaded = scenario.Scenario(3, 100, 0, (), other)
        with self.assertRaises(ValueError) as caught:
            scenario.check_bitmap(self.bmp, loaded)
        message = str(caught.exception)
        self.assertIn("mismatch", message)
        self.assertIn(other, message)
        self.assertIn(self.digest, message)

    def test_unreadable_bitmap_is_a_value_error(self):
        loaded = scenario.Scenario(3, 100, 0, (), self.digest)
        with self.assertRaises(ValueError) as caught:
            scenario.check_bitmap(self.root / "absent.bmp", loaded)
        self.assertIn("not readable", str(caught.exception))

    def test_scenario_without_digest_is_a_value_error(self):
        with self.assertRaises(ValueError):
            scenario.check_bitmap(self.bmp, {"frames": 3})


if __name__ == "__main__":
    unittest.main()
