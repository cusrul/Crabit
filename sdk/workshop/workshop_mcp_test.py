"""Focused tests for the App Workshop MCP handler and shell relay."""

import base64
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workshop_mcp as workshop  # noqa: E402


WORKSHOP_DIR = Path(workshop.__file__).resolve().parent
SHELL_SCRIPT = WORKSHOP_DIR / workshop.SCRIPT_NAME


class FakeDispatch:
    def __init__(self, result=None, error=None):
        self.calls = []
        self.result = result if result is not None else [{"type": "text", "text": "ok"}]
        self.error = error

    def __call__(self, name, arguments):
        self.calls.append((name, arguments))
        if self.error is not None:
            raise self.error
        return self.result


def _reply(response):
    assert isinstance(response, bytes)
    return json.loads(response.decode("ascii"))


def _request(method, request_id=1, params=None):
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


class McpProtocolTests(unittest.TestCase):
    def setUp(self):
        self.dispatch = FakeDispatch()
        self.server = workshop.WorkshopMcp(self.dispatch)

    def call(self, message):
        return self.server.handle_message(message)

    def call_line(self, message):
        return _reply(self.server.handle_line(json.dumps(message).encode("utf-8")))

    def test_initialize_negotiates_supported_protocol(self):
        for protocol in workshop.SUPPORTED_PROTOCOLS:
            with self.subTest(protocol=protocol):
                response = self.call(_request("initialize", params={"protocolVersion": protocol}))
                result = response["result"]
                self.assertEqual(result["protocolVersion"], protocol)
                self.assertEqual(result["serverInfo"]["name"], workshop.SERVER_NAME)
                self.assertFalse(result["capabilities"]["tools"]["listChanged"])
                self.assertIn("simulator", result["instructions"])

    def test_initialize_unknown_protocol_uses_default(self):
        response = self.call(_request("initialize", params={"protocolVersion": "2099-01-01"}))
        self.assertEqual(response["result"]["protocolVersion"], workshop.DEFAULT_PROTOCOL)

    def test_initialize_without_params_is_accepted(self):
        response = self.call(_request("initialize"))
        self.assertEqual(response["result"]["protocolVersion"], workshop.DEFAULT_PROTOCOL)

    def test_initialize_rejects_non_string_protocol(self):
        response = self.call(_request("initialize", params={"protocolVersion": 1}))
        self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)

    def test_ping(self):
        self.assertEqual(self.call(_request("ping"))["result"], {})

    def test_notifications_get_no_response_and_do_not_call_tools(self):
        for method in ("notifications/initialized", "notifications/cancelled"):
            with self.subTest(method=method):
                self.assertIsNone(self.call({"jsonrpc": "2.0", "method": method}))
        self.assertIsNone(
            self.call(
                {
                    "jsonrpc": "2.0",
                    "method": "tools/call",
                    "params": {"name": "publish", "arguments": {}},
                }
            )
        )
        self.assertEqual(self.dispatch.calls, [])

    def test_tools_list_has_model_friendly_names_and_schemas(self):
        response = self.call(_request("tools/list"))
        tools = response["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], list(workshop.TOOL_NAMES))
        preview = tools[0]
        actions = preview["inputSchema"]["properties"]["actions"]
        self.assertEqual(actions["items"]["enum"], list(workshop.ACTION_KEYS))
        self.assertEqual(actions["maxItems"], workshop.MAX_ACTION_COUNT)
        self.assertFalse(preview["inputSchema"]["additionalProperties"])
        for tool in tools[1:3]:
            self.assertEqual(tool["inputSchema"]["properties"], {})
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertIn("does not write", tools[2]["description"])
        flash = tools[3]
        self.assertEqual(flash["name"], "flash")
        self.assertEqual(flash["inputSchema"]["required"], ["tag"])
        self.assertFalse(flash["inputSchema"]["additionalProperties"])

    def test_tools_call_text_result(self):
        response = self.call_line(_request("tools/call", params={"name": "trial_build"}))
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(response["result"]["content"], [{"type": "text", "text": "ok"}])
        self.assertEqual(self.dispatch.calls, [("trial_build", {})])

    def test_preview_with_actions_is_normalised(self):
        response = self.call(
            _request(
                "tools/call",
                params={
                    "name": "preview",
                    "arguments": {"actions": ["DOWN", "OK", "OK_LONG", "OK"]},
                },
            )
        )
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(
            self.dispatch.calls,
            [("preview", {"actions": ["DOWN", "OK", "OK_LONG", "OK"]})],
        )

    def test_preview_without_actions_and_empty_list_are_equivalent(self):
        for arguments in (None, {}, {"actions": []}, {"actions": None}):
            with self.subTest(arguments=arguments):
                self.dispatch.calls.clear()
                response = self.call(
                    _request(
                        "tools/call",
                        params={"name": "preview", "arguments": arguments},
                    )
                )
                self.assertFalse(response["result"]["isError"])
                self.assertEqual(self.dispatch.calls, [("preview", {})])

    def test_preview_rejects_bad_actions(self):
        bad_values = (
            ["UP"],
            "UP",
            {"actions": "UP"},
            {"actions": ["up"]},
            {"actions": ["OK"] * (workshop.MAX_ACTION_COUNT + 1)},
            {"actions": ["OK", 1]},
            {"actions": ["OK"], "extra": True},
        )
        for arguments in bad_values:
            with self.subTest(arguments=arguments):
                self.dispatch.calls.clear()
                response = self.call(
                    _request(
                        "tools/call",
                        params={"name": "preview", "arguments": arguments},
                    )
                )
                self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)
                self.assertEqual(self.dispatch.calls, [])

    def test_flash_normalises_tag_and_local_dir(self):
        response = self.call(
            _request(
                "tools/call",
                params={
                    "name": "flash",
                    "arguments": {
                        "tag": " local-0.3.0-local.5 ",
                        "local_dir": " /mnt/c/build/releases/0.3.0-local.5 ",
                    },
                },
            )
        )
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(
            self.dispatch.calls,
            [
                (
                    "flash",
                    {
                        "tag": "local-0.3.0-local.5",
                        "local_dir": "/mnt/c/build/releases/0.3.0-local.5",
                    },
                )
            ],
        )

    def test_flash_rejects_bad_arguments(self):
        bad_values = (
            {},
            {"tag": ""},
            {"tag": "v0.3.0", "extra": True},
            {"tag": "v 0.3.0"},
            {"tag": "-v0.3.0"},
            {"tag": "v0.3.0", "local_dir": 1},
            {"tag": "v0.3.0", "local_dir": "  "},
        )
        for arguments in bad_values:
            with self.subTest(arguments=arguments):
                self.dispatch.calls.clear()
                response = self.call(
                    _request(
                        "tools/call",
                        params={"name": "flash", "arguments": arguments},
                    )
                )
                self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)
                self.assertEqual(self.dispatch.calls, [])

    def test_zero_argument_tools_reject_arguments(self):
        for name in ("trial_build", "publish"):
            with self.subTest(name=name):
                self.dispatch.calls.clear()
                response = self.call(
                    _request(
                        "tools/call",
                        params={"name": name, "arguments": {"actions": ["OK"]}},
                    )
                )
                self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)
                self.assertEqual(self.dispatch.calls, [])

    def test_scoped_catalog_exposes_only_the_phone_write_proposal(self):
        dispatch = FakeDispatch()
        server = workshop.WorkshopMcp(
            dispatch,
            tools=workshop.PROPOSAL_TOOLS,
            allowed_tools=workshop.PROPOSAL_TOOL_NAMES,
            instructions=workshop.PROPOSAL_INSTRUCTIONS,
        )
        initial = server.handle_message(_request("initialize"))
        self.assertIn("propose_phone_write", initial["result"]["instructions"])
        self.assertIn("never", initial["result"]["instructions"])
        tools = server.handle_message(_request("tools/list"))["result"]["tools"]
        self.assertEqual(
            [tool["name"] for tool in tools],
            ["propose_phone_write"],
        )
        names = {tool["name"] for tool in tools}
        self.assertNotIn("flash", names)
        self.assertNotIn("publish", names)
        self.assertNotIn("preview", names)
        proposal = tools[0]
        self.assertEqual(
            proposal["inputSchema"]["properties"]["manifest_sha256"]["maxLength"],
            64,
        )
        self.assertEqual(proposal["inputSchema"]["required"], ["tag"])
        self.assertFalse(proposal["inputSchema"]["additionalProperties"])

        rejected = server.handle_message(
            _request("tools/call", params={"name": "flash", "arguments": {}})
        )
        self.assertEqual(rejected["error"]["code"], workshop.INVALID_PARAMS)
        self.assertEqual(dispatch.calls, [])

        called = server.handle_message(
            _request(
                "tools/call",
                params={
                    "name": "propose_phone_write",
                    "arguments": {
                        "tag": " local-0.3.0-local.1a2b3c4d ",
                        "manifest_sha256": "a" * 64,
                    },
                },
            )
        )
        self.assertFalse(called["result"]["isError"])
        self.assertEqual(
            dispatch.calls,
            [
                (
                    "propose_phone_write",
                    {
                        "tag": "local-0.3.0-local.1a2b3c4d",
                        "manifest_sha256": "a" * 64,
                    },
                )
            ],
        )

    def test_shared_device_catalog_bounds_targets_and_has_no_confirm_tool(self):
        dispatch = FakeDispatch()
        server = workshop.WorkshopMcp(
            dispatch,
            tools=workshop.LAN_AUTHOR_TOOLS,
            allowed_tools=tuple(tool["name"] for tool in workshop.LAN_AUTHOR_TOOLS),
            instructions=workshop.SHARED_AUTHOR_INSTRUCTIONS,
        )
        tools = server.handle_message(_request("tools/list"))["result"]["tools"]
        names = [tool["name"] for tool in tools]
        self.assertIn("request_flash", names)
        self.assertIn("task_status", names)
        self.assertNotIn("propose_phone_write", names)
        self.assertNotIn("flash", names)
        self.assertFalse(any("confirm" in name or "accept" in name for name in names))
        request_tool = next(tool for tool in tools if tool["name"] == "request_flash")
        self.assertIn("does not need to repeat", request_tool["description"])
        self.assertIn(
            "do not ask the user to retype it",
            request_tool["inputSchema"]["properties"]["tag"]["description"],
        )
        initial = server.handle_message(_request("initialize"))
        self.assertIn("without repeating the tag", initial["result"]["instructions"])

        called = server.handle_message(
            _request(
                "tools/call",
                params={
                    "name": "request_flash",
                    "arguments": {
                        "tag": " local-0.3.0-local.1a2b3c4d ",
                        "manifest_sha256": "a" * 64,
                        "client_id": "b" * 32,
                        "device_serial": " 208F398D4834 ",
                    },
                },
            )
        )
        self.assertFalse(called["result"]["isError"])
        self.assertEqual(
            dispatch.calls,
            [
                (
                    "request_flash",
                    {
                        "tag": "local-0.3.0-local.1a2b3c4d",
                        "manifest_sha256": "a" * 64,
                        "client_id": "b" * 32,
                        "device_serial": "208F398D4834",
                    },
                )
            ],
        )

        for name, arguments in (
            ("request_flash", {"tag": "local-ok", "client_id": "B" * 32}),
            ("request_flash", {"tag": "local-ok", "device_serial": "../watch"}),
            ("request_flash", {"tag": "local-ok", "local_dir": "/tmp/x"}),
            ("save_release", {"tag": ""}),
            ("task_status", {"id": "short"}),
            ("list_clients", {"tag": "x"}),
        ):
            response = server.handle_message(
                _request("tools/call", params={"name": name, "arguments": arguments})
            )
            self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)
        self.assertEqual(len(dispatch.calls), 1)

    def test_shared_script_catalog_edits_only_local_library(self):
        dispatch = FakeDispatch()
        server = workshop.WorkshopMcp(
            dispatch,
            tools=workshop.LAN_AUTHOR_TOOLS,
            allowed_tools=tuple(tool["name"] for tool in workshop.LAN_AUTHOR_TOOLS),
            instructions=workshop.SHARED_AUTHOR_INSTRUCTIONS,
        )
        tools = server.handle_message(_request("tools/list"))["result"]["tools"]
        names = [tool["name"] for tool in tools]
        for name in ("list_local_scripts", "read_local_script", "save_local_script"):
            self.assertIn(name, names)
        self.assertFalse(any("run" in name or "upload" in name for name in names))

        added = server.handle_message(
            _request(
                "tools/call",
                params={
                    "name": "save_local_script",
                    "arguments": {
                        "mode": "add",
                        "title": "  新脚本  ",
                        "body": "STRING Hello\nDELAY 100",
                    },
                },
            )
        )
        self.assertFalse(added["result"]["isError"])
        modified = server.handle_message(
            _request(
                "tools/call",
                params={
                    "name": "save_local_script",
                    "arguments": {
                        "mode": "modify",
                        "script_id": "a" * 32,
                        "title": "改名",
                        "body": "UP",
                        "client_id": "b" * 32,
                    },
                },
            )
        )
        self.assertFalse(modified["result"]["isError"])
        read = server.handle_message(
            _request(
                "tools/call",
                params={
                    "name": "read_local_script",
                    "arguments": {"script_id": "a" * 32},
                },
            )
        )
        self.assertFalse(read["result"]["isError"])
        self.assertEqual(
            dispatch.calls,
            [
                (
                    "save_local_script",
                    {
                        "mode": "add",
                        "title": "新脚本",
                        "body": "STRING Hello\nDELAY 100",
                    },
                ),
                (
                    "save_local_script",
                    {
                        "mode": "modify",
                        "script_id": "a" * 32,
                        "title": "改名",
                        "body": "UP",
                        "client_id": "b" * 32,
                    },
                ),
                ("read_local_script", {"script_id": "a" * 32}),
            ],
        )

        for arguments in (
            {"mode": "modify", "title": "x", "body": "UP"},
            {"mode": "add", "title": "x", "body": "UP", "script_id": "a" * 32},
            {"mode": "add", "title": "x", "body": "STRING 你好"},
            {"mode": "add", "title": "x" * 61, "body": "UP"},
            {"mode": "add", "title": "x", "body": "UP", "path": "/tmp/x"},
        ):
            response = server.handle_message(
                _request(
                    "tools/call",
                    params={"name": "save_local_script", "arguments": arguments},
                )
            )
            self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)
        self.assertEqual(len(dispatch.calls), 3)

    def test_scoped_catalog_rejects_bad_proposal_arguments(self):
        dispatch = FakeDispatch()
        server = workshop.WorkshopMcp(
            dispatch,
            tools=workshop.PROPOSAL_TOOLS,
            allowed_tools=workshop.PROPOSAL_TOOL_NAMES,
        )
        for arguments in (
            {},
            {"tag": ""},
            {"tag": "-local"},
            {"tag": "local-ok", "manifest_sha256": "A" * 64},
            {"tag": "local-ok", "manifest_sha256": "a" * 63},
            {"tag": "local-ok", "local_dir": "/tmp/release"},
        ):
            with self.subTest(arguments=arguments):
                response = server.handle_message(
                    _request(
                        "tools/call",
                        params={
                            "name": "propose_phone_write",
                            "arguments": arguments,
                        },
                    )
                )
                self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)
        self.assertEqual(dispatch.calls, [])

    def test_scoped_catalog_must_match_its_allowed_names(self):
        dispatch = FakeDispatch()
        with self.assertRaises(ValueError):
            workshop.WorkshopMcp(
                dispatch,
                tools=workshop.PROPOSAL_TOOLS,
                allowed_tools=("flash",),
            )
        with self.assertRaises(ValueError):
            workshop.WorkshopMcp(
                dispatch,
                tools=workshop.PROPOSAL_TOOLS,
                allowed_tools=(),
            )

    def test_unknown_tool_does_not_dispatch(self):
        response = self.call(_request("tools/call", params={"name": "run_shell", "arguments": {}}))
        self.assertEqual(response["error"]["code"], workshop.INVALID_PARAMS)
        self.assertEqual(self.dispatch.calls, [])

    def test_unknown_method_is_a_jsonrpc_error(self):
        response = self.call(_request("shell/run"))
        self.assertEqual(response["error"]["code"], workshop.METHOD_NOT_FOUND)

    def test_invalid_json_and_batch_are_rejected(self):
        self.assertEqual(
            _reply(self.server.handle_line(b"{not json"))["error"]["code"],
            workshop.PROTOCOL_ERROR,
        )
        self.assertEqual(
            self.call_line([_request("ping")])["error"]["code"],
            workshop.INVALID_REQUEST,
        )
        deeply_nested = b"[" * 2000 + b"]" * 2000
        self.assertIn(
            _reply(self.server.handle_line(deeply_nested))["error"]["code"],
            (workshop.PROTOCOL_ERROR, workshop.INVALID_REQUEST),
        )

    def test_invalid_id_is_rejected_without_echo(self):
        for request_id in (True, 1.5, {}, [], "x" * (workshop.MAX_ID_CHARS + 1)):
            with self.subTest(request_id=type(request_id).__name__):
                response = self.call(_request("ping", request_id=request_id))
                self.assertEqual(response["error"]["code"], workshop.INVALID_REQUEST)
                self.assertIsNone(response["id"])

    def test_wrong_jsonrpc_version_is_rejected(self):
        response = self.call({"jsonrpc": "1.0", "id": 1, "method": "ping"})
        self.assertEqual(response["error"]["code"], workshop.INVALID_REQUEST)

    def test_image_content_is_standard_mcp(self):
        png = b"\x89PNG\r\n\x1a\n" + b"pixels"
        encoded = base64.b64encode(png).decode("ascii")
        self.dispatch.result = [
            {"type": "image", "data": encoded, "mimeType": "image/png"},
            {"type": "text", "text": "snapshot 1234"},
        ]
        response = self.call(_request("tools/call", params={"name": "preview", "arguments": {}}))
        content = response["result"]["content"]
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(content[0]["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(content[0]["data"]), png)
        self.assertEqual(content[1], {"type": "text", "text": "snapshot 1234"})

    def test_invalid_dispatch_content_becomes_bounded_tool_error(self):
        cases = (
            None,
            [],
            {"type": "text", "text": "not a list"},
            [{"type": "text"}],
            [{"type": "text", "text": "x" * (workshop.MAX_TEXT_CHARS + 1)}],
            [{"type": "image", "data": "***", "mimeType": "image/png"}],
            [{"type": "image", "data": "", "mimeType": "image/png"}],
            [{"type": "image", "data": "", "mimeType": "text/plain"}],
            [{"type": "resource", "resource": {}}],
            [{"type": "text", "text": "ok"}] * (workshop.MAX_CONTENT_ITEMS + 1),
        )
        for result in cases:
            with self.subTest(result=type(result).__name__):
                self.dispatch.result = result
                response = self.call(_request("tools/call", params={"name": "preview"}))
                self.assertTrue(response["result"]["isError"])
                self.assertLessEqual(
                    len(response["result"]["content"][0]["text"]),
                    workshop.MAX_ERROR_CHARS,
                )

    def test_dispatch_exception_is_bounded_and_not_a_traceback(self):
        self.dispatch.error = RuntimeError("preview exploded " + "x" * 2000)
        response = self.call(_request("tools/call", params={"name": "preview"}))
        text = response["result"]["content"][0]["text"]
        self.assertTrue(response["result"]["isError"])
        self.assertEqual(len(text), workshop.MAX_ERROR_CHARS)
        self.assertNotIn("Traceback", text)

    def test_oversized_line_is_rejected(self):
        oversized = b"x" * (workshop.MAX_LINE_BYTES + 1)
        response = _reply(self.server.handle_line(oversized))
        self.assertEqual(response["error"]["code"], workshop.INVALID_REQUEST)

    def test_serve_drains_an_oversized_line(self):
        good = json.dumps(_request("ping")).encode("ascii")
        input_stream = io.BytesIO(b"x" * (workshop.MAX_LINE_BYTES + 1) + b"\n" + good + b"\n")
        output_stream = io.BytesIO()
        self.server.serve(stdin=input_stream, stdout=output_stream)
        lines = output_stream.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["error"]["code"], workshop.INVALID_REQUEST)
        self.assertEqual(json.loads(lines[1])["result"], {})

    def test_constructor_rejects_unbounded_settings(self):
        for value in (0, 1024 * 1024):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    workshop.WorkshopMcp(self.dispatch, max_line_bytes=value)


class MailboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.session = "100-1700000000"
        self.dispatch = FakeDispatch()
        self.server = workshop.WorkshopMcp(self.dispatch)
        self.mailbox = workshop.create_mailbox(self.parent)
        self.addCleanup(self.mailbox.close)
        self.relay = workshop.MailboxRelay(
            self.mailbox,
            self.server,
            poll_interval=0.01,
            request_max_age=5.0,
        ).start()
        self.addCleanup(self.relay.close)

    def _name(self, kind, seq, session=None):
        return f"{kind}.{self.mailbox.token}.{session or self.session}.{seq}"

    def _write(self, seq, data, *, age=None, session=None):
        request = self.mailbox.inbox / self._name("req", seq, session)
        temporary = self.mailbox.inbox / f".test-{seq}"
        temporary.write_bytes(data)
        if age is not None:
            stamp = time.time() - age
            os.utime(temporary, (stamp, stamp))
        os.replace(temporary, request)

    def _wait_reply(self, seq, timeout=3.0, session=None):
        reply = self.mailbox.outbox / self._name("res", seq, session)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if reply.exists():
                return reply.read_bytes()
            time.sleep(0.01)
        self.fail(f"no mailbox reply for sequence {seq}")

    def _roundtrip(self, seq, message, *, age=None, session=None):
        self._write(seq, json.dumps(message).encode("utf-8"), age=age, session=session)
        return self._wait_reply(seq, session=session)

    def test_initialize_roundtrip(self):
        data = self._roundtrip(1, _request("initialize", params={"protocolVersion": "2025-03-26"}))
        response = json.loads(data)
        self.assertEqual(response["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(self.dispatch.calls, [])

    def test_tool_call_roundtrip(self):
        message = _request(
            "tools/call",
            params={"name": "preview", "arguments": {"actions": ["OK"]}},
        )
        response = json.loads(self._roundtrip(2, message))
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(self.dispatch.calls, [("preview", {"actions": ["OK"]})])

    def test_tool_call_roundtrip_preserves_opencode_session_context(self):
        calls = []

        def dispatch(name, arguments, session_id):
            calls.append((name, arguments, session_id))
            return [{"type": "text", "text": "recorded"}]

        legacy = self.relay.server
        self.relay.server = workshop.WorkshopMcp(
            self.dispatch,
            tools=workshop.PROPOSAL_TOOLS,
            allowed_tools=workshop.PROPOSAL_TOOL_NAMES,
            dispatch_with_session=dispatch,
        )
        tag = "local-0.3.0-local.1a2b3c4d"
        try:
            response = json.loads(self._roundtrip(1, _request("tools/call", params={
                "name": "propose_phone_write",
                "arguments": {"tag": tag},
                "_meta": {"ai.opencode/sessionID": "ses_workshop"},
            })))
        finally:
            self.relay.server = legacy
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(calls, [("propose_phone_write", {"tag": tag}, "ses_workshop")])
        self.assertEqual(self.dispatch.calls, [])

    def test_notification_gets_an_empty_reply(self):
        self._write(
            3, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
        )
        self.assertEqual(self._wait_reply(3), b"")
        self.assertEqual(self.dispatch.calls, [])

    def test_duplicate_sequence_uses_cached_reply(self):
        message = _request("tools/call", params={"name": "publish"})
        first = json.loads(self._roundtrip(4, message))
        reply = self.mailbox.outbox / self._name("res", 4)
        reply.unlink()
        second = json.loads(self._roundtrip(4, message))
        self.assertEqual(first, second)
        self.assertEqual(self.dispatch.calls, [("publish", {})])

    def test_lower_sequence_in_a_new_session_is_processed(self):
        first = json.loads(self._roundtrip(5, _request("ping")))
        self.assertEqual(first["result"], {})
        new_session = "200-1700000100"
        second = json.loads(
            self._roundtrip(
                1,
                _request("tools/call", params={"name": "publish"}),
                session=new_session,
            )
        )
        self.assertFalse(second["result"]["isError"])
        self.assertEqual(self.dispatch.calls, [("publish", {})])
        self.assertTrue((self.mailbox.outbox / self._name("res", 1, new_session)).exists())

    def test_symlinked_request_is_not_followed(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks are unavailable")
        secret = self.parent / "secret.json"
        secret.write_text(json.dumps(_request("tools/call", params={"name": "publish"})))
        request = self.mailbox.inbox / self._name("req", 5)
        try:
            request.symlink_to(secret)
        except OSError:
            self.skipTest("cannot create symlinks on this host")
        response = json.loads(self._wait_reply(5))
        self.assertEqual(response["error"]["code"], workshop.RELAY_ERROR)
        self.assertEqual(self.dispatch.calls, [])
        self.assertTrue(secret.exists())

    def test_oversized_request_is_rejected_without_dispatch(self):
        self._write(6, b"x" * (workshop.MAX_LINE_BYTES + 1))
        response = json.loads(self._wait_reply(6))
        self.assertEqual(response["error"]["code"], workshop.RELAY_ERROR)
        self.assertEqual(self.dispatch.calls, [])

    def test_expired_request_is_rejected_without_dispatch(self):
        self._write(
            7,
            json.dumps(_request("tools/call", params={"name": "publish"})).encode(),
            age=60,
        )
        response = json.loads(self._wait_reply(7))
        self.assertEqual(response["error"]["code"], workshop.RELAY_ERROR)
        self.assertEqual(self.dispatch.calls, [])

    def test_unknown_request_name_is_ignored(self):
        (self.mailbox.inbox / "req.00000000000000000000000000000000.1.1").write_bytes(
            b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
        )
        (self.mailbox.inbox / f"req.{self.mailbox.token}.{self.session}.0").write_bytes(
            b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
        )
        time.sleep(0.15)
        self.assertEqual(self.dispatch.calls, [])
        self.assertEqual(list(self.mailbox.outbox.iterdir()), [])
        self.assertEqual(json.loads(self._roundtrip(8, _request("ping")))["result"], {})

    def test_older_session_request_is_discarded(self):
        old_session = "50-1600000000"
        # Stop the relay before both files exist so the test controls arrival.
        self.relay.close()
        self._write(
            1,
            json.dumps(_request("tools/call", params={"name": "publish"})).encode(),
            age=1,
            session=old_session,
        )
        self._write(
            1,
            json.dumps(_request("ping")).encode(),
            session=self.session,
            age=None,
        )
        self.relay.start()
        response = json.loads(self._wait_reply(1))
        self.assertEqual(response["result"], {})
        self.assertEqual(self.dispatch.calls, [])
        self.assertFalse((self.mailbox.inbox / self._name("req", 1, old_session)).exists())

    def test_request_is_removed_and_no_temporary_reply_remains(self):
        response = json.loads(self._roundtrip(9, _request("ping")))
        self.assertEqual(response["result"], {})
        reply = self.mailbox.outbox / self._name("res", 9)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(reply.stat().st_mode), 0o644)
        request = self.mailbox.inbox / self._name("req", 9)
        deadline = time.monotonic() + 2.0
        while request.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(request.exists())
        self.assertEqual(
            [entry.name for entry in self.mailbox.outbox.iterdir() if entry.name.endswith(".tmp")],
            [],
        )

    def test_mailbox_permissions_when_posix(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions only")
        self.assertEqual(self.mailbox.inbox.stat().st_mode & 0o7777, 0o1733)
        self.assertEqual(self.mailbox.outbox.stat().st_mode & 0o7777, 0o711)

    def test_environment_is_explicit(self):
        environment = self.mailbox.environment(container_path="/run/crabit-mcp", timeout=30)
        self.assertEqual(environment[workshop.MAILBOX_ENV], "/run/crabit-mcp")
        self.assertEqual(environment[workshop.TOKEN_ENV], self.mailbox.token)
        self.assertEqual(environment[workshop.TIMEOUT_ENV], "30")
        with self.assertRaises(ValueError):
            self.mailbox.environment(container_path="relative")
        with self.assertRaises(ValueError):
            self.mailbox.environment(container_path="/run/\nmailbox")
        with self.assertRaises(ValueError):
            self.mailbox.environment(timeout=0)
        with self.assertRaises(ValueError):
            workshop.Mailbox(self.parent / "other", "not-a-token")

    def test_close_refuses_a_directory_it_did_not_create(self):
        rogue = self.parent / "rogue"
        rogue.mkdir()
        (rogue / "keep.txt").write_text("keep", encoding="utf-8")
        workshop.Mailbox(rogue, "a" * 32).close()
        self.assertTrue((rogue / "keep.txt").exists())

    def test_relay_context_manager_closes_cleanly(self):
        with TemporaryDirectory() as parent:
            with workshop.relay_mailbox(
                FakeDispatch(), parent=Path(parent), poll_interval=0.01
            ) as (mailbox, server, relay):
                self.assertTrue(mailbox.root.exists())
                self.assertIsInstance(server, workshop.WorkshopMcp)
                self.assertTrue(relay._thread.is_alive())
            self.assertFalse(mailbox.root.exists())


@unittest.skipUnless(sys.platform.startswith("linux"), "needs a POSIX shell relay")
class ShellRelayTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dispatch = FakeDispatch()
        self.server = workshop.WorkshopMcp(self.dispatch)
        self.mailbox = workshop.create_mailbox(Path(self.temp.name))
        self.addCleanup(self.mailbox.close)
        self.relay = workshop.MailboxRelay(self.mailbox, self.server, poll_interval=0.01).start()
        self.addCleanup(self.relay.close)
        busybox = shutil.which("busybox")
        self.command = (
            [busybox, "sh", str(SHELL_SCRIPT)] if busybox else ["/bin/sh", str(SHELL_SCRIPT)]
        )

    def run_shell(self, lines, *, timeout=10, environment=None):
        env = os.environ.copy()
        env.update(self.mailbox.environment())
        if environment:
            env.update(environment)
        process = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            stdout, stderr = process.communicate(lines, timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            self.fail("shell relay did not exit")
        return process.returncode, stdout, stderr

    def test_shell_roundtrip_with_busybox_style_shell(self):
        first = json.dumps(_request("initialize", params={"protocolVersion": "2024-11-05"}))
        second = json.dumps(
            _request(
                "tools/call",
                params={"name": "preview", "arguments": {"actions": ["UP", "OK"]}},
            )
        )
        code, stdout, stderr = self.run_shell(first + "\n" + second + "\n")
        self.assertEqual(code, 0, stderr)
        lines = stdout.splitlines()
        self.assertEqual(len(lines), 2, stdout)
        self.assertEqual(json.loads(lines[0])["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(
            json.loads(lines[1])["result"]["content"],
            [{"type": "text", "text": "ok"}],
        )
        self.assertEqual(self.dispatch.calls, [("preview", {"actions": ["UP", "OK"]})])

    def test_shell_notification_emits_nothing(self):
        code, stdout, stderr = self.run_shell(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout, "")

    def test_shell_rejects_an_oversized_line_without_writing_a_request(self):
        line = "x" * (workshop.MAX_LINE_BYTES + 1)
        code, stdout, stderr = self.run_shell(line + "\n")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["error"]["code"], workshop.RELAY_ERROR)
        self.assertEqual(list(self.mailbox.inbox.iterdir()), [])

    def test_shell_quotes_a_mailbox_path_with_spaces(self):
        self.relay.close()
        self.mailbox.close()
        parent = Path(self.temp.name) / "dir with spaces"
        parent.mkdir()
        self.mailbox = workshop.create_mailbox(parent)
        self.addCleanup(self.mailbox.close)
        self.relay = workshop.MailboxRelay(self.mailbox, self.server, poll_interval=0.01).start()
        self.addCleanup(self.relay.close)
        code, stdout, stderr = self.run_shell(json.dumps(_request("ping")) + "\n")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"], {})

    def test_shell_never_evaluates_request_text(self):
        marker = Path(self.temp.name) / "executed"
        payload = "$(touch %s) `touch %s` ; touch %s" % (marker, marker, marker)
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"x": payload}})
        code, stdout, stderr = self.run_shell(line + "\n")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"], {})
        self.assertFalse(marker.exists())

    def test_shell_deadline_returns_a_bounded_error(self):
        self.relay.close()
        line = json.dumps(_request("ping"))
        code, stdout, stderr = self.run_shell(
            line + "\n", timeout=10, environment={workshop.TIMEOUT_ENV: "1"}
        )
        self.assertEqual(code, 0, stderr)
        response = json.loads(stdout)
        self.assertEqual(response["error"]["code"], workshop.RELAY_ERROR)
        self.assertEqual(self.dispatch.calls, [])
        self.assertEqual(list(self.mailbox.inbox.iterdir()), [])

    def test_shell_request_is_readable_by_a_different_host_uid(self):
        self.relay.close()
        env = os.environ.copy()
        env.update(self.mailbox.environment())
        env[workshop.TIMEOUT_ENV] = "2"
        process = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        request = None
        try:
            process.stdin.write(json.dumps(_request("ping")) + "\n")
            process.stdin.flush()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and request is None:
                found = [
                    path for path in self.mailbox.inbox.iterdir() if path.name.startswith("req.")
                ]
                if found:
                    request = found[0]
                else:
                    time.sleep(0.01)
            self.assertIsNotNone(request)
            # The host may run as a different UID from the container.
            self.assertEqual(stat.S_IMODE(request.stat().st_mode), 0o644)
        finally:
            try:
                stdout, stderr = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                self.fail("shell relay did not exit")
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(json.loads(stdout)["error"]["code"], workshop.RELAY_ERROR)

    def test_shell_rejects_bad_mailbox_settings(self):
        for environment in (
            {workshop.MAILBOX_ENV: ""},
            {workshop.TOKEN_ENV: "ABC"},
            {workshop.TOKEN_ENV: "abcd"},
        ):
            with self.subTest(environment=environment):
                env = os.environ.copy()
                env.update(self.mailbox.environment())
                env.update(environment)
                process = subprocess.run(
                    self.command,
                    input="",
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    timeout=10,
                )
                self.assertNotEqual(process.returncode, 0)
                self.assertIn("workshop MCP relay", process.stderr)


if __name__ == "__main__":
    unittest.main()
