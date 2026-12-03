"""Tests for the LAN workshop backend; no Docker and no off-loopback network."""

import base64
import hashlib
import io
import json
from pathlib import Path
import socket
import sys
import threading
import time
import zipfile
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend as backend_module  # noqa: E402
import opencode_local as runner  # noqa: E402
import shared_tasks  # noqa: E402
import scripts as script_store_module  # noqa: E402

REPO_ROOT = Path(runner.__file__).resolve().parents[2]
IMAGE = "sha256:" + "1" * 64
APP_DIGEST = "a" * 64
ARTIFACT = b'{"schema_version":1,"target":"stm32-watch-a7"}'
ELF = b"\x7fELF" + b"\x00" * 60
ARTIFACT_SHA = hashlib.sha256(ARTIFACT).hexdigest()
ELF_SHA = hashlib.sha256(ELF).hexdigest()
BUILT_AT = "2026-11-24T10:00:00Z"
# Obviously fake and long enough for --lan; tests assert it never reaches
# stdout/stderr, so it is not a credential and must not look like one.
LAN_TOKEN = "test-lan-pair-code-" + "x" * 40

RECORD = {
    "id": "2" * 32,
    "app_id": "workshop-stm32-face",
    "app_sha256": APP_DIGEST,
    "sdk_image_id": IMAGE,
    "build_id": "3" * 32,
    "built_at": BUILT_AT,
    "elf_sha256": ELF_SHA,
    "artifact_sha256": ARTIFACT_SHA,
    "receipt_sha256": "4" * 64,
    "payload_bytes": 100,
    "capacity_bytes": 221184,
    "spare_raw_bytes": 221084,
}

RECEIPT = {
    "ok": True,
    "target": "stm32-watch-a7",
    "app_id": "workshop-stm32-face",
    "sha256": ELF_SHA,
    "layout": "stm32-a7-three-page-v3",
    "build_id": "3" * 32,
    "payload_bytes": 100,
    "capacity_bytes": 221184,
    "spare_raw_bytes": 221084,
    "artifact": "/tmp/artifact.json",
    "elf": "/tmp/crabit_st_a7_update.elf",
    "written": False,
    "app_sha256": APP_DIGEST,
    "sdk_image_id": IMAGE,
}


class FakeSession:
    """Stands in for opencode_local.Session (no Docker)."""

    def __init__(self):
        self.password = "S3cret-OpenCode-Password"
        self.host = "127.0.0.1"
        self.tools = False
        self.proposal = None
        self.url = None
        self.pair_url = None
        self.port = None
        self.started = 0
        self.closed = False
        self.freezes = []
        self.pair_calls = 0
        self.pair_error = None
        self.pair_override = None
        self.close_result = {"ok": True}
        self.close_calls = 0

    def start(self):
        self.started += 1
        self.url = "http://192.168.1.20:4096/"
        self.pair_url = self.url + "auth/connect/pair-code"
        self.port = 4096
        return {
            "url": self.url,
            "pair_url": self.pair_url,
            "port": self.port,
            "expires_in": 300,
            "version": "2.3.2",
            "container": "crabit-sdk-workshop-test",
            "docs_root": "/opt/crabit",
        }

    def freeze(self, snapshot, sdk_image_id):
        self.freezes.append((Path(snapshot), sdk_image_id))
        Path(snapshot).mkdir()
        return {"ok": True, "app_sha256": APP_DIGEST, "sdk_image_id": sdk_image_id}

    def redact(self, text):
        return backend_module._redact(text).replace(self.password, "[redacted]")

    def new_pair_url(self):
        self.pair_calls += 1
        if self.pair_error is not None:
            raise self.pair_error
        if self.pair_override is not None:
            return self.pair_override
        return {
            "ok": True,
            "pair_url": self.url + "auth/connect/fresh-pair-code",
            "expires_in": 300,
        }

    def close(self):
        self.closed = True
        self.close_calls += 1
        return dict(self.close_result)


class FakeOpenCodeHttp:
    """Bounded stand-in for the loopback OpenCode API used by scoped chat."""

    def __init__(self):
        self.calls = []
        self.fail_start = None
        self.session_model = None
        self.prompt_status = 200
        self.messages = [
            {
                "id": "msg_user",
                "type": "user",
                "text": "make the clock larger",
            },
            {
                "id": "msg_assistant",
                "type": "assistant",
                "content": [
                    {"type": "reasoning", "text": "private reasoning"},
                    {"type": "text", "text": "I updated the clock layout."},
                    {"type": "tool", "name": "shell", "state": {}},
                ],
            },
        ]

    def __call__(self, url, *, method="GET", password=None, timeout=5.0, body=None):
        self.calls.append((method, url, body))
        if password != "S3cret-OpenCode-Password":
            return 401, None
        if method == "POST" and url.endswith("/api/session"):
            if self.fail_start is not None:
                return self.fail_start, None
            model = body.get("model") if self.session_model is None else self.session_model
            return 200, {"data": {"id": body["id"], "model": model}}
        if method == "POST" and "/prompt" in url:
            return self.prompt_status, {"data": {}}
        if method == "GET" and "/message?" in url:
            messages = list(self.messages)
            if "order=desc" in url:
                messages.reverse()
            return 200, {"data": messages}
        return 404, None


class FakeLanFreeze:
    """Stands in for the LAN freeze helper (no helper process, no Docker)."""

    def __init__(self):
        self.calls = []
        self.error = None
        self.digest = APP_DIGEST
        self.image = None

    def __call__(self, snapshot, image):
        self.calls.append((Path(snapshot), image))
        if self.error is not None:
            raise self.error
        Path(snapshot).mkdir()
        return {
            "ok": True,
            "app_sha256": self.digest,
            "sdk_image_id": self.image or image,
        }


class FakeCli:
    """Stands in for WorkshopCli (no Docker, no helper processes)."""

    def __init__(self):
        self.calls = []
        self.restore_failure = None

    def versions(self, image):
        self.calls.append(("versions", image))
        assert image == IMAGE
        return {"versions": [dict(RECORD)]}

    def restore(self, image, version_id, destination):
        self.calls.append(("restore", image, version_id, Path(destination)))
        if self.restore_failure is not None:
            raise self.restore_failure
        assert image == IMAGE
        if version_id != RECORD["id"]:
            raise backend_module.CliError("Version not found in the archive")
        destination = Path(destination)
        snapshot = destination / "snapshot"
        app = snapshot / "app"
        app.mkdir(parents=True)
        (app / "app.h").write_text("// archived\n", encoding="utf-8")
        (snapshot / "snapshot.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "sdk_image_id": IMAGE,
                    "app_sha256": APP_DIGEST,
                }
            ),
            encoding="utf-8",
        )
        return dict(RECORD)

    def build(self, snapshot, export):
        self.calls.append(("build", Path(snapshot), Path(export)))
        assert Path(snapshot).is_dir()
        assert Path(export).is_dir() and not any(Path(export).iterdir())
        return dict(RECEIPT)

    def build_bw16(self, snapshot, export):
        self.calls.append(("build_bw16", Path(snapshot), Path(export)))
        assert Path(snapshot).is_dir()
        assert Path(export).is_dir() and not any(Path(export).iterdir())
        return {
            "ok": True,
            "written": False,
            "target": "bw16-experience",
            "app_sha256": APP_DIGEST,
            "sdk_image_id": IMAGE,
        }

    def local_release(self, app, bw16, version, out):
        self.calls.append(("local_release", Path(app), Path(bw16), version, Path(out)))
        assert Path(app).is_dir() and Path(bw16).is_dir()
        out = Path(out)
        assert not out.exists()
        out.mkdir()
        (out / "manifest.json").write_bytes(
            json.dumps({"schema": 1, "version": version}, separators=(",", ":")).encode("ascii")
        )
        for name in backend_module.RELEASE_FILES[1:]:
            (out / name).write_bytes(b"x" * 8)
        return {
            "ok": True,
            "bundle": str(out),
            "manifest": str(out / "manifest.json"),
            "version": version,
            "tag": f"local-{version}",
        }

    def stage_receipt(self, stage, receipt):
        self.calls.append(("stage_receipt", Path(stage), dict(receipt)))

    def publish(self, image, stage):
        self.calls.append(("publish", image, Path(stage)))
        return dict(RECORD)

    def bundle(self, image, version_id):
        self.calls.append(("bundle", image, version_id))
        if version_id != RECORD["id"]:
            raise backend_module.CliError("Version not found in the archive")
        return {
            "version": dict(RECORD),
            "artifact_b64": base64.b64encode(ARTIFACT).decode("ascii"),
            "elf_b64": base64.b64encode(ELF).decode("ascii"),
        }


class _FakeServer:
    """Stands in for the HTTP server in main() lifecycle tests."""

    server_address = ("192.168.1.20", 8770)

    def __init__(self, on_serve=None):
        self.served = False
        self.closed = False
        self.shutdown_called = False
        self.on_serve = on_serve

    def serve_forever(self):
        self.served = True
        if self.on_serve is not None:
            self.on_serve()
        raise KeyboardInterrupt

    def shutdown(self):
        self.shutdown_called = True

    def server_close(self):
        self.closed = True


class _BoundServer:
    """Captures the address make_server would bind without opening a socket."""

    def __init__(self, address, backend):
        self.server_address = address
        self.backend = backend


def write_fake_preview(path):
    path.write_text(
        "import os\n"
        "import sys\n"
        "frame = bytearray(1024)\n"
        "frame[:4] = os.getpid().to_bytes(4, 'big')\n"
        "sys.stdout.buffer.write(bytes(frame))\n"
        "sys.stdout.buffer.flush()\n"
        "for line in sys.stdin:\n"
        "    if not line.strip():\n"
        "        continue\n"
        "    frame[4] = (frame[4] + 1) % 256\n"
        "    sys.stdout.buffer.write(bytes(frame))\n"
        "    sys.stdout.buffer.flush()\n",
        encoding="utf-8",
    )


def _start_workshop(tmp_path, *, lan_mode=False, lan_authoring=False):
    session = tmp_path / "session-test"
    project = session / "project"
    app = project / runner.APP_REAL_RELATIVE
    app.mkdir(parents=True)
    (session / "stage.json").write_text("{}", encoding="utf-8")
    (app / "app_clock.h").write_text("// draft\n", encoding="utf-8")
    preview_script = tmp_path / "fake_preview.py"
    write_fake_preview(preview_script)
    fake_session = FakeSession()
    fake_lan_freeze = FakeLanFreeze()
    fake_cli = FakeCli()
    backend = backend_module.WorkshopBackend(
        draft=session,
        host="192.168.1.20" if lan_mode else "127.0.0.1",
        port=0,
        code="123456",
        image=IMAGE,
        session=fake_session if not lan_mode else None,
        session_factory=(
            (lambda: fake_session)
            if lan_authoring
            else None
        ),
        cli=fake_cli,
        repo_root=REPO_ROOT,
        preview_command=lambda snapshot: [
            sys.executable,
            "-B",
            str(preview_script),
            str(snapshot),
        ],
        lan_freeze=fake_lan_freeze,
        lan_mode=lan_mode,
        lan_authoring=lan_authoring,
    )
    backend.start()
    # The test listener stays on loopback; --lan only changes the configured
    # bind/advertised address and the session host.  The LAN guard itself is
    # covered separately, so the transport here cannot open a real LAN port.
    if lan_mode:
        server = backend_module._Server(("127.0.0.1", 0), backend)
        backend.port = server.server_address[1]
    else:
        server = backend.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return backend, fake_session, fake_cli, server, thread


def _wait_for_active_operations(backend, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with backend._lifecycle_lock:
            if backend._active_operations == 0:
                return True
        time.sleep(0.01)
    return False


def _stop_workshop(backend, server, thread):
    server.shutdown()
    server.server_close()
    _wait_for_active_operations(backend)
    backend.close()
    thread.join(timeout=5.0)


def direct_lan_authoring_backend(tmp_path, factory):
    session = tmp_path / "session-direct"
    project = session / "project"
    app = project / runner.APP_REAL_RELATIVE
    app.mkdir(parents=True)
    (session / "stage.json").write_text("{}", encoding="utf-8")
    (app / "app_clock.h").write_text("// draft\n", encoding="utf-8")
    backend = backend_module.WorkshopBackend(
        draft=session,
        host="192.168.1.20",
        port=0,
        code="123456",
        image=IMAGE,
        session=None,
        session_factory=factory,
        repo_root=REPO_ROOT,
        lan_mode=True,
        lan_authoring=True,
    )
    backend.start()
    return backend


class BlockingStartSession(FakeSession):
    def __init__(self):
        super().__init__()
        self.started_event = threading.Event()
        self.cancel_event = threading.Event()

    def start(self):
        self.started += 1
        self.started_event.set()
        if not self.cancel_event.wait(5.0):
            raise runner.RunnerError("test start timed out")
        raise runner.RunnerError("cancelled by stop")

    def cancel(self):
        self.cancel_event.set()

    def close(self):
        self.cancel_event.set()
        return super().close()


@pytest.fixture
def workshop(tmp_path):
    backend, fake_session, fake_cli, server, thread = _start_workshop(tmp_path)
    try:
        yield backend, fake_session, fake_cli, server.server_address[1]
    finally:
        _stop_workshop(backend, server, thread)


@pytest.fixture
def lan_workshop(tmp_path):
    backend, fake_session, fake_cli, server, thread = _start_workshop(
        tmp_path, lan_mode=True
    )
    try:
        yield backend, backend._lan_freeze, fake_cli, server.server_address[1]
    finally:
        _stop_workshop(backend, server, thread)


@pytest.fixture
def lan_authoring_workshop(tmp_path, monkeypatch):
    chat = FakeOpenCodeHttp()
    monkeypatch.setattr(runner, "http_json", chat)
    backend, fake_session, fake_cli, server, thread = _start_workshop(
        tmp_path, lan_mode=True, lan_authoring=True
    )
    try:
        yield (
            backend,
            fake_session,
            chat,
            backend._lan_freeze,
            fake_cli,
            server.server_address[1],
        )
    finally:
        _stop_workshop(backend, server, thread)


def request(port, method, path, *, code=None, body=None, client=None, cookie=None):
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {}
    data = None
    if code is not None:
        headers["x-crabit-code"] = code
    if client is not None:
        headers["x-crabit-client"] = client
    if cookie is not None:
        headers["Cookie"] = f"crabit_author={cookie}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        return response.status, (json.loads(raw) if raw else None)
    finally:
        connection.close()


def freeze_candidate(port):
    status, body = request(port, "POST", "/api/freeze", code="123456")
    assert status == 200
    return body["version"]["id"]


def open_candidate(port, archived=RECORD["id"]):
    status, body = request(port, "POST", "/api/open", code="123456", body={"version": archived})
    assert status == 200
    return body["version"]


def test_health_matches_the_documented_shape(workshop):
    _, _, _, port = workshop
    status, body = request(port, "GET", "/api/health")
    assert status == 200
    assert body == {
        "ok": True,
        "app": "crabit-workshop",
        "version": 1,
        "mode": "dev",
        "authoring": True,
        "features": [
            "preview",
            "freeze",
            "versions",
            "build",
            "local-release",
            "bundle",
            "open",
            "release",
            "authoring",
        ],
    }
    # A client that sends a code gets it checked, so the phone can reject a
    # wrong pairing code at connect time instead of failing every later call.
    status, body = request(port, "GET", "/api/health", code="123456")
    assert status == 200
    status, body = request(port, "GET", "/api/health", code="000000")
    assert status == 403
    assert body == {"ok": False, "error": "forbidden"}


@pytest.mark.parametrize(
    "path",
    ["/api/session", "/api/versions", "/api/bundle?version=" + RECORD["id"]],
)
def test_get_endpoints_require_the_code(workshop, path):
    _, _, _, port = workshop
    status, body = request(port, "GET", path)
    assert status == 403
    assert body == {"ok": False, "error": "forbidden"}
    status, body = request(port, "GET", path, code="000000")
    assert status == 403
    status, body = request(port, "GET", path, code="123456")
    assert status == 200


def test_lan_health_hides_authoring_but_keeps_workshop_features(lan_workshop):
    backend, _, _, port = lan_workshop
    status, body = request(port, "GET", "/api/health", code="123456")
    assert status == 200
    assert body["mode"] == "lan"
    assert body["authoring"] is False
    assert body["features"] == ["preview", "freeze", "local-release"]
    assert set(body["features"]) == set(backend_module.LAN_FEATURES)
    assert "authoring" not in body["features"]
    assert "versions" not in body["features"]
    assert backend.session is None
    assert backend.opencode is None


def test_lan_start_line_binds_the_chosen_private_address_without_authoring(lan_workshop):
    backend, _, _, port = lan_workshop
    line = backend.start_line(port)
    assert backend.host == "192.168.1.20"
    assert line["app"] == "crabit-workshop"
    assert line["api"] == f"http://192.168.1.20:{port}/"
    assert line["mode"] == "lan"
    assert line["authoring"] is False
    assert line["features"] == ["preview", "freeze", "local-release"]
    assert "opencode" not in line
    assert set(line) == {
        "ok",
        "app",
        "api",
        "code",
        "mode",
        "authoring",
        "features",
        "version",
    }


def test_lan_keeps_versions_route_for_the_android_client_without_advertising_it(
    lan_workshop,
):
    _, _, _, port = lan_workshop
    _, health = request(port, "GET", "/api/health", code="123456")
    assert "versions" not in health["features"]
    # The existing Android runtime calls /api/versions while opening the
    # workshop, so the route stays compatible even though the capability list
    # only names the verified preview/freeze/local-release slice.
    status, versions = request(port, "GET", "/api/versions", code="123456")
    assert status == 200
    assert versions == {"versions": [RECORD]}


def test_lan_keeps_the_authoring_routes_closed_even_with_the_code(lan_workshop):
    backend, _, _, port = lan_workshop
    for method, path in (("GET", "/api/session"), ("POST", "/api/pair")):
        status, _ = request(port, method, path)
        assert status == 403
        status, body = request(port, method, path, code="123456")
        assert status == 404
        assert body == {
            "ok": False,
            "error": "Stock OpenCode web is not exposed in LAN mode",
        }
    assert backend.session is None


def test_lan_authoring_opt_in_advertises_a_narrow_lazy_capability(
    lan_authoring_workshop,
):
    backend, fake_session, chat, _, _, port = lan_authoring_workshop
    status, health = request(port, "GET", "/api/health", code="123456")
    assert status == 200
    assert health["mode"] == "lan"
    assert health["authoring"] is True
    assert health["features"] == list(backend_module.LAN_AUTHORING_FEATURES)
    assert "authoring" in health["features"]
    assert "versions" not in health["features"]
    assert "build" not in health["features"]
    assert fake_session.started == 0
    assert backend.session is None
    assert chat.calls == []

    line = backend.start_line(port)
    assert line["authoring"] is True
    assert line["features"] == list(backend_module.LAN_AUTHORING_FEATURES)
    assert line["code"] == "123456"
    assert "opencode" not in line


def test_lan_authoring_keeps_stock_web_pairing_and_enumeration_closed(
    lan_authoring_workshop,
):
    backend, _, chat, _, _, port = lan_authoring_workshop
    for method, path in (
        ("GET", "/api/session"),
        ("POST", "/api/pair"),
    ):
        status, _ = request(port, method, path)
        assert status == 403
        status, body = request(port, method, path, code="123456")
        assert status == 404
        assert body == {
            "ok": False,
            "error": "Stock OpenCode web is not exposed in LAN mode",
        }
    for method, path in (
        ("GET", "/api/pty"),
        ("GET", "/api/provider"),
    ):
        status, _ = request(port, method, path)
        assert status == 403
        status, body = request(port, method, path, code="123456")
        assert status == 404
        assert body == {"ok": False, "error": "not found"}
    assert chat.calls == []
    assert backend.session is None


def test_lan_chat_routes_require_the_code_and_the_opt_in(lan_workshop):
    _, _, _, port = lan_workshop
    for method, path in (
        ("GET", "/api/chat/status"),
        ("POST", "/api/chat/start"),
        ("GET", "/api/chat/messages"),
        ("POST", "/api/chat/message"),
        ("POST", "/api/chat/stop"),
    ):
        status, _ = request(port, method, path)
        assert status == 403
        payload = {"text": "x"} if path == "/api/chat/message" else None
        status, body = request(
            port,
            method,
            path,
            code="123456",
            body=payload,
        )
        assert status == 404
        assert body == {"ok": False, "error": "Scoped chat is not enabled"}


def test_lan_chat_status_is_authenticated_and_does_not_start(
    lan_authoring_workshop,
):
    backend, fake_session, chat, _, _, port = lan_authoring_workshop
    status, _ = request(port, "GET", "/api/chat/status")
    assert status == 403
    status, body = request(port, "GET", "/api/chat/status", code="123456")
    assert status == 200
    assert body == {"ok": True, "available": True, "started": False}
    assert backend.session is None
    assert fake_session.started == 0
    assert chat.calls == []


def test_lan_chat_starts_lazily_once_and_uses_a_fixed_session(
    lan_authoring_workshop,
):
    backend, fake_session, chat, _, _, port = lan_authoring_workshop
    status, body = request(port, "POST", "/api/chat/start", code="123456")
    assert status == 200
    assert body == {"ok": True, "started": True}
    assert fake_session.started == 1
    assert backend.session is fake_session
    create_calls = [call for call in chat.calls if call[0] == "POST"]
    assert len(create_calls) == 1
    assert create_calls[0][1].endswith("/api/session")
    session_id = create_calls[0][2]["id"]
    assert backend_module.CHAT_ID.fullmatch(session_id)
    assert create_calls[0][2]["location"] == {"directory": "/workspace"}
    assert create_calls[0][2]["model"] == backend_module.CHAT_MODEL
    assert create_calls[0][2]["model"] is not backend_module.CHAT_MODEL

    status, body = request(port, "POST", "/api/chat/start", code="123456")
    assert status == 200
    assert body == {"ok": True, "started": True}
    assert fake_session.started == 1
    assert len([call for call in chat.calls if call[0] == "POST"]) == 1


def test_author_web_link_is_single_use_and_revoked_with_chat(
    lan_authoring_workshop, monkeypatch,
):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    import opencode_web

    backend, session, _, _, _, port = lan_authoring_workshop
    assert request(port, "POST", "/api/chat/web", code="123456")[0] == 404
    backend.author_web = True
    assert request(port, "POST", "/api/chat/web")[0] == 403
    status, body = request(port, "POST", "/api/chat/web", code="123456")
    assert status == 200
    assert body["url"].startswith(f"http://192.168.1.20:{port}/author/open/")
    link = urlsplit(body["url"])
    session.url = "http://127.0.0.1:4096/"

    def browser(method, path, headers, body=None):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(method, path, body=body, headers={"Host": link.netloc, **headers})
            result = connection.getresponse()
            result.read()
            return result.status, result.headers
        finally:
            connection.close()

    assert browser("GET", link.path, {"Host": "unrelated.invalid"})[0] == 403
    status, headers = browser("GET", link.path, {})
    assert status == 303
    assert headers["Location"].startswith("/server/")
    assert headers["Location"].endswith(f"/session/{backend._chat_id}")
    browser_cookie = headers["Set-Cookie"].split(";", 1)[0]
    cookie = browser_cookie.split("=", 1)[1]
    assert backend.author_web_session(cookie) == (session, backend._chat_id)
    assert browser("GET", link.path, {})[0] == 404

    _, second = request(port, "POST", "/api/chat/web", code="123456")
    status, headers = browser("GET", urlsplit(second["url"]).path, {})
    assert status == 303
    second_cookie = headers["Set-Cookie"].split(";", 1)[0].split("=", 1)[1]
    assert second_cookie != cookie
    assert backend.author_web_session(second_cookie) == (session, backend._chat_id)
    assert session.started == 1

    authenticated = {"Cookie": browser_cookie}
    assert request(port, "POST", "/api/chat/stop", code="123456")[0] == 404
    assert request(port, "GET", "/api/chat/messages", code="123456")[0] == 404
    for path in ("/auth/connect/example", "/api/pair"):
        assert browser("GET", path, authenticated)[0] == 404
    assert browser("GET", "/", {**authenticated, "Origin": "https://unrelated.invalid"})[0] == 403

    forward = opencode_web.WebGateway.forward
    paths = []
    prompt = f"/api/session/{backend._chat_id}/prompt"

    def forward_index(self, method, path, **kwargs):
        paths.append(path)
        if path == "/":
            return opencode_web.WebResponse(
                200, "OK", (("Content-Length", "2"),), body=b"ok",
            )
        if path == prompt:
            assert len(kwargs["body"]) > backend_module.MAX_BODY_BYTES
            return opencode_web.WebResponse(204, "No Content", ())
        return forward(self, method, path, **kwargs)

    monkeypatch.setattr(opencode_web.WebGateway, "forward", forward_index)
    assert browser("GET", "/", {})[0] == 403
    assert browser("GET", "/", authenticated)[0] == 200
    assert browser("POST", prompt, {
        **authenticated, "Origin": f"http://{link.netloc}",
        "Content-Type": "application/json",
    }, b'{"text":"hello"}' + b" " * backend_module.MAX_BODY_BYTES)[0] == 204
    assert paths == ["/", prompt]
    backend.chat_stop()
    assert backend.author_web_session(cookie) is None
    assert backend.author_web_session(second_cookie) is None
    assert browser("GET", "/", authenticated)[0] == 403


def test_author_web_gateway_uses_native_web(
    lan_authoring_workshop, monkeypatch,
):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    import opencode_web

    backend, session, _, _, _, port = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    session.url = "http://127.0.0.1:4096/"
    seen = []
    original = opencode_web.WebGateway.from_session.__func__

    def recording_from_session(cls, target, **kwargs):
        seen.append(kwargs)
        return original(cls, target, **kwargs)

    monkeypatch.setattr(
        opencode_web.WebGateway,
        "from_session",
        classmethod(recording_from_session),
    )
    status, body = request(port, "POST", "/api/chat/web", code="123456")
    assert status == 200
    link = urlsplit(body["url"])
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", link.path, headers={"Host": link.netloc})
        response = connection.getresponse()
        response.read()
    finally:
        connection.close()
    assert response.status == 303
    assert seen
    assert seen[-1] == {
        "origin": f"http://{link.netloc}",
        "native_web": True,
        "max_body": 32 * 1024 * 1024,
    }


def test_render_ui_returns_only_final_pixels_and_keeps_user_preview(lan_authoring_workshop):
    import base64
    import struct
    import zlib

    backend, session, _, _, _, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    session.author_tool("preview", {"actions": ["OK"]})
    selected = backend.author_preview()
    candidates = set(backend.candidates)
    with pytest.raises(ValueError, match="Invalid virtual"):
        session.author_tool("render_ui", {"actions": ["ERASE"]})
    text, image = session.author_tool("render_ui", {"actions": ["UP", "DOWN"]})
    assert text["type"] == "text"
    assert (image["type"], image["mimeType"]) == ("image", "image/png")
    png = base64.b64decode(image["data"], validate=True)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", png[16:24]) == (384, 192)
    compressed_length = struct.unpack(">I", png[33:37])[0]
    assert png[37:41] == b"IDAT"
    rows = zlib.decompress(png[41:41 + compressed_length])
    assert len(rows) == 192 * 385
    assert rows[1 + 32 * 3:1 + 40 * 3] == b"\0" * 18 + b"\xff" * 3 + b"\0" * 3
    assert backend.author_preview() == selected
    assert set(backend.candidates) == candidates
    assert backend.preview_count() == 0


def test_render_ui_failure_releases_candidate_and_slot(lan_authoring_workshop):
    backend, session, _, _, _, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    backend._preview_command = lambda snapshot: [sys.executable, "-c", "raise SystemExit(1)"]
    with pytest.raises(backend_module.PreviewClosed, match="before a frame"):
        session.author_tool("render_ui", {})
    assert not backend.candidates
    assert backend.preview_count() == 0


def test_package_release_returns_build_diagnostics_to_model(
    lan_authoring_workshop, monkeypatch, tmp_path,
):
    backend, session, _, _, _, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    cli = backend_module.WorkshopCli(REPO_ROOT, diagnostics_root=tmp_path)

    def fail(*_args):
        raise cli._failure(
            "build",
            "FAILED: crabit_st_a7_update.elf\n"
            + "warning: failure context\n" * 32
            + "ld: region `APP' overflowed by 472 bytes\n"
            + "lulu_face.h:72: error: missing symbol\n"
            + '73 | password = "private-value";',
        )

    monkeypatch.setattr(backend.cli, "build", fail)
    relay_runtime = tmp_path / "relay"
    relay_runtime.mkdir()
    tool_session = runner.Session(
        backend.draft, runtime=relay_runtime, tools=False,
        proposal=session.proposal, author_tool=session.author_tool,
    )
    tool_session._start_proposal()
    try:
        reply = tool_session.proposal_server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "package_release"},
        })["result"]
        assert reply["isError"] is True
        message = reply["content"][0]["text"]
        assert message.startswith("ld: region `APP' overflowed by 472 bytes\n")
        assert message.index("lulu_face.h:72") > 512
        assert "private-value" not in message
        assert not backend.candidates
    finally:
        tool_session.relay.close()


