import unittest
import json

from tools.build_diagnostics import MAX_DIAGNOSTIC_BYTES, diagnostic_text


class BuildDiagnosticsTests(unittest.TestCase):
    def test_unwraps_container_json_without_losing_diagnostics(self):
        text = diagnostic_text(json.dumps({
            "ok": False,
            "error": "app.h:17: error: missing_api\nCommand failed (exit 1)",
        }))
        self.assertIn("missing_api", text)
        self.assertIn("Command failed", text)

    def test_keeps_compiler_error_not_progress_or_source(self):
        text = diagnostic_text(
            'building...\napp.h:17: error: missing_member was not declared\n'
            ' 17 | connect("private-wifi");\n | ^~~~~\n'
            'Command failed (exit 1); inspect /work/compile.log'
        )
        self.assertIn("missing_member", text)
        self.assertIn("compile.log", text)
        self.assertNotIn("private-wifi", text)
        self.assertNotIn("building...", text)

    def test_omits_credentials_and_quoted_values(self):
        text = diagnostic_text(
            'error: password = private-value\nerror: invalid "private-value"\n'
            "error: invalid 'private-value'"
        )
        self.assertNotIn("private-value", text)
        self.assertIn("credential-related", text)

    def test_bounds_bytes_and_accepts_timeout_bytes(self):
        text = diagnostic_text(b"error: invalid \xff", "error: long\n" * 10000)
        self.assertLessEqual(len(text.encode("utf-8")), MAX_DIAGNOSTIC_BYTES)
        self.assertIn("invalid", text)
