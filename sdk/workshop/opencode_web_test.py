from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opencode_web as web


PASSWORD = "unit-test-password-never-print"
SENTINEL = "SENTINEL-NEVER-FORWARD"


def _session(session_id, title):
    return {
        "id": session_id,
        "projectID": "project_1",
        "title": title,
        "cost": 0,
        "tokens": {},
        "time": {"created": 1, "updated": 2},
        "location": {"directory": "/workspace"},
    }


def _start_upstream():
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        requests = []
        port = 0
        event_release = threading.Event()

        def _handle(self):
            length = self.headers.get("Content-Length")
            body = self.rfile.read(int(length)) if length else b""
            self.requests.append(
                SimpleNamespace(
                    method=self.command,
                    path=self.path,
                    headers=dict(self.headers),
                    body=body,
                )
            )
            path = self.path.split("?", 1)[0]
            if path == "/api/info":
                payload = json.dumps({"version": "2.3.2"}).encode()
                headers = [
                    ("Content-Type", "application/json"),
                    ("Content-Length", str(len(payload))),
                    ("Set-Cookie", "upstream=secret"),
                    ("WWW-Authenticate", 'Basic realm="opencode"'),
                    (
                        "Location",
                        f"http://127.0.0.1:{Handler.port}/settings",
                    ),
                ]
                self._send(200, headers, payload)
                return
            if path == "/api/session":
                payload = json.dumps(
                    {
                        "data": [
                            _session("s1", "fixed session"),
                            _session("s2", "second session"),
                        ],
                        "cursor": {"previous": None, "next": "next-page"},
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/session/active":
                payload = json.dumps(
                    {
                        "data": {
                            "s1": {"type": "running"},
                            "s2": {"type": "running"},
                        }
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/session/s2":
                payload = json.dumps(
                    {"data": _session("s2", "second session")}
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/session/s2/message":
                payload = json.dumps(
                    {"data": [{"id": "m2", "text": SENTINEL}]}
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/session/s1/message":
                payload = b'{"data":[]}' + (b"x" * 200)
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/session/s1/prompt":
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(body))),
                    ],
                    body,
                )
                return
            if path in ("/api/session/s1/agent", "/api/session/s1/model"):
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(body))),
                    ],
                    body,
                )
                return
            if path == "/api/session/s1":
                if self.command == "GET":
                    payload = json.dumps(
                        {"data": _session("s1", "fixed session")}
                    ).encode()
                    self._send(
                        200,
                        [
                            ("Content-Type", "application/json"),
                            ("Content-Length", str(len(payload))),
                        ],
                        payload,
                    )
                    return
                self._send(
                    204,
                    [("Content-Type", "application/json")],
                    b"",
                )
                return
            if path == "/api/model":
                if self.headers.get("If-None-Match") == '"v1"':
                    self._send(304, [("ETag", '"v1"')], b"")
                    return
                payload = json.dumps(
                    {
                        "data": [
                            {
                                "id": "gpt",
                                "providerID": "openai",
                                "settings": {
                                    "apiKey": SENTINEL + "-model",
                                    "baseURL": "https://api.example",
                                },
                                "limit": {"context": 1000},
                            }
                        ],
                        "location": {"directory": "/workspace"},
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/model/default":
                payload = json.dumps(
                    {
                        "id": "gpt",
                        "providerID": "openai",
                        "apiKey": SENTINEL + "-default",
                        "settings": {
                            "apiKey": SENTINEL + "-default-settings",
                            "baseURL": "https://api.example",
                        },
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/provider":
                if self.headers.get("Accept") == "application/x-fail":
                    payload = json.dumps({"apiKey": SENTINEL}).encode()
                    self._send(
                        503,
                        [
                            ("Content-Type", "application/json"),
                            ("Content-Length", str(len(payload))),
                        ],
                        payload,
                    )
                    return
                payload = json.dumps(
                    {
                        "data": [
                            {
                                "id": "openai",
                                "name": "OpenAI",
                                "models": [{"id": "gpt"}],
                                "settings": {
                                    "transport": "websocket",
                                    "apiKey": SENTINEL + "-key",
                                    "baseURL": "https://api.example",
                                },
                                "env": ["OPENAI_API_KEY"],
                                "nested": {
                                    "access_token": SENTINEL + "-token",
                                    "token": SENTINEL + "-string-token",
                                    "limit": 123,
                                },
                            }
                        ],
                        "secret": SENTINEL + "-root",
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json; charset=utf-8"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/config":
                payload = json.dumps(
                    [
                        {"type": "directory", "path": "/root/.config/opencode"},
                        {
                            "type": "document",
                            "path": "/etc/opencode/opencode.json",
                            "info": {
                                "permissions": [
                                    {"action": "edit", "resource": "*", "effect": "deny"}
                                ],
                                "providers": {
                                    "openai": {
                                        "settings": {
                                            "apiKey": SENTINEL + "-config",
                                            "baseURL": "https://api.example",
                                        },
                                        "env": ["OPENAI_API_KEY"],
                                    }
                                },
                            },
                        },
                    ]
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/form":
                payload = json.dumps(
                    {
                        "location": {"directory": "/workspace"},
                        "data": [
                            {
                                "id": "f1",
                                "sessionID": "s1",
                                "title": "fixed form",
                                "fields": [],
                            },
                            {
                                "id": "f2",
                                "sessionID": "s2",
                                "title": SENTINEL,
                                "fields": [],
                            },
                            {
                                "id": "f3",
                                "title": "unscoped form",
                                "fields": [],
                            },
                        ],
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/permission/request":
                payload = json.dumps(
                    {
                        "location": {"directory": "/workspace"},
                        "data": [
                            {
                                "id": "p1",
                                "sessionID": "s1",
                                "action": "read",
                                "resources": ["src/main.cpp"],
                            },
                            {
                                "id": "p2",
                                "sessionID": "s2",
                                "action": "read",
                                "resources": [SENTINEL],
                            },
                        ],
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/credential":
                payload = json.dumps(
                    {
                        "data": [
                            {
                                "id": "c1",
                                "name": "OpenCode Go",
                                "credential": {"token": SENTINEL},
                                "secret": SENTINEL,
                            }
                        ]
                    }
                ).encode()
                self._send(
                    200,
                    [
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            if path == "/api/event":
                if self.headers.get("Accept") == "application/x-fail":
                    self._send(500, [("Content-Type", "text/event-stream")], b"")
                    return
                self._send_event()
                return
            if path == "/api/experimental/media/abcd":
                payload = b"\x89PNG\r\n\x1a\n"
                self._send(200, [
                    ("Content-Type", "image/png"),
                    ("Content-Length", str(len(payload))),
                ], payload)
                return
            if path == "/":
                payload = b"<html>official shell</html>"
                self._send(
                    200,
                    [
                        ("Content-Type", "text/html"),
                        ("Content-Length", str(len(payload))),
                    ],
                    payload,
                )
                return
            self._send(404, [], b"")

        def _send_event(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._chunk(b'data: {"type":"server.connected","data":{}}\n\n')
            Handler.event_release.wait(timeout=10)
            self._chunk(
                b'data: {"type":"credential.updated","data":{"value":"'
                + SENTINEL.encode()
                + b'"}}\n\n'
            )
            self._chunk(
                b'data: {"type":"model.updated","data":{"settings":{"apiKey":"'
                + SENTINEL.encode()
                + b'"}}}\n\n'
            )
            self._chunk(
                b'data: {"type":"session.updated","data":{"sessionID":"s1",'
                b'"title":"fixed session"}}\n\n'
            )
            self._chunk(
                b'data: {"type":"session.updated","data":{"sessionID":"s2",'
                b'"title":"' + SENTINEL.encode() + b'"}}\n\n'
            )
            self._chunk(
                b'data: {"type":"message.updated","properties":{"sessionID":"s1",'
                b'"text":"fixed message"}}\n\n'
            )
            self._chunk(
                b'data: {"type":"message.updated","properties":{"sessionID":"s2",'
                b'"text":"' + SENTINEL.encode() + b'"}}\n\n'
            )
            self._chunk(b'data: {"type":"message.updated","data":{"id":"m1"}}\n\n')
            self._chunk(
                b'data: {"type":"agent.updated","data":{"id":"build"}}\n\n'
            )
            self._chunk(
                b'data: {"type":"form.created","data":{"form":'
                b'{"id":"f2","sessionID":"s2"}}}\n\n'
            )
            self._chunk(
                b'data: {"type":"form.created","data":{"form":'
                b'{"id":"f1","sessionID":"s1"}}}\n\n'
            )
            self._chunk(b"")

        def _chunk(self, data):
            self.wfile.write(f"{len(data):X}\r\n".encode("ascii"))
            self.wfile.write(data)
            self.wfile.write(b"\r\n")
            self.wfile.flush()

        def _send(self, status, headers, body):
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        do_GET = _handle
        do_HEAD = _handle
        do_POST = _handle
        do_PATCH = _handle
        do_PUT = _handle
        do_DELETE = _handle

        def log_message(self, format, *args):  # noqa: A002 - stdlib name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Handler.port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, Handler, f"http://127.0.0.1:{server.server_port}/"


class GatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.thread, cls.handler, cls.url = _start_upstream()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.handler.requests.clear()
        self.handler.event_release.clear()
        self.gateway = web.WebGateway(self.url, PASSWORD)

    def _route(self, method, path):
        return self.gateway.route(method, path)

    def test_static_and_spa_routes_are_allowed(self):
        for method, path in (
            ("GET", "/"),
            ("HEAD", "/"),
            ("GET", "/_assets/index-BWsziAR3.js"),
            ("GET", "/_assets/IBMPlexMono-Text-BtGO5jh3.woff2"),
            ("GET", "/_assets/notification.aac"),
            ("GET", "/assets/Inter.ttf"),
            ("GET", "/assets/JetBrainsMonoNerdFontMono-Bold.woff2"),
            ("GET", "/icons/prod/favicon.ico"),
            ("GET", "/site.webmanifest"),
            ("GET", "/sw.js"),
            ("GET", "/oc-theme-preload.js"),
            ("GET", "/social-share.png"),
            ("GET", "/social-share-zen.png"),
            ("GET", "/apple-touch-icon-v3.png"),
            ("GET", "/web-app-manifest-512x512.png"),
            ("GET", "/settings"),
            ("GET", "/new-session"),
            ("GET", "/server/local/session/ses123"),
            ("GET", "/new-session?draftId=draft-1"),
        ):
            with self.subTest(path=path):
                route = self._route(method, path)
                self.assertIn(route.kind, {"index", "static"})

    def test_blocked_surfaces_are_default_denied(self):
        blocked = (
            ("GET", "/api/pair"),
            ("POST", "/api/pair"),
            ("GET", "/auth/connect/code"),
            ("GET", "/api/pty"),
            ("POST", "/api/pty"),
            ("GET", "/api/shell"),
            ("POST", "/api/shell"),
            ("GET", "/api/config/shell"),
            ("PATCH", "/api/experimental/config"),
            ("DELETE", "/api/credential"),
            ("GET", "/api/plugin"),
            ("GET", "/api/mcp"),
            ("GET", "/api/worktree"),
            ("GET", "/api/debug/location"),
            ("POST", "/api/rpc/one/two"),
            ("POST", "/api/experimental/fs/write"),
            ("PUT", "/api/experimental/mcp/one"),
            ("GET", "/api/experimental/session/stats"),
            ("GET", "/api/experimental/session/s1/log"),
            ("GET", "/api/fs/list"),
            ("GET", "/api/fs/find?query=secret"),
            ("GET", "/api/fs/read/src/main.cpp"),
            ("GET", "/api/agent/one"),
            ("POST", "/api/session"),
            ("DELETE", "/api/session/s1"),
            ("POST", "/api/session/s1/move"),
            ("POST", "/api/session/s1/shell"),
            ("PUT", "/api/session/s1/environment"),
            ("POST", "/api/session/s1/revert/stage"),
            ("POST", "/api/session/s1/model"),
            ("POST", "/api/session/s1/agent"),
            ("DELETE", "/api/session/s1/inbox/i1"),
            ("GET", "/manifest.json"),
        )
        for method, path in blocked:
            with self.subTest(path=path):
                with self.assertRaises(web.WebGatewayError) as caught:
                    self._route(method, path)
                self.assertIn(caught.exception.status, {404, 405})

    def test_path_traversal_and_ambiguous_targets_are_refused(self):
        for path in (
            "/_assets/../api/info",
            "/%2e%2e/api/info",
            "//evil/api/info",
            "/api/info%2f..",
            "/api/fs/read/%2Fworkspace%2F..%2Fetc%2Fpasswd",
            "/api/fs/read/%2Fworkspace%2Ffoo%5cbar",
            "/api/info?x=1#fragment",
        ):
            with self.subTest(path=path):
                with self.assertRaises(web.WebGatewayError) as caught:
                    self._route("GET", path)
                self.assertIn(caught.exception.status, {400, 404})

    def test_query_selectors_are_an_explicit_allowlist(self):
        for path in (
            "/api/session?limit=20&order=desc&archived=false",
            "/api/session?location[directory]=/workspace",
            "/api/session?directory=/workspace&subpath=src",
            "/api/session?search=hello&parentID=parent_1",
            "/api/session?cursor=abc_-123&project=proj_1",
            "/api/session?limit=&order=&subpath=&types=",
            "/api/event?types=message.updated&location[directory]=/workspace",
            "/api/vcs/diff?mode=working&base=HEAD~1&context=3",
        ):
            with self.subTest(path=path):
                self._route("GET", path)
        for path in (
            "/api/session?foo=bar",
            "/api/session?location",
            "/api/session?limit=20&",
            "/api/session?=value",
            "/api/session?location[worktree]=/workspace",
            "/api/session?location[directory]=/tmp",
            "/api/session?directory=/etc",
            "/api/session?subpath=/etc",
            "/api/session?path=/etc/passwd",
            "/api/session?types=%3Cscript%3E",
            "/api/session?limit=0",
            "/api/session?order=sideways",
        ):
            with self.subTest(path=path):
                with self.assertRaises(web.WebGatewayError) as caught:
                    self._route("GET", path)
                self.assertEqual(caught.exception.status, 400)

    def test_event_types_are_stripped_before_the_upstream_request(self):
        response = self.gateway.forward(
            "GET",
            "/api/event?types=credential.updated&location[directory]=/workspace",
        )
        self.handler.event_release.set()
        b"".join(response.iter_bytes())
        response.close()
        target = self.handler.requests[-1].path
        self.assertNotIn("types", target)
        self.assertIn("location", target)

    def test_range_is_only_forwarded_for_static_files(self):
        response = self.gateway.forward(
            "GET",
            "/api/provider",
            headers={"Range": "bytes=0-10", "If-Range": '"v1"'},
        )
        response.close()
        request = self.handler.requests[-1]
        self.assertNotIn("range", request.headers)
        self.assertNotIn("if-range", request.headers)
        response = self.gateway.forward(
            "GET",
            "/",
            headers={"Range": "bytes=0-2", "If-Range": '"v1"'},
        )
        response.close()
        request = self.handler.requests[-1]
        self.assertEqual(request.headers["range"], "bytes=0-2")
        self.assertEqual(request.headers["if-range"], '"v1"')

    def test_native_web_forwards_original_prompt_and_media_requests(self):
        origin = "http://127.0.0.1:9988"
        gateway = web.WebGateway(self.url, PASSWORD, origin=origin, native_web=True)
        prompt = "/api/session/another/prompt?location%5Bdirectory%5D=%2Fworkspace"
        attachment = b'{"text":"look","files":[{"uri":"data:image/png;base64,iVBORw0KGgo="}]}'
        response = gateway.forward(
            "POST", prompt,
            headers={"Origin": origin, "Cookie": "crabit_author=private"},
            body=attachment,
        )
        response.close()
        upstream = self.handler.requests[-1]
        self.assertEqual(upstream.body, attachment)
        self.assertNotIn("cookie", upstream.headers)
        response = gateway.forward("GET", "/api/experimental/media/abcd")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, b"\x89PNG\r\n\x1a\n")
        response.close()
        for method, path in (("POST", "/api/%70air"), ("GET", "/auth/connect/test")):
            with self.assertRaises(web.WebGatewayError) as caught:
                gateway.route(method, path)
            self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(web.WebGatewayError) as caught:
            gateway.forward("POST", prompt, headers={"Origin": "https://other.invalid"})
        self.assertEqual(caught.exception.status, 403)

    def test_native_web_preserves_event_types(self):
        gateway = web.WebGateway(self.url, PASSWORD, native_web=True)
        self.handler.event_release.set()
        response = gateway.forward("GET", "/api/event")
        try:
            self.assertIn(b'"type":"form.created"', b"".join(response.stream))
        finally:
            response.close()

    def test_websearch_routes_are_scoped(self):
        query = "?location%5Bdirectory%5D=%2Fworkspace"
        self._route("GET", "/api/websearch/provider" + query)
        route = self._route("POST", "/api/websearch" + query)
        self.assertEqual(route.max_body, 64 * 1024)
        for method, path, status in (
            ("GET", "/api/websearch", 405),
            ("POST", "/api/websearch/provider", 405),
            ("GET", "/api/websearch/other", 404),
            ("GET", "/api/websearch/provider" + query.replace("workspace", "etc"), 400),
        ):
            with self.subTest(method=method, path=path):
                with self.assertRaises(web.WebGatewayError) as caught:
                    self._route(method, path)
                self.assertEqual(caught.exception.status, status)

    def test_provider_login_routes_are_allowed_without_leaking_credentials(self):
        for method, path in (
            ("GET", "/api/provider"),
            ("GET", "/api/provider/opencode-go"),
            ("GET", "/api/integration"),
            ("GET", "/api/integration/opencode-go"),
            ("POST", "/api/integration/opencode-go/connect/command"),
            ("GET", "/api/integration/opencode-go/connect/command/attempt_1"),
            ("POST", "/api/integration/opencode-go/connect/oauth"),
            ("POST", "/api/integration/opencode-go/connect/oauth/attempt_1/complete"),
            ("POST", "/api/integration/opencode-go/connect/key"),
            ("GET", "/api/credential"),
            ("POST", "/api/credential"),
            ("PATCH", "/api/credential/c1"),
            ("POST", "/api/credential/c1/activate"),
        ):
            with self.subTest(path=path):
                self._route(method, path)
        for method, path in (
            ("GET", "/api/integration/opencode-go/connect/command/attempt_1/complete"),
            ("DELETE", "/api/integration/opencode-go/connect/key"),
            ("POST", "/api/credential/c1"),
            ("GET", "/api/credential/c1/activate"),
            ("POST", "/api/integration/x/connect/unknown"),
        ):
            with self.subTest(path=path):
                with self.assertRaises(web.WebGatewayError) as caught:
                    self._route(method, path)
                self.assertIn(caught.exception.status, {404, 405})
        response = self.gateway.forward("GET", "/api/credential")
        self.assertEqual(response.status, 200)
        text = response.body.decode("utf-8")
        self.assertNotIn(SENTINEL, text)
        self.assertIn('"name":"OpenCode Go"', text)
        response.close()

    def test_provider_payload_is_redacted(self):
        response = self.gateway.forward("GET", "/api/provider")
        self.assertEqual(response.status, 200)
        text = response.body.decode("utf-8")
        self.assertNotIn(SENTINEL, text)
        self.assertNotIn("settings", text)
        self.assertNotIn("baseURL", text)
        self.assertIn("OPENAI_API_KEY", text)
        self.assertIn('"limit":123', text)
        self.assertEqual(response.header("Content-Length"), str(len(response.body)))
        response.close()

    def test_model_payload_is_redacted(self):
        for path in ("/api/model", "/api/model/default"):
            with self.subTest(path=path):
                response = self.gateway.forward("GET", path)
                self.assertEqual(response.status, 200)
                text = response.body.decode("utf-8")
                self.assertNotIn(SENTINEL, text)
                self.assertNotIn("settings", text)
                self.assertNotIn("baseURL", text)
                response.close()

    def test_config_bootstrap_does_not_read_upstream(self):
        response = self.gateway.forward("GET", "/api/config")
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.body), [])
        self.assertEqual(response.header("Content-Length"), str(len(response.body)))
        self.assertEqual(self.handler.requests, [])
        response.close()

    def test_goal_bootstrap_answers_locally_without_enabling_rpc(self):
        path = "/api/rpc/opencode.goal/get"
        response = self.gateway.forward(
            "POST", path, body=b'{"input":{"sessionID":"s1"}}'
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.body), {"output": None})
        self.assertEqual(self.handler.requests, [])
        with self.assertRaises(web.WebGatewayError) as invalid:
            self.gateway.forward("POST", path, body=b'{"input":{}}')
        self.assertEqual(invalid.exception.status, 400)
        self.assertFalse(self.gateway.matches("POST", "/api/rpc/opencode.goal/set"))

    def test_location_bootstrap_uses_default_workspace_only_for_blank_selector(self):
        for path in ("/api/location", "/api/vcs"):
            with self.subTest(path=path):
                response = self.gateway.forward("GET", path + "?location%5Bdirectory%5D=")
                response.close()
                self.assertEqual(self.handler.requests[-1].path, path)
                self.assertFalse(self.gateway.matches("GET", path + "?directory=%2Fetc"))
                self.assertFalse(self.gateway.matches("GET", path + "?directory=&directory=%2Fetc"))
                self.assertFalse(self.gateway.matches("GET", path + "?directory=&unrecognised=1"))

    def test_fixed_model_and_agent_switches_are_rebuilt(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            model={"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
            agent="build",
        )
        cases = (
            ("/api/session/s1/agent", {"agent": "build"}),
            (
                "/api/session/s1/model",
                {
                    "model": {
                        "id": "deepseek-v4.1-flash",
                        "providerID": "opencode-go",
                    }
                },
            ),
            (
                "/api/session/s1/model",
                {
                    "model": {
                        "id": "deepseek-v4.1-flash",
                        "providerID": "opencode-go",
                        "variant": "max",
                    }
                },
            ),
        )
        for path, body in cases:
            with self.subTest(path=path):
                response = gateway.forward(
                    "POST",
                    path,
                    body=json.dumps(body, separators=(",", ":")).encode(),
                )
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.body), body)
                response.close()

    def test_fixed_switches_refuse_another_choice(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            model={"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
            agent="build",
        )
        refused = (
            ("/api/session/s1/agent", {"agent": "general"}),
            ("/api/session/s1/agent", {"agent": "build", "extra": "x"}),
            (
                "/api/session/s1/model",
                {
                    "model": {
                        "id": "deepseek-v4.1-flash",
                        "providerID": "another-provider",
                    }
                },
            ),
            (
                "/api/session/s1/model",
                {
                    "model": {
                        "id": "another-model",
                        "providerID": "opencode-go",
                    }
                },
            ),
            (
                "/api/session/s1/model",
                {
                    "model": {
                        "id": "deepseek-v4.1-flash",
                        "providerID": "opencode-go",
                        "settings": {"apiKey": SENTINEL},
                    }
                },
            ),
            ("/api/session/s1/model", {"id": "deepseek-v4.1-flash"}),
        )
        for path, body in refused:
            with self.subTest(path=path, body=body):
                with self.assertRaises(web.WebGatewayError) as caught:
                    gateway.forward(
                        "POST",
                        path,
                        body=json.dumps(body, separators=(",", ":")).encode(),
                    )
                self.assertEqual(caught.exception.status, 400)
                self.assertNotIn(SENTINEL, str(caught.exception))

    def test_fixed_switches_need_the_one_pair(self):
        with self.assertRaises(ValueError):
            web.WebGateway(self.url, PASSWORD, model={"id": "gpt"})
        with self.assertRaises(ValueError):
            web.WebGateway(self.url, PASSWORD, model={"id": "gpt", "providerID": " "})
        with self.assertRaises(ValueError):
            web.WebGateway(self.url, PASSWORD, agent="build and more")

    def test_redacted_model_not_modified_is_forwarded(self):
        response = self.gateway.forward(
            "GET",
            "/api/model",
            headers={"If-None-Match": '"v1"'},
        )
        self.assertEqual(response.status, 304)
        self.assertEqual(response.body, b"")
        self.assertIsNone(response.header("Content-Length"))
        response.close()

    def test_redacted_and_stream_routes_fail_closed_on_upstream_errors(self):
        with self.assertRaises(web.WebGatewayError) as caught:
            self.gateway.forward(
                "GET",
                "/api/provider",
                headers={"Accept": "application/x-fail"},
            )
        self.assertEqual(caught.exception.status, 502)
        self.assertNotIn(SENTINEL, str(caught.exception))
        with self.assertRaises(web.WebGatewayError) as caught:
            self.gateway.forward(
                "GET",
                "/api/event",
                headers={"Accept": "application/x-fail"},
            )
        self.assertEqual(caught.exception.status, 502)

    def test_session_patch_is_limited_to_title_and_archive(self):
        response = self.gateway.forward(
            "PATCH",
            "/api/session/s1",
            body=json.dumps({"title": "new name"}).encode(),
        )
        response.close()
        with self.assertRaises(web.WebGatewayError) as caught:
            self.gateway.forward(
                "PATCH",
                "/api/session/s1",
                body=json.dumps({"permissions": []}).encode(),
            )
        self.assertEqual(caught.exception.status, 400)

    def test_forward_injects_auth_and_strips_client_credentials(self):
        response = self.gateway.forward(
            "GET",
            "/api/info",
            headers={
                "Authorization": "Basic client",
                "Cookie": "phone=1",
                "Host": "evil.example",
                "X-Forwarded-Host": "evil.example",
                "Accept": "text/plain",
            },
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, b'{"version": "2.3.2"}')
        request = self.handler.requests[-1]
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.path, "/api/info")
        expected = "Basic " + base64.b64encode(
            f"opencode:{PASSWORD}".encode()
        ).decode()
        self.assertEqual(request.headers["Authorization"], expected)
        self.assertNotIn("Cookie", request.headers)
        self.assertNotIn("X-Forwarded-Host", request.headers)
        self.assertEqual(request.headers["Host"], self.url.split("//", 1)[1].rstrip("/"))
        self.assertEqual(request.headers["accept"], "text/plain")
        self.assertEqual(request.headers["Accept-Encoding"], "identity")
        self.assertEqual(request.headers["Connection"], "close")
        self.assertNotIn(PASSWORD, repr(response))
        response.close()

    def test_response_headers_are_filtered_and_location_is_rewritten(self):
        response = self.gateway.forward("GET", "/api/info")
        self.assertIsNone(response.header("Set-Cookie"))
        self.assertIsNone(response.header("WWW-Authenticate"))
        self.assertEqual(response.header("Location"), "/settings")
        self.assertEqual(response.header("Content-Type"), "application/json")
        response.close()

    def test_event_stream_filters_sensitive_events_and_flushes(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            expected_session_id="s1",
        )
        response = gateway.forward(
            "GET",
            "/api/event",
            headers={"Accept": "text/event-stream"},
        )
        self.assertEqual(response.status, 200)
        self.assertIsNone(response.body)
        self.assertEqual(response.header("Content-Type"), "text/event-stream")
        iterator = response.iter_bytes()
        first = []
        ready = threading.Event()

        def read_first():
            first.append(next(iterator))
            ready.set()

        thread = threading.Thread(target=read_first, daemon=True)
        thread.start()
        try:
            self.assertTrue(
                ready.wait(timeout=3),
                "the first SSE frame was buffered instead of flushed",
            )
        finally:
            self.handler.event_release.set()
        thread.join(timeout=5)
        rest = b"".join(iterator)
        response.close()
        payload = first[0] + rest
        self.assertIn(b'"type":"server.connected"', payload)
        self.assertIn(b'"type":"message.updated"', payload)
        self.assertNotIn(b"credential.updated", payload)
        self.assertNotIn(b"model.updated", payload)
        self.assertNotIn(SENTINEL.encode(), payload)

    def test_expected_session_limits_list_and_active(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            expected_session_id="s1",
        )
        response = gateway.forward(
            "GET",
            "/api/session?limit=20&order=desc&parentID=null&directory=%2Fworkspace",
            headers={
                "If-None-Match": '"opaque"',
                "If-Modified-Since": "Wed, 21 Oct 2015 07:28:00 GMT",
            },
        )
        self.assertEqual(response.status, 200)
        body = json.loads(response.body)
        self.assertEqual([item["id"] for item in body["data"]], ["s1"])
        self.assertEqual(body["cursor"], {"previous": None, "next": None})
        self.assertEqual(response.header("Content-Type"), "application/json")
        self.assertEqual(response.header("Cache-Control"), "no-store")
        request = self.handler.requests[-1]
        self.assertEqual(request.path, "/api/session/s1")
        self.assertNotIn("if-none-match", request.headers)
        self.assertNotIn("if-modified-since", request.headers)
        self.assertNotIn(b"s2", response.body)
        response.close()

        response = gateway.forward("GET", "/api/session/active")
        self.assertEqual(response.status, 200)
        body = json.loads(response.body)
        self.assertEqual(set(body["data"]), {"s1"})
        self.assertNotIn(b"s2", response.body)
        response.close()

    def test_shared_home_bootstrap_has_no_upstream_worktree_access(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            origin="http://workshop.test:8770",
            expected_session_id="s1",
        )
        headers = {"Origin": "http://workshop.test:8770"}
        count = len(self.handler.requests)
        listed = gateway.forward("GET", "/api/worktree?projectID=global")
        self.assertEqual((listed.status, json.loads(listed.body)), (200, []))
        refreshed = gateway.forward(
            "POST",
            "/api/worktree/refresh",
            headers=headers,
            body=b'{"projectID":"global"}',
        )
        self.assertEqual((refreshed.status, refreshed.body), (204, b""))
        self.assertFalse(gateway.matches("POST", "/api/worktree"))
        self.assertFalse(gateway.matches("GET", "/api/worktree?projectID=../outside"))
        with self.assertRaises(web.WebGatewayError) as rejected:
            gateway.forward(
                "POST",
                "/api/worktree/refresh",
                headers={"Origin": "http://other.test"},
                body=b'{"projectID":"global"}',
            )
        self.assertEqual(rejected.exception.status, 403)
        self.assertEqual(len(self.handler.requests), count)

    def test_expected_session_limits_form_and_permission_lists(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            expected_session_id="s1",
        )
        for path, expected_id, dropped_id in (
            ("/api/form", "f1", "f2"),
            ("/api/permission/request", "p1", "p2"),
        ):
            with self.subTest(path=path):
                response = gateway.forward("GET", path)
                self.assertEqual(response.status, 200)
                body = json.loads(response.body)
                self.assertEqual(
                    [item["id"] for item in body["data"]],
                    [expected_id],
                )
                self.assertEqual(body["location"], {"directory": "/workspace"})
                self.assertNotIn(dropped_id.encode(), response.body)
                self.assertNotIn(SENTINEL.encode(), response.body)
                self.assertEqual(response.header("Cache-Control"), "no-store")
                response.close()

    def test_expected_session_refuses_other_paths_and_selectors(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            expected_session_id="s1",
        )
        for method, path in (
            ("GET", "/api/session/s2"),
            ("GET", "/api/session/s2/message"),
            ("POST", "/api/session/s2/prompt"),
            ("POST", "/api/session/s2/agent"),
            ("GET", "/api/session/s2/form/f2"),
            ("GET", "/api/session/active/message"),
            ("GET", "/api/session?sessionID=s2"),
            ("GET", "/api/session?parentID=s2"),
            ("GET", "/api/event?sessionID=s2"),
        ):
            with self.subTest(path=path):
                with self.assertRaises(web.WebGatewayError) as caught:
                    gateway.route(method, path)
                self.assertIn(caught.exception.status, {400, 404})
        for method, path in (
            ("GET", "/api/session/s1"),
            ("GET", "/api/session/s1/message"),
            ("GET", "/api/session?sessionID=s1"),
            ("GET", "/api/session/active"),
        ):
            with self.subTest(path=path):
                self.assertTrue(gateway.matches(method, path))
        self.handler.requests.clear()
        with self.assertRaises(web.WebGatewayError):
            gateway.forward("GET", "/api/session/s2/message")
        self.assertEqual(self.handler.requests, [])

    def test_expected_session_drops_other_and_unscoped_event_frames(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            expected_session_id="s1",
        )
        response = gateway.forward("GET", "/api/event")
        self.handler.event_release.set()
        payload = b"".join(response.iter_bytes())
        response.close()
        self.assertIn(b'"type":"server.connected"', payload)
        self.assertIn(b'"type":"agent.updated"', payload)
        self.assertIn(b'"type":"form.created"', payload)
        self.assertIn(b'"title":"fixed session"', payload)
        self.assertIn(b'"text":"fixed message"', payload)
        self.assertNotIn(b'"type":"form.created","data":{"form":{"id":"f2"', payload)
        self.assertNotIn(b'"title":"' + SENTINEL.encode(), payload)
        self.assertNotIn(b'"text":"' + SENTINEL.encode(), payload)
        self.assertNotIn(b'"id":"m1"', payload)
        self.assertEqual(payload.count(b'"type":"session.updated"'), 1)
        self.assertEqual(payload.count(b'"type":"message.updated"'), 1)
        self.assertNotIn(b"credential.updated", payload)
        self.assertNotIn(b"model.updated", payload)
        self.assertNotIn(SENTINEL.encode(), payload)

    def test_expected_session_must_be_one_identifier(self):
        for value in ("", "s1/more", "../s1", "s" * 129, 1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    web.WebGateway(
                        self.url,
                        PASSWORD,
                        expected_session_id=value,
                    )

    def test_close_shuts_down_the_captured_upstream_socket_first(self):
        events = []

        class FakeSocket:
            def shutdown(self, how):
                events.append(("shutdown", how))

            def close(self):
                events.append(("socket", None))

        class FakeUpstream:
            status = 200
            reason = "OK"

            def getheaders(self):
                return (("Content-Type", "text/event-stream"),)

            def getheader(self, name, default=None):
                if name.lower() == "content-type":
                    return "text/event-stream"
                if name.lower() == "content-encoding":
                    return None
                return default

            def read1(self, size):
                return b""

            def close(self):
                events.append(("upstream", None))

        class FakeConnection:
            def __init__(self):
                self.sock = FakeSocket()

            def request(self, *args, **kwargs):
                return None

            def getresponse(self):
                self.sock = None
                return FakeUpstream()

            def close(self):
                events.append(("connection", None))

        connection = FakeConnection()
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            connection_factory=lambda timeout: connection,
        )
        response = gateway.forward("GET", "/api/event")
        response.close()
        names = [name for name, _ in events]
        self.assertEqual(events[0], ("shutdown", socket.SHUT_RDWR))
        self.assertIn("socket", names)
        self.assertIn("upstream", names)
        self.assertLess(names.index("shutdown"), names.index("socket"))
        self.assertLess(names.index("socket"), names.index("upstream"))
        self.assertEqual(names[-1], "connection")

    def test_large_response_streams_and_small_buffer(self):
        gateway = web.WebGateway(self.url, PASSWORD, max_buffer=10)
        response = gateway.forward("GET", "/api/session/s1/message")
        self.assertIsNone(response.body)
        payload = b"".join(response.iter_bytes())
        self.assertTrue(payload.startswith(b'{"data":[]}'))
        response.close()

    def test_prompt_is_rebuilt_without_attachments_or_overrides(self):
        body = json.dumps(
            {
                "id": "msg_1",
                "text": "hello",
                "files": [],
                "agents": [{"name": "builder"}],
                "skills": [{"id": "skill_1"}],
                "metadata": {
                    "displayText": "hello",
                    "attachments": [],
                    "model": {"providerID": "p", "modelID": "m"},
                },
                "delivery": "steer",
                "resume": False,
            }
        ).encode()
        response = self.gateway.forward(
            "POST",
            "/api/session/s1/prompt",
            headers={"Content-Type": "application/json"},
            body=body,
        )
        self.assertEqual(response.status, 200)
        forwarded = json.loads(self.handler.requests[-1].body)
        self.assertEqual(forwarded, {"text": "hello", "id": "msg_1", "delivery": "steer"})
        response.close()

    def test_prompt_rejects_attachments_and_unknown_overrides(self):
        bodies = (
            {"text": "look", "files": [{"uri": "data:text/plain;base64,QQ=="}]},
            {"text": "look", "files": [{"uri": "file:///etc/passwd"}]},
            {"text": "look", "metadata": {"attachments": [{"id": "a"}]}},
            {"text": "look", "model": {"providerID": "p", "modelID": "m"}},
            {"text": "look", "resume": True},
            {"text": "look", "delivery": "later"},
            {"text": "look", "id": "../escape"},
        )
        for value in bodies:
            with self.subTest(value=value):
                with self.assertRaises(web.WebGatewayError) as caught:
                    self.gateway.forward(
                        "POST",
                        "/api/session/s1/prompt",
                        headers={"Content-Type": "application/json"},
                        body=json.dumps(value).encode(),
                    )
                self.assertEqual(caught.exception.status, 400)

    def test_origin_check_is_optional_and_enforced_for_writes(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            origin="http://192.168.1.20:8770",
        )
        response = gateway.forward(
            "POST",
            "/api/session/s1/prompt",
            headers={
                "Content-Type": "application/json",
                "Origin": "http://192.168.1.20:8770",
            },
            body=b'{"text":"hi"}',
        )
        response.close()
        for origin in (None, "http://evil.example"):
            headers = {"Content-Type": "application/json"}
            if origin is not None:
                headers["Origin"] = origin
            with self.subTest(origin=origin):
                with self.assertRaises(web.WebGatewayError) as caught:
                    gateway.forward(
                        "POST",
                        "/api/session/s1/prompt",
                        headers=headers,
                        body=b'{"text":"hi"}',
                    )
                self.assertEqual(caught.exception.status, 403)

    def test_body_limit(self):
        gateway = web.WebGateway(self.url, PASSWORD, max_body=4)
        with self.assertRaises(web.WebGatewayError) as caught:
            gateway.forward("POST", "/api/session/s1/prompt", body=b"12345")
        self.assertEqual(caught.exception.status, 413)

    def test_entry_path_matches_the_stock_ui_route(self):
        gateway = web.WebGateway(
            self.url,
            PASSWORD,
            origin="http://192.168.1.20:8770",
        )
        self.assertEqual(
            gateway.entry_path("ses_abc"),
            "/server/aHR0cDovLzE5Mi4xNjguMS4yMDo4Nzcw/session/ses_abc",
        )
        self.assertTrue(gateway.matches("GET", gateway.entry_path("ses_abc")))
        with self.assertRaises(ValueError):
            gateway.entry_path("../escape")
        with self.assertRaises(ValueError):
            web.WebGateway(self.url, PASSWORD).entry_path("ses_abc")

    def test_head_static_has_headers_and_no_body(self):
        response = self.gateway.forward("HEAD", "/")
        self.assertEqual(response.status, 200)
        self.assertTrue(response.omit_body)
        self.assertEqual(list(response.iter_bytes()), [])
        self.assertEqual(response.header("Content-Type"), "text/html")
        response.close()

    def test_upstream_failure_is_redacted(self):
        with __import__("socket").socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        gateway = web.WebGateway(f"http://127.0.0.1:{port}/", PASSWORD)
        with self.assertRaises(web.WebGatewayError) as caught:
            gateway.forward("GET", "/api/info")
        self.assertEqual(caught.exception.status, 502)
        self.assertNotIn(PASSWORD, str(caught.exception))
        self.assertNotIn(str(port), str(caught.exception))

    def test_upstream_must_be_one_loopback_literal(self):
        for value in (
            "https://127.0.0.1:4096/",
            "http://192.168.1.20:4096/",
            "http://localhost:4096/",
            "http://127.0.0.1:4096/path",
            "http://127.0.0.1/",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    web.WebGateway(value, PASSWORD)

    def test_from_session_requires_a_scoped_loopback_session(self):
        session = SimpleNamespace(url=self.url, password=PASSWORD, tools=False)
        gateway = web.WebGateway.from_session(session)
        self.assertEqual(gateway.workspace, "/workspace")
        gateway = web.WebGateway.from_session(session, expected_session_id="s1")
        self.assertEqual(gateway.expected_session_id, "s1")
        with self.assertRaises(ValueError):
            web.WebGateway.from_session(
                SimpleNamespace(url=self.url, password=PASSWORD, tools=True)
            )
        with self.assertRaises(ValueError):
            web.WebGateway.from_session(
                SimpleNamespace(url=None, password=PASSWORD, tools=False)
            )

    def test_unknown_and_wrong_method_are_refused(self):
        with self.assertRaises(web.WebGatewayError) as caught:
            self._route("GET", "/does-not-exist")
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(web.WebGatewayError) as caught:
            self._route("POST", "/api/info")
        self.assertEqual(caught.exception.status, 405)

    def test_write_response_writes_buffered_and_streamed_bodies(self):
        class Writer:
            def __init__(self):
                self.data = io.BytesIO()
                self.flushes = 0

            def write(self, value):
                self.data.write(value)

            def flush(self):
                self.flushes += 1

        class Handler:
            close_connection = False

            def __init__(self):
                self.status = None
                self.reason = None
                self.headers = []
                self.wfile = Writer()

            def send_response(self, status, reason=None):
                self.status = status
                self.reason = reason

            def send_header(self, name, value):
                self.headers.append((name, value))

            def end_headers(self):
                return

        buffered = web.WebResponse(
            200,
            "OK",
            (("Content-Type", "text/plain"),),
            body=b"hello",
        )
        handler = Handler()
        web.write_response(handler, buffered)
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.wfile.data.getvalue(), b"hello")

        def chunks():
            yield b"one"
            yield b"two"

        streamed = web.WebResponse(
            200,
            "OK",
            (("Content-Type", "text/event-stream"),),
            stream=chunks(),
        )
        handler = Handler()
        web.write_response(handler, streamed)
        self.assertEqual(handler.wfile.data.getvalue(), b"onetwo")
        self.assertGreaterEqual(handler.wfile.flushes, 2)
        self.assertIn(("Connection", "close"), handler.headers)
        self.assertTrue(handler.close_connection)


if __name__ == "__main__":
    unittest.main()