def test_author_tools_freeze_without_pausing_and_cannot_write(lan_authoring_workshop):
    backend, session, chat, freeze, _, port = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    assert chat.calls[-1][2]["model"] == backend_module.AUTHOR_WEB_MODEL
    with pytest.raises(ValueError, match="Unknown"):
        session.author_tool("flash", {})
    with pytest.raises(ValueError, match="Invalid virtual"):
        session.author_tool("preview", {"actions": ["ERASE"]})
    preview = session.author_tool("preview", {"actions": ["UP", "OK"]})
    assert "virtual demo" in preview
    assert "NanoUI" in preview
    assert "UI preview" in preview
    assert "does not run STM32 or BW16 firmware" in preview
    assert "returned no image" in preview
    status, body = request(port, "GET", "/api/chat/author-preview", code="123456")
    assert status == 200
    assert backend.candidates[body["version"]]["author_actions"] == ("UP", "OK")
    assert "local-0.3.0-local." in session.author_tool("package_release", {})
    tag = next(
        item["release"]["tag"]
        for item in backend.candidates.values()
        if item.get("release") is not None
    )
    with pytest.raises(backend_module.ApiError) as disabled:
        session.proposal({"tag": tag})
    assert disabled.value.status == 404
    assert len(freeze.calls) == 2
    assert session.freezes == []
    old_tool = session.author_tool
    backend.chat_stop()
    with pytest.raises(ValueError, match="no longer running"):
        old_tool("package_release", {})


def test_repeated_author_preview_reclaims_superseded_candidates(
    lan_authoring_workshop,
):
    backend, session, _, _, _, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    backend.candidates.limit = 2

    stages = []
    for _ in range(5):
        assert "virtual demo" in session.author_tool("preview", {"actions": []})
        version = backend._author_preview
        assert version in backend.candidates
        stages.append(Path(backend.candidates[version]["stage"]))

    assert len(backend.candidates) == 2
    assert stages[-1].is_dir()
    assert all(not stage.exists() for stage in stages[:-2])


def _author_package(backend, session):
    before = set(backend.candidates)
    message = session.author_tool("package_release", {})
    assert "release packaged" in message
    version = next(item for item in backend.candidates if item not in before)
    return version, backend.candidates[version]["release"]


def test_author_package_returned_handle_survives_full_capacity(lan_authoring_workshop):
    backend, session, _, _, _, port = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    http_versions = [freeze_candidate(port) for _ in range(7)]

    package, release = _author_package(backend, session)
    package_stage = Path(backend.candidates[package]["stage"])
    assert len(backend.candidates) == 8
    assert backend.candidates.pinned(package) is False

    before = sorted(entry.name for entry in backend.output_root.iterdir())
    status, body = request(port, "POST", "/api/freeze", code="123456")
    assert status == 409
    assert body["ok"] is False
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before
    assert package in backend.candidates
    assert all(version in backend.candidates for version in http_versions)
    assert all(
        Path(backend.candidates[version]["stage"]).is_dir() for version in [package, *http_versions]
    )
    assert package_stage.is_dir()

    message = session.author_tool(
        "save_release",
        {"tag": release["tag"], "manifest_sha256": release["manifest_sha256"]},
    )
    assert "Saved" in message
    saved = backend.shared.find_release(release["tag"])
    assert saved["manifest_sha256"] == release["manifest_sha256"]
    assert (backend.shared._library_dir / f"{saved['id']}.zip").is_file()


def test_open_build_rejects_a_full_author_package_capacity(lan_authoring_workshop):
    backend, session, _, _, fake_cli, port = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    for _ in range(7):
        freeze_candidate(port)
    package, release = _author_package(backend, session)
    stage = Path(backend.candidates[package]["stage"])
    before = sorted(entry.name for entry in backend.output_root.iterdir())

    status, body = request(port, "POST", "/api/open", code="123456", body={"version": RECORD["id"]})
    assert status == 409
    assert body["ok"] is False
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before
    assert "restore" not in [call[0] for call in fake_cli.calls]
    assert package in backend.candidates and stage.is_dir()

    message = session.author_tool(
        "save_release",
        {"tag": release["tag"], "manifest_sha256": release["manifest_sha256"]},
    )
    assert "Saved" in message
    assert backend.shared.find_release(release["tag"]) is not None


def test_author_package_rejects_before_a_ninth_stage_when_preview_is_active(
    lan_authoring_workshop,
):
    backend, session, _, _, _, port = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    http_versions = [freeze_candidate(port) for _ in range(7)]
    session.author_tool("preview", {"actions": []})
    preview = backend._author_preview
    preview_stage = Path(backend.candidates[preview]["stage"])
    assert len(backend.candidates) == 8
    before = sorted(entry.name for entry in backend.output_root.iterdir())

    with pytest.raises(backend_module.ApiError) as error:
        session.author_tool("package_release", {})
    assert error.value.status == 409
    assert len(backend.candidates) == 8
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before
    assert backend._author_preview == preview
    assert preview_stage.is_dir()
    assert all(
        Path(backend.candidates[version]["stage"]).is_dir() for version in [preview, *http_versions]
    )

    session.author_tool("preview", {"actions": ["OK"]})
    replacement = backend._author_preview
    assert len(backend.candidates) == 8
    assert replacement != preview
    assert not preview_stage.exists()
    assert Path(backend.candidates[replacement]["stage"]).is_dir()
    assert all(version in backend.candidates for version in http_versions)


def test_author_package_stays_stable_through_previews_and_freezes(
    lan_authoring_workshop,
):
    backend, session, _, _, _, port = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    package, release = _author_package(backend, session)
    package_stage = Path(backend.candidates[package]["stage"])
    first = session.author_tool(
        "save_release",
        {"tag": release["tag"], "manifest_sha256": release["manifest_sha256"]},
    )
    assert "Saved" in first
    saved = backend.shared.find_release(release["tag"])
    library_zip = backend.shared._library_dir / f"{saved['id']}.zip"
    bundle_sha256 = saved["bundle_sha256"]
    assert library_zip.is_file()

    session.author_tool("preview", {"actions": []})
    superseded_preview = backend._author_preview
    superseded_stage = Path(backend.candidates[superseded_preview]["stage"])
    for _ in range(6):
        freeze_candidate(port)
    assert len(backend.candidates) == 8

    session.author_tool("preview", {"actions": ["OK"]})
    assert len(backend.candidates) == 8
    assert backend._author_preview != superseded_preview
    assert not superseded_stage.exists()
    assert package in backend.candidates and package_stage.is_dir()

    second = session.author_tool(
        "save_release",
        {"tag": release["tag"], "manifest_sha256": release["manifest_sha256"]},
    )
    assert "Saved" in second
    assert backend.shared.find_release(release["tag"])["bundle_sha256"] == bundle_sha256
    assert library_zip.is_file()
    cached = backend.candidates[package]["release"]
    assert cached["manifest_sha256"] == release["manifest_sha256"]
    assert hashlib.sha256(base64.b64decode(cached["zip_b64"])).hexdigest() == bundle_sha256


def test_author_package_failure_releases_its_temporary_owner_and_can_retry(
    lan_authoring_workshop, monkeypatch
):
    backend, session, _, _, fake_cli, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    original_build = fake_cli.build

    def failing_build(snapshot, export):
        raise backend_module.CliError("trial build failed")

    monkeypatch.setattr(fake_cli, "build", failing_build)
    before = sorted(entry.name for entry in backend.output_root.iterdir())
    with pytest.raises(backend_module.CliError):
        session.author_tool("package_release", {})
    assert not backend.candidates
    assert backend.candidates._pinned == {}
    assert backend.candidates._releasing == set()
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before

    monkeypatch.setattr(fake_cli, "build", original_build)
    package, _ = _author_package(backend, session)
    assert backend.candidates._pinned == {}
    assert backend.candidates._handed_out == {package}


def test_author_package_cancellation_releases_its_temporary_owner(
    lan_authoring_workshop, monkeypatch
):
    backend, session, _, _, fake_cli, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()

    def cancelled_build(snapshot, export):
        raise KeyboardInterrupt

    monkeypatch.setattr(fake_cli, "build", cancelled_build)
    before = sorted(entry.name for entry in backend.output_root.iterdir())
    with pytest.raises(KeyboardInterrupt):
        session.author_tool("package_release", {})
    assert not backend.candidates
    assert backend.candidates._pinned == {}
    assert backend.candidates._releasing == set()
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before


def test_author_package_session_loss_and_release_failure_leave_retryable_candidate(
    lan_authoring_workshop, monkeypatch
):
    backend, session, _, _, fake_cli, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    original_build = fake_cli.build
    real_rmtree = backend_module.shutil.rmtree
    failed_stage = {}

    def build_then_lose_session(snapshot, export):
        result = original_build(snapshot, export)
        backend._chat_ready = False
        return result

    def fail_stage_delete(path, *args, **kwargs):
        if failed_stage.get("path") == Path(path):
            raise OSError("simulated stage delete failure")
        return real_rmtree(path, *args, **kwargs)

    original_new_stage = backend._new_stage

    def new_stage():
        stage = original_new_stage()
        failed_stage["path"] = stage
        return stage

    monkeypatch.setattr(fake_cli, "build", build_then_lose_session)
    monkeypatch.setattr(backend_module.shutil, "rmtree", fail_stage_delete)
    monkeypatch.setattr(backend, "_new_stage", new_stage)

    with pytest.raises(ValueError, match="no longer running"):
        session.author_tool("package_release", {})

    version = next(iter(backend.candidates))
    stage = Path(backend.candidates[version]["stage"])
    assert failed_stage["path"] == stage
    assert version not in backend.candidates._handed_out
    assert backend.candidates.pinned(version) is False
    assert backend.candidates._releasing == set()
    assert stage.is_dir()
    assert backend.candidates[version]["release"]["tag"].startswith("local-")

    monkeypatch.setattr(backend_module.shutil, "rmtree", real_rmtree)
    assert backend._reclaim_candidates() == []
    backend.candidates.limit = 0
    assert backend._reclaim_candidates() == [version]
    backend.candidates.limit = 8
    assert version not in backend.candidates
    assert not stage.exists()


def test_author_package_rollback_tracks_failed_stage_cleanup_until_close_retry(
    lan_authoring_workshop, monkeypatch
):
    backend, _, _, _, _, port = lan_authoring_workshop
    backend.candidates.limit = 8
    http_versions = [freeze_candidate(port) for _ in range(7)]
    opened = backend.freeze(from_author_tool=True)["version"]["id"]
    backend.candidates.unpin(opened)
    assert len(backend.candidates) == 8
    active_stages = {
        version: Path(backend.candidates[version]["stage"]) for version in [opened, *http_versions]
    }
    assert all(stage.is_dir() for stage in active_stages.values())

    real_new_stage = backend._new_stage
    real_rmtree = backend_module.shutil.rmtree
    failed_stage = {}
    created = []

    def new_stage_with_proposal():
        stage = real_new_stage()
        created.append(stage)
        backend._proposal = {"candidate_id": opened}
        failed_stage["path"] = stage
        return stage

    def fail_selected_stage(path, *args, **kwargs):
        if failed_stage.get("path") == Path(path):
            raise OSError("simulated stage delete failure")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(backend, "_new_stage", new_stage_with_proposal)
    monkeypatch.setattr(backend_module.shutil, "rmtree", fail_selected_stage)

    status, body = request(port, "POST", "/api/freeze", code="123456")
    assert status == 409
    assert "pending cleanup" in body["error"]
    assert len(created) == 1
    orphan_stage = created[0]
    assert orphan_stage.is_dir()
    assert len(backend.candidates) == 8
    assert all(version in backend.candidates for version in active_stages)
    assert all(stage.is_dir() for stage in active_stages.values())
    assert orphan_stage not in {
        Path(backend.candidates[version]["stage"]) for version in backend.candidates
    }
    assert backend.candidates.pending_cleanup_count() == 1

    before = sorted(entry.name for entry in backend.output_root.iterdir())
    status, body = request(port, "POST", "/api/freeze", code="123456")
    assert status == 409
    assert "pending cleanup" in body["error"]
    assert len(created) == 1
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before

    refused = backend.close()
    assert refused["ok"] is False
    assert "candidates" in refused["active"]
    assert "1 discarded workshop staging folder" in refused["error"]
    assert str(orphan_stage) not in refused["error"]
    assert "version-" not in refused["error"]
    assert backend._closed is False
    assert backend.candidates.pending_cleanup_count() == 1
    assert orphan_stage.is_dir()
    assert all(not stage.exists() for stage in active_stages.values())

    monkeypatch.setattr(backend_module.shutil, "rmtree", real_rmtree)
    closed = backend.close()
    assert closed["ok"] is True
    assert backend._closed is True
    assert backend.candidates.pending_cleanup_count() == 0
    assert not orphan_stage.exists()


def test_close_during_author_package_keeps_the_stage_and_allows_explicit_release(
    lan_authoring_workshop, monkeypatch
):
    backend, session, _, _, fake_cli, port = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()
    original_build = fake_cli.build
    entered = threading.Event()
    proceed = threading.Event()

    def blocking_build(snapshot, export):
        entered.set()
        assert proceed.wait(5.0)
        return original_build(snapshot, export)

    monkeypatch.setattr(fake_cli, "build", blocking_build)
    messages = []
    errors = []

    def package():
        try:
            messages.append(session.author_tool("package_release", {}))
        except BaseException as error:  # noqa: BLE001 - re-raised below
            errors.append(error)

    thread = threading.Thread(target=package)
    thread.start()
    try:
        assert entered.wait(5.0)
        refused = backend.close()
        assert refused["ok"] is False
        assert "author-tool" in refused["active"]
        assert len(backend.candidates) == 1
        version = next(iter(backend.candidates))
        stage = Path(backend.candidates[version]["stage"])
        assert stage.is_dir()
    finally:
        proceed.set()
        thread.join(timeout=5.0)
    assert thread.is_alive() is False
    assert errors == []
    assert "release packaged" in messages[0]
    assert version in backend.candidates
    assert backend.candidates._pinned == {}
    assert backend.candidates._handed_out == {version}
    assert stage.is_dir()

    status, body = request(port, "POST", "/api/release", code="123456", body={"id": version})
    assert status == 200 and body == {"ok": True}
    assert version not in backend.candidates
    assert not stage.exists()


def test_author_request_flash_rejects_an_unverifiable_session_before_service(
    lan_authoring_workshop, monkeypatch
):
    backend, session, _, _, _, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()

    def forbidden(payload):
        raise AssertionError("request_flash reached the device task service")

    monkeypatch.setattr(backend.device_tasks, "request_flash", forbidden)

    with pytest.raises(ValueError, match="Cannot verify the proposing OpenCode session"):
        session.author_tool(
            "request_flash", {"tag": "local-session.1"}, session_id="invalid-session"
        )


def test_author_request_flash_rejects_a_non_200_session_check_before_service(
    lan_authoring_workshop, monkeypatch
):
    backend, session, chat, _, _, _ = lan_authoring_workshop
    backend.author_web = True
    backend.chat_start()

    def messages_unavailable(url, **kwargs):
        if "/message?" in url:
            return 503, None
        return chat(url, **kwargs)

    monkeypatch.setattr(backend_module.opencode_local, "http_json", messages_unavailable)

    def forbidden(payload):
        raise AssertionError("request_flash reached the device task service")

    monkeypatch.setattr(backend.device_tasks, "request_flash", forbidden)

    with pytest.raises(ValueError, match="Cannot verify the proposing OpenCode session"):
        session.author_tool(
            "request_flash",
            {"tag": "local-session.2"},
            session_id=backend._chat_id,
        )


def test_author_setup_command_uses_private_stdin_and_keeps_shutdown_working():
    setup = threading.Event()
    shutdown = threading.Event()
    backend_module.watch_shutdown_stdin(
        io.StringIO('{"command":"author-setup"}\n{"command":"shutdown"}\n'),
        shutdown,
        setup.set,
    )
    assert setup.wait(timeout=1)
    assert shutdown.is_set()


def test_lan_chat_sends_text_and_returns_only_text_messages(
    lan_authoring_workshop,
):
    backend, _, chat, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    status, body = request(
        port,
        "POST",
        "/api/chat/message",
        code="123456",
        body={"text": "  make the clock larger  ", "files": ["ignored"]},
    )
    assert status == 200
    assert body == {"ok": True}
    prompt = [call for call in chat.calls if "/prompt" in call[1]]
    assert prompt == [
        (
            "POST",
            f"{backend.session.url}api/session/{backend._chat_id}/prompt",
            {"text": "make the clock larger"},
        )
    ]

    status, body = request(port, "GET", "/api/chat/messages", code="123456")
    assert status == 200
    assert body == {
        "ok": True,
        "messages": [
            {"role": "user", "text": "make the clock larger"},
            {"role": "assistant", "text": "I updated the clock layout."},
        ],
    }
    assert "private reasoning" not in json.dumps(body)
    assert "shell" not in json.dumps(body)


def test_lan_chat_messages_never_echo_the_container_password(
    lan_authoring_workshop,
):
    backend, fake_session, chat, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    chat.messages = [
        {
            "type": "assistant",
            "content": [
                {"type": "text", "text": f"leak {fake_session.password}"}
            ],
        }
    ]
    status, body = request(port, "GET", "/api/chat/messages", code="123456")
    assert status == 200
    text = json.dumps(body)
    assert fake_session.password not in text
    assert "[redacted]" in text


def test_lan_chat_rejects_missing_or_unbounded_text(lan_authoring_workshop):
    _, fake_session, chat, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    before = len(chat.calls)
    for body in ({}, {"text": ""}, {"text": "x" * 4001}, {"text": 1}):
        status, _ = request(
            port,
            "POST",
            "/api/chat/message",
            code="123456",
            body=body,
        )
        assert status == 400
    assert len(chat.calls) == before
    assert fake_session.started == 1


def test_lan_chat_stop_is_truthful_and_idempotent(lan_authoring_workshop):
    backend, fake_session, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    status, body = request(port, "POST", "/api/chat/stop", code="123456")
    assert status == 200
    assert body == {"ok": True, "started": False}
    assert fake_session.closed is True
    assert backend.session is None

    status, body = request(port, "GET", "/api/chat/status", code="123456")
    assert status == 200
    assert body == {"ok": True, "available": True, "started": False}
    status, body = request(port, "POST", "/api/chat/stop", code="123456")
    assert status == 200
    assert body == {"ok": True, "started": False}
    status, _ = request(port, "GET", "/api/chat/messages", code="123456")
    assert status == 409


def test_lan_chat_start_failure_closes_the_lazy_session(lan_authoring_workshop):
    backend, fake_session, chat, _, _, port = lan_authoring_workshop
    chat.fail_start = 500
    status, body = request(port, "POST", "/api/chat/start", code="123456")
    assert status == 502
    assert body["ok"] is False
    assert fake_session.closed is True
    assert backend.session is None
    status, body = request(port, "GET", "/api/chat/status", code="123456")
    assert body["started"] is False


def test_lan_chat_start_requires_the_free_model_to_be_selected(
    lan_authoring_workshop,
):
    backend, fake_session, chat, _, _, port = lan_authoring_workshop
    chat.session_model = {"id": "another-model", "providerID": "opencode"}
    status, body = request(port, "POST", "/api/chat/start", code="123456")
    assert status == 502
    assert body["ok"] is False
    assert fake_session.closed is True
    assert backend.session is None
    status, body = request(port, "GET", "/api/chat/status", code="123456")
    assert body["started"] is False


def test_lan_chat_messages_keep_the_newest_hundred_in_order(
    lan_authoring_workshop,
):
    backend, _, chat, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    chat.messages = [
        {"id": f"m{index}", "type": "user", "text": f"message {index}"}
        for index in range(150)
    ]
    status, body = request(port, "GET", "/api/chat/messages", code="123456")
    assert status == 200
    texts = [message["text"] for message in body["messages"]]
    assert len(texts) == 100
    assert texts[0] == "message 50"
    assert texts[-1] == "message 149"
    message_calls = [call for call in chat.calls if "/message?" in call[1]]
    assert message_calls[-1][1].endswith("limit=100&order=desc")


def test_chat_stop_cancels_a_blocked_lazy_start_without_chat_lock(
    tmp_path,
):
    session = BlockingStartSession()
    backend = direct_lan_authoring_backend(tmp_path, lambda: session)
    results = []

    def start():
        try:
            backend.chat_start()
        except backend_module.ApiError as error:
            results.append(error)

    thread = threading.Thread(target=start, daemon=True)
    thread.start()
    assert session.started_event.wait(2.0)

    began = time.monotonic()
    assert backend.chat_stop() == {"ok": True, "started": False}
    assert time.monotonic() - began < 2.0
    thread.join(timeout=2.0)
    assert thread.is_alive() is False
    assert results and "cancel" in results[0].message.lower()
    assert backend.session is None
    assert session.close_calls >= 1
    assert backend.close()["ok"] is True


def test_backend_close_does_not_wait_for_a_long_prompt(
    tmp_path, monkeypatch
):
    session = FakeSession()
    chat = FakeOpenCodeHttp()
    monkeypatch.setattr(backend_module.opencode_local, "http_json", chat)
    backend = direct_lan_authoring_backend(tmp_path, lambda: session)
    backend.chat_start()

    entered = threading.Event()
    release = threading.Event()

    def blocking(url, *, method="GET", password=None, timeout=5.0, body=None):
        if "/prompt" in url:
            entered.set()
            release.wait(5.0)
            return 200, {"data": {}}
        return chat(
            url,
            method=method,
            password=password,
            timeout=timeout,
            body=body,
        )

    monkeypatch.setattr(backend_module.opencode_local, "http_json", blocking)
    send = threading.Thread(target=lambda: backend.chat_send("long edit"))
    send.start()
    assert entered.wait(2.0)

    closed = threading.Event()

    def close():
        backend.close()
        closed.set()

    closer = threading.Thread(target=close, daemon=True)
    closer.start()
    closer.join(timeout=2.0)
    assert closer.is_alive() is False
    assert closed.is_set() is True
    release.set()
    send.join(timeout=2.0)


def test_chat_stop_does_not_wait_for_a_running_freeze(tmp_path, monkeypatch):
    session = FakeSession()
    monkeypatch.setattr(
        backend_module.opencode_local, "http_json", FakeOpenCodeHttp()
    )
    backend = direct_lan_authoring_backend(tmp_path, lambda: session)
    backend.chat_start()
    entered = threading.Event()
    release = threading.Event()

    def freeze(snapshot, image):
        Path(snapshot).mkdir()
        entered.set()
        release.wait(5.0)
        return {"ok": True, "app_sha256": APP_DIGEST, "sdk_image_id": image}

    session.freeze = freeze
    frozen = []
    thread = threading.Thread(target=lambda: frozen.append(backend.freeze()))
    thread.start()
    assert entered.wait(2.0)

    began = time.monotonic()
    assert backend.chat_stop() == {"ok": True, "started": False}
    assert time.monotonic() - began < 2.0
    release.set()
    thread.join(timeout=2.0)
    assert frozen and frozen[0]["version"]["app_sha256"] == APP_DIGEST
    assert backend.close()["ok"] is True


def test_chat_stop_reports_a_cleanup_failure_and_can_retry(
    lan_authoring_workshop,
):
    backend, fake_session, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    fake_session.close_result = {
        "ok": False,
        "error": "container is still present",
    }
    status, body = request(port, "POST", "/api/chat/stop", code="123456")
    assert status == 502
    assert body["ok"] is False
    assert "did not stop" in body["error"]
    assert "still present" in body["error"]
    assert backend.session is fake_session
    assert backend._chat_ready is False

    fake_session.close_result = {"ok": True}
    status, body = request(port, "POST", "/api/chat/stop", code="123456")
    assert status == 200
    assert body == {"ok": True, "started": False}
    assert backend.session is None


def test_lan_authoring_refuses_non_loopback_sessions(tmp_path):
    common = dict(
        draft=tmp_path,
        host="192.168.1.20",
        port=0,
        code="123456",
        image=IMAGE,
        repo_root=REPO_ROOT,
        lan_mode=True,
        lan_authoring=True,
    )
    injected = FakeSession()
    injected.host = "192.168.1.20"
    with pytest.raises(ValueError, match="loopback"):
        backend_module.WorkshopBackend(
            **common,
            session=injected,
            session_factory=lambda: FakeSession(),
        )

    factory_session = FakeSession()
    factory_session.host = "0.0.0.0"
    backend = backend_module.WorkshopBackend(
        **common,
        session=None,
        session_factory=lambda: factory_session,
    )
    with pytest.raises(backend_module.ApiError) as error:
        backend.chat_start()
    assert error.value.status == 503
    assert "loopback" in error.value.message
    assert backend.session is None

    tools_session = FakeSession()
    tools_session.tools = True
    backend = backend_module.WorkshopBackend(
        **common,
        session=None,
        session_factory=lambda: tools_session,
    )
    with pytest.raises(backend_module.ApiError) as error:
        backend.chat_start()
    assert error.value.status == 503
    assert "full tool" in error.value.message


def _build_cached_release(port):
    version = freeze_candidate(port)
    status, body = request(
        port,
        "POST",
        "/api/local-release",
        code="123456",
        body={"version": version},
    )
    assert status == 200
    return version, body


def test_lan_chat_proposal_routes_are_closed_without_authoring(lan_workshop):
    _, _, _, port = lan_workshop
    status, _ = request(port, "GET", "/api/chat/proposal", code="123456")
    assert status == 404
    for path in ("/api/chat/proposal/open", "/api/chat/proposal/reject"):
        status, _ = request(
            port,
            "POST",
            path,
            code="123456",
            body={"id": "0" * 32},
        )
        assert status == 404


def test_lan_chat_proposal_cannot_be_created_by_http(
    lan_authoring_workshop,
):
    backend, _, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    status, _ = request(
        port,
        "POST",
        "/api/chat/proposal",
        code="123456",
        body={"tag": "local-0.3.0-local.33333333"},
    )
    assert status == 405
    status, body = request(port, "GET", "/api/chat/proposal", code="123456")
    assert status == 200
    assert body == {"ok": True, "proposal": None}
    assert backend._proposal is None


def test_lan_chat_proposal_requires_authentication(lan_authoring_workshop):
    _, _, _, _, _, port = lan_authoring_workshop
    for method, path, body in (
        ("GET", "/api/chat/proposal", None),
        ("POST", "/api/chat/proposal/open", {"id": "0" * 32}),
        ("POST", "/api/chat/proposal/reject", {"id": "0" * 32}),
    ):
        status, _ = request(port, method, path, body=body)
        assert status == 403


def test_lan_chat_proposal_uses_only_one_exact_cached_release(
    lan_authoring_workshop,
):
    backend, _, _, _, fake_cli, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")

    with pytest.raises(ValueError, match="exact tag"):
        backend.propose_phone_write({"tag": "local-0.3.0-local.33333333"})
    status, body = request(port, "GET", "/api/chat/proposal", code="123456")
    assert body == {"ok": True, "proposal": None}

    version, release = _build_cached_release(port)
    calls = list(fake_cli.calls)
    with pytest.raises(ValueError, match="manifest SHA-256"):
        backend.propose_phone_write(
            {
                "tag": release["tag"],
                "manifest_sha256": "9" * 64,
            }
        )
    with pytest.raises(ValueError, match="exact tag"):
        backend.propose_phone_write({"tag": "local-0.3.0-local.deadbeef"})

    message = backend.propose_phone_write(
        {
            "tag": release["tag"],
            "manifest_sha256": release["manifest_sha256"],
        }
    )
    assert release["tag"] in message
    assert "no watch was written" in message
    assert fake_cli.calls == calls

    status, body = request(port, "GET", "/api/chat/proposal", code="123456")
    assert status == 200
    proposal = body["proposal"]
    assert set(proposal) == {
        "id",
        "tag",
        "manifest_sha256",
        "created_at",
    }
    assert backend_module.PROPOSAL_ID.fullmatch(proposal["id"])
    assert proposal["tag"] == release["tag"]
    assert proposal["manifest_sha256"] == release["manifest_sha256"]
    assert backend.candidates[version]["release"]["zip_b64"] == release["zip_b64"]
    assert fake_cli.calls == calls

    with pytest.raises(ValueError, match="already pending"):
        backend.propose_phone_write({"tag": release["tag"]})
    assert backend._proposal["id"] == proposal["id"]

    status, opened = request(
        port,
        "POST",
        "/api/chat/proposal/open",
        code="123456",
        body={"id": proposal["id"]},
    )
    assert status == 200
    assert opened["ok"] is True
    assert opened["tag"] == release["tag"]
    assert opened["manifest_sha256"] == release["manifest_sha256"]
    assert base64.b64decode(opened["zip_b64"]) == base64.b64decode(
        release["zip_b64"]
    )
    assert opened["bytes"] == release["bytes"]
    assert fake_cli.calls == calls

    status, _ = request(port, "GET", "/api/chat/proposal", code="123456")
    assert status == 200
    status, _ = request(
        port,
        "POST",
        "/api/chat/proposal/open",
        code="123456",
        body={"id": proposal["id"]},
    )
    assert status == 409
    status, body = request(port, "GET", "/api/chat/proposal", code="123456")
    assert body == {"ok": True, "proposal": None}


def test_lan_chat_proposal_fails_closed_on_an_ambiguous_tag(
    lan_authoring_workshop,
):
    backend, _, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    _, first = _build_cached_release(port)
    _, second = _build_cached_release(port)
    assert first["tag"] == second["tag"]
    with pytest.raises(ValueError, match="More than one"):
        backend.propose_phone_write({"tag": first["tag"]})
    assert backend._proposal is None
    status, body = request(port, "GET", "/api/chat/proposal", code="123456")
    assert body == {"ok": True, "proposal": None}


def test_lan_chat_proposal_rejects_forged_and_replayed_ids(
    lan_authoring_workshop,
):
    backend, _, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    _, release = _build_cached_release(port)
    backend.propose_phone_write({"tag": release["tag"]})
    proposal = backend._proposal

    status, _ = request(
        port,
        "POST",
        "/api/chat/proposal/open",
        code="123456",
        body={"tag": release["tag"]},
    )
    assert status == 400
    status, _ = request(
        port,
        "POST",
        "/api/chat/proposal/open",
        code="123456",
        body={"id": "f" * 32, "tag": release["tag"]},
    )
    assert status == 400
    status, _ = request(
        port,
        "POST",
        "/api/chat/proposal/open",
        code="123456",
        body={"id": "f" * 32},
    )
    assert status == 409
    assert backend._proposal["id"] == proposal["id"]

    status, body = request(
        port,
        "POST",
        "/api/chat/proposal/reject",
        code="123456",
        body={"id": proposal["id"]},
    )
    assert status == 200
    assert body == {"ok": True}
    assert backend._proposal is None
    status, _ = request(
        port,
        "POST",
        "/api/chat/proposal/reject",
        code="123456",
        body={"id": proposal["id"]},
    )
    assert status == 409


def test_lan_chat_proposal_is_cleared_by_stop_and_candidate_release(
    lan_authoring_workshop,
):
    backend, _, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    version, release = _build_cached_release(port)
    backend.propose_phone_write({"tag": release["tag"]})
    request(port, "POST", "/api/chat/stop", code="123456")
    assert backend._proposal is None
    status, body = request(port, "GET", "/api/chat/proposal", code="123456")
    assert body == {"ok": True, "proposal": None}

    request(port, "POST", "/api/chat/start", code="123456")
    backend.propose_phone_write({"tag": release["tag"]})
    status, body = request(
        port,
        "POST",
        "/api/release",
        code="123456",
        body={"id": version},
    )
    assert status == 200
    assert body == {"ok": True}
    assert backend._proposal is None
    status, _ = request(
        port,
        "POST",
        "/api/chat/proposal/open",
        code="123456",
        body={"id": "0" * 32},
    )
    assert status == 409


def test_stale_proposal_callback_cannot_publish_after_stop_or_restart(
    lan_authoring_workshop,
):
    backend, fake_session, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    _, release = _build_cached_release(port)
    stale = fake_session.proposal
    assert callable(stale)

    request(port, "POST", "/api/chat/stop", code="123456")
    with pytest.raises(ValueError, match="not running"):
        stale({"tag": release["tag"]})
    assert backend._proposal is None

    request(port, "POST", "/api/chat/start", code="123456")
    with pytest.raises(ValueError, match="not running"):
        stale({"tag": release["tag"]})
    assert backend._proposal is None

    current = fake_session.proposal
    assert callable(current)
    message = current({"tag": release["tag"]})
    assert release["tag"] in message
    assert backend._proposal is not None
    assert backend._proposal["tag"] == release["tag"]


def test_lan_chat_proposal_is_cleared_when_the_backend_closes(
    lan_authoring_workshop,
):
    backend, _, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    _, release = _build_cached_release(port)
    backend.propose_phone_write({"tag": release["tag"]})
    assert backend._proposal is not None

    assert backend.close()["ok"] is True
    assert backend._proposal is None
    status, body = request(port, "GET", "/api/chat/proposal", code="123456")
    assert status == 200
    assert body == {"ok": True, "proposal": None}


def test_lan_chat_proposal_fails_closed_when_the_cache_changes(
    lan_authoring_workshop,
):
    backend, _, _, _, _, port = lan_authoring_workshop
    request(port, "POST", "/api/chat/start", code="123456")
    version, release = _build_cached_release(port)
    backend.propose_phone_write({"tag": release["tag"]})
    proposal = backend._proposal
    backend.candidates[version]["release"]["zip_b64"] = base64.b64encode(
        b"not a release"
    ).decode("ascii")

    status, body = request(
        port,
        "POST",
        "/api/chat/proposal/open",
        code="123456",
        body={"id": proposal["id"]},
    )
    assert status == 409
    assert body["ok"] is False
    assert backend._proposal is None


def test_lan_authoring_freeze_uses_a_started_chat_session(lan_authoring_workshop):
    backend, fake_session, _, lan_freeze, _, port = lan_authoring_workshop
    version = freeze_candidate(port)
    assert lan_freeze.calls == [(Path(backend.candidates[version]["snapshot"]), IMAGE)]
    assert fake_session.freezes == []

    request(port, "POST", "/api/chat/start", code="123456")
    version = freeze_candidate(port)
    assert len(lan_freeze.calls) == 1
    assert fake_session.freezes == [
        (Path(backend.candidates[version]["snapshot"]), IMAGE)
    ]


def test_lan_authoring_constructor_requires_the_opt_in_and_a_factory(
    tmp_path,
):
    session = tmp_path / "session-test"
    project = session / "project"
    app = project / runner.APP_REAL_RELATIVE
    app.mkdir(parents=True)
    (session / "stage.json").write_text("{}", encoding="utf-8")
    (app / "app_clock.h").write_text("// draft\n", encoding="utf-8")
    common = dict(
        draft=session,
        host="192.168.1.20",
        port=0,
        code="123456",
        image=IMAGE,
        repo_root=REPO_ROOT,
    )
    with pytest.raises(ValueError, match="LAN-only opt-in"):
        backend_module.WorkshopBackend(
            **common,
            session=FakeSession(),
            lan_mode=False,
            lan_authoring=True,
        )
    with pytest.raises(ValueError, match="scoped session factory"):
        backend_module.WorkshopBackend(
            **common,
            session=None,
            lan_mode=True,
            lan_authoring=True,
        )
    with pytest.raises(ValueError, match="does not start an authoring session"):
        backend_module.WorkshopBackend(
            **common,
            session=FakeSession(),
            lan_mode=True,
            lan_authoring=False,
        )


def test_lan_freeze_and_preview_still_require_the_code(lan_workshop):
    _, freeze, _, port = lan_workshop
    status, _ = request(port, "POST", "/api/freeze")
    assert status == 403
    status, _ = request(port, "POST", "/api/freeze", code="000000")
    assert status == 403
    assert freeze.calls == []

    version = freeze_candidate(port)
    connection, status, _ = websocket_handshake(port, f"/preview?version={version}")
    connection.close()
    assert status == 403


def test_lan_keeps_freeze_preview_and_local_release(lan_workshop):
    backend, freeze, _, port = lan_workshop
    version = freeze_candidate(port)
    assert freeze.calls == [(Path(backend.candidates[version]["snapshot"]), IMAGE)]
    assert backend.session is None
    assert backend.opencode is None

    connection, status, _ = websocket_handshake(
        port,
        f"/preview?version={version}",
        headers={"x-crabit-code": "123456"},
    )
    try:
        assert status == 101
        opcode, first = websocket_read(connection)
        assert opcode == 0x2
        assert len(first) == 1024
    finally:
        connection.close()
    wait_for_preview_release(backend)

    status, body = request(
        port, "POST", "/api/local-release", code="123456", body={"version": version}
    )
    assert status == 200
    assert body["ok"] is True
    assert body["tag"].startswith("local-")
    assert body["build_id"] == "3" * 32


def test_lan_freeze_failure_cleans_up_without_a_container(lan_workshop):
    backend, freeze, _, port = lan_workshop
    freeze.error = runner.RunnerError("project-freeze timed out")
    status, body = request(port, "POST", "/api/freeze", code="123456")
    assert status == 409
    assert body["ok"] is False
    assert "timed out" in body["error"]
    assert freeze.calls
    assert backend.candidates == {}
    assert list(backend.output_root.glob("version-*")) == []


def test_lan_freeze_rejects_a_receipt_from_another_image(lan_workshop):
    backend, freeze, _, port = lan_workshop
    freeze.image = "sha256:" + "9" * 64
    status, body = request(port, "POST", "/api/freeze", code="123456")
    assert status == 502
    assert body["ok"] is False
    assert backend.candidates == {}
    assert list(backend.output_root.glob("version-*")) == []


def test_lan_freeze_uses_the_shared_snapshot_helper(tmp_path, monkeypatch):
    calls = []

    def fake_freeze(draft, snapshot, image, *, repo_root, timeout):
        calls.append((Path(draft), Path(snapshot), image, Path(repo_root), timeout))
        Path(snapshot).mkdir(parents=True)
        return {"app_sha256": APP_DIGEST, "sdk_image_id": image}

    monkeypatch.setattr(backend_module.opencode_local, "freeze_snapshot", fake_freeze)
    draft = tmp_path / "stage"
    draft.mkdir()
    (draft / "stage.json").write_text("{}", encoding="utf-8")
    backend = backend_module.WorkshopBackend(
        draft=draft,
        host="192.168.1.20",
        port=0,
        code="123456",
        image=IMAGE,
        session=None,
        repo_root=REPO_ROOT,
        lan_mode=True,
    )

    result = backend.freeze()

    version = result["version"]["id"]
    snapshot = Path(backend.candidates[version]["snapshot"])
    assert calls == [(draft, snapshot, IMAGE, REPO_ROOT, 120.0)]
    assert result["version"]["app_sha256"] == APP_DIGEST
    assert backend.session is None
    assert backend.opencode is None


def test_lan_freeze_wraps_a_helper_error_without_a_container(tmp_path, monkeypatch):
    def failing_freeze(draft, snapshot, image, *, repo_root, timeout=30.0):
        raise runner.RunnerError("project-freeze failed: exit 1")

    monkeypatch.setattr(backend_module.opencode_local, "freeze_snapshot", failing_freeze)
    draft = tmp_path / "stage"
    draft.mkdir()
    (draft / "stage.json").write_text("{}", encoding="utf-8")
    backend = backend_module.WorkshopBackend(
        draft=draft,
        host="192.168.1.20",
        port=0,
        code="123456",
        image=IMAGE,
        session=None,
        repo_root=REPO_ROOT,
        lan_mode=True,
    )

    with pytest.raises(backend_module.ApiError) as raised:
        backend.freeze()

    assert raised.value.status == 409
    assert "project-freeze failed" in str(raised.value)
    assert backend.candidates == {}
    assert list(backend.output_root.glob("version-*")) == []


def test_lan_backend_generates_a_strong_code_when_omitted(tmp_path):
    backend = backend_module.WorkshopBackend(
        draft=tmp_path,
        host="192.168.1.20",
        port=0,
        image=IMAGE,
        session=None,
        lan_mode=True,
        print_code=False,
    )
    assert len(backend.code) >= 43
    assert backend.code.isprintable()


def test_lan_mode_is_not_selected_by_a_wildcard_or_loopback_bind(tmp_path):
    for host in ("0.0.0.0", "::", "127.0.0.1", "::1", "", "8.8.8.8", "example.local"):
        with pytest.raises(ValueError):
            backend_module.WorkshopBackend(
                draft=tmp_path,
                host=host,
                port=0,
                code="123456",
                image=IMAGE,
                session=None,
                lan_mode=True,
            )


def test_lan_refuses_an_authoring_session(tmp_path):
    session = FakeSession()
    with pytest.raises(ValueError):
        backend_module.WorkshopBackend(
            draft=tmp_path,
            host="192.168.1.20",
            port=0,
            code="123456",
            image=IMAGE,
            session=session,
            lan_mode=True,
        )
    assert session.started == 0


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ("192.168.1.20", "192.168.1.20"),
        ("10.2.3.4", "10.2.3.4"),
        ("172.16.0.1", "172.16.0.1"),
        ("100.64.0.1", "100.64.0.1"),
        ("169.254.10.10", "169.254.10.10"),
        ("fd00::1", "fd00::1"),
        ("[fd00::1]", "fd00::1"),
    ],
)
def test_lan_bind_host_accepts_one_private_literal(literal, expected):
    assert backend_module.lan_bind_host(literal) == expected


@pytest.mark.parametrize(
    "literal",
    [
        "",
        "0.0.0.0",
        "::",
        "[::]",
        "127.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "8.8.8.8",
        "2606:4700:4700::1111",
        "192.168.1.20/24",
        "192.168.1.20:8770",
        "example.local",
    ],
)
def test_lan_bind_host_refuses_wildcard_loopback_public_and_names(literal):
    with pytest.raises(ValueError):
        backend_module.lan_bind_host(literal)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/freeze", None),
        ("/api/build", {"version": RECORD["id"]}),
        ("/api/local-release", {"version": RECORD["id"]}),
        ("/api/pair", None),
        ("/api/open", {"version": RECORD["id"]}),
        ("/api/release", {"id": "0" * 32}),
    ],
)
def test_post_endpoints_require_the_code(workshop, path, body):
    _, _, _, port = workshop
    status, _ = request(port, "POST", path, body=body)
    assert status == 403
    status, _ = request(port, "POST", path, code="wrong", body=body)
    assert status == 403


@pytest.mark.parametrize(
    "path", ["/api/pair", "/api/open", "/api/release", "/api/local-release"]
)
def test_new_routes_only_accept_post(workshop, path):
    _, _, _, port = workshop
    status, body = request(port, "GET", path, code="123456")
    assert status == 405
    assert body == {"ok": False, "error": "method not allowed"}


def test_non_ascii_code_is_refused(workshop):
    _, _, _, port = workshop
    status, _ = request(port, "GET", "/api/session", code="café")
    assert status == 403
    assert backend_module.code_matches("123456", "123456")
    assert not backend_module.code_matches("123456", "123457")
    assert not backend_module.code_matches(None, "123456")


def test_session_versions_freeze_build_and_bundle_shapes(workshop):
    backend, fake_session, fake_cli, port = workshop

    status, session = request(port, "GET", "/api/session", code="123456")
    assert status == 200
    assert set(session) == {"ok", "url", "pair_url", "port"}
    assert session["url"] == fake_session.url
    assert session["pair_url"] == fake_session.pair_url
    assert session["port"] == 4096

    status, versions = request(port, "GET", "/api/versions", code="123456")
    assert status == 200
    assert versions == {"versions": [RECORD]}

    status, frozen = request(port, "POST", "/api/freeze", code="123456")
    assert status == 200
    assert set(frozen) == {"version"}
    version = frozen["version"]
    assert set(version) == {"id", "app_sha256", "sdk_image_id", "created_at"}
    assert backend_module.VERSION_ID.fullmatch(version["id"])
    assert version["app_sha256"] == APP_DIGEST
    assert version["sdk_image_id"] == IMAGE
    assert fake_session.freezes and fake_session.freezes[0][1] == IMAGE

    status, receipt = request(
        port, "POST", "/api/build", code="123456", body={"version": version["id"]}
    )
    assert status == 200
    assert set(receipt) == {"receipt"}
    assert receipt["receipt"] == RECEIPT
    assert any(call[0] == "publish" for call in fake_cli.calls)

    status, bundle = request(port, "GET", "/api/bundle?version=" + version["id"], code="123456")
    assert status == 200
    assert set(bundle) == {"version", "artifact_b64", "elf_b64"}
    assert bundle["version"] == RECORD
    assert base64.b64decode(bundle["artifact_b64"]) == ARTIFACT
    assert base64.b64decode(bundle["elf_b64"]) == ELF


def test_bundle_accepts_an_archived_version(workshop):
    _, _, fake_cli, port = workshop
    status, bundle = request(port, "GET", "/api/bundle?version=" + RECORD["id"], code="123456")
    assert status == 200
    assert bundle["version"]["id"] == RECORD["id"]
    assert ("bundle", IMAGE, RECORD["id"]) in fake_cli.calls


def test_bundle_before_build_is_refused(workshop):
    _, _, _, port = workshop
    _, frozen = request(port, "POST", "/api/freeze", code="123456")
    status, body = request(
        port, "GET", "/api/bundle?version=" + frozen["version"]["id"], code="123456"
    )
    assert status == 409
    assert body["ok"] is False


def test_pair_returns_a_fresh_pairing_link(workshop):
    _, fake_session, _, port = workshop
    assert fake_session.pair_calls == 0
    status, body = request(port, "POST", "/api/pair", code="123456")
    assert status == 200
    assert set(body) == {"pair_url", "expires_in"}
    assert body["pair_url"] == fake_session.url + "auth/connect/fresh-pair-code"
    assert body["pair_url"].startswith(fake_session.url)
    assert body["expires_in"] == 300
    assert fake_session.pair_calls == 1
    assert fake_session.password not in json.dumps(body)


def test_pair_needs_a_running_session(workshop):
    backend, fake_session, _, port = workshop
    fake_session.pair_error = runner.RunnerError("OpenCode is paused")
    status, body = request(port, "POST", "/api/pair", code="123456")
    assert status == 503
    assert body["ok"] is False
    assert "paused" in body["error"]
    backend.opencode = None
    status, body = request(port, "POST", "/api/pair", code="123456")
    assert status == 503
    assert set(body) == {"ok", "error"}


def test_pair_validates_the_session_reply(workshop):
    _, fake_session, _, port = workshop
    fake_session.pair_override = {"ok": True, "pair_url": ""}
    status, body = request(port, "POST", "/api/pair", code="123456")
    assert status == 502
    assert body["ok"] is False
    fake_session.pair_override = {"ok": True, "pair_url": fake_session.url + "x"}
    status, body = request(port, "POST", "/api/pair", code="123456")
    assert status == 200
    assert body == {"pair_url": fake_session.url + "x", "expires_in": None}
    fake_session.pair_override = {"ok": True, "pair_url": 1, "expires_in": 300}
    status, _ = request(port, "POST", "/api/pair", code="123456")
    assert status == 502


def test_open_restores_an_archived_build_as_a_candidate(workshop):
    backend, _, fake_cli, port = workshop
    version = open_candidate(port)
    assert set(version) == {"id", "digest", "app_id", "build_id", "built_at", "archived"}
    assert backend_module.VERSION_ID.fullmatch(version["id"])
    assert version["id"] != RECORD["id"]
    assert version["digest"] == APP_DIGEST
    assert version["app_id"] == RECORD["app_id"]
    assert version["build_id"] == RECORD["build_id"]
    assert version["built_at"] == BUILT_AT
    assert version["archived"] is True

    candidate = backend.candidates[version["id"]]
    stage = Path(candidate["stage"])
    assert stage.parent == backend.output_root
    assert backend_module.STAGE_NAME.fullmatch(stage.name)
    assert Path(candidate["snapshot"]) == stage / "restored" / "snapshot"
    assert Path(candidate["snapshot"]).is_dir()
    restores = [call for call in fake_cli.calls if call[0] == "restore"]
    assert len(restores) == 1
    assert restores[0][1:3] == (IMAGE, RECORD["id"])
    assert restores[0][3] == stage / "restored"

    status, bundle = request(port, "GET", "/api/bundle?version=" + version["id"], code="123456")
    assert status == 200
    assert bundle["version"] == RECORD
    # An archived candidate is previewed and downloaded, not rebuilt.
    status, _ = request(port, "POST", "/api/build", code="123456", body={"version": version["id"]})
    assert status == 409


def test_opened_build_can_be_previewed(workshop):
    backend, _, _, port = workshop
    version = open_candidate(port)
    connection, status, _ = websocket_handshake(
        port,
        f"/preview?version={version['id']}",
        headers={"x-crabit-code": "123456"},
    )
    try:
        assert status == 101
        opcode, first = websocket_read(connection)
        assert opcode == 0x2
        assert len(first) == 1024
    finally:
        connection.close()
    wait_for_preview_release(backend)


def test_open_rejects_unknown_versions_and_missing_image(workshop, monkeypatch):
    backend, _, _, port = workshop
    status, body = request(port, "POST", "/api/open", code="123456", body={"version": "f" * 32})
    assert status == 404
    assert body["ok"] is False
    status, _ = request(port, "POST", "/api/open", code="123456", body={"version": "nope"})
    assert status == 400
    status, _ = request(port, "POST", "/api/open", code="123456", body={})
    assert status == 400
    monkeypatch.setattr(backend, "image", None)
    status, body = request(port, "POST", "/api/open", code="123456", body={"version": RECORD["id"]})
    assert status == 409
    assert "image" in body["error"]


def test_open_failure_removes_the_new_stage(workshop):
    backend, _, fake_cli, port = workshop
    before = sorted(entry.name for entry in backend.output_root.iterdir())
    fake_cli.restore_failure = backend_module.CliError("archive restore failed")
    status, body = request(port, "POST", "/api/open", code="123456", body={"version": RECORD["id"]})
    assert status == 502
    assert body["ok"] is False
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before
    assert not backend.candidates


def test_freeze_refuses_capacity_before_creating_an_untracked_stage(workshop):
    backend, _, _, port = workshop
    backend.candidates.limit = 2
    first = freeze_candidate(port)
    second = freeze_candidate(port)
    assert backend._reclaim_candidates() == []
    assert {first, second} <= set(backend.candidates)
    first_stage = Path(backend.candidates[first]["stage"])
    second_stage = Path(backend.candidates[second]["stage"])
    assert first_stage.is_dir() and second_stage.is_dir()

    status, _ = request(port, "POST", "/api/build", code="123456", body={"version": first})
    assert status == 200

    before = sorted(entry.name for entry in backend.output_root.iterdir())
    status, body = request(port, "POST", "/api/freeze", code="123456")
    assert status == 409
    assert body["ok"] is False
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before
    assert first_stage.is_dir() and second_stage.is_dir()

    status, _ = request(port, "POST", "/api/release", code="123456", body={"id": first})
    assert status == 200
    assert freeze_candidate(port)


def test_open_refuses_capacity_before_restoring_a_stage(workshop):
    backend, _, fake_cli, port = workshop
    backend.candidates.limit = 1
    freeze_candidate(port)
    before = sorted(entry.name for entry in backend.output_root.iterdir())

    status, body = request(port, "POST", "/api/open", code="123456", body={"version": RECORD["id"]})
    assert status == 409
    assert body["ok"] is False
    assert sorted(entry.name for entry in backend.output_root.iterdir()) == before
    assert "restore" not in [call[0] for call in fake_cli.calls]


def test_release_drops_an_opened_candidate(workshop):
    backend, _, _, port = workshop
    version = open_candidate(port)
    stage = Path(backend.candidates[version["id"]]["stage"])
    assert stage.is_dir()
    status, body = request(port, "POST", "/api/release", code="123456", body={"id": version["id"]})
    assert status == 200
    assert body == {"ok": True}
    assert version["id"] not in backend.candidates
    assert not stage.exists()
    status, _ = request(port, "GET", "/api/bundle?version=" + version["id"], code="123456")
    assert status == 404
    connection, status, _ = websocket_handshake(
        port,
        f"/preview?version={version['id']}",
        headers={"x-crabit-code": "123456"},
    )
    connection.close()
    assert status == 404
    status, _ = request(port, "POST", "/api/release", code="123456", body={"id": version["id"]})
    assert status == 404
    status, _ = request(port, "POST", "/api/release", code="123456", body={"id": "nope"})
    assert status == 400
    status, _ = request(port, "POST", "/api/release", code="123456", body={})
    assert status == 400


def test_release_keeps_a_published_archive(workshop):
    backend, _, fake_cli, port = workshop
    version_id = freeze_candidate(port)
    status, _ = request(port, "POST", "/api/build", code="123456", body={"version": version_id})
    assert status == 200
    stage = Path(backend.candidates[version_id]["stage"])
    status, body = request(port, "POST", "/api/release", code="123456", body={"id": version_id})
    assert status == 200
    assert body == {"ok": True}
    assert not stage.exists()
    assert version_id not in backend.candidates
    status, bundle = request(port, "GET", "/api/bundle?version=" + RECORD["id"], code="123456")
    assert status == 200
    assert bundle["version"] == RECORD
    calls = [call[0] for call in fake_cli.calls]
    assert calls.count("publish") == 1
    assert "release" not in calls


def test_release_refuses_while_a_preview_holds_the_candidate(workshop):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    stage = Path(backend.candidates[version]["stage"])
    connection, status, _ = websocket_handshake(
        port,
        f"/preview?version={version}",
        headers={"x-crabit-code": "123456"},
    )
    try:
        assert status == 101
        assert websocket_read(connection)[0] == 0x2
        assert backend.preview_count() == 1

        status, body = request(port, "POST", "/api/release", code="123456", body={"id": version})
        assert status == 409
        assert body["ok"] is False
        assert version in backend.candidates
        assert stage.is_dir()
    finally:
        connection.close()

    deadline = time.monotonic() + 5.0
    while backend.preview_count() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert backend.preview_count() == 0
    assert backend.candidates.pinned(version) is False

    status, body = request(port, "POST", "/api/release", code="123456", body={"id": version})
    assert status == 200
    assert body == {"ok": True}
    assert version not in backend.candidates
    assert not stage.exists()


def test_release_keeps_a_recoverable_candidate_when_the_stage_cannot_be_removed(
    workshop, monkeypatch
):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    stage = Path(backend.candidates[version]["stage"])
    real_rmtree = backend_module.shutil.rmtree

    def failing_rmtree(path, *arguments, **keywords):
        if Path(path) == stage:
            raise OSError("stage is locked")
        return real_rmtree(path, *arguments, **keywords)

    monkeypatch.setattr(backend_module.shutil, "rmtree", failing_rmtree)
    status, body = request(port, "POST", "/api/release", code="123456", body={"id": version})
    assert status == 500
    assert body["ok"] is False
    assert version in backend.candidates
    assert backend.candidates.pinned(version) is False
    assert stage.is_dir()

    monkeypatch.setattr(backend_module.shutil, "rmtree", real_rmtree)
    status, body = request(port, "POST", "/api/release", code="123456", body={"id": version})
    assert status == 200
    assert version not in backend.candidates
    assert not stage.exists()


def test_release_clears_author_preview_and_proposal_ownership(workshop):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    backend._author_preview = version
    backend._proposal = {"candidate_id": version}

    status, _ = request(port, "POST", "/api/release", code="123456", body={"id": version})
    assert status == 200
    assert backend._author_preview is None
    assert backend._proposal is None


def test_build_without_publish_runs_only_the_trial(workshop):
    _, _, fake_cli, port = workshop
    version_id = freeze_candidate(port)
    status, body = request(
        port, "POST", "/api/build", code="123456", body={"version": version_id, "publish": False}
    )
    assert status == 200
    assert body == {"receipt": RECEIPT}
    calls = [call[0] for call in fake_cli.calls]
    assert calls[-2:] == ["build", "stage_receipt"]
    assert "publish" not in calls
    status, _ = request(port, "GET", "/api/bundle?version=" + version_id, code="123456")
    assert status == 409

    status, body = request(port, "POST", "/api/build", code="123456", body={"version": version_id})
    assert status == 200
    assert body == {"receipt": RECEIPT}
    assert "publish" in [call[0] for call in fake_cli.calls]
    status, _ = request(port, "GET", "/api/bundle?version=" + version_id, code="123456")
    assert status == 200

    status, _ = request(
        port, "POST", "/api/build", code="123456", body={"version": version_id, "publish": "no"}
    )
    assert status == 400


def test_local_release_returns_the_six_file_zip_and_caches_it(workshop):
    _, _, cli, port = workshop
    version = freeze_candidate(port)
    status, body = request(
        port, "POST", "/api/local-release", code="123456", body={"version": version}
    )
    assert status == 200
    assert body["ok"] is True
    assert body["tag"] == "local-0.3.0-local." + "3" * 8
    assert body["build_id"] == "3" * 32
    payload = base64.b64decode(body["zip_b64"])
    assert body["bytes"] == len(payload)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert sorted(archive.namelist()) == sorted(backend_module.RELEASE_FILES)
        manifest = archive.read("manifest.json")
    assert body["manifest_sha256"] == hashlib.sha256(manifest).hexdigest()

    calls = [call[0] for call in cli.calls]
    assert calls.count("build") == 1
    assert calls.count("build_bw16") == 1
    assert calls.count("local_release") == 1

    status, again = request(
        port, "POST", "/api/local-release", code="123456", body={"version": version}
    )
    assert status == 200 and again == body
    assert [call[0] for call in cli.calls].count("local_release") == 1


def test_local_release_refuses_unknown_versions_and_a_missing_image(workshop):
    backend, _, _, port = workshop
    status, body = request(
        port, "POST", "/api/local-release", code="123456", body={"version": "f" * 32}
    )
    assert status == 404
    assert body["ok"] is False
    status, _ = request(
        port, "POST", "/api/local-release", code="123456", body={"version": "nope"}
    )
    assert status == 400
    backend.image = None
    status, _ = request(
        port, "POST", "/api/local-release", code="123456", body={"version": "f" * 32}
    )
    assert status == 409


def test_build_and_bundle_reject_unknown_versions(workshop):
    _, _, _, port = workshop
    unknown = "f" * 32
    status, _ = request(port, "POST", "/api/build", code="123456", body={"version": unknown})
    assert status == 404
    status, _ = request(port, "GET", "/api/bundle?version=" + unknown, code="123456")
    # Not a frozen version here, so it is delegated to the archive helper,
    # which reports that the id is not in the version store.
    assert status == 502
    status, _ = request(port, "POST", "/api/build", code="123456", body={"version": "nope"})
    assert status == 400


def test_preview_websocket_requires_the_header_code(workshop):
    _, _, _, port = workshop
    _, frozen = request(port, "POST", "/api/freeze", code="123456")
    version = frozen["version"]["id"]
    for headers in (None, {"x-crabit-code": "000000"}):
        connection, status, _ = websocket_handshake(
            port, "/preview?version=" + version, headers=headers
        )
        connection.close()
        assert status == 403


def test_preview_websocket_refuses_a_query_code(workshop):
    _, _, _, port = workshop
    _, frozen = request(port, "POST", "/api/freeze", code="123456")
    version = frozen["version"]["id"]
    connection, status, _ = websocket_handshake(
        port,
        f"/preview?version={version}&code=123456",
        headers={"x-crabit-code": "123456"},
    )
    connection.close()
    assert status == 400


def test_wrong_codes_are_rate_limited_and_recover(workshop, monkeypatch):
    _, _, _, port = workshop
    monkeypatch.setattr(backend_module, "MAX_CODE_FAILURES", 3)
    monkeypatch.setattr(backend_module, "CODE_LOCKOUT_SECONDS", 0.4)
    statuses = [
        request(port, "GET", "/api/health", code="000000")[0] for _ in range(4)
    ]
    assert statuses == [403, 403, 429, 429]
    # The right code does not bypass an active lockout.
    assert request(port, "GET", "/api/health", code="123456")[0] == 429
    time.sleep(0.5)
    assert request(port, "GET", "/api/health", code="123456")[0] == 200


def test_a_successful_code_clears_earlier_failures(workshop, monkeypatch):
    _, _, _, port = workshop
    monkeypatch.setattr(backend_module, "MAX_CODE_FAILURES", 3)
    assert request(port, "GET", "/api/health", code="000000")[0] == 403
    assert request(port, "GET", "/api/health", code="000000")[0] == 403
    assert request(port, "GET", "/api/health", code="123456")[0] == 200
    assert request(port, "GET", "/api/health", code="000000")[0] == 403


def test_preview_websocket_serves_1024_byte_frames_and_acks(workshop):
    backend, _, _, port = workshop
    _, frozen = request(port, "POST", "/api/freeze", code="123456")
    version = frozen["version"]["id"]
    connection, status, headers = websocket_handshake(
        port,
        f"/preview?version={version}",
        headers={"x-crabit-code": "123456"},
    )
    try:
        assert status == 101
        assert headers["sec-websocket-accept"] == expected_accept(headers["key"])
        opcode, first = websocket_read(connection)
        assert opcode == 0x2
        assert len(first) == 1024
        websocket_send_text(connection, "key:1:OK")
        acked = False
        frames = 1
        deadline = time.time() + 8.0
        while not acked and time.time() < deadline:
            opcode, payload = websocket_read(connection)
            if opcode == 0x2:
                assert len(payload) == 1024
                frames += 1
            elif opcode == 0x1:
                assert payload.decode("ascii") == "ack:1"
                acked = True
        assert acked
        assert frames >= 2
    finally:
        connection.close()
    wait_for_preview_release(backend)


def test_two_previews_share_one_candidate_with_independent_input(workshop):
    backend, _, _, port = workshop
    _, frozen = request(port, "POST", "/api/freeze", code="123456")
    version = frozen["version"]["id"]
    path = f"/preview?version={version}"
    headers = {"x-crabit-code": "123456"}
    first, first_status, _ = websocket_handshake(port, path, headers=headers)
    second, second_status, _ = websocket_handshake(port, path, headers=headers)
    try:
        assert first_status == 101
        assert second_status == 101
        first_frame = websocket_read(first)[1]
        second_frame = websocket_read(second)[1]
        assert len(first_frame) == 1024
        assert len(second_frame) == 1024
        assert first_frame[:4] != second_frame[:4]

        websocket_send_text(first, "key:11:OK")
        assert read_preview_ack(first) == "11"
        websocket_send_text(second, "key:22:DOWN")
        assert read_preview_ack(second) == "22"

        first.close()
        wait_for_preview_count(backend, 1)
        websocket_send_text(second, "key:23:OK")
        assert read_preview_ack(second) == "23"
    finally:
        first.close()
        second.close()
    wait_for_preview_release(backend)


def test_preview_capacity_is_bounded_and_reusable(workshop, monkeypatch):
    backend, _, _, port = workshop
    monkeypatch.setattr(backend_module, "MAX_PREVIEW_CLIENTS", 2)
    _, frozen = request(port, "POST", "/api/freeze", code="123456")
    version = frozen["version"]["id"]
    path = f"/preview?version={version}"
    headers = {"x-crabit-code": "123456"}
    first, first_status, _ = websocket_handshake(port, path, headers=headers)
    second, second_status, _ = websocket_handshake(port, path, headers=headers)
    replacement = None
    try:
        assert first_status == 101
        assert second_status == 101
        assert websocket_read(first)[0] == 0x2
        assert websocket_read(second)[0] == 0x2

        refused, refused_status, _ = websocket_handshake(port, path, headers=headers)
        refused.close()
        assert refused_status == 503

        first.close()
        wait_for_preview_count(backend, 1)
        replacement, replacement_status, _ = websocket_handshake(
            port, path, headers=headers
        )
        assert replacement_status == 101
        assert websocket_read(replacement)[0] == 0x2
    finally:
        first.close()
        second.close()
        if replacement is not None:
            replacement.close()
    wait_for_preview_release(backend)


def test_non_private_clients_are_refused(workshop, monkeypatch):
    _, _, _, port = workshop
    monkeypatch.setattr(backend_module, "allowed_client", lambda address: False)
    status, body = request(port, "GET", "/api/health")
    assert status == 403
    assert body == {"ok": False, "error": "forbidden"}


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "10.2.3.4",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.20",
        "169.254.10.10",
        "100.64.0.1",
        "100.127.255.254",
        "fd00::1",
        "fd7a:115c:a1e0::1",
        "fe80::1%eth0",
    ],
)
def test_private_client_addresses_are_allowed(address):
    assert backend_module.allowed_client((address, 5000))


@pytest.mark.parametrize(
    "address",
    [
        "8.8.8.8",
        "1.1.1.1",
        "172.32.0.1",
        "100.128.0.1",
        "192.0.2.1",
        "2001:db8::1",
        "2606:4700:4700::1111",
        "",
        "not-an-address",
    ],
)
def test_non_private_client_addresses_are_refused(address):
    assert not backend_module.allowed_client((address, 5000))
    assert not backend_module.allowed_client([])


def test_https_scheme_is_advertised(workshop):
    backend, _, _, port = workshop
    backend.scheme = "https"
    assert backend.start_line(port)["api"].startswith("https://")


def test_cli_rejects_codes_that_cannot_travel_in_a_header(capsys):
    for code in ("a b", "密码"):
        with pytest.raises(SystemExit):
            backend_module.main(["serve", "--draft", ".", "--pair-code", code])
        assert "printable ASCII" in capsys.readouterr().err


def test_cli_requires_a_matched_tls_pair(tmp_path, capsys):
    with pytest.raises(SystemExit):
        backend_module.main(
            ["serve", "--draft", ".", "--tls-cert", str(tmp_path / "cert.pem")]
        )
    assert "used together" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        backend_module.main(
            [
                "serve",
                "--draft",
                ".",
                "--tls-cert",
                str(tmp_path / "cert.pem"),
                "--tls-key",
                str(tmp_path / "key.pem"),
            ]
        )
    assert "TLS file not found" in capsys.readouterr().err


def test_lan_mode_requires_one_private_host_and_an_image(capsys):
    cases = (
        (
            ["serve", "--lan", "--draft", ".", "--image", IMAGE],
            "loopback",
        ),
        (
            ["serve", "--lan", "--host", "0.0.0.0", "--draft", ".", "--image", IMAGE],
            "explicit private",
        ),
        (
            ["serve", "--lan", "--host", "8.8.8.8", "--draft", ".", "--image", IMAGE],
            "private LAN address",
        ),
        (
            ["serve", "--lan", "--host", "192.168.1.20", "--draft", "."],
            "needs --image",
        ),
    )
    for argv, expected in cases:
        with pytest.raises(SystemExit):
            backend_module.main(argv)
        assert expected in capsys.readouterr().err


def _patch_lan_main(monkeypatch, *, session, server=None, start=None):
    created = {"sessions": 0}

    def session_factory(workspace, host=None, **kwargs):
        created["sessions"] += 1
        created["workspace"] = workspace
        created["host"] = host
        created["session_kwargs"] = dict(kwargs)
        return session

    monkeypatch.setattr(backend_module.opencode_local, "Session", session_factory)
    monkeypatch.setattr(
        backend_module.opencode_local, "validate_draft", lambda draft, repo: draft
    )
    monkeypatch.setattr(backend_module.signal, "signal", lambda *args, **kwargs: None)
    original_init = backend_module.WorkshopBackend.__init__

    def capture_backend(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        created["backend"] = self

    monkeypatch.setattr(backend_module.WorkshopBackend, "__init__", capture_backend)
    if start is not None:
        monkeypatch.setattr(backend_module.WorkshopBackend, "start", start)
    if server is not None:
        def make_server(self, host=None, port=None):
            created["bind_host"] = host
            created["bind_port"] = port
            return server

        monkeypatch.setattr(
            backend_module.WorkshopBackend,
            "make_server",
            make_server,
        )
    return created


def test_lan_main_starts_no_container_and_cleans_up(monkeypatch, capsys):
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=None, server=server)
    status = backend_module.main(
        [
            "serve",
            "--lan",
            "--host",
            "192.168.1.20",
            "--port",
            "8770",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            LAN_TOKEN,
        ]
    )
    assert status == 0
    assert created["sessions"] == 0
    assert created["backend"].session is None
    assert created["bind_host"] == "192.168.1.20"
    assert created["bind_port"] == 8770
    assert created["backend"].code == LAN_TOKEN
    assert created["backend"]._print_code is False
    assert server.served is True
    assert server.closed is True
    captured = capsys.readouterr()
    assert LAN_TOKEN not in captured.out
    assert LAN_TOKEN not in captured.err
    line = json.loads(captured.out.strip().splitlines()[-1])
    assert line["app"] == "crabit-workshop"
    assert line["api"] == "http://192.168.1.20:8770/"
    assert line["mode"] == "lan"
    assert line["authoring"] is False
    assert line["code"] == "***"
    assert line["features"] == ["preview", "freeze", "local-release"]
    assert "opencode" not in line


@pytest.mark.parametrize("author_web", [False, True])
def test_lan_authoring_opt_in_starts_the_scoped_session_lazily_and_cleans_up(
    monkeypatch, capsys, author_web,
):
    session = FakeSession()
    chat = FakeOpenCodeHttp()
    monkeypatch.setattr(backend_module.opencode_local, "http_json", chat)
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=session, server=server)
    server.on_serve = lambda: created["backend"].chat_start()
    status = backend_module.main(
        [
            "serve",
            "--lan",
            "--authoring",
            *(["--author-web"] if author_web else []),
            "--host",
            "192.168.1.20",
            "--port",
            "8770",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            LAN_TOKEN,
        ]
    )
    assert status == 0
    assert created["sessions"] == 1
    assert created["host"] == "127.0.0.1"
    assert created["session_kwargs"]["tools"] is False
    assert callable(created["session_kwargs"]["proposal"])
    assert created["backend"].lan_authoring is True
    assert created["backend"].session is None
    assert session.started == 1
    assert session.closed is True
    assert [call for call in chat.calls if call[0] == "POST"]
    assert server.closed is True
    captured = capsys.readouterr()
    assert LAN_TOKEN not in captured.out
    assert LAN_TOKEN not in captured.err
    line = json.loads(captured.out.strip().splitlines()[-1])
    assert line["mode"] == "lan"
    assert line["authoring"] is True
    assert line["code"] == "***"
    assert line["features"] == [
        *backend_module.LAN_AUTHORING_FEATURES,
        *(["author-web"] if author_web else []),
    ]
    assert "opencode" not in line


def test_authoring_opt_in_refuses_a_tls_backend_origin(capsys):
    with pytest.raises(SystemExit):
        backend_module.main(
            [
                "serve",
                "--lan",
                "--authoring",
                "--host",
                "192.168.1.20",
                "--draft",
                ".",
                "--image",
                IMAGE,
                "--tls-cert",
                "cert.pem",
                "--tls-key",
                "key.pem",
            ]
        )
    assert "does not support a direct TLS backend" in capsys.readouterr().err


def test_authoring_opt_in_is_rejected_outside_lan_mode(capsys):
    with pytest.raises(SystemExit):
        backend_module.main(
            [
                "serve",
                "--authoring",
                "--host",
                "127.0.0.1",
                "--draft",
                ".",
                "--image",
                IMAGE,
            ]
        )
    assert "--authoring is only available with --lan" in capsys.readouterr().err


def test_default_main_still_uses_the_advertised_session_host(monkeypatch, capsys):
    session = FakeSession()
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=session, server=server)
    monkeypatch.setattr(backend_module, "advertised_host", lambda host: "192.168.1.20")
    status = backend_module.main(
        [
            "serve",
            "--host",
            "0.0.0.0",
            "--port",
            "8770",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            "123456",
        ]
    )
    assert status == 0
    assert created["sessions"] == 1
    assert created["host"] == "192.168.1.20"
    assert created["bind_host"] == "0.0.0.0"
    assert session.closed is True
    assert server.closed is True
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["app"] == "crabit-workshop"
    assert line["mode"] == "dev"
    assert line["authoring"] is True
    assert line["code"] == "123456"
    assert line["opencode"]["url"] == session.url


def test_lan_main_reads_the_pair_code_from_stdin_without_printing_it(
    monkeypatch, capsys
):
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=None, server=server)
    monkeypatch.setattr(
        backend_module.sys,
        "stdin",
        io.StringIO(json.dumps({"pair_code": LAN_TOKEN}) + "\n"),
    )
    status = backend_module.main(
        [
            "serve",
            "--lan",
            "--host",
            "192.168.1.20",
            "--port",
            "8770",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code-stdin",
        ]
    )
    assert status == 0
    assert created["sessions"] == 0
    assert created["backend"].code == LAN_TOKEN
    assert created["backend"]._print_code is False
    captured = capsys.readouterr()
    assert LAN_TOKEN not in captured.out
    assert LAN_TOKEN not in captured.err
    line = json.loads(captured.out.strip().splitlines()[-1])
    assert line["app"] == "crabit-workshop"
    assert line["code"] == "***"


def test_lan_main_generates_a_strong_hidden_pair_code(monkeypatch, capsys):
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=None, server=server)
    status = backend_module.main(
        [
            "serve",
            "--lan",
            "--host",
            "192.168.1.20",
            "--port",
            "8770",
            "--draft",
            ".",
            "--image",
            IMAGE,
        ]
    )
    assert status == 0
    assert created["sessions"] == 0
    code = created["backend"].code
    assert len(code) >= 43
    assert code.isprintable()
    assert created["backend"]._print_code is False
    captured = capsys.readouterr()
    assert code not in captured.out
    assert code not in captured.err
    line = json.loads(captured.out.strip().splitlines()[-1])
    assert line["code"] == "***"


def test_lan_refuses_a_short_pair_code_without_echoing_it(capsys):
    with pytest.raises(SystemExit):
        backend_module.main(
            [
                "serve",
                "--lan",
                "--host",
                "192.168.1.20",
                "--draft",
                ".",
                "--image",
                IMAGE,
                "--pair-code",
                "123456",
            ]
        )
    error = capsys.readouterr().err
    assert "16-64 printable ASCII" in error
    assert "123456" not in error


def test_pair_code_flag_and_stdin_are_exclusive(capsys):
    with pytest.raises(SystemExit):
        backend_module.main(
            [
                "serve",
                "--lan",
                "--host",
                "192.168.1.20",
                "--draft",
                ".",
                "--image",
                IMAGE,
                "--pair-code",
                LAN_TOKEN,
                "--pair-code-stdin",
            ]
        )
    error = capsys.readouterr().err
    assert "cannot be used together" in error
    assert LAN_TOKEN not in error


def test_read_pair_code_stdin_is_bounded_and_structured():
    assert (
        backend_module.read_pair_code_stdin(
            io.StringIO(json.dumps({"pair_code": LAN_TOKEN}) + "\n")
        )
        == LAN_TOKEN
    )
    invalid = (
        "",
        "not json\n",
        "{}\n",
        '{"pair_code":1}\n',
        '{"pair_code":"' + LAN_TOKEN + '","extra":1}\n',
        "x" * (backend_module.PAIR_CODE_STDIN_LIMIT + 1) + "\n",
    )
    for text in invalid:
        with pytest.raises(ValueError) as raised:
            backend_module.read_pair_code_stdin(io.StringIO(text))
        assert LAN_TOKEN not in str(raised.value)


def test_stdin_shutdown_accepts_one_command_or_eof():
    shutdown = threading.Event()
    backend_module.watch_shutdown_stdin(io.StringIO('{"command":"shutdown"}\n'), shutdown)
    assert shutdown.is_set()

    shutdown = threading.Event()
    backend_module.watch_shutdown_stdin(io.StringIO(""), shutdown)
    assert shutdown.is_set()

    shutdown = threading.Event()
    backend_module.watch_shutdown_stdin(io.StringIO('{"command":"status"}\n'), shutdown)
    assert shutdown.is_set()

    shutdown = threading.Event()
    backend_module.watch_shutdown_stdin(
        io.StringIO('{"command":"shutdown"} trailing\nmore\n'),
        shutdown,
    )
    assert shutdown.is_set()


def test_stdin_shutdown_event_stops_the_serving_thread():
    shutdown = threading.Event()
    server = _FakeServer()
    waiter = threading.Thread(
        target=backend_module._shutdown_when_requested,
        args=(shutdown, server),
        daemon=True,
    )
    waiter.start()
    assert waiter.is_alive()
    shutdown.set()
    waiter.join(5)
    assert not waiter.is_alive()
    assert server.shutdown_called


def test_stdin_shutdown_command_is_bounded_and_structured():
    shutdown = threading.Event()
    backend_module.watch_shutdown_stdin(
        io.StringIO("x" * (backend_module.CONTROL_STDIN_LIMIT + 1)),
        shutdown,
    )
    assert shutdown.is_set()


def test_lan_advertise_must_equal_the_bind_address(tmp_path, capsys):
    with pytest.raises(SystemExit):
        backend_module.main(
            [
                "serve",
                "--lan",
                "--host",
                "192.168.1.20",
                "--advertise",
                "192.168.1.21",
                "--draft",
                ".",
                "--image",
                IMAGE,
            ]
        )
    assert "must equal --host" in capsys.readouterr().err

    with pytest.raises(SystemExit):
        backend_module.main(
            [
                "serve",
                "--lan",
                "--host",
                "192.168.1.20",
                "--advertise",
                "8.8.8.8",
                "--draft",
                ".",
                "--image",
                IMAGE,
            ]
        )
    assert "private LAN address" in capsys.readouterr().err

    with pytest.raises(ValueError):
        backend_module.WorkshopBackend(
            draft=tmp_path,
            host="192.168.1.20",
            port=0,
            code=LAN_TOKEN,
            image=IMAGE,
            session=None,
            advertise="192.168.1.21",
            lan_mode=True,
        )
    backend = backend_module.WorkshopBackend(
        draft=tmp_path,
        host="192.168.1.20",
        port=0,
        code=LAN_TOKEN,
        image=IMAGE,
        session=None,
        advertise="192.168.1.20",
        lan_mode=True,
    )
    assert backend.advertise == "192.168.1.20"


def test_lan_make_server_cannot_be_redirected_or_widened(tmp_path, monkeypatch):
    backend = backend_module.WorkshopBackend(
        draft=tmp_path,
        host="192.168.1.20",
        port=0,
        code=LAN_TOKEN,
        image=IMAGE,
        session=None,
        lan_mode=True,
    )
    monkeypatch.setattr(backend_module, "_Server", _BoundServer)
    assert backend.make_server(None, 0).server_address[0] == "192.168.1.20"
    assert backend.make_server("192.168.1.20", 0).server_address[0] == "192.168.1.20"
    for host in ("0.0.0.0", "127.0.0.1", "192.168.1.21", "8.8.8.8"):
        with pytest.raises(ValueError):
            backend.make_server(host, 0)


def test_dev_make_server_still_honours_the_host_override(tmp_path, monkeypatch):
    backend = backend_module.WorkshopBackend(
        draft=tmp_path,
        host="127.0.0.1",
        port=0,
        code="123456",
        image=IMAGE,
        session=FakeSession(),
    )
    monkeypatch.setattr(backend_module, "_Server", _BoundServer)
    assert backend.make_server("0.0.0.0", 0).server_address == ("0.0.0.0", 0)


def test_a_lan_bind_failure_starts_no_container(monkeypatch, capsys):
    created = _patch_lan_main(monkeypatch, session=None)
    monkeypatch.setattr(
        backend_module.WorkshopBackend,
        "make_server",
        lambda self, host=None, port=None: (_ for _ in ()).throw(
            OSError("cannot bind the chosen address")
        ),
    )
    status = backend_module.main(
        [
            "serve",
            "--lan",
            "--host",
            "192.168.1.20",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            LAN_TOKEN,
        ]
    )
    assert status == 1
    assert created["sessions"] == 0
    assert created["backend"].session is None
    captured = capsys.readouterr()
    assert LAN_TOKEN not in captured.out
    assert LAN_TOKEN not in captured.err
    emitted = json.loads(captured.out.strip().splitlines()[-1])
    assert emitted["ok"] is False
    assert "cannot bind" in emitted["error"]


def test_a_dev_bind_failure_still_closes_the_session(monkeypatch, capsys):
    session = FakeSession()
    created = _patch_lan_main(monkeypatch, session=session)
    monkeypatch.setattr(
        backend_module.WorkshopBackend,
        "make_server",
        lambda self, host=None, port=None: (_ for _ in ()).throw(
            OSError("cannot bind the chosen address")
        ),
    )
    status = backend_module.main(
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            "123456",
        ]
    )
    assert status == 1
    assert created["sessions"] == 1
    assert session.closed is True
    captured = capsys.readouterr()
    emitted = json.loads(captured.out.strip().splitlines()[-1])
    assert emitted["ok"] is False
    assert "cannot bind" in emitted["error"]


def test_a_dev_start_failure_still_closes_the_session(monkeypatch, capsys):
    session = FakeSession()
    created = _patch_lan_main(monkeypatch, session=session)

    def fail_start(self):
        raise runner.RunnerError("docker is unavailable")

    monkeypatch.setattr(backend_module.WorkshopBackend, "start", fail_start)
    status = backend_module.main(
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            "123456",
        ]
    )
    assert status == 1
    assert created["sessions"] == 1
    assert session.closed is True
    captured = capsys.readouterr()
    emitted = json.loads(captured.out.strip().splitlines()[-1])
    assert emitted["ok"] is False
    assert "docker is unavailable" in emitted["error"]


def test_main_exit_waits_for_active_work_before_releasing_the_session(monkeypatch, capsys):
    session = FakeSession()
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=session, server=server)

    def on_serve():
        backend = created["backend"]
        with backend._lifecycle_lock:
            backend._active_operations = 1

        def finish():
            while not backend._quiescing:
                time.sleep(0.01)
            with backend._lifecycle_lock:
                backend._active_operations = 0

        threading.Thread(target=finish, daemon=True).start()

    server.on_serve = on_serve
    status = backend_module.main(
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            "123456",
        ]
    )
    assert status == 0
    assert session.closed is True
    assert created["backend"]._active_operations == 0
    assert "cleanup failed" not in capsys.readouterr().err


def test_main_retries_a_failed_final_cleanup_with_close(monkeypatch, capsys):
    session = FakeSession()
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=session, server=server)

    def explode(*arguments, **keywords):
        raise RuntimeError("final cleanup failed")

    monkeypatch.setattr(backend_module.WorkshopBackend, "close_for_exit", explode)
    status = backend_module.main(
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--draft",
            ".",
            "--image",
            IMAGE,
            "--pair-code",
            "123456",
        ]
    )

    assert status == 0
    assert session.closed is True
    assert created["backend"]._closed is True
    assert "cleanup failed" not in capsys.readouterr().err


def test_main_exit_reports_work_that_outlives_the_final_deadline(
    monkeypatch, capsys
):
    session = FakeSession()
    server = _FakeServer()
    created = _patch_lan_main(monkeypatch, session=session, server=server)
    monkeypatch.setattr(backend_module, "FINAL_SHUTDOWN_TIMEOUT", 0.02)

    def on_serve():
        with created["backend"]._lifecycle_lock:
            created["backend"]._active_operations = 1

    server.on_serve = on_serve
    try:
        status = backend_module.main(
            [
                "serve",
                "--host",
                "127.0.0.1",
                "--draft",
                ".",
                "--image",
                IMAGE,
                "--pair-code",
                "123456",
            ]
        )
        assert status == 0
        assert session.closed is False
        assert created["backend"]._closed is False
        error = capsys.readouterr().err
        assert "cleanup failed" in error
        assert "Still active: request" in error
    finally:
        with created["backend"]._lifecycle_lock:
            created["backend"]._active_operations = 0
        created["backend"].cancel_shutdown()
        created["backend"].close()


def test_tls_serves_the_same_routes(workshop, tmp_path):
    import http.client
    import shutil
    import ssl
    import subprocess

    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed")
    backend, _, _, _ = workshop
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-sha256",
            "-days",
            "1",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    server = backend.make_server("127.0.0.1", 0)
    context = backend_module.tls_context(cert, key)
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_context.check_hostname = False
    client_context.verify_mode = ssl.CERT_NONE
    try:
        connection = http.client.HTTPSConnection(
            "127.0.0.1",
            server.server_address[1],
            timeout=10,
            context=client_context,
        )
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            body = json.loads(response.read())
        finally:
            connection.close()
        assert response.status == 200
        assert body == {
            "ok": True,
            "app": backend_module.APP_NAME,
            "version": 1,
            "mode": "dev",
            "authoring": True,
            "features": [
                "preview",
                "freeze",
                "versions",
                "build",
                "local-release",
                "bundle",
                "open",
                "release",
                "authoring",
            ],
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_hide_code_keeps_secrets_out_of_logs(workshop):
    backend, fake_session, _, port = workshop
    backend._print_code = False
    line = json.dumps(backend.start_line(port))
    parsed = json.loads(line)
    assert parsed["code"] == "***"
    assert parsed["opencode"]["pair_url"] is None
    assert "123456" not in line
    assert fake_session.pair_url not in line


def test_the_opencode_password_never_appears_in_output(workshop, capsys):
    backend, fake_session, _, port = workshop
    request(port, "GET", "/api/session", code="123456")
    request(port, "POST", "/api/freeze", code="123456")
    line = json.dumps(backend.start_line(port))
    captured = capsys.readouterr()
    for text in (line, captured.out, captured.err):
        assert fake_session.password not in text
        assert "OPENCODE_PASSWORD" not in text
    assert fake_session.password not in backend.redact("boom " + fake_session.password)
    assert set(json.loads(line)) == {
        "ok",
        "app",
        "api",
        "code",
        "mode",
        "authoring",
        "features",
        "opencode",
        "version",
    }
    assert line.count("password") == 0
    assert json.loads(line)["code"] == "123456"


def test_new_routes_never_leak_the_password(workshop, capsys):
    backend, fake_session, fake_cli, port = workshop
    bodies = []
    status, body = request(port, "POST", "/api/pair", code="123456")
    assert status == 200
    bodies.append(body)
    opened = open_candidate(port)
    bodies.append({"version": opened})
    status, body = request(port, "GET", "/api/bundle?version=" + opened["id"], code="123456")
    assert status == 200
    bodies.append(body)
    status, body = request(port, "POST", "/api/release", code="123456", body={"id": opened["id"]})
    assert status == 200
    bodies.append(body)

    fake_session.pair_error = runner.RunnerError("denied " + fake_session.password)
    status, body = request(port, "POST", "/api/pair", code="123456")
    assert status == 503
    bodies.append(body)
    fake_cli.restore_failure = backend_module.CliError("restore " + fake_session.password)
    status, body = request(port, "POST", "/api/open", code="123456", body={"version": RECORD["id"]})
    assert status == 502
    bodies.append(body)

    serialized = json.dumps(bodies)
    assert fake_session.password not in serialized
    captured = capsys.readouterr()
    assert fake_session.password not in captured.out
    assert fake_session.password not in captured.err
    assert fake_session.password not in json.dumps(backend.start_line(port))


def test_session_layout_accepts_a_project_directory(tmp_path):
    session = tmp_path / "session-layout"
    project = session / "project"
    project.mkdir(parents=True)
    (session / "stage.json").write_text("{}", encoding="utf-8")
    assert backend_module.session_layout(session) == (session, session)
    assert backend_module.session_layout(project) == (session, session)
    flat = tmp_path / "flat-draft"
    flat.mkdir()
    assert backend_module.session_layout(flat) == (flat, tmp_path)


def test_start_line_uses_the_advertised_address():
    backend = backend_module.WorkshopBackend(
        draft=Path("/tmp/session"),
        host="0.0.0.0",
        port=8770,
        code="123456",
        image=IMAGE,
        advertise="192.168.1.20",
    )
    backend.opencode = {"url": "http://192.168.1.20:4096/", "pair_url": "p", "port": 4096}
    line = backend.start_line()
    assert line["app"] == "crabit-workshop"
    assert line["api"] == "http://192.168.1.20:8770/"
    assert line["opencode"] == {"url": "http://192.168.1.20:4096/", "pair_url": "p"}


def test_preview_event_matches_the_bridge_protocol():
    assert backend_module.preview_event("UP") == ("UP", None)
    assert backend_module.preview_event("key:12:OK_LONG") == ("OK_LONG", 12)
    for invalid in ("key:0:OK", "key:1:TICK", "TICK", "UP\n", "DOWN ", "x"):
        assert backend_module.preview_event(invalid) is None


def test_opencode_local_host_default_and_override(tmp_path):
    draft = tmp_path / "draft"
    draft.mkdir()
    password_file = tmp_path / "password.env"
    default = runner.build_run_command(
        draft.resolve(),
        name="workshop-test",
        host_port=0,
        password_file=password_file,
        repo_root=REPO_ROOT,
        user="1000:1000",
    )
    assert "127.0.0.1:0:4096" in default
    lan = runner.build_run_command(
        draft.resolve(),
        name="workshop-test",
        host_port=0,
        host="192.168.1.20",
        password_file=password_file,
        repo_root=REPO_ROOT,
        user="1000:1000",
    )
    assert "192.168.1.20:0:4096" in lan
    assert runner.url_host("fe80::1") == "[fe80::1]"
    with mock.patch.object(runner, "container_user", return_value="1000:1000"):
        session = runner.Session(
            draft.resolve(),
            docker=lambda *arguments, **keywords: None,
            http=lambda *arguments, **keywords: (0, None),
            runtime=tmp_path,
            host="192.168.1.20",
        )
    assert session.host == "192.168.1.20"


# -- WebSocket test client -------------------------------------------------


def websocket_handshake(port, path, headers=None, timeout=10.0):
    key = base64.b64encode(b"0123456789abcdef").decode("ascii")
    connection = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    extra = "".join(f"{name}: {value}\r\n" for name, value in (headers or {}).items())
    request_text = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"{extra}"
        "\r\n"
    )
    connection.sendall(request_text.encode("ascii"))
    header = b""
    while b"\r\n\r\n" not in header:
        chunk = connection.recv(1)
        if not chunk:
            break
        header += chunk
    lines = header.decode("latin-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    fields = {}
    for line in lines[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            fields[name.strip().lower()] = value.strip()
    fields["key"] = key
    return connection, status, fields


def expected_accept(key):
    digest = hashlib.sha1((key + backend_module.WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def read_exactly(connection, size):
    data = b""
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise EOFError("socket closed")
        data += chunk
    return data


def websocket_read(connection):
    first = read_exactly(connection, 2)
    opcode = first[0] & 0x0F
    length = first[1] & 0x7F
    assert first[1] & 0x80 == 0, "server frames must not be masked"
    if length == 126:
        length = int.from_bytes(read_exactly(connection, 2), "big")
    elif length == 127:
        length = int.from_bytes(read_exactly(connection, 8), "big")
    return opcode, read_exactly(connection, length)


def websocket_send_text(connection, text):
    payload = text.encode("utf-8")
    mask = b"\x01\x02\x03\x04"
    header = bytearray([0x81])
    if len(payload) < 126:
        header.append(0x80 | len(payload))
    else:
        header.append(0x80 | 126)
        header += len(payload).to_bytes(2, "big")
    masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
    connection.sendall(bytes(header) + mask + masked)


def wait_for_preview_release(backend, timeout=5.0):
    deadline = time.time() + timeout
    while backend.preview_count() and time.time() < deadline:
        time.sleep(0.05)
    assert backend.preview_count() == 0, "preview session was not released"


def wait_for_preview_count(backend, count, timeout=5.0):
    deadline = time.time() + timeout
    while backend.preview_count() > count and time.time() < deadline:
        time.sleep(0.05)
    assert backend.preview_count() <= count, "preview session was not released"


def read_preview_ack(connection, timeout=8.0):
    connection.settimeout(timeout)
    deadline = time.time() + timeout
    while time.time() < deadline:
        opcode, payload = websocket_read(connection)
        if opcode == 0x1:
            text = payload.decode("ascii")
            if text.startswith("ack:"):
                return text.split(":", 1)[1]
    raise AssertionError("preview did not acknowledge the key event")


def assert_preview_connection_closed(connection, timeout=3.0):
    connection.settimeout(timeout)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            chunk = connection.recv(4096)
        except socket.timeout:
            raise AssertionError("preview connection stayed open") from None
        except OSError:
            return
        if not chunk:
            return
    raise AssertionError("preview connection stayed open")


def test_cli_failure_keeps_compiler_error_and_persistent_diagnostic(monkeypatch, tmp_path):
    completed = mock.Mock(
        returncode=1,
        stdout=b"",
        stderr=b'app.h:9: error: missing_api\n9 | password = "private-value";\n'
        b'BW16 split build failed; inspect /work/gone/compile.log\n',
    )
    monkeypatch.setattr(backend_module.subprocess, "run", lambda *a, **k: completed)
    cli = backend_module.WorkshopCli(REPO_ROOT, diagnostics_root=tmp_path)
    with pytest.raises(backend_module.CliError) as caught:
        cli.build_bw16(Path("snapshot"), Path("export"))
    assert "missing_api" in str(caught.value)
    assert "private-value" not in str(caught.value)
    logs = list(tmp_path.glob("failure-*.log"))
    assert len(logs) == 1
    assert "missing_api" in logs[0].read_text(encoding="utf-8")
    assert "private-value" not in logs[0].read_text(encoding="utf-8")


def test_cli_timeout_keeps_partial_diagnostics(monkeypatch, tmp_path):
    def timeout(*args, **kwargs):
        raise backend_module.subprocess.TimeoutExpired(
            "build", 1, output=b"error: partial compiler failure"
        )

    monkeypatch.setattr(backend_module.subprocess, "run", timeout)
    cli = backend_module.WorkshopCli(REPO_ROOT, diagnostics_root=tmp_path)
    with pytest.raises(backend_module.CliError, match="partial compiler failure"):
        cli.build_bw16(Path("snapshot"), Path("export"))
    assert len(list(tmp_path.glob("failure-*.log"))) == 1


def test_cli_linker_cause_and_host_log_survive_mcp_error_limit(tmp_path):
    from workshop_mcp import _bounded_message

    cli = backend_module.WorkshopCli(REPO_ROOT, diagnostics_root=tmp_path)
    error = cli._failure(
        "build",
        "FAILED: crabit_st_a7_update.elf\n"
        + "ld: error: " + ("long command " * 100) + "\n"
        + "ld: region `APP' overflowed by 472 bytes\n"
        + '9 | password = "private-value";',
    )
    log, = tmp_path.glob("failure-*.log")
    message = _bounded_message(error)
    assert message.splitlines()[0] == "ld: region `APP' overflowed by 472 bytes"
    assert str(log) in message
    assert "private-value" not in log.read_text(encoding="utf-8")
    assert "private-value" not in message


def test_cli_failure_survives_unwritable_diagnostics_directory(monkeypatch, tmp_path):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("keep", encoding="utf-8")
    cli = backend_module.WorkshopCli(REPO_ROOT, diagnostics_root=blocked)
    error = cli._failure("build", "app.h:7: error: missing_api")
    assert "missing_api" in str(error)
    assert "could not be saved" in str(error)
    assert blocked.read_text(encoding="utf-8") == "keep"


def test_cli_helpers_never_inherit_the_control_stdin(monkeypatch):
    seen = []
    completed = mock.Mock(returncode=0, stdout=b'{"ok": true}\n', stderr=b"")

    def fake_run(command, **kwargs):
        seen.append(kwargs)
        return completed

    monkeypatch.setattr(backend_module.subprocess, "run", fake_run)
    cli = backend_module.WorkshopCli(REPO_ROOT)
    cli.versions(IMAGE)
    cli.build(Path("snapshot"), Path("export"))
    cli.stage_receipt(Path("stage"), {"ok": True})

    assert seen[0]["stdin"] is backend_module.subprocess.DEVNULL
    assert seen[1]["stdin"] is backend_module.subprocess.DEVNULL
    assert "input" not in seen[0]
    assert "stdin" not in seen[2]
    assert seen[2]["input"] == b'{"ok": true}\n'


def test_close_stops_every_active_preview_before_cleaning_the_stage(workshop):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    path = f"/preview?version={version}"
    headers = {"x-crabit-code": "123456"}
    first, first_status, _ = websocket_handshake(port, path, headers=headers)
    second, second_status, _ = websocket_handshake(port, path, headers=headers)
    try:
        assert first_status == 101
        assert second_status == 101
        assert websocket_read(first)[0] == 0x2
        assert websocket_read(second)[0] == 0x2

        _wait_for_active_operations(backend)
        started = time.monotonic()
        cleanup = backend.close()
        assert cleanup["ok"] is True
        assert time.monotonic() - started < backend_module.PREVIEW_STOP_TIMEOUT + 2.0
        assert backend.preview_count() == 0
        assert backend.candidates == {}
        assert_preview_connection_closed(first)
        assert_preview_connection_closed(second)
    finally:
        first.close()
        second.close()


def test_close_keeps_candidates_when_a_preview_does_not_stop(workshop, monkeypatch, capsys):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    stage = Path(backend.candidates[version]["stage"])
    assert stage.is_dir()
    original_stop = backend.stop_preview
    calls = []

    def flaky_stop(*arguments, **keywords):
        calls.append(True)
        if len(calls) == 1:
            return False
        return original_stop(*arguments, **keywords)

    _wait_for_active_operations(backend)
    monkeypatch.setattr(backend, "stop_preview", flaky_stop)

    cleanup = backend.close()

    assert cleanup["ok"] is False
    assert "preview" in cleanup["active"]
    assert version in backend.candidates
    assert stage.is_dir()
    assert backend._closed is False
    error = capsys.readouterr().err
    assert "preview cleanup timed out" in error
    assert str(stage) not in error
    assert backend.code not in error

    cleanup = backend.close_for_exit(timeout=5.0)
    assert cleanup["ok"] is True
    assert backend._closed is True
    assert backend.candidates == {}
    assert not stage.exists()


def test_stop_preview_is_bounded_when_a_session_stays_open(workshop):
    backend, _, _, _ = workshop
    session = backend.begin_preview()
    try:
        started = time.monotonic()
        assert backend.stop_preview(timeout=0.1) is False
        assert time.monotonic() - started < 2.0
    finally:
        backend.end_preview(session)
    assert backend.stop_preview(timeout=0.1) is True


def test_stop_preview_budget_includes_closing_each_client(workshop):
    backend, _, _, _ = workshop
    session = backend.begin_preview()

    class RecordingCondition:
        def __init__(self):
            self.waits = []

        def __enter__(self):
            return self

        def __exit__(self, *arguments):
            return False

        def wait(self, timeout):
            self.waits.append(timeout)
            return False

        def notify_all(self):
            pass

    def slow_request_stop():
        time.sleep(0.25)

    session.request_stop = slow_request_stop
    original = backend._preview_condition
    condition = RecordingCondition()
    backend._preview_condition = condition
    try:
        assert backend.stop_preview(timeout=0.05) is False
    finally:
        backend._preview_condition = original
        backend.end_preview(session)
    assert condition.waits == []


def test_preview_releases_startup_gate_before_the_first_frame(workshop):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    events = []

    class RecordingWebSocket:
        def send_binary(self, payload):
            assert events == ["released"]
            raise backend_module.PreviewClosed("stop after the first frame")

        def send_text(self, text):
            pass

        def receive(self, timeout):
            raise backend_module.PreviewClosed("closed")

        def close(self):
            pass

    session = backend.begin_preview()
    try:
        backend.serve_preview(
            RecordingWebSocket(),
            backend.candidates[version],
            session,
            started=lambda: events.append("released"),
        )
    finally:
        backend.end_preview(session)
    assert events == ["released"]


def test_preview_cleanup_survives_kill_and_wait_errors(workshop):
    backend, _, _, port = workshop
    version = freeze_candidate(port)

    class FaultyProcess:
        def __init__(self):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(bytes(1024))
            self.stderr = io.BytesIO()

        def poll(self):
            return None

        def wait(self, timeout=None):
            raise backend_module.subprocess.TimeoutExpired("preview", timeout)

        def kill(self):
            raise OSError("kill failed")

    class PreviewWebSocket:
        closed = False

        def send_binary(self, payload):
            pass

        def send_text(self, text):
            pass

        def receive(self, timeout):
            raise backend_module.PreviewClosed("closed")

        def close(self):
            self.closed = True

    process = FaultyProcess()
    websocket = PreviewWebSocket()
    with mock.patch.object(
        backend_module.subprocess, "Popen", return_value=process
    ):
        backend.serve_preview(websocket, backend.candidates[version])
    assert websocket.closed
    assert process.stdin.closed
    assert process.stdout.closed
    assert backend.preview_count() == 0


def test_preview_cleanup_unregisters_when_unpin_raises(workshop, monkeypatch):
    backend, _, _, port = workshop
    version = freeze_candidate(port)

    class Process:
        def __init__(self):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(bytes(1024))
            self.stderr = io.BytesIO()

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    class PreviewWebSocket:
        closed = False

        def send_binary(self, payload):
            raise backend_module.PreviewClosed("stop after the first frame")

        def send_text(self, text):
            pass

        def receive(self, timeout):
            raise backend_module.PreviewClosed("closed")

        def close(self):
            self.closed = True

    def fail_unpin(version):
        raise OSError("unpin failed")

    monkeypatch.setattr(backend.candidates, "unpin", fail_unpin)
    process = Process()
    websocket = PreviewWebSocket()
    with mock.patch.object(backend_module.subprocess, "Popen", return_value=process):
        with pytest.raises(OSError, match="unpin failed"):
            backend.serve_preview(websocket, backend.candidates[version])

    assert websocket.closed
    assert backend.preview_count() == 0


def test_preview_handler_releases_its_slots_when_unpin_raises(workshop, monkeypatch):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    _wait_for_active_operations(backend)

    def fail_unpin(version):
        raise OSError("unpin failed")

    monkeypatch.setattr(backend.candidates, "unpin", fail_unpin)
    connection, status, _ = websocket_handshake(
        port,
        f"/preview?version={version}",
        headers={"x-crabit-code": "123456"},
    )
    try:
        assert status == 101
        assert websocket_read(connection)[0] == 0x2
    finally:
        connection.close()

    deadline = time.monotonic() + 5.0
    operations = None
    while time.monotonic() < deadline:
        with backend._lifecycle_lock:
            operations = backend._active_preview_operations
        if backend.preview_count() == 0 and operations == 0:
            break
        time.sleep(0.01)
    assert backend.preview_count() == 0
    assert operations == 0


def test_stop_preview_closes_every_client_and_refuses_new_ones(workshop):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    path = f"/preview?version={version}"
    headers = {"x-crabit-code": "123456"}
    first, first_status, _ = websocket_handshake(port, path, headers=headers)
    second, second_status, _ = websocket_handshake(port, path, headers=headers)
    try:
        assert first_status == 101
        assert second_status == 101
        assert websocket_read(first)[0] == 0x2
        assert websocket_read(second)[0] == 0x2

        started = time.monotonic()
        assert backend.stop_preview() is True
        assert time.monotonic() - started < backend_module.PREVIEW_STOP_TIMEOUT + 2.0
        assert backend.preview_count() == 0
        assert_preview_connection_closed(first)
        assert_preview_connection_closed(second)

        refused, refused_status, _ = websocket_handshake(port, path, headers=headers)
        refused.close()
        assert refused_status == 503
    finally:
        first.close()
        second.close()


def test_a_preview_after_stop_never_starts_a_process(workshop):
    backend, _, _, port = workshop
    version = freeze_candidate(port)
    backend.stop_preview()

    class DummyWebSocket:
        closed = False

        def close(self):
            self.closed = True

    websocket = DummyWebSocket()
    started = time.monotonic()
    with mock.patch.object(
        backend_module.subprocess, "Popen", side_effect=AssertionError("started")
    ):
        backend.serve_preview(websocket, backend.candidates[version])
    assert time.monotonic() - started < 1.0
    assert websocket.closed


# --- single-owner Windows lifecycle ---------------------------------------

LOCAL_OWNER_TOKEN = "local-owner-token-" + "y" * 32
LAN_SHARE_TOKEN = "lan-share-token-" + "z" * 32


def _free_loopback_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _start_single_owner(tmp_path, monkeypatch):
    chat = FakeOpenCodeHttp()
    monkeypatch.setattr(runner, "http_json", chat)
    session = tmp_path / "session-owner"
    project = session / "project"
    app = project / runner.APP_REAL_RELATIVE
    app.mkdir(parents=True)
    (session / "stage.json").write_text("{}", encoding="utf-8")
    (app / "app_clock.h").write_text("// draft\n", encoding="utf-8")
    preview_script = tmp_path / "owner_preview.py"
    write_fake_preview(preview_script)
    fake_session = FakeSession()
    backend = backend_module.WorkshopBackend(
        draft=session,
        host="127.0.0.1",
        port=0,
        code=LOCAL_OWNER_TOKEN,
        image=IMAGE,
        session_factory=lambda: fake_session,
        cli=FakeCli(),
        repo_root=REPO_ROOT,
        preview_command=lambda snapshot: [
            sys.executable,
            "-B",
            str(preview_script),
            str(snapshot),
        ],
        single_owner=True,
        author_web=True,
    )
    backend.start()
    server = backend.make_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return backend, fake_session, chat, server, thread


@pytest.fixture
def single_owner_workshop(tmp_path, monkeypatch):
    backend, session, chat, server, thread = _start_single_owner(
        tmp_path, monkeypatch
    )
    try:
        yield backend, session, chat, server.server_address[1]
    finally:
        _stop_workshop(backend, server, thread)


def test_single_owner_start_line_is_one_loopback_authority(
    single_owner_workshop,
):
    backend, session, _, port = single_owner_workshop
    line = backend.start_line(port)
    assert line["mode"] == "local"
    assert line["api"] == f"http://127.0.0.1:{port}/"
    assert line["code"] == "***"
    assert line["authoring"] is True
    assert line["features"] == list(backend_module.SINGLE_OWNER_FEATURES)
    assert "opencode" not in line
    assert session.closed is False
    # The owner starts no container until the desktop entry asks for it.
    assert session.started == 0
    status, health = request(port, "GET", "/api/health", code=LOCAL_OWNER_TOKEN)
    assert status == 200
    assert health["mode"] == "local"
    assert health["authoring"] is True
    assert health["features"] == list(backend_module.SINGLE_OWNER_FEATURES)


def test_single_owner_runs_the_shared_web_session_without_lan(
    single_owner_workshop,
):
    backend, session, chat, port = single_owner_workshop
    status, body = request(
        port, "POST", "/api/chat/web", code=LOCAL_OWNER_TOKEN
    )
    assert status == 200, body
    assert body["url"].startswith(f"http://127.0.0.1:{port}/author/open/")
    assert session.started == 1
    assert backend.chat_status()["started"] is True
    # A fresh local ticket is redeemed only in the local scope.
    ticket = body["url"].rsplit("/", 1)[1]
    with pytest.raises(backend_module.ApiError):
        backend.redeem_author_web(ticket, "lan")
    cookie, opened, session_id = backend.redeem_author_web(ticket, "local")
    assert opened is session
    assert session_id == backend._chat_id
    assert backend.author_web_session(cookie, "local") == (session, session_id)
    assert backend.author_web_session(cookie, "lan") is None


def test_shared_author_tool_binding_keeps_the_session_id_keyword(
    single_owner_workshop,
):
    backend, session, _, _ = single_owner_workshop
    backend.chat_start()
    session.url = "http://127.0.0.1:4096/"
    bound = session.author_tool
    assert callable(bound)
    text = bound("list_local_scripts", {}, session_id=backend._chat_id)
    assert "No USB script page" in text


def test_shared_author_web_disables_legacy_phone_write_proposals(
    single_owner_workshop,
):
    backend, _, _, port = single_owner_workshop
    with pytest.raises(backend_module.ApiError) as error:
        backend.propose_phone_write({"tag": "local-test.1"})
    assert error.value.status == 404
    status, _ = request(
        port, "GET", "/api/chat/proposal", code=LOCAL_OWNER_TOKEN
    )
    assert status == 404


@pytest.mark.skipif(not hasattr(socket, "SO_EXCLUSIVEADDRUSE"), reason="Windows only")
def test_single_owner_windows_listener_rejects_shared_bind(single_owner_workshop):
    _, _, _, port = single_owner_workshop
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            other.bind(("127.0.0.1", port))


def test_single_owner_lan_web_limits_do_not_evict_local_access(
    single_owner_workshop, monkeypatch,
):
    backend, _, _, port = single_owner_workshop
    monkeypatch.setattr(backend_module, "lan_bind_host", lambda host: "127.0.0.1")
    backend.attach_lan("192.168.1.20", _free_loopback_port(), LAN_SHARE_TOKEN)
    listener = backend._lan_server

    def ticket(scope):
        origin = listener.public_api if scope == "lan" else f"http://127.0.0.1:{port}"
        value = backend.issue_author_web(origin, scope, listener)
        return value["url"].rsplit("/", 1)[1]

    local_cookie, session, session_id = backend.redeem_author_web(ticket("local"))
    for _ in range(33):
        backend.redeem_author_web(ticket("lan"), "lan")
    assert backend.author_web_session(local_cookie, "local") == (session, session_id)

    for _ in range(16):
        ticket("lan")
    with pytest.raises(backend_module.ApiError, match="Too many pending"):
        ticket("lan")
    assert backend.redeem_author_web(ticket("local"))[1:] == (session, session_id)


def test_single_owner_attaches_and_detaches_the_private_lan_listener(
    single_owner_workshop, monkeypatch,
):
    backend, session, chat, port = single_owner_workshop
    monkeypatch.setattr(
        backend_module, "lan_bind_host", lambda host: "127.0.0.1"
    )
    lan_port = _free_loopback_port()
    attached = backend.attach_lan("192.168.1.20", lan_port, LAN_SHARE_TOKEN)
    assert attached["attached"] is True
    assert attached["port"] == lan_port
    status = backend.lan_status()
    assert status["attached"] is True
    assert status["api"] == f"http://127.0.0.1:{lan_port}/"
    try:
        # The LAN listener answers only with its own token.
        status, health = request(
            lan_port, "GET", "/api/health", code=LAN_SHARE_TOKEN
        )
        assert status == 200
        assert health["mode"] == "local"
        assert backend.code_status("127.0.0.1", LOCAL_OWNER_TOKEN, "lan") == (403, 0)
        assert backend.code_status("127.0.0.1", LAN_SHARE_TOKEN, "local") == (403, 0)
        # Mobiles cannot enumerate sessions, pair or stop the owner container.
        for method, path in (
            ("GET", "/api/session"),
            ("POST", "/api/pair"),
            ("POST", "/api/chat/stop"),
        ):
            status, _ = request(
                lan_port, method, path, code=LAN_SHARE_TOKEN
            )
            assert status == 404
        # The original page entry uses the LAN origin, never the upstream port.
        status, body = request(
            lan_port, "POST", "/api/chat/web", code=LAN_SHARE_TOKEN
        )
        assert status == 200
        assert body["url"].startswith(
            f"http://127.0.0.1:{lan_port}/author/open/"
        )
        # The local owner still reaches its own web entry while sharing.
        status, local = request(
            port, "POST", "/api/chat/web", code=LOCAL_OWNER_TOKEN
        )
        assert status == 200
        assert local["url"].startswith(f"http://127.0.0.1:{port}/author/open/")
    finally:
        backend.detach_lan()
    assert backend.lan_status()["attached"] is False
    # Detaching the LAN listener never closes the shared local session.
    assert session.closed is False
    assert backend.chat_status()["started"] is True


def test_single_owner_shares_home_and_new_sessions_on_both_listeners(
    single_owner_workshop, monkeypatch, tmp_path,
):
    import opencode_web

    backend, session, chat, local_port = single_owner_workshop
    monkeypatch.setattr(backend_module, "lan_bind_host", lambda host: "127.0.0.1")
    lan_port = _free_loopback_port()
    backend.attach_lan("192.168.1.20", lan_port, LAN_SHARE_TOKEN)
    backend.chat_start()
    session.url = "http://127.0.0.1:4096/"
    original = opencode_web.WebGateway.from_session.__func__
    sessions = {backend._chat_id: {"id": backend._chat_id}}
    messages = {backend._chat_id: []}

    def upstream_api(url, **kwargs):
        for session_id, history in messages.items():
            if url.endswith(f"/api/session/{session_id}/message?limit=100&order=desc"):
                assert kwargs["method"] == "GET"
                assert kwargs["password"] == session.password
                return 200, {"data": list(reversed(history))}
        if "/message?" in url:
            return 404, None
        return chat(url, **kwargs)

    monkeypatch.setattr(runner, "http_json", upstream_api)

    freeze = FakeSession()
    monkeypatch.setattr(backend, "_lan_freeze", freeze.freeze)
    assert "virtual demo" in session.author_tool("preview", {"actions": ["OK"]})
    assert "Local STM32 and BW16 release packaged" in session.author_tool("package_release", {})
    assert len(freeze.freezes) == 2
    assert session.freezes == []
    release = next(
        item["release"] for item in backend.candidates.values() if item.get("release")
    )
    tag = release["tag"]
    runtime = tmp_path / "proposal-mailbox"
    runtime.mkdir()
    tool_session = runner.Session(
        backend.draft, runtime=runtime, tools=False,
        proposal=session.proposal, author_tool=session.author_tool,
    )
    tool_session._start_proposal()
    try:
        _assert_shared_session_proposals(
            backend, session, local_port, lan_port, original, sessions, messages,
            tag, release, tool_session.proposal_server, monkeypatch,
        )
    finally:
        tool_session.close()


def _assert_shared_session_proposals(
    backend, session, local_port, lan_port, original, sessions, messages,
    tag, release, proposal_server, monkeypatch,
):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    import opencode_web

    def bind_upstream(cls, target, **kwargs):
        assert target is session
        assert kwargs["native_web"] is True
        return original(cls, target, connection_factory=lambda _: Connection(), **kwargs)

    class Connection:
        def request(self, method, target, **kwargs):
            if method == "GET" and target in ("/", "/new-session"):
                self.kind, self.body = "text/html", b"<html>OpenCode</html>"
                return
            self.kind = "application/json"
            if method == "GET" and target == "/api/credential":
                self.body = json.dumps({
                    "data": {
                        "id": "c1",
                        "name": "OpenCode Go",
                    }
                }).encode()
                return
            if method == "POST" and target == "/api/session":
                value = json.loads(kwargs["body"])
                assert value["location"] == {"directory": "/workspace"}
                assert value["model"] == {"id": "alternative", "providerID": "example"}
                assert value["agent"] == "alternative"
                data = sessions.setdefault(value["id"], {"id": value["id"]})
                messages.setdefault(value["id"], [])
            elif method == "POST" and target.endswith("/prompt"):
                session_id = target.split("/")[3]
                messages[session_id].append({"type": "user", "text": json.loads(kwargs["body"])["text"]})
                data = {}
            elif method == "GET" and target == "/api/session?directory=%2Fworkspace&parentID=null":
                self.body = json.dumps({"data": list(sessions.values()), "cursor": {}}).encode()
                return
            elif method == "GET" and target == "/api/worktree?projectID=global":
                self.body = b'{"data":[{"id":"worktree-from-upstream"}]}'
                return
            else:
                assert method == "GET" and target.startswith("/api/session/")
                data = sessions[target.rsplit("/", 1)[1]]
            self.body = json.dumps({"data": data}).encode()

        def getresponse(self):
            from http.client import HTTPResponse

            raw = (
                f"HTTP/1.1 200 OK\r\nContent-Type: {self.kind}\r\n"
                f"Content-Length: {len(self.body)}\r\n\r\n".encode() + self.body
            )
            response = HTTPResponse(mock.Mock(makefile=lambda *args: io.BytesIO(raw)))
            response.begin()
            return response

        def close(self):
            pass

    monkeypatch.setattr(opencode_web.WebGateway, "from_session", classmethod(bind_upstream))

    def browser(port, path, headers=None, *, method="GET", body=None):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    paired_by_port = {}
    session_by_port = {}
    for port, code in ((local_port, LOCAL_OWNER_TOKEN), (lan_port, LAN_SHARE_TOKEN)):
        assert browser(port, "/")[0] == 403
        assert browser(port, "/new-session")[0] == 403
        assert browser(port, "/api/session", method="POST")[0] == 403
        assert browser(port, "/api/credential")[0] == 403
        status, entry = request(port, "POST", "/api/chat/web", code=code)
        assert status == 200
        status, headers, _ = browser(port, urlsplit(entry["url"]).path)
        assert status == 303
        assert headers["Location"].endswith(f"/session/{backend._chat_id}")
        paired = {"Cookie": headers["Set-Cookie"].split(";", 1)[0]}
        paired_by_port[port] = paired
        status, headers, body = browser(port, "/", paired)
        assert (status, body) == (200, b"<html>OpenCode</html>")
        assert browser(port, "/new-session", paired)[::2] == (200, b"<html>OpenCode</html>")
        assert headers["Connection"] == "close"
        status, _, body = browser(port, "/api/credential", paired)
        assert status == 200
        assert b"OpenCode Go" in body
        assert browser(port, "/api/worktree?projectID=global", paired)[::2] == (
            200, b'{"data":[{"id":"worktree-from-upstream"}]}',
        )
        create_headers = {
            **paired, "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json",
        }
        new_id = f"ses_created_{port}"
        payload = json.dumps({
            "id": new_id,
            "location": {"directory": "/workspace"},
            "agent": "alternative",
            "model": {"id": "alternative", "providerID": "example"},
        })
        assert browser(
            port, "/api/session", {**create_headers, "Origin": "http://unrelated.invalid"},
            method="POST", body=payload,
        )[0] == 403
        status, _, body = browser(
            port, "/api/session", create_headers, method="POST", body=payload,
        )
        assert status == 200
        assert json.loads(body)["data"]["id"] == new_id
        session_by_port[port] = new_id

    assert session.started == 1
    assert len(sessions) == 3
    for port, paired in paired_by_port.items():
        status, _, body = browser(
            port, "/api/session?directory=%2Fworkspace&parentID=null", paired,
        )
        assert status == 200
        assert {item["id"] for item in json.loads(body)["data"]} == set(sessions)
        for session_id in sessions:
            status, _, body = browser(port, f"/api/session/{session_id}", paired)
            assert status == 200
            assert json.loads(body)["data"]["id"] == session_id

    def propose(session_id, arguments=None):
        params = {
            "name": "request_flash",
            "arguments": arguments
            or {"tag": tag, "device_serial": "208F398D4834"},
        }
        if session_id is not None:
            params["_meta"] = {"ai.opencode/sessionID": session_id}
        result = proposal_server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params,
        })
        return result

    def prompt(port, text):
        headers = {
            **paired_by_port[port], "Origin": f"http://127.0.0.1:{port}",
            "Content-Type": "application/json",
        }
        assert browser(
            port, f"/api/session/{session_by_port[port]}/prompt", headers,
            method="POST", body=json.dumps({"text": text}),
        )[0] == 200

    registered = backend.shared.register_client(
        "9" * 32, "Android 手机", "android", "1"
    )
    client = backend.shared.authenticate_client(
        "9" * 32, registered["client_secret"]
    )
    backend.shared.heartbeat(client, {
        "state": "ready",
        "serial": "208F398D4834",
        "scheme": "a7",
        "layout": 3,
        "build": "c" * 32,
        "checked_at": int(time.time()),
    })

    calls = list(backend.cli.calls)
    assert propose(None)["result"]["isError"]
    assert propose("ses/../wrong")["result"]["isError"]
    assert propose("ses_unknown")["result"]["isError"]
    assert "error" in propose(session_by_port[lan_port], {
        "tag": tag, "sessionID": backend._chat_id,
    })
    local = session_by_port[local_port]
    assert "error" in propose(local, {"tag": "bad tag"})
    assert propose(local, {"tag": "local-not-built"})["result"]["isError"]
    assert propose(local, {"tag": tag, "manifest_sha256": "b" * 64})["result"]["isError"]
    assert propose(local, {"tag": tag, "device_serial": "NO-SUCH-WATCH"})["result"]["isError"]
    assert backend.shared.list_tasks()["tasks"] == []
    prompt(local_port, "好了连上了")
    applied = propose(local)
    assert not applied["result"]["isError"], applied
    assert "Created write request" in applied["result"]["content"][0]["text"]
    tasks = backend.shared.list_tasks()["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["status"] == "pending"
    assert tasks[0]["tag"] == tag
    assert tasks[0]["device_serial"] == "208F398D4834"
    assert backend.cli.calls == calls


def test_single_owner_detach_revokes_lan_tickets_cookies_and_streams(
    single_owner_workshop, monkeypatch,
):
    backend, session, chat, lan_or_local = single_owner_workshop
    monkeypatch.setattr(
        backend_module, "lan_bind_host", lambda host: "127.0.0.1"
    )
    lan_port = _free_loopback_port()
    backend.attach_lan("192.168.1.20", lan_port, LAN_SHARE_TOKEN)
    status, body = request(
        lan_port, "POST", "/api/chat/web", code=LAN_SHARE_TOKEN
    )
    assert status == 200
    ticket = body["url"].rsplit("/", 1)[1]
    cookie, opened, session_id = backend.redeem_author_web(ticket, "lan")
    assert opened is session
    assert backend.author_web_session(cookie, "lan") == (session, session_id)

    class Stream:
        closed = False

        def close(self):
            self.closed = True

    stream = Stream()
    first_listener = backend._lan_server
    assert backend.register_lan_stream(first_listener, stream)
    backend.detach_lan()
    assert stream.closed is True
    assert not backend.register_lan_stream(first_listener, Stream())
    backend.attach_lan("192.168.1.20", _free_loopback_port(), LAN_SHARE_TOKEN)
    assert not backend.register_lan_stream(first_listener, Stream())
    assert not backend.register_lan_preview(first_listener, lambda: None)
    with pytest.raises(backend_module.ApiError, match="LAN sharing is closed"):
        backend.issue_author_web(first_listener.public_api, "lan", first_listener)
    assert backend.author_web_session(cookie, "lan") is None
    with pytest.raises(backend_module.ApiError):
        backend.redeem_author_web(ticket, "lan")
    # The same local session is still usable.
    assert backend.chat_status()["started"] is True
    status, _ = request(
        lan_or_local, "POST", "/api/chat/web", code=LOCAL_OWNER_TOKEN
    )
    assert status == 200


def test_single_owner_detach_disconnects_open_lan_event_socket(
    single_owner_workshop, monkeypatch,
):
    from contextlib import closing
    from http.client import HTTPConnection
    import opencode_web

    backend, _, _, _ = single_owner_workshop
    monkeypatch.setattr(backend_module, "lan_bind_host", lambda host: "127.0.0.1")
    port = _free_loopback_port()
    backend.attach_lan("192.168.1.20", port, LAN_SHARE_TOKEN)
    listener = backend._lan_server
    link = backend.issue_author_web(listener.public_api, "lan", listener)
    cookie, session, _ = backend.redeem_author_web(link["url"].rsplit("/", 1)[1], "lan")
    session.url = "http://127.0.0.1:4096/"

    closed = threading.Event()

    class Stream:
        def close(self):
            closed.set()

    frame = b'data: {"type":"server.connected"}\n\n'

    def frames():
        yield frame
        closed.wait(5)

    monkeypatch.setattr(
        opencode_web.WebGateway, "forward",
        lambda *_args, **_kwargs: opencode_web.WebResponse(
            200, "OK", (("Content-Type", "text/event-stream"),),
            stream=frames(), close=Stream(),
        ),
    )
    with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as connection:
        connection.request("GET", "/api/event", headers={"Cookie": f"crabit_author={cookie}"})
        response = connection.getresponse()
        assert response.status == 200
        assert response.read(len(frame)) == frame
        backend.detach_lan()
        assert closed.is_set()
        assert response.read() == b""
    assert backend.chat_status()["started"] is True


def test_single_owner_rejects_a_non_loopback_bind_and_implies_author_web(
    tmp_path,
):
    session = tmp_path / "draft"
    (session / "project" / runner.APP_REAL_RELATIVE).mkdir(parents=True)
    (session / "stage.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        backend_module.WorkshopBackend(
            draft=session,
            host="192.168.1.20",
            port=0,
            code=LOCAL_OWNER_TOKEN,
            image=IMAGE,
            session_factory=lambda: FakeSession(),
            single_owner=True,
        )
    backend = backend_module.WorkshopBackend(
        draft=session,
        host="127.0.0.1",
        port=0,
        code=LOCAL_OWNER_TOKEN,
        image=IMAGE,
        session_factory=lambda: FakeSession(),
        single_owner=True,
        print_code=False,
    )
    assert backend.author_web is True
    assert backend.authoring is True
    assert "author-web" in backend.features()


def test_single_owner_stdin_control_attaches_closes_and_shuts_down():
    class Control:
        def __init__(self):
            self.attached = []
            self.detaches = 0

        def attach_lan_from_control(self, payload):
            self.attached.append(payload)
            return True

        def detach_lan(self):
            self.detaches += 1

    control = Control()
    shutdown = threading.Event()
    lines = [
        json.dumps(
            {
                "command": "lan-open",
                "host": "192.168.1.20",
                "port": 8770,
                "pair_code": LAN_SHARE_TOKEN,
            }
        ),
        json.dumps({"command": "lan-close"}),
        json.dumps({"command": "shutdown"}),
    ]
    backend_module.watch_shutdown_stdin(
        io.StringIO("\n".join(lines) + "\n"),
        shutdown,
        lan_control=control,
    )
    assert control.attached == [
        {
            "command": "lan-open",
            "host": "192.168.1.20",
            "port": 8770,
            "pair_code": LAN_SHARE_TOKEN,
        }
    ]
    assert control.detaches == 1
    assert shutdown.is_set()


def _register_client(port, client_id="1" * 32, name="Android 手机", platform="android"):
    status, body = request(
        port,
        "POST",
        "/api/clients/register",
        code="123456",
        body={
            "client_id": client_id,
            "name": name,
            "platform": platform,
            "app_version": "1",
        },
    )
    assert status == 200
    return body["client_secret"]


def _client_request(port, method, path, client_id, secret, body=None):
    from http.client import HTTPConnection

    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(
            method,
            path,
            body=None if body is None else json.dumps(body).encode("utf-8"),
            headers={
                "x-crabit-code": "123456",
                "x-crabit-client": f"{client_id}.{secret}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        raw = response.read()
        return response.status, (json.loads(raw) if raw else None)
    finally:
        connection.close()


def _heartbeat(port, client_id, secret, state="ready", serial="208F398D4834"):
    status, body = _client_request(
        port,
        "POST",
        "/api/clients/heartbeat",
        client_id,
        secret,
        body={
            "device": {
                "state": state,
                **({"serial": serial} if serial is not None else {}),
                **({"scheme": "a7", "layout": 3, "build": "b" * 32} if serial is not None else {}),
                "checked_at": int(time.time()),
            }
        },
    )
    return status, body


def test_shared_device_routes_require_the_token_and_client_secret(lan_authoring_workshop):
    _, _, _, _, _, port = lan_authoring_workshop
    assert request(port, "GET", "/api/clients")[0] == 403
    assert request(port, "POST", "/api/clients/register", body={})[0] == 403
    assert request(port, "GET", "/api/clients", code="123456")[0] == 200
    secret = _register_client(port)
    assert request(port, "GET", "/api/clients/tasks", code="123456")[0] == 403
    status, value = _client_request(
        port, "GET", "/api/clients/tasks", "1" * 32, secret
    )
    assert status == 200
    assert value["tasks"] == []


def test_shared_flash_task_is_bound_to_client_watch_and_digest(lan_authoring_workshop):
    backend, _, _, _, _, port = lan_authoring_workshop
    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    release = backend.shared.save_release("local-test.1", "a" * 64, b"zip-bytes")
    client = backend.shared.authenticate_client("1" * 32, secret)
    task = backend.shared.create_flash_task(release, backend.shared.choose_target())
    assert task["status"] == "pending"
    assert task["device_serial"] == "208F398D4834"
    assert task["manifest_sha256"] == "a" * 64
    with pytest.raises(shared_tasks.SharedWorkshopError):
        backend.shared.accept_task(
            client, task["id"], "999999999999", release["manifest_sha256"]
        )

    second = backend.shared.save_release("local-test.1b", "d" * 64, b"zip-other")
    status, body = request(
        port,
        "POST",
        "/api/shared/tasks/flash",
        code="123456",
        body={"tag": second["tag"]},
    )
    assert status == 200
    assert body["task"]["status"] == "pending"
    assert body["task"]["client_id"] == "1" * 32
    assert body["task"]["device_serial"] == "208F398D4834"


def test_shared_http_boundaries_keep_rejection_statuses_and_task_state(
    lan_authoring_workshop,
):
    backend, _, _, _, _, port = lan_authoring_workshop
    status, _ = request(
        port,
        "POST",
        "/api/shared/check",
        code="123456",
        body={"unexpected": True},
    )
    assert status == 400
    assert backend.shared.list_tasks()["tasks"] == []

    status, _ = request(
        port,
        "GET",
        f"/api/firmware/library/{'f' * 64}",
        code="123456",
    )
    assert status == 404

    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    release = backend.shared.save_release("local-http.1", "e" * 64, b"zip-http")
    task = backend.shared.create_flash_task(
        release, backend.shared.choose_target(client_id="1" * 32)
    )

    status, _ = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{task['id']}/accept",
        "1" * 32,
        secret,
        body={
            "device_serial": "999999999999",
            "manifest_sha256": release["manifest_sha256"],
        },
    )
    assert status == 409
    status, _ = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{task['id']}/accept",
        "1" * 32,
        secret,
        body={
            "device_serial": "208F398D4834",
            "manifest_sha256": "d" * 64,
        },
    )
    assert status == 409
    assert backend.shared.public_task(task["id"])["task"]["status"] == "pending"


def test_http_and_author_flash_requests_share_the_device_task_service(
    lan_authoring_workshop, monkeypatch
):
    backend, session, _, _, _, port = lan_authoring_workshop
    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    backend.author_web = True
    backend.chat_start()
    first = backend.shared.save_release("local-service.1", "8" * 64, b"zip-one")
    second = backend.shared.save_release("local-service.2", "9" * 64, b"zip-two")

    original = backend.device_tasks.request_flash
    seen = []

    def recording(payload):
        seen.append(dict(payload))
        return original(payload)

    monkeypatch.setattr(backend.device_tasks, "request_flash", recording)

    status, body = request(
        port,
        "POST",
        "/api/shared/tasks/flash",
        code="123456",
        body={"tag": first["tag"]},
    )
    assert status == 200
    assert body["task"]["tag"] == first["tag"]
    text = session.author_tool("request_flash", {"tag": second["tag"]}, session_id=backend._chat_id)
    assert "Created write request" in text
    assert seen == [{"tag": first["tag"]}, {"tag": second["tag"]}]


def test_shared_client_tasks_are_invisible_to_another_client(lan_authoring_workshop):
    backend, _, _, _, _, port = lan_authoring_workshop
    first = _register_client(port, "1" * 32)
    second = _register_client(port, "2" * 32)
    assert _heartbeat(port, "1" * 32, first)[0] == 200
    release = backend.shared.save_release("local-test.2", "b" * 64, b"zip")
    task = backend.shared.create_flash_task(
        release, backend.shared.choose_target(client_id="1" * 32)
    )
    other = backend.shared.authenticate_client("2" * 32, second)
    assert backend.shared.tasks_for_client(other)["tasks"] == []
    with pytest.raises(shared_tasks.SharedWorkshopError):
        backend.shared.task_release(other, task["id"])


def test_shared_check_requests_each_online_client_and_reports_authorization(lan_authoring_workshop):
    backend, _, _, _, _, port = lan_authoring_workshop
    first = _register_client(port, "1" * 32)
    second = _register_client(port, "2" * 32, name="Windows 电脑", platform="windows")
    assert _heartbeat(port, "1" * 32, first)[0] == 200
    assert _heartbeat(port, "2" * 32, second, state="unauthorized", serial=None)[0] == 200
    status, body = request(
        port, "POST", "/api/shared/check", code="123456", body={}
    )
    assert status == 200
    assert len(body["tasks"]) == 2
    clients = {item["client_id"]: item for item in body["clients"]}
    assert clients["1" * 32]["device"]["state"] == "ready"
    assert clients["2" * 32]["device"]["state"] == "unauthorized"
    with pytest.raises(shared_tasks.SharedWorkshopError) as error:
        backend.shared.choose_target(client_id="2" * 32)
    assert "authoriz" in str(error.value).lower() or "授权" in str(error.value)


def test_shared_library_endpoint_lists_persistent_releases(lan_authoring_workshop):
    backend, _, _, _, _, port = lan_authoring_workshop
    backend.shared.save_release("local-test.3", "c" * 64, b"zip-three")
    status, body = request(
        port, "GET", "/api/firmware/library", code="123456"
    )
    assert status == 200
    assert body["releases"][0]["tag"] == "local-test.3"
    status, body = request(
        port,
        "GET",
        f"/api/firmware/library/{'c' * 64}",
        code="123456",
    )
    assert status == 200
    assert body["zip_b64"] == "emlwLXRocmVl"



def test_shared_and_script_registration_cannot_hijack_an_existing_client(
    lan_authoring_workshop,
):
    _, _, _, _, _, port = lan_authoring_workshop
    client_id = "7" * 32
    status, body = request(
        port,
        "POST",
        "/api/clients/register",
        code="123456",
        body={
            "client_id": client_id,
            "name": "Android 手机",
            "platform": "android",
            "app_version": "1",
        },
    )
    assert status == 200
    secret = body["client_secret"]
    status, _ = request(
        port,
        "POST",
        "/api/clients/register",
        code="123456",
        body={
            "client_id": client_id,
            "name": "Hijacker",
            "platform": "android",
            "app_version": "1",
        },
    )
    assert status == 409
    status, rotated = request(
        port,
        "POST",
        "/api/clients/register",
        code="123456",
        client=f"{client_id}.{secret}",
        body={
            "client_id": client_id,
            "name": "Android 手机",
            "platform": "android",
            "app_version": "1",
        },
    )
    assert status == 200
    assert rotated["client_secret"] != secret
    assert _heartbeat(port, client_id, secret, state="absent", serial=None)[0] == 403
    assert _heartbeat(port, client_id, rotated["client_secret"])[0] == 200

    script_id = "8" * 32
    status, body = request(
        port,
        "POST",
        "/api/script-clients/register",
        code="123456",
        body={
            "client_id": script_id,
            "name": "Android USB 脚本页",
            "platform": "android",
            "app_version": "1",
        },
    )
    assert status == 200
    script_secret = body["client_secret"]
    status, _ = request(
        port,
        "POST",
        "/api/script-clients/register",
        code="123456",
        body={
            "client_id": script_id,
            "name": "Hijacker",
            "platform": "android",
            "app_version": "1",
        },
    )
    assert status == 409
    status, rotated = request(
        port,
        "POST",
        "/api/script-clients/register",
        code="123456",
        client=f"{script_id}.{script_secret}",
        body={
            "client_id": script_id,
            "name": "Android USB 脚本页",
            "platform": "android",
            "app_version": "1",
        },
    )
    assert status == 200
    assert rotated["client_secret"] != script_secret


def _register_script_client(port, client_id="1" * 32, name="Android USB 脚本页"):
    status, body = request(
        port,
        "POST",
        "/api/script-clients/register",
        code="123456",
        body={
            "client_id": client_id,
            "name": name,
            "platform": "android",
            "app_version": "1",
        },
    )
    assert status == 200
    return body["client_secret"]


def _script_record(script_id="a" * 32, body="STRING Hello"):
    return {
        "id": script_id,
        "title": "脚本",
        "body": body,
        "revision": 1,
        "updated_at": 1_700_000_000_000,
    }


def test_script_routes_require_token_client_and_apply_one_task(lan_authoring_workshop):
    backend, _, _, _, _, port = lan_authoring_workshop
    assert request(port, "GET", "/api/script-clients")[0] == 403
    assert request(
        port,
        "POST",
        "/api/script-clients/register",
        body={"client_id": "1" * 32, "name": "x", "platform": "android"},
    )[0] == 403
    secret = _register_script_client(port)
    assert request(
        port, "POST", "/api/script-clients/sync", code="123456", body={"scripts": []}
    )[0] == 403
    status, body = _client_request(
        port,
        "POST",
        "/api/script-clients/sync",
        "1" * 32,
        secret,
        body={"scripts": [_script_record()]},
    )
    assert status == 200
    assert body["scripts"] == 1
    assert body["tasks"] == []

    client = backend.script_store.client_by_id("1" * 32)
    task = backend.script_store.create_task(client, "modify", "改名", "UP", "a" * 32)
    status, body = _client_request(
        port,
        "POST",
        "/api/script-clients/sync",
        "1" * 32,
        secret,
        body={"scripts": [_script_record()]},
    )
    assert status == 200
    assert [item["id"] for item in body["tasks"]] == [task["id"]]

    status, body = _client_request(
        port,
        "POST",
        f"/api/script-clients/tasks/{task['id']}",
        "1" * 32,
        secret,
        body={"status": "applied", "detail": "", "revision": 2},
    )
    assert status == 200
    assert body["status"] == "applied"
    assert body["revision"] == 2
    status, body = _client_request(
        port,
        "POST",
        f"/api/script-clients/tasks/{task['id']}",
        "1" * 32,
        secret,
        body={"status": "applied", "revision": 3},
    )
    assert status == 409
    stored = backend.script_store.read_script(client, "a" * 32)["script"]
    assert stored["revision"] == 2
    assert stored["previous_body"] == "STRING Hello"


def test_shared_script_tools_require_an_explicit_client_and_never_execute(
    lan_authoring_workshop,
):
    backend, _, _, _, _, _ = lan_authoring_workshop
    backend.script_wait_seconds = 0
    first = backend.script_store.register_client(
        "1" * 32, "Android USB 脚本页", "android", "1"
    )
    second = backend.script_store.register_client(
        "2" * 32, "Windows USB 脚本页", "windows", "1"
    )
    first_client = backend.script_store.authenticate_header(
        f"{'1' * 32}.{first['client_secret']}"
    )
    backend.script_store.sync_library(first_client, [_script_record()])

    with pytest.raises(script_store_module.ScriptTargetAmbiguous):
        backend._save_local_script(
            {"mode": "add", "title": "新脚本", "body": "UP"}
        )
    text = backend._save_local_script(
        {
            "client_id": "1" * 32,
            "mode": "add",
            "title": "新脚本",
            "body": "STRING two",
        }
    )
    assert "Queued" in text
    assert "nothing was sent" in text.lower()
    with pytest.raises(script_store_module.ScriptError):
        backend._save_local_script(
            {
                "client_id": "1" * 32,
                "mode": "modify",
                "script_id": "b" * 32,
                "title": "x",
                "body": "UP",
            }
        )
    with pytest.raises(script_store_module.ScriptTargetAmbiguous):
        backend.script_store.choose_client()
    assert backend.script_store.choose_client("2" * 32) is not None

    listed = backend._list_local_scripts("1" * 32)
    assert "a" * 32 in listed
    assert "新脚本" not in listed
    task = [
        item
        for item in backend.script_store._tasks.values()
        if item["client_id"] == "1" * 32
    ][0]
    backend.script_store.complete_task(first_client, task["id"], "applied", revision=1)
    listed = backend._list_local_scripts("1" * 32)
    assert "新脚本" in listed
    read = backend._read_local_script("1" * 32, task["script_id"])
    assert "STRING two" in read
    assert "never" not in read.lower()


def test_prepare_shutdown_refuses_active_shared_task_and_still_reports(workshop):
    backend, _, _, port = workshop
    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    release = backend.shared.save_release("shutdown-test.1", "a" * 64, b"zip-one")
    client = backend.shared.authenticate_header(f"{'1' * 32}.{secret}")
    task = backend.shared.create_flash_task(
        release, backend.shared.choose_target(client_id="1" * 32)
    )
    accepted = backend.shared.accept_task(
        client, task["id"], "208F398D4834", release["manifest_sha256"]
    )
    assert accepted["task"]["status"] == "accepted"

    result = backend.prepare_shutdown()
    assert result["ok"] is False
    assert any(item.startswith("shared-task:") for item in result["active"])
    assert backend._quiescing is False

    backend.shared.report_task(client, task["id"], "running", "writing")
    result = backend.prepare_shutdown()
    assert result["ok"] is False
    assert any(item.startswith("shared-task:") for item in result["active"])
    assert backend._quiescing is False

    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    status, body = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{task['id']}/status",
        "1" * 32,
        secret,
        body={"status": "failed", "detail": "test only"},
    )
    assert status == 200
    assert body["task"]["status"] == "failed"


def test_shutdown_gate_keeps_result_reports_but_never_promotes_pending(workshop):
    backend, _, _, port = workshop
    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    client = backend.shared.authenticate_header(f"{'1' * 32}.{secret}")
    accepted_release = backend.shared.save_release("shutdown-report.1", "1" * 64, b"zip-report-one")
    accepted = backend.shared.create_flash_task(
        accepted_release, backend.shared.choose_target(client_id="1" * 32)
    )
    backend.shared.accept_task(
        client,
        accepted["id"],
        "208F398D4834",
        accepted_release["manifest_sha256"],
    )
    pending_release = backend.shared.save_release("shutdown-report.2", "2" * 64, b"zip-report-two")
    pending = backend.shared.create_flash_task(
        pending_release, backend.shared.choose_target(client_id="1" * 32)
    )

    held = backend.prepare_shutdown(hold=True)
    assert held["ok"] is False
    assert any(item.startswith("shared-task:") for item in held["active"])

    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    status, _ = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{pending['id']}/status",
        "1" * 32,
        secret,
        body={"status": "running", "detail": "must not start"},
    )
    assert status == 409
    status, body = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{accepted['id']}/status",
        "1" * 32,
        secret,
        body={"status": "running", "detail": "writing"},
    )
    assert status == 200
    assert body["task"]["status"] == "running"
    status, body = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{accepted['id']}/status",
        "1" * 32,
        secret,
        body={"status": "failed", "detail": "test only"},
    )
    assert status == 200
    backend.cancel_shutdown()
    assert backend.close()["ok"] is True


def test_prepare_shutdown_gates_pending_tasks_until_cancel_or_close(workshop):
    backend, _, _, port = workshop
    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    release = backend.shared.save_release("shutdown-test.2", "b" * 64, b"zip-two")
    task = backend.shared.create_flash_task(
        release, backend.shared.choose_target(client_id="1" * 32)
    )
    assert task["status"] == "pending"

    result = backend.prepare_shutdown()
    assert result["ok"] is True
    assert backend.shared.public_task(task["id"])["task"]["status"] == "pending"
    status, _ = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{task['id']}/accept",
        "1" * 32,
        secret,
        body={
            "device_serial": "208F398D4834",
            "manifest_sha256": release["manifest_sha256"],
        },
    )
    assert status == 423

    backend.cancel_shutdown()
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    status, body = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{task['id']}/accept",
        "1" * 32,
        secret,
        body={
            "device_serial": "208F398D4834",
            "manifest_sha256": release["manifest_sha256"],
        },
    )
    assert status == 200
    assert body["task"]["status"] == "accepted"
    reported = backend.shared.report_task(
        backend.shared.authenticate_header(f"{'1' * 32}.{secret}"),
        task["id"],
        "failed",
        "test only",
    )
    assert reported["task"]["status"] == "failed"
    assert backend.close()["ok"] is True


def test_cancel_shutdown_does_not_revive_an_expired_pending_task(workshop):
    backend, _, _, port = workshop
    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    release = backend.shared.save_release("shutdown-test.4", "f" * 64, b"zip-four")
    task = backend.shared.create_flash_task(
        release, backend.shared.choose_target(client_id="1" * 32)
    )
    assert backend.prepare_shutdown()["ok"] is True
    backend.cancel_shutdown()
    backend.shared._clock = lambda: time.time() + shared_tasks.FLASH_TASK_SECONDS + 1
    assert backend.shared.public_task(task["id"])["task"]["status"] == "expired"
    status, _ = _client_request(
        port,
        "POST",
        f"/api/clients/tasks/{task['id']}/accept",
        "1" * 32,
        secret,
        body={
            "device_serial": "208F398D4834",
            "manifest_sha256": release["manifest_sha256"],
        },
    )
    assert status == 409


def test_close_invalidates_pending_tasks_without_waiting_for_them(workshop):
    backend, _, _, port = workshop
    secret = _register_client(port)
    assert _heartbeat(port, "1" * 32, secret)[0] == 200
    release = backend.shared.save_release("shutdown-test.3", "c" * 64, b"zip-three")
    task = backend.shared.create_flash_task(
        release, backend.shared.choose_target(client_id="1" * 32)
    )

    assert backend.close()["ok"] is True
    assert backend.shared.public_task(task["id"])["task"]["status"] == "expired"


def test_close_continues_to_the_session_when_pending_invalidation_fails(workshop, monkeypatch):
    backend, fake_session, _, port = workshop
    version = freeze_candidate(port)
    _wait_for_active_operations(backend)
    original = backend.shared.invalidate_pending

    def fail(*arguments, **keywords):
        raise OSError("pending store unavailable")

    monkeypatch.setattr(backend.shared, "invalidate_pending", fail)
    cleanup = backend.close()

    assert cleanup["ok"] is False
    assert "pending" in cleanup["error"].lower()
    assert fake_session.closed is True
    assert backend._closed is True
    assert version not in backend.candidates

    monkeypatch.setattr(backend.shared, "invalidate_pending", original)
    assert backend.close()["ok"] is True


def test_close_keeps_the_container_when_shared_task_state_is_unreadable(workshop, monkeypatch):
    backend, fake_session, _, _ = workshop
    _wait_for_active_operations(backend)
    original = backend.shared.list_tasks

    def fail():
        raise OSError("tasks.json unavailable")

    monkeypatch.setattr(backend.shared, "list_tasks", fail)
    cleanup = backend.close()

    assert cleanup["ok"] is False
    assert cleanup["active"] == ["shared-tasks"]
    assert fake_session.closed is False
    assert backend.session is fake_session
    assert backend._closed is False

    monkeypatch.setattr(backend.shared, "list_tasks", original)
    assert backend.close()["ok"] is True


def test_close_refuses_until_a_finished_response_handler_releases_its_slot(workshop, monkeypatch):
    backend, _, _, port = workshop
    handler_blocked = threading.Event()
    resume = threading.Event()
    original = backend.end_request_operation

    def blocked(started):
        if started and not handler_blocked.is_set():
            handler_blocked.set()
            assert resume.wait(5.0)
        original(started)

    monkeypatch.setattr(backend, "end_request_operation", blocked)
    freeze_candidate(port)
    assert handler_blocked.wait(2.0)

    refused = backend.close()
    assert refused["ok"] is False
    assert "request" in refused["active"]
    assert backend._closed is False

    resume.set()
    cleanup = backend.close_for_exit(timeout=5.0)
    assert cleanup["ok"] is True
    assert backend._closed is True


def test_prepare_shutdown_seals_new_work_until_cancel(workshop):
    backend, _, _, port = workshop
    status, body = request(port, "POST", "/api/shutdown/prepare", code="123456")
    assert status == 200
    assert body["ok"] is True
    assert backend._quiescing is True

    assert request(port, "POST", "/api/freeze", code="123456")[0] == 423
    status, body = request(port, "POST", "/api/shutdown/cancel", code="123456")
    assert status == 200
    assert body["ok"] is True
    assert backend._quiescing is False
    assert request(port, "POST", "/api/freeze", code="123456")[0] == 200


def test_prepare_shutdown_blocks_author_tools_and_cancel_reopens(
    lan_authoring_workshop,
):
    backend, _, _, _, _, _ = lan_authoring_workshop
    backend.author_web = True
    backend._chat_ready = True
    backend._chat_generation = 0
    session = object()
    backend.session = session

    assert backend.prepare_shutdown()["ok"] is True
    with pytest.raises(ValueError, match="shutting down"):
        backend.author_tool("list_clients", {}, 0, session)
    assert backend.cancel_shutdown()["ok"] is True

    backend._quiescing = True
    with pytest.raises(ValueError, match="shutting down"):
        backend.author_tool("list_clients", {}, 0, session)
    backend._quiescing = False


def test_close_for_exit_waits_for_registered_work_then_reclaims(workshop):
    backend, fake_session, _, _ = workshop
    with backend._lifecycle_lock:
        backend._active_operations = 1

    def finish():
        while not backend._quiescing:
            time.sleep(0.01)
        with backend._lifecycle_lock:
            backend._active_operations = 0

    thread = threading.Thread(target=finish)
    thread.start()
    try:
        cleanup = backend.close_for_exit(timeout=5.0)
    finally:
        thread.join(timeout=2.0)
    assert thread.is_alive() is False
    assert cleanup["ok"] is True
    assert fake_session.closed is True
    assert backend._active_operations == 0
    assert backend._closed is True


def test_close_for_exit_reports_busy_work_without_destroying_it(workshop):
    backend, fake_session, _, _ = workshop
    with backend._lifecycle_lock:
        backend._active_operations = 1
    try:
        cleanup = backend.close_for_exit(timeout=0)
        assert cleanup["ok"] is False
        assert cleanup["active"] == ["request"]
        assert backend._closed is False
        assert fake_session.closed is False
        assert backend.session is fake_session
    finally:
        with backend._lifecycle_lock:
            backend._active_operations = 0
        backend.cancel_shutdown()
        assert backend.close()["ok"] is True


def test_close_refuses_active_request_or_author_tool(workshop):
    backend, _, _, _ = workshop
    with backend._lifecycle_lock:
        backend._active_operations = 1
        backend._active_author_tools = 1
    result = backend.close()
    assert result["ok"] is False
    assert "request" in result["active"]
    assert "author-tool" in result["active"]
    assert backend._closed is False
    assert backend._quiescing is False
    with backend._lifecycle_lock:
        backend._active_operations = 0
        backend._active_author_tools = 0


def test_prepare_shutdown_distinguishes_idle_and_starting_preview(workshop):
    backend, _, _, _ = workshop
    idle = backend.begin_preview()
    try:
        assert backend.prepare_shutdown()["ok"] is True
        assert backend.begin_preview_activity() is False
        backend.cancel_shutdown()

        assert backend.begin_preview_operation() is True
        try:
            result = backend.prepare_shutdown()
            assert result["ok"] is False
            assert "preview" in result["active"]
            closed = backend.close()
            assert closed["ok"] is False
            assert "preview" in closed["active"]
        finally:
            backend.end_preview_operation()

        assert backend.prepare_shutdown()["ok"] is True
        backend.cancel_shutdown()
    finally:
        backend.end_preview(idle)


def test_prepare_shutdown_rejects_new_preview_start_even_when_idle(workshop):
    backend, _, _, _ = workshop
    assert backend.prepare_shutdown()["ok"] is True
    try:
        with pytest.raises(backend_module.ApiError) as error:
            backend.begin_preview_operation()
        assert error.value.status == 423
    finally:
        backend.cancel_shutdown()


def test_prepare_shutdown_blocks_new_author_proxy_writes_but_not_reads(
    single_owner_workshop,
):
    backend, _, _, port = single_owner_workshop
    status, body = request(
        port, "POST", "/api/chat/web", code=LOCAL_OWNER_TOKEN
    )
    assert status == 200
    ticket = body["url"].rsplit("/", 1)[1]
    cookie, _, session_id = backend.redeem_author_web(ticket, "local")

    prepared = None
    for _ in range(20):
        prepared = backend.prepare_shutdown()
        if prepared["ok"]:
            break
        time.sleep(0.05)
    assert prepared["ok"] is True
    status, _ = request(
        port,
        "POST",
        f"/api/session/{session_id}/prompt",
        cookie=cookie,
        body={"parts": []},
    )
    assert status == 423
    # A read-only gateway request must not be turned into a shutdown 423.
    status, _ = request(port, "GET", "/api/info", cookie=cookie)
    assert status != 423
    backend.cancel_shutdown()


def test_prepare_and_new_operation_registration_are_serialized(workshop):
    backend, _, _, _ = workshop
    for _ in range(10):
        barrier = threading.Barrier(2)
        results = {}

        def prepare():
            barrier.wait()
            results["prepare"] = backend.prepare_shutdown()

        def register():
            barrier.wait()
            try:
                results["register"] = backend.begin_author_proxy("POST")
            except backend_module.ApiError as error:
                results["register"] = error.status

        first = threading.Thread(target=prepare)
        second = threading.Thread(target=register)
        first.start()
        second.start()
        first.join(2)
        second.join(2)
        assert not first.is_alive()
        assert not second.is_alive()
        assert not (results["prepare"]["ok"] and results["register"] is True)
        if results["register"] is True:
            backend.end_request_operation(True)
        backend.cancel_shutdown()


@pytest.mark.parametrize(
    "control",
    ["", '{"command":"status"}\n', '{"command":"shutdown"}\n'],
)
def test_stdin_shutdown_waits_for_active_work(workshop, control):
    backend, _, _, _ = workshop
    with backend._lifecycle_lock:
        backend._active_operations = 1
    shutdown = threading.Event()
    thread = threading.Thread(
        target=backend_module.watch_shutdown_stdin,
        args=(io.StringIO(control), shutdown, None, None, backend),
        daemon=True,
    )
    thread.start()
    try:
        time.sleep(0.2)
        assert not shutdown.is_set()
    finally:
        with backend._lifecycle_lock:
            backend._active_operations = 0
    thread.join(2)
    assert not thread.is_alive()
    assert shutdown.is_set()
    backend.cancel_shutdown()
