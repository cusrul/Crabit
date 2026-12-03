"""One LAN development backend for the Crabit App Workshop.

The Windows Flutter client normally drives the workshop by spawning WSL
processes and a loopback-only preview bridge.  This service exposes the same
operations on one address so a phone on the same LAN can use the workshop too:

    python sdk/workshop/backend.py serve --draft /abs/session-... \
        --host 0.0.0.0 --port 8770 --image sha256:<64 hex>

The service builds on the existing helpers and does not invent a second
semantics:

* ``opencode_local.Session`` owns the pinned OpenCode container.  It accepts
  exactly one ``docker port`` mapping on the requested host and rejects a
  wildcard, additional, other-address or invalid mapping.  Desktop dev keeps
  its configured advertise host; scoped LAN chat is always loopback.  Default
  LAN starts no session and freezes the draft directly.
* ``workspace.py project-freeze`` (through ``Session.freeze`` in dev mode and
  ``opencode_local.freeze_snapshot`` in LAN mode) freezes the current draft
  exactly like the app.
* ``local_app.py build-a7``, ``stage_receipt.py`` and
  ``version_store.py publish`` reproduce the app's trial build and archive.
* ``version_store.py list``/``restore``/``bundle`` feed the history, preview
  and download views.
* ``opencode_local.Session.new_pair_url`` issues a fresh pairing link for the
  running authoring session.

Every JSON endpoint except ``/api/health`` requires the ``x-crabit-code``
header, and so does the preview WebSocket.  Only loopback, private LAN, CGNAT,
link-local and unique-local peers are accepted; wrong codes are rate-limited.
The service never announces itself, so a client must be given the printed
address.  There is no fallback to the container's own network: Docker keeps
``--network none`` for builds.  A public deployment must sit behind an
encrypted tunnel or a TLS reverse proxy, use a long ``--pair-code`` and
``--hide-code`` if stdout is collected.

The printed start line is the only stdout output and never contains the
OpenCode password:

    {"ok":true,"app":"crabit-workshop","api":"http://192.168.1.20:8770/",
     "code":"123456","mode":"dev","authoring":true,
     "features":["preview","freeze","versions","build","local-release",
                 "bundle","open","release","authoring"],
     "opencode":{"url":"http://192.168.1.20:4096/","pair_url":"..."},"version":1}

``serve --lan`` is the Windows App one-click mode.  It requires one explicit
private ``--host`` (never a wildcard or loopback address), a pinned image and
at least a 16-character pair code supplied through ``--pair-code-stdin`` or
``--pair-code``; an internally generated ``secrets.token_urlsafe(32)`` is
never printed.  It starts no OpenCode container: the backend owns the only
LAN port, and freeze reads the project snapshot directly instead of waiting
for a container pause.  The authoring routes are not exposed in that mode:
health and the start line report the limited capability set, and
``/api/session``/``/api/pair`` answer 404.

``serve --lan --authoring`` is the explicit desktop opt-in to a scoped text
chat.  It keeps the same one private address, pinned image and long token, and
advertises ``preview``, ``freeze``, ``local-release`` plus ``authoring``.  The
OpenCode container is started lazily on the first authenticated chat request
and is published on loopback only.  The LAN listener exposes just
``/api/chat/status``, ``/api/chat/start``, ``/api/chat/messages``,
``/api/chat/message`` and ``/api/chat/stop``; it never proxies the stock web
UI, pairing link, PTY, shell, provider, credential, config or session
enumeration routes, and it accepts text only.  Start and stop run their
blocking Docker/HTTP work outside ``_chat_lock``; stop cancels a lazy start and
reports ``started:false`` only after the owned container is verified removed.
The phone reads the newest 100 messages in chronological order, and a start
that does not return the fixed free model is closed and rejected.  The
container keeps its read-only root, no host network, non-root and managed
policy limits, and its client tool channel stays disabled: the phone can edit
the same draft and trigger preview/freeze/package through the normal routes;
it cannot ask OpenCode to build, publish or flash.  ``/api/session`` and
``/api/pair`` stay closed in all LAN modes.

With ``--pair-code-stdin`` the App owns a second, bounded control line.  After
the one JSON pair-code line, writing ``{"command":"shutdown"}`` or simply
closing stdin asks the server to stop normally.  That is the Windows App's
graceful stop path; it does not depend on ``TerminateProcess`` and also cleans
up a child whose parent crashed.  A dev launch that supplies ``--pair-code``
on the command line keeps stdin untouched.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import zipfile
import zlib
from collections import deque
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import candidate_store  # noqa: E402
import device_task_service  # noqa: E402
import opencode_local  # noqa: E402
import shared_tasks  # noqa: E402
import scripts as script_store_module  # noqa: E402
from workshop_mcp import ACTION_KEYS, MAX_ACTION_COUNT, WorkshopBuildDiagnostic  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from build_diagnostics import diagnostic_text  # noqa: E402

VERSION = 1
DEFAULT_PORT = 8770
APP_NAME = "crabit-workshop"
MODE_DEV = "dev"
MODE_LAN = "lan"
MODE_OWNER = "local"
PAIR_CODE_MIN_LAN = 16
PAIR_CODE_STDIN_LIMIT = 4096
CONTROL_STDIN_LIMIT = 4096
SHUTDOWN_COMMAND = {"command": "shutdown"}
AUTHOR_SETUP_COMMAND = {"command": "author-setup"}

# Health/start-line capability names.  ``features`` describes what this build
# has verified for the UI, not every route the HTTP handler still answers: the
# Android client already calls /api/versions, so that route stays compatible
# without being advertised as a verified Windows archive capability.
DEV_FEATURES = (
    "preview",
    "freeze",
    "versions",
    "build",
    "local-release",
    "bundle",
    "open",
    "release",
    "authoring",
)
LAN_FEATURES = ("preview", "freeze", "local-release")
SHARED_DEVICE_FEATURE = "shared-device"
SHARED_SCRIPTS_FEATURE = "shared-scripts"
# The explicit desktop opt-in keeps the LAN capability set narrow.  Authoring
# reaches only this draft's own per-session OpenCode container; the archive,
# build and publish routes are not added to the advertised LAN contract.
LAN_AUTHORING_FEATURES = (
    *LAN_FEATURES,
    "authoring",
    SHARED_DEVICE_FEATURE,
    SHARED_SCRIPTS_FEATURE,
)
# The single-owner Windows candidate keeps one loopback owner: the desktop and
# the optional LAN listener share this exact session and original web page.
SINGLE_OWNER_FEATURES = (*LAN_AUTHORING_FEATURES, "author-web")
# A single-owner LAN listener may answer only these authenticated workshop
# routes.  Session enumeration, pairing links, archive/open/release and build
# stay on the loopback owner; the OpenCode port is never published.
SINGLE_OWNER_LAN_PATHS = frozenset(
    {
        "/api/health",
        "/api/versions",
        "/api/freeze",
        "/api/local-release",
        "/api/bundle",
        "/api/chat/status",
        "/api/chat/start",
        "/api/chat/web",
        "/api/chat/proposal",
        "/api/chat/proposal/open",
        "/api/chat/proposal/reject",
        "/api/chat/author-preview",
        "/api/clients",
        "/api/clients/register",
        "/api/clients/heartbeat",
        "/api/clients/tasks",
        "/api/script-clients",
        "/api/script-clients/register",
        "/api/script-clients/sync",
        "/api/shared/check",
        "/api/shared/tasks",
        "/api/shared/tasks/flash",
        "/api/firmware/library",
    }
)
LAN_OPEN_COMMAND = "lan-open"
LAN_CLOSE_COMMAND = "lan-close"
CHAT_MESSAGE_LIMIT = 4000
CHAT_PAGE_LIMIT = 100
CHAT_TEXT_LIMIT = 8000
CHAT_TIMEOUT = 30.0
CHAT_ID = re.compile(r"ses[0-9a-f]{24}\Z")
PROPOSAL_ID = re.compile(r"[0-9a-f]{32}\Z")
PROPOSAL_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
PROPOSAL_SESSION_ID = re.compile(r"ses[A-Za-z0-9_-]{1,125}\Z")
# The phone chat never collects provider credentials.  Use the documented
# official free model instead; the Windows WebView keeps the personal-provider
# path for users who need a different model.
CHAT_MODEL = {"id": "deepseek-v4.1-flash-free", "providerID": "opencode"}
AUTHOR_WEB_MODEL = {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"}
# The stock composer switches the session back to its selected model and agent
# before every prompt.  Shared authoring keeps both fixed to the session the
# backend created, so the gateway only accepts this one pair.
AUTHOR_WEB_AGENT = "build"


PREVIEW_STOP_TIMEOUT = 5.0
FINAL_SHUTDOWN_TIMEOUT = 10.0
FINAL_SHUTDOWN_POLL = 0.05
MAX_PREVIEW_CLIENTS = 4
FRAME_BYTES = 128 * 64 // 8
FRAME_INTERVAL = 0.016667
PREVIEW_EVENTS = frozenset({"UP", "DOWN", "LEFT", "RIGHT", "OK", "BACK", "OK_LONG"})
PREVIEW_FIRST_FRAME_TIMEOUT = 150.0
PREVIEW_FRAME_TIMEOUT = 2.0
PREVIEW_QUEUE_LIMIT = 8

IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
VERSION_ID = re.compile(r"[0-9a-f]{32}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
STAGE_NAME = re.compile(r"version-[0-9a-f]{12}\Z")
KEY_EVENT = re.compile(r"^key:([1-9]\d{0,8}):([A-Z_]+)\Z")

RECORD_KEYS = frozenset(
    {
        "id",
        "app_id",
        "app_sha256",
        "sdk_image_id",
        "build_id",
        "built_at",
        "elf_sha256",
        "artifact_sha256",
        "receipt_sha256",
        "payload_bytes",
        "capacity_bytes",
        "spare_raw_bytes",
    }
)
BUNDLE_KEYS = frozenset({"version", "artifact_b64", "elf_b64"})
BUILD_TARGET = "stm32-watch-a7"
BUILD_LAYOUT = "stm32-a7-three-page-v3"

MAX_BODY_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_BUNDLE_BYTES = 24 * 1024 * 1024
MAX_WS_PAYLOAD = 64 * 1024
CLI_TIMEOUT = 120.0
HOST_FREEZE_TIMEOUT = 120.0
BUILD_TIMEOUT = 300.0
BW16_BUILD_TIMEOUT = 1500.0
BUNDLE_TIMEOUT = 240.0
RESTORE_TIMEOUT = 360.0
MAX_RELEASE_JSON_BYTES = 8 * 1024 * 1024
RELEASE_FILES = (
    "manifest.json",
    "stm32-app.elf",
    "bw16-main.bin",
    "bw16-extension.bin",
    "bw16-report.json",
    "bw16-inputs.json",
)

# A six-digit code is a LAN convenience, not an internet password. Even behind
# a tunnel or proxy, bound the guesses one peer can make and how many peers are
# tracked, so a wrong-code loop cannot run forever or grow memory without end.
MAX_CODE_FAILURES = 10
CODE_FAILURE_WINDOW = 600.0
CODE_LOCKOUT_SECONDS = 900
MAX_TRACKED_CLIENTS = 4096

PRIVATE_NETWORKS_V4 = tuple(
    ipaddress.ip_network(network)
    for network in (
        "10.0.0.0/8",
        "100.64.0.0/10",  # CGNAT; Tailscale hands out 100.x addresses
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
    )
)
PRIVATE_NETWORKS_V6 = tuple(ipaddress.ip_network(network) for network in ("fc00::/7", "fe80::/10"))
WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]"})
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _header_secret(header):
    if not isinstance(header, str):
        return None
    match = re.fullmatch(r"[0-9a-f]{32}\.([A-Za-z0-9_-]{24,128})", header)
    return match.group(1) if match else None


class ApiError(RuntimeError):
    """An HTTP error with a status and a client-safe message."""
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class CliError(RuntimeError):
    """A workshop helper command failed."""


class CliDiagnosticError(CliError):
    pass


class PreviewClosed(RuntimeError):
    """The preview child or its frame stream ended."""


class PreviewTimeout(RuntimeError):
    """The preview child did not produce a frame in time."""


def allowed_client(remote_address):
    """Accept loopback, private LAN, CGNAT, link-local and ULA peers only."""
    if isinstance(remote_address, (tuple, list)):
        if not remote_address:
            return False
        text = str(remote_address[0])
    else:
        text = str(remote_address)
    text = text.strip()
    if not text:
        return False
    # A scoped IPv6 literal arrives as "fe80::1%eth0".
    text = text.split("%", 1)[0]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if address.version == 4:
        return address.is_loopback or any(address in network for network in PRIVATE_NETWORKS_V4)
    return address.is_loopback or any(address in network for network in PRIVATE_NETWORKS_V6)


def advertised_host(bind_host):
    """Return the address clients should use for a wildcard bind address."""
    text = str(bind_host or "").strip()
    if text not in WILDCARD_HOSTS:
        return text.strip("[]") if text.startswith("[") else text
    try:
        # 10.255.255.255 is only used to ask the OS which local address the
        # default route would use; connecting a UDP socket sends no packet.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 9))
            address = probe.getsockname()[0]
        if address and not address.startswith("127."):
            return address
    except OSError:
        pass
    return "127.0.0.1"


def lan_bind_host(host):
    """Return the one explicit private address ``--lan`` is allowed to bind.

    The Windows App one-click mode is deliberately not a wildcard bind: the
    operator chooses the private interface, and an unassigned, loopback or
    public literal is refused instead of silently falling back.  The returned
    text is the normalised literal (IPv6 without brackets).
    """
    text = str(host or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if not text or text in WILDCARD_HOSTS:
        raise ValueError("--lan needs one explicit private --host address")
    try:
        address = ipaddress.ip_address(text)
    except ValueError as error:
        raise ValueError("--lan --host must be one private IP address literal") from error
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if address.is_loopback:
        raise ValueError("--lan --host must not be a loopback address")
    networks = PRIVATE_NETWORKS_V4 if address.version == 4 else PRIVATE_NETWORKS_V6
    if not any(address in network for network in networks):
        raise ValueError("--lan --host must be a private LAN address")
    return str(address)


def is_loopback_host(host):
    """Return whether ``host`` is one loopback IP literal."""
    try:
        address = ipaddress.ip_address(str(host).strip("[]"))
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_loopback


def pair_code_problem(code, *, minimum=1):
    """Return a client-safe reason a pair code cannot travel in the header."""
    if (
        not isinstance(code, str)
        or not code.strip()
        or not minimum <= len(code) <= 64
        or any(not 0x21 <= ord(character) <= 0x7E for character in code)
    ):
        return f"must be {minimum}-64 printable ASCII characters"
    return None


def read_pair_code_stdin(stream):
    """Read one bounded structured pair code from a private stdin pipe.

    The App generates a long token and writes it here instead of putting it in
    argv.  The line is intentionally small and the error never repeats the
    value, so a failing launch cannot dump the credential into a console log.
    """
    if not hasattr(stream, "readline"):
        raise ValueError("--pair-code-stdin needs a readable stdin pipe")
    line = stream.readline(PAIR_CODE_STDIN_LIMIT + 1)
    if not line:
        raise ValueError("--pair-code-stdin expected one JSON object line")
    if len(line) > PAIR_CODE_STDIN_LIMIT:
        raise ValueError("--pair-code-stdin input is too large")
    try:
        payload = json.loads(line)
    except (TypeError, json.JSONDecodeError) as error:
        raise ValueError("--pair-code-stdin must be one JSON object line") from error
    if not isinstance(payload, dict) or set(payload) != {"pair_code"}:
        raise ValueError('--pair-code-stdin needs exactly {"pair_code":"..."}')
    code = payload["pair_code"]
    if not isinstance(code, str):
        raise ValueError("--pair-code-stdin pair_code must be a string")
    return code


def _wait_for_stdin_shutdown(shutdown, shutdown_control):
    """Keep the stdin control sealed until active work naturally ends."""
    if shutdown_control is None:
        shutdown.set()
        return
    while True:
        try:
            prepared = shutdown_control.prepare_shutdown(hold=True)
        except Exception:  # noqa: BLE001 - never bypass the active gate
            time.sleep(0.1)
            continue
        if prepared.get("ok"):
            shutdown.set()
            return
        time.sleep(0.1)


def watch_shutdown_stdin(
    stream, shutdown, author_setup=None, lan_control=None, shutdown_control=None
):
    """Turn one owned stdin control line or EOF into a normal shutdown.

    ``--pair-code-stdin`` has already consumed exactly one line. The App owns
    the private pipe, including the local provider setup, the LAN listener
    attach/detach commands and shutdown.  EOF is also accepted because it is
    the crash-safe signal: the OS closes the pipe when the parent disappears.
    Any other line is never echoed; it simply waits for EOF so a malformed
    command cannot stop the server early.
    """
    try:
        while True:
            line = stream.readline(CONTROL_STDIN_LIMIT + 1)
            if not line:
                _wait_for_stdin_shutdown(shutdown, shutdown_control)
                return
            if len(line) <= CONTROL_STDIN_LIMIT:
                try:
                    payload = json.loads(line)
                except (TypeError, json.JSONDecodeError):
                    payload = None
                if payload == SHUTDOWN_COMMAND:
                    if shutdown_control is not None:
                        prepared = shutdown_control.prepare_shutdown()
                        if not prepared.get("ok"):
                            continue
                    shutdown.set()
                    return
                if payload == AUTHOR_SETUP_COMMAND and author_setup is not None:
                    threading.Thread(target=author_setup, daemon=True).start()
                    continue
                if (
                    lan_control is not None
                    and isinstance(payload, dict)
                    and payload.get("command") == LAN_OPEN_COMMAND
                ):
                    lan_control.attach_lan_from_control(payload)
                    continue
                if (
                    lan_control is not None
                    and payload == {"command": LAN_CLOSE_COMMAND}
                ):
                    lan_control.detach_lan()
                    continue
            while stream.read(4096):
                pass
            _wait_for_stdin_shutdown(shutdown, shutdown_control)
            return
    except (OSError, ValueError):
        _wait_for_stdin_shutdown(shutdown, shutdown_control)


def _shutdown_when_requested(shutdown, server):
    shutdown.wait()
    server.shutdown()


def session_layout(draft):
    """Return ``(workspace, output)`` for a project session or flat draft.

    ``workspace`` is what ``opencode_local.Session`` needs (a session root when
    ``stage.json`` exists, otherwise the flat draft).  ``output`` is the folder
    that owns ``version-*`` staging folders, matching
    ``opencode_local.parse_freeze_command``.
    """
    draft = Path(draft)
    if (draft / "stage.json").is_file():
        return draft, draft
    if draft.name == "project" and (draft.parent / "stage.json").is_file():
        return draft.parent, draft.parent
    return draft, draft.parent


def preview_event(message):
    """Parse the bridge's text protocol; ``None`` means the frame was invalid."""
    if message in PREVIEW_EVENTS:
        return message, None
    match = KEY_EVENT.match(message)
    if match is None or match.group(2) not in PREVIEW_EVENTS:
        return None
    return match.group(2), int(match.group(1))


def tls_context(cert, key):
    """Return a server TLS context for ``--tls-cert``/``--tls-key``.

    TLS 1.2 is the floor so an old client cannot negotiate down to a protocol
    this service has not considered. Certificate validation stays the client's
    job; a self-signed certificate is accepted only by a client that opts in.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context


def code_matches(supplied, expected):
    """Constant-time comparison that tolerates a non-ASCII header value."""
    if not isinstance(supplied, str) or not isinstance(expected, str):
        return False
    return secrets.compare_digest(
        supplied.encode("utf-8", "surrogatepass"),
        expected.encode("utf-8", "surrogatepass"),
    )


def _utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _redact(text):
    return opencode_local.redact(str(text))


def release_zip(folder):
    """Zip one verified local release folder into the flat six-file upload.

    The Android Workshop accepts exactly these names at the archive root; a
    stale or partial bundle folder is refused rather than zipped.
    """
    folder = Path(folder)
    names = sorted(path.name for path in folder.iterdir())
    if names != sorted(RELEASE_FILES) or not all(
        (folder / name).is_file() for name in RELEASE_FILES
    ):
        raise ValueError("release folder does not hold exactly the six upload files")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in RELEASE_FILES:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, (folder / name).read_bytes())
    return buffer.getvalue()


class WorkshopCli:
    """Run the workshop's existing helpers and parse their last JSON line."""

    def __init__(self, repo_root, *, python=None, diagnostics_root=None):
        self.repo_root = Path(repo_root)
        self.python = python or sys.executable
        self.diagnostics_root = (
            Path(diagnostics_root)
            if diagnostics_root is not None
            else self.repo_root / "build" / "workshop-diagnostics"
        )

    def _failure(self, script, *outputs):
        detail = _redact(diagnostic_text(*outputs)) or f"{script} failed without diagnostics"
        lines = detail.splitlines()
        cause = next((
            line for line in lines
            if re.search(r"overflowed by|undefined reference|multiple definition|will not fit", line, re.I)
        ), None)
        if cause is None:
            cause = next((
                line for line in lines
                if re.search(r"\b(?:fatal error|error|timed out)\b", line, re.I)
            ), lines[0])
        try:
            self.diagnostics_root.mkdir(parents=True, exist_ok=True)
            name = f"failure-{time.time_ns()}-{secrets.token_hex(4)}.log"
            path = self.diagnostics_root / name
            with path.open("x", encoding="utf-8") as stream:
                stream.write(detail + "\n")
        except OSError:
            location = "Diagnostic log could not be saved."
        else:
            location = f"Host diagnostic log (not in the author container): {path.resolve()}"
        excerpt = detail
        if len(excerpt) > 6000:
            excerpt = f"{detail[:2000]}\n[diagnostic excerpt shortened]\n{detail[-4000:]}"
        return CliDiagnosticError(f"{cause[:220]}\n{location}\n{excerpt}")

    def _run(
        self,
        script,
        arguments,
        *,
        stdin_text=None,
        timeout=CLI_TIMEOUT,
        limit=MAX_OUTPUT_BYTES,
        parse=True,
    ):
        command = [
            self.python,
            "-B",
            str(self.repo_root / "sdk" / script),
            *[str(argument) for argument in arguments],
        ]
        try:
            if stdin_text is None:
                result = subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=timeout,
                )
            else:
                result = subprocess.run(
                    command,
                    input=stdin_text.encode("utf-8"),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=timeout,
                )
        except FileNotFoundError as error:
            raise CliError(f"{script} is not available: {error}") from error
        except subprocess.TimeoutExpired as error:
            raise self._failure(
                script, f"{script} timed out", error.stdout, error.stderr
            ) from error
        output = result.stdout or b""
        if result.returncode:
            raise self._failure(
                script, result.stderr, output, f"exit status {result.returncode}"
            )
        if len(output) > limit:
            raise CliError(f"{script} returned more than {limit} bytes")
        if not parse:
            return None
        lines = [line for line in output.decode("utf-8", "replace").splitlines() if line.strip()]
        if not lines:
            raise CliError(f"{script} produced no JSON")
        try:
            return json.loads(lines[-1])
        except json.JSONDecodeError as error:
            raise CliError(f"{script} did not return JSON") from error

    def versions(self, image):
        return self._run("workshop/version_store.py", ["list", image])

    def restore(self, image, version_id, destination):
        return self._run(
            "workshop/version_store.py",
            ["restore", image, version_id, destination],
            timeout=RESTORE_TIMEOUT,
        )

    def build(self, snapshot, export):
        return self._run(
            "container/local_app.py",
            ["build-a7", snapshot, export],
            timeout=BUILD_TIMEOUT,
        )

    def build_bw16(self, snapshot, export):
        return self._run(
            "container/local_app.py",
            ["build-bw16", snapshot, export],
            timeout=BW16_BUILD_TIMEOUT,
        )

    def local_release(self, app, bw16, version, out):
        return self._run(
            "workshop/firmware_bundle.py",
            [
                "--app", app,
                "--bw16", bw16,
                "--version", version,
                "--channel", "dev",
                "--out", out,
            ],
            timeout=BUNDLE_TIMEOUT,
        )

    def stage_receipt(self, stage, receipt):
        return self._run(
            "workshop/stage_receipt.py",
            [stage],
            stdin_text=json.dumps(receipt, ensure_ascii=True) + "\n",
            parse=False,
        )

    def publish(self, image, stage):
        return self._run("workshop/version_store.py", ["publish", image, stage])

    def bundle(self, image, version_id):
        return self._run(
            "workshop/version_store.py",
            ["bundle", image, version_id],
            timeout=CLI_TIMEOUT,
            limit=MAX_BUNDLE_BYTES,
        )


class _PreviewSession:
    """One client's own emulator child and the signal that stops it."""

    def __init__(self):
        self.stop = threading.Event()
        self.websocket = None
        self._lock = threading.Lock()

    def attach(self, websocket):
        with self._lock:
            self.websocket = websocket
            stopped = self.stop.is_set()
        if stopped:
            websocket.close()

    def request_stop(self):
        self.stop.set()
        with self._lock:
            websocket = self.websocket
        if websocket is not None:
            websocket.close()


class _FrameSource:
    """Read exact 1024-byte frames from a child without blocking forever."""

    def __init__(self, stream):
        self._stream = stream
        self._lock = threading.Lock()
        self._ready = threading.Condition(self._lock)
        self._buffer = bytearray()
        self._eof = False
        self._closed = False
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self):
        try:
            while True:
                # read1 returns whatever is available instead of waiting for
                # the full buffer, so the first frame is not delayed.
                chunk = self._stream.read1(4096)
                if not chunk:
                    break
                with self._ready:
                    self._buffer += chunk
                    self._ready.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            with self._ready:
                self._eof = True
                self._ready.notify_all()

    def read_frame(self, timeout):
        deadline = time.monotonic() + max(0.0, timeout)
        with self._ready:
            while len(self._buffer) < FRAME_BYTES:
                if self._closed:
                    raise PreviewClosed("preview stream was closed")
                if self._eof:
                    raise PreviewClosed("preview exited before a frame")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PreviewTimeout("preview produced no frame in time")
                self._ready.wait(remaining)
            frame = bytes(self._buffer[:FRAME_BYTES])
            del self._buffer[:FRAME_BYTES]
            return frame

    def close(self):
        with self._ready:
            self._closed = True
            self._ready.notify_all()
        try:
            self._stream.close()
        except (OSError, ValueError):
            pass


class _WebSocket:
    """Minimal RFC 6455 server endpoint: binary frames and UTF-8 text only."""

    def __init__(self, connection):
        self._socket = connection
        self._send_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed = False
        # Bound a stalled peer's send without affecting the select-based reads.
        try:
            self._socket.settimeout(30.0)
        except OSError:
            pass

    def _send_locked(self, opcode, payload):
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length <= 0xFFFF:
            header.append(126)
            header += length.to_bytes(2, "big")
        else:
            header.append(127)
            header += length.to_bytes(8, "big")
        if self._closed:
            raise PreviewClosed("preview socket is closed")
        self._socket.sendall(bytes(header) + payload)

    def _send(self, opcode, payload):
        with self._send_lock:
            self._send_locked(opcode, payload)

    def send_binary(self, payload):
        self._send(0x2, payload)

    def send_text(self, text):
        self._send(0x1, text.encode("utf-8"))

    def _read_exact(self, size, deadline):
        data = bytearray()
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("websocket read timed out")
            readable, _, _ = select.select([self._socket], [], [], remaining)
            if not readable:
                raise socket.timeout("websocket read timed out")
            chunk = self._socket.recv(size - len(data))
            if not chunk:
                raise PreviewClosed("preview client closed")
            data += chunk
        return bytes(data)

    def _read_frame(self, deadline):
        first = self._read_exact(2, deadline)
        final = bool(first[0] & 0x80)
        opcode = first[0] & 0x0F
        masked = bool(first[1] & 0x80)
        length = first[1] & 0x7F
        if length == 126:
            length = int.from_bytes(self._read_exact(2, deadline), "big")
        elif length == 127:
            length = int.from_bytes(self._read_exact(8, deadline), "big")
        if length > MAX_WS_PAYLOAD:
            raise PreviewClosed("websocket message is too large")
        if not masked:
            raise PreviewClosed("websocket client frame is not masked")
        mask = self._read_exact(4, deadline)
        payload = self._read_exact(length, deadline)
        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        return final, opcode, payload

    def receive(self, timeout):
        """Return ``("text", payload)``, ``("binary", payload)`` or ``("close", b"")``."""
        deadline = time.monotonic() + max(0.0, timeout)
        fragments = bytearray()
        while True:
            final, opcode, payload = self._read_frame(deadline)
            if opcode == 0x8:  # close
                return "close", b""
            if opcode == 0x9:  # ping
                self._send(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x0:  # continuation
                if not fragments:
                    raise PreviewClosed("unexpected websocket continuation")
                fragments += payload
                if len(fragments) > MAX_WS_PAYLOAD:
                    raise PreviewClosed("websocket message is too large")
                if final:
                    return "text", bytes(fragments)
                continue
            if opcode not in (0x1, 0x2):
                raise PreviewClosed("unsupported websocket opcode")
            if opcode == 0x2:
                # The bridge protocol is text-only; a binary message is invalid.
                return "binary", payload
            if not final:
                fragments = bytearray(payload)
                continue
            return "text", payload

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            acquired = self._send_lock.acquire(timeout=0.2)
            try:
                if acquired:
                    try:
                        self._socket.settimeout(0.2)
                    except OSError:
                        pass
                    try:
                        self._send_locked(0x8, b"")
                    except (OSError, PreviewClosed):
                        pass
                self._closed = True
            finally:
                if acquired:
                    self._send_lock.release()
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._socket.close()
            except OSError:
                pass


class WorkshopBackend:
    """State and protocol for one workshop session exposed on one address."""

    def __init__(
        self,
        *,
        draft,
        host="127.0.0.1",
        port=DEFAULT_PORT,
        code=None,
        image=None,
        session=None,
        cli=None,
        advertise=None,
        repo_root=None,
        preview_command=None,
        lan_freeze=None,
        print_code=True,
        scheme="http",
        lan_mode=False,
        lan_authoring=False,
        session_factory=None,
        author_web=False,
        single_owner=False,
    ):
        self.draft = Path(draft)
        self.repo_root = Path(repo_root or Path(__file__).resolve().parents[2])
        self.lan_mode = bool(lan_mode)
        self.lan_authoring = bool(lan_authoring)
        self.author_web = bool(author_web)
        self.single_owner = bool(single_owner)
        if self.single_owner and self.lan_mode:
            raise ValueError("Single-owner mode is not a LAN bind")
        if self.single_owner:
            # The owner always keeps one loopback listener and lazily starts
            # the one shared OpenCode container; the LAN listener is attached
            # later.  The original web page is part of this contract.
            self.author_web = True
        if self.author_web and not (self.lan_authoring or self.single_owner):
            raise ValueError("Shared web authoring requires authoring")
        if self.lan_authoring and not self.lan_mode:
            raise ValueError("Scoped authoring is a LAN-only opt-in")
        if self.single_owner and not is_loopback_host(host):
            raise ValueError("The single-owner backend must bind loopback")
        self.host = lan_bind_host(host) if self.lan_mode else host
        self.port = int(port)
        if self.lan_mode:
            # A different advertised address would tell clients to look
            # somewhere this process is not listening.  Keep it identical to
            # the one validated bind address rather than silently widening or
            # redirecting the contract.
            if advertise is not None:
                try:
                    advertised = lan_bind_host(advertise)
                except ValueError as error:
                    raise ValueError(
                        "LAN mode must advertise its bound private address"
                    ) from error
                if advertised != self.host:
                    raise ValueError(
                        "LAN mode must advertise its bound private address"
                    )
            self.advertise = self.host
        else:
            self.advertise = advertise or advertised_host(host)
        if self.single_owner:
            self.advertise = self.host
        if not code:
            # A LAN or owner caller that omits the code still gets a strong
            # hidden token; six digits remain a dev-only convenience.
            self.code = (
                secrets.token_urlsafe(32)
                if (self.lan_mode or self.single_owner)
                else f"{secrets.randbelow(1_000_000):06d}"
            )
        else:
            self.code = code
        self._print_code = bool(print_code)
        self.scheme = "https" if scheme == "https" else "http"
        self.image = image
        if self.lan_mode and not self.lan_authoring and session is not None:
            # Default LAN has no authoring pane, so it must not start or pause
            # an OpenCode container.  Refuse instead of quietly keeping a
            # container alive for a freeze sequence that no longer uses it.
            raise ValueError("LAN mode does not start an authoring session")
        if (self.lan_authoring or self.single_owner) and session_factory is None:
            raise ValueError("Scoped authoring needs a scoped session factory")
        if (self.lan_authoring or self.single_owner) and session is not None:
            if not is_loopback_host(getattr(session, "host", None)):
                raise ValueError(
                    "Scoped authoring sessions must publish on a loopback address"
                )
            if getattr(session, "tools", False):
                raise ValueError(
                    "Scoped authoring sessions cannot expose the full tool channel"
                )
        if session_factory is not None and (self.lan_authoring or self.single_owner):
            factory = session_factory

            def session_factory():
                created = factory()
                if not is_loopback_host(getattr(created, "host", None)):
                    try:
                        created.close()
                    except Exception:  # noqa: BLE001 - keep the boundary error
                        pass
                    raise opencode_local.RunnerError(
                        "The scoped session must publish on a loopback address"
                    )
                if getattr(created, "tools", False):
                    try:
                        created.close()
                    except Exception:  # noqa: BLE001 - keep the boundary error
                        pass
                    raise opencode_local.RunnerError(
                        "The scoped session cannot expose the full tool channel"
                    )
                return created
        self.session = session
        self._session_factory = session_factory
        self.cli = cli or WorkshopCli(self.repo_root)
        self.workspace, self.output_root = session_layout(self.draft)
        self.shared = shared_tasks.SharedWorkshopStore(
            self.output_root / "shared-workshop"
        )
        self.device_tasks = device_task_service.DeviceTaskService(self.shared, self._shared_release)
        self.script_store = script_store_module.ScriptStore(
            self.output_root / "shared-workshop" / "scripts"
        )
        self.inspect_wait_seconds = 3.0
        self.script_wait_seconds = 8.0
        self.opencode = None
        self._lan_freeze = lan_freeze
        self.candidates = candidate_store.CandidateStore(self.output_root)
        # Released IDs are remembered so a later bundle or preview answers 404
        # instead of falling through to the archive helper.
        self.released = self.candidates.released
        self._preview_condition = threading.Condition()
        self._preview_sessions = set()
        self._preview_close = threading.Event()
        self._lock = threading.Lock()
        self._work_lock = threading.Lock()
        self._code_lock = threading.Lock()
        self._chat_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._chat_id = f"ses{secrets.token_hex(12)}"
        self._chat_ready = False
        self._chat_generation = 0
        self._chat_starting = False
        self._chat_busy = False
        self._chat_cancel = threading.Event()
        self._proposal_lock = threading.Lock()
        self._proposal = None
        self._author_preview = None
        self._web_tickets = {}
        self._web_clients = {}
        self._lan_lock = threading.Lock()
        self._lan_server = None
        self._lan_thread = None
        self._lan_code = None
        self._lan_host = None
        self._lan_port = None
        self._lan_error = None
        self._lan_streams = set()
        self._lan_connections = set()
        self._lan_streams_lock = threading.Lock()
        self._lan_preview_closers = set()
        self._code_failures = {}
        self._preview_command = preview_command or self._default_preview_command
        self._started = False
        self._closed = False
        self._lifecycle_lock = threading.RLock()
        self._active_operations = 0
        self._active_author_tools = 0
        self._active_preview_operations = 0
        self._quiescing = False
        self._shutdown_prepared = False

    # -- access --------------------------------------------------------

    def code_status(self, client_ip, supplied, scope="local"):
        """Return ``(http_status, retry_after)`` for one access-code attempt.

        A correct code clears that peer's failures. A wrong code returns 403
        until the window holds ``MAX_CODE_FAILURES`` entries, then the peer is
        locked out with 429 for ``CODE_LOCKOUT_SECONDS``. The table is bounded;
        when it is full of active peers, new peers fail closed.  The local
        owner and the attached LAN listener never accept each other's token.
        """
        now = time.monotonic()
        key = f"{scope}:{client_ip or ''}"
        token = self._scope_token(scope)
        with self._code_lock:
            entry = self._code_failures.get(key)
            if entry is not None and entry["locked_until"] > now:
                return 429, max(1, int(entry["locked_until"] - now + 0.999))
            if token is not None and code_matches(supplied, token):
                self._code_failures.pop(key, None)
                return 200, 0
            if entry is None:
                if len(self._code_failures) >= MAX_TRACKED_CLIENTS:
                    self._prune_code_failures(now)
                    if len(self._code_failures) >= MAX_TRACKED_CLIENTS:
                        return 429, CODE_LOCKOUT_SECONDS
                entry = {"failures": deque(), "locked_until": 0.0}
                self._code_failures[key] = entry
            failures = entry["failures"]
            failures.append(now)
            while failures and now - failures[0] > CODE_FAILURE_WINDOW:
                failures.popleft()
            if len(failures) >= MAX_CODE_FAILURES:
                entry["locked_until"] = now + CODE_LOCKOUT_SECONDS
                failures.clear()
                return 429, CODE_LOCKOUT_SECONDS
            return 403, 0

    def _prune_code_failures(self, now):
        for key, entry in list(self._code_failures.items()):
            if entry["locked_until"] <= now and (
                not entry["failures"]
                or now - entry["failures"][-1] > CODE_FAILURE_WINDOW
            ):
                del self._code_failures[key]

    def _scope_token(self, scope):
        if scope == "lan":
            return self._lan_code
        return self.code

    # -- LAN sharing lifecycle ----------------------------------------

    def attach_lan_from_control(self, payload):
        """Handle one bounded private-stdin ``lan-open`` command.

        stdin has no reply channel, so a failure is kept as a client-safe
        status string that the loopback owner can read from ``lan_status``.
        """
        if set(payload) != {"command", "host", "port", "pair_code"}:
            self._lan_error = "lan-open needs host, port and pair_code"
            return False
        if not isinstance(payload["host"], str) or not isinstance(
            payload["pair_code"], str
        ):
            self._lan_error = "lan-open needs string host and pair_code"
            return False
        try:
            self.attach_lan(payload["host"], payload["port"], payload["pair_code"])
        except (TypeError, ValueError, OSError, ApiError) as error:
            self._lan_error = self.redact(error)
            return False
        self._lan_error = None
        return True

    def attach_lan(self, host, port, code):
        """Bind the optional private LAN listener onto the same owner.

        The caller owns the token in the private pipe.  The listener shares the
        one session and the one workspace; it never exposes the upstream
        OpenCode port or the loopback owner token.
        """
        if not self.single_owner:
            raise ApiError(404, "LAN sharing is not available")
        bind = lan_bind_host(host)
        problem = pair_code_problem(code, minimum=PAIR_CODE_MIN_LAN)
        if problem is not None:
            raise ValueError(f"LAN pair code {problem}")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("LAN port must be 1-65535")
        with self._lan_lock:
            if self._closed:
                raise ApiError(503, "Workshop is closing")
            if self._lan_server is not None:
                raise ApiError(409, "LAN sharing is already open")
            server = None
            try:
                server_class = _ServerV6 if ":" in bind else _Server
                server = server_class(
                    (bind, port), self, scope="lan"
                )
            except OSError as error:
                raise ApiError(
                    503,
                    self.redact(f"Cannot bind the LAN workshop address: {error}"),
                ) from error
            actual_port = server.server_address[1]
            server.public_api = f"http://{opencode_local.url_host(bind)}:{actual_port}/"
            self._lan_code = code
            self._lan_host = bind
            self._lan_port = actual_port
            self._lan_server = server
            self._lan_error = None
            self._revoke_lan_access_locked()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            self._lan_thread = thread
            thread.start()
            return {
                "ok": True,
                "attached": True,
                "api": server.public_api,
                "host": bind,
                "port": actual_port,
            }

    def detach_lan(self):
        """Close the LAN listener and revoke every mobile credential/stream.

        The loopback owner, its OpenCode container and its local web session
        are deliberately left running.
        """
        with self._lan_lock:
            server = self._lan_server
            thread = self._lan_thread
            self._lan_server = None
            self._lan_thread = None
            self._lan_code = None
            self._lan_host = None
            self._lan_port = None
            self._lan_error = None
            self._revoke_lan_access_locked()
            with self._lan_streams_lock:
                connections = list(self._lan_connections)
                self._lan_connections.clear()
                streams = list(self._lan_streams)
                self._lan_streams.clear()
                closers = list(self._lan_preview_closers)
                self._lan_preview_closers.clear()
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        for stream in streams:
            try:
                stream.close()
            except Exception:  # noqa: BLE001 - revocation must continue
                pass
        for closer in closers:
            try:
                closer()
            except Exception:  # noqa: BLE001 - revocation must continue
                pass
        if server is not None:
            try:
                server.shutdown()
            except Exception:  # noqa: BLE001 - keep closing the rest
                pass
            try:
                server.server_close()
            except Exception:  # noqa: BLE001 - keep closing the rest
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        return {"ok": True, "attached": False}

    def _revoke_lan_access_locked(self):
        with self._chat_lock:
            self._web_tickets = {
                key: value
                for key, value in self._web_tickets.items()
                if value[2] != "lan"
            }
            self._web_clients = {
                key: value
                for key, value in self._web_clients.items()
                if value[1] != "lan"
            }

    def lan_status(self):
        with self._lan_lock:
            attached = self._lan_server is not None
            return {
                "ok": True,
                "available": self.single_owner,
                "attached": attached,
                "api": (
                    self._lan_server.public_api
                    if attached and hasattr(self._lan_server, "public_api")
                    else None
                ),
                "error": self._lan_error,
            }

    def register_lan_stream(self, server, response):
        return self._register_lan_connection(server, self._lan_streams, response)

    def unregister_lan_stream(self, response):
        with self._lan_streams_lock:
            self._lan_streams.discard(response)

    def register_lan_preview(self, server, closer):
        return self._register_lan_connection(server, self._lan_preview_closers, closer)

    def _register_lan_connection(self, server, connections, connection):
        with self._lan_lock:
            if self.single_owner and self._lan_server is not server:
                return False
            with self._lan_streams_lock:
                connections.add(connection)
            return True

    def unregister_lan_preview(self, closer):
        with self._lan_streams_lock:
            self._lan_preview_closers.discard(closer)

    # -- lifecycle -----------------------------------------------------

    def _default_preview_command(self, snapshot):
        return [
            sys.executable,
            "-B",
            str(self.repo_root / "sdk/container/local_app.py"),
            "preview",
            str(snapshot),
            "--stream",
        ]

    def redact(self, text):
        text = _redact(text)
        session = self.session
        if session is not None and hasattr(session, "redact"):
            try:
                text = session.redact(text)
            except Exception:  # noqa: BLE001 - diagnostics must not fail a request
                pass
        return text

    @property
    def authoring(self):
        return self.single_owner or not self.lan_mode or self.lan_authoring

    def start(self):
        """Start the OpenCode session through the existing runner.

        LAN mode never starts one at launch.  Default LAN has no authoring
        pane; the explicit LAN authoring opt-in starts its loopback-only
        container lazily on the first authenticated chat request.  That keeps
        a startup timeout from leaving a published container behind.
        """
        if self._started:
            return self.opencode
        if self.lan_mode:
            self._started = True
            return None
        if self.single_owner:
            # The owner listener starts without a container; the desktop entry
            # starts the one shared session lazily on its first request.
            self._started = True
            return None
        if self.session is None:
            raise ApiError(503, "No OpenCode session is configured")
        try:
            ready = self.session.start()
        except opencode_local.RunnerError as error:
            raise ApiError(503, self.redact(error)) from error
        if not isinstance(ready, dict) or not isinstance(ready.get("url"), str):
            raise ApiError(502, "OpenCode did not report a session URL")
        self.opencode = {
            "url": ready["url"],
            "pair_url": ready.get("pair_url"),
            "port": ready.get("port"),
        }
        self._started = True
        return self.opencode

    def start_line(self, port=None):
        actual_port = self.port if port is None else int(port)
        line = {
            "ok": True,
            "app": APP_NAME,
            "api": f"{self.scheme}://{opencode_local.url_host(self.advertise)}:{actual_port}/",
            "code": (
                self.code
                if self._print_code and not self.single_owner
                else "***"
            ),
            "mode": (
                MODE_OWNER
                if self.single_owner
                else MODE_LAN if self.lan_mode else MODE_DEV
            ),
            "authoring": self.authoring,
            "features": self.features(),
            "version": VERSION,
        }
        if not self.lan_mode and not self.single_owner:
            if self.opencode is None:
                raise ApiError(503, "OpenCode session is not running")
            line["opencode"] = {
                "url": self.opencode["url"],
                # The pairing link is a credential too. With --hide-code it is
                # replaced, and a client can request a fresh one via /api/pair.
                "pair_url": self.opencode["pair_url"] if self._print_code else None,
            }
        return line

    def features(self):
        if self.single_owner:
            return list(SINGLE_OWNER_FEATURES)
        if not self.lan_mode:
            return list(DEV_FEATURES)
        features = list(LAN_AUTHORING_FEATURES if self.lan_authoring else LAN_FEATURES)
        if self.author_web:
            features.append("author-web")
        return features

    def make_server(self, host=None, port=None):
        if self.lan_mode:
            if host is not None:
                try:
                    normalized = lan_bind_host(host)
                except ValueError as error:
                    raise ValueError(
                        "LAN mode cannot bind that address"
                    ) from error
                if normalized != self.host:
                    raise ValueError(
                        "LAN mode binds only its configured private address"
                    )
            address_host = self.host
        elif self.single_owner:
            if host is not None and not is_loopback_host(host):
                raise ValueError("The single-owner listener must bind loopback")
            address_host = host or self.host
        else:
            address_host = host or self.host
        address = (address_host, self.port if port is None else int(port))
        server_class = _ServerV6 if ":" in str(address[0]) else _Server
        server = server_class(address, self)
        self.port = server.server_address[1]
        server.public_api = (
            f"{self.scheme}://{opencode_local.url_host(address_host)}:"
            f"{server.server_address[1]}/"
        )
        return server

    def close(self):
        with self._lifecycle_lock:
            self._quiescing = True
            if not self._shutdown_prepared:
                try:
                    busy = self._shutdown_busy_locked()
                except Exception as error:  # noqa: BLE001 - keep the write guard
                    self._quiescing = False
                    return {
                        "ok": False,
                        "active": ["shared-tasks"],
                        "error": self.redact(
                            f"Cannot read shared task state; the container was kept: {error}"
                        ),
                    }
                if busy:
                    self._quiescing = False
                    return {
                        "ok": False,
                        "active": busy,
                        "error": "工坊还有任务、构建或创作操作正在进行，拒绝关闭。",
                    }
            self._shutdown_prepared = True
        pending_error = self._invalidate_pending_best_effort()
        self.detach_lan()
        with self._close_lock:
            with self._chat_lock:
                session = self.session
                self.session = None
                self._chat_ready = False
                self._chat_generation += 1
                self._chat_cancel.set()
                self._clear_proposal()
                self._web_tickets.clear()
                self._web_clients.clear()
            cleanup = {"ok": True}
            if session is not None:
                try:
                    cleanup = session.close()
                except Exception as error:  # noqa: BLE001 - report, keep going
                    cleanup = {"ok": False, "error": self.redact(error)}
                if not cleanup.get("ok"):
                    # Preserve the handle so a caller can retry the same
                    # owner-specific stop/removal instead of starting a second
                    # container with this name.
                    with self._chat_lock:
                        if self.session is None:
                            self.session = session
            candidate_error = None
            if not self._closed:
                if self.stop_preview():
                    self.candidates.discard_all()
                    pending = self.candidates.pending_cleanup_count()
                    if pending:
                        candidate_error = (
                            f"{pending} discarded workshop staging folder(s) could not be "
                            "removed; they were kept for retry."
                        )
                    else:
                        self._closed = True
                else:
                    sys.stderr.write(
                        "workshop preview cleanup timed out; candidates were kept\n"
                    )
                    sys.stderr.flush()
            errors = []
            active = list(cleanup.get("active", []))
            if not cleanup.get("ok") and cleanup.get("error"):
                errors.append(str(cleanup["error"]))
            if pending_error:
                errors.append(f"Shared pending tasks could not be invalidated: {pending_error}")
            if not self._closed:
                if candidate_error is not None:
                    active.append("candidates")
                    errors.append(candidate_error)
                else:
                    active.append("preview")
                    errors.append("工坊预览未能在限时内结束，候选与 stage 已保留。")
            if errors:
                return {"ok": False, "active": active, "error": "; ".join(errors)}
            return cleanup

    def _invalidate_pending_best_effort(self):
        try:
            self.shared.invalidate_pending()
        except Exception as error:  # noqa: BLE001 - close must still clean up
            return self.redact(error)
        return None

    def close_for_exit(self, timeout=None):
        """Seal new work, wait a bounded time and reclaim process resources.

        An interactive close still refuses active writes or builds.  Process
        exit has no caller left to retry, so this path holds the same gate and
        waits for registered work to finish instead of cancelling it.  If the
        deadline passes, active stages and the session handle are kept and
        reported rather than destroyed underneath a running operation.
        """
        limit = FINAL_SHUTDOWN_TIMEOUT if timeout is None else timeout
        deadline = time.monotonic() + max(0.0, float(limit))
        while True:
            result = self.prepare_shutdown(hold=True)
            if result["ok"]:
                cleanup = self.close()
                if cleanup.get("ok"):
                    return cleanup
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {
                        "ok": False,
                        "prepared": True,
                        "active": list(cleanup.get("active", [])),
                        "error": cleanup.get("error")
                        or "Workshop cleanup did not finish before the final deadline.",
                    }
                time.sleep(min(FINAL_SHUTDOWN_POLL, remaining))
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "ok": False,
                    "prepared": False,
                    "active": list(result.get("active", [])),
                    "error": result.get("error")
                    or "Workshop work did not finish before the final cleanup deadline.",
                }
            time.sleep(min(FINAL_SHUTDOWN_POLL, remaining))

    # -- protocol ------------------------------------------------------

    def health(self):
        return {
            "ok": True,
            "app": APP_NAME,
            "version": VERSION,
            "mode": (
                MODE_OWNER
                if self.single_owner
                else MODE_LAN if self.lan_mode else MODE_DEV
            ),
            "authoring": self.authoring,
            "features": self.features(),
        }

    def _shutdown_busy_locked(self):
        busy = []
        if self._active_operations:
            busy.append("request")
        if self._active_author_tools:
            busy.append("author-tool")
        if self._active_preview_operations:
            busy.append("preview")
        if self._work_lock.locked():
            busy.append("build")
        with self._chat_lock:
            if self._chat_starting:
                busy.append("chat-starting")
            if self._chat_busy:
                busy.append("chat")
        for task in self.shared.list_tasks()["tasks"]:
            if task.get("status") in ("accepted", "running"):
                busy.append(f"shared-task:{task.get('id', '')}")
        return busy

    def prepare_shutdown(self, *, hold=False):
        """Seal new work and report whether the workshop is idle.

        The gate is set before the check so a request cannot pass the old
        state and start work while shutdown is deciding.  Active work is
        never cancelled: the caller must retry after it finishes.  ``hold``
        keeps new work sealed while a stdin waiter retries.
        """
        with self._lifecycle_lock:
            self._quiescing = True
            if self._shutdown_prepared:
                result = {"ok": True, "prepared": True, "active": []}
            else:
                try:
                    busy = self._shutdown_busy_locked()
                except Exception as error:  # noqa: BLE001 - keep the write guard
                    if not hold:
                        self._quiescing = False
                    return {
                        "ok": False,
                        "prepared": False,
                        "active": ["shared-tasks"],
                        "error": self.redact(
                            f"Cannot read shared task state; shutdown is blocked: {error}"
                        ),
                    }
                if busy:
                    if not hold:
                        self._quiescing = False
                    result = {
                        "ok": False,
                        "prepared": False,
                        "active": busy,
                        "error": "工坊还有任务、构建或创作操作正在进行，暂时不能关闭。",
                    }
                else:
                    self._shutdown_prepared = True
                    result = {"ok": True, "prepared": True, "active": []}
        return result

    def cancel_shutdown(self):
        with self._lifecycle_lock:
            self._quiescing = False
            self._shutdown_prepared = False
        return {"ok": True, "prepared": False}

    def begin_request_operation(self, path, method):
        if not self._is_workshop_mutation(path, method):
            return False
        with self._lifecycle_lock:
            if self._quiescing:
                raise ApiError(423, "Workshop is shutting down")
            self._active_operations += 1
        return True

    def begin_author_proxy(self, method):
        """Register one author-gateway mutation until its proxy call returns.

        Static GET/HEAD streams stay outside this counter so an idle author
        page is not treated as permanent work.
        """
        if method not in ("POST", "PUT", "PATCH", "DELETE"):
            return False
        with self._lifecycle_lock:
            if self._quiescing:
                raise ApiError(423, "Workshop is shutting down")
            self._active_operations += 1
        return True

    def begin_preview_operation(self):
        """Register preview startup so a concurrent shutdown refuses."""
        with self._lifecycle_lock:
            if self._quiescing:
                raise ApiError(423, "Workshop is shutting down")
            self._active_preview_operations += 1
        return True

    def end_preview_operation(self):
        with self._lifecycle_lock:
            if self._active_preview_operations > 0:
                self._active_preview_operations -= 1

    def begin_preview_activity(self):
        """Register one already-open preview input operation.

        Returns False after shutdown has sealed work; the preview then stops
        instead of performing another write.
        """
        with self._lifecycle_lock:
            if self._quiescing:
                return False
            self._active_preview_operations += 1
        return True

    def end_request_operation(self, started):
        if not started:
            return
        with self._lifecycle_lock:
            if self._active_operations > 0:
                self._active_operations -= 1

    @staticmethod
    def _is_workshop_mutation(path, method):
        if method not in ("POST", "PUT", "PATCH", "DELETE"):
            return path.startswith("/api/clients/tasks/") and path.endswith("/release")
        if re.fullmatch(
            r"/api/clients/tasks/[0-9a-f]{32}/(?:accept|reject)", path
        ):
            return True
        if re.fullmatch(r"/api/clients/tasks/[0-9a-f]{32}/release", path):
            return True
        if path in {
            "/api/chat/start",
            "/api/chat/web",
            "/api/chat/message",
            "/api/chat/proposal/open",
            "/api/script-clients/register",
            "/api/script-clients/sync",
            "/api/clients/register",
            "/api/shared/check",
            "/api/shared/tasks/flash",
            "/api/freeze",
            "/api/open",
            "/api/release",
            "/api/build",
            "/api/local-release",
        }:
            return True
        return False

    def _refuse_hidden_authoring(self):
        if self.lan_mode:
            # The stock loopback pairing credential is never a native LAN API response.
            raise ApiError(404, "Stock OpenCode web is not exposed in LAN mode")

    def session_info(self):
        self._refuse_hidden_authoring()
        if self.opencode is None:
            raise ApiError(503, "OpenCode session is not running")
        return {
            "ok": True,
            "url": self.opencode["url"],
            "pair_url": self.opencode["pair_url"],
            "port": self.opencode["port"],
        }

    def pair(self):
        """Issue a fresh pairing link from the running OpenCode session."""
        self._refuse_hidden_authoring()
        if self.opencode is None or self.session is None:
            raise ApiError(503, "OpenCode session is not running")
        try:
            value = self.session.new_pair_url()
        except opencode_local.RunnerError as error:
            raise ApiError(503, self.redact(error)) from error
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("pair_url"), str)
            or not value["pair_url"]
        ):
            raise ApiError(502, "OpenCode did not issue a pairing link")
        expires_in = value.get("expires_in")
        return {
            "pair_url": value["pair_url"],
            "expires_in": expires_in if type(expires_in) is int and expires_in > 0 else None,
        }

    # -- scoped chat ---------------------------------------------------

    def _require_lan_chat(self):
        if not (self.lan_authoring or self.single_owner):
            raise ApiError(404, "Scoped chat is not enabled")

    def _require_chat_started(self):
        self._require_lan_chat()
        if not self._chat_ready or self.session is None:
            raise ApiError(409, "Scoped chat is not running")

    def _opencode_chat(
        self,
        path,
        *,
        method="GET",
        body=None,
        timeout=CHAT_TIMEOUT,
        session=None,
    ):
        session = self.session if session is None else session
        if session is None:
            raise ApiError(409, "Scoped chat is not running")
        try:
            status, value = opencode_local.http_json(
                f"{session.url}api/{path}",
                method=method,
                password=session.password,
                body=body,
                timeout=timeout,
            )
        except opencode_local.RunnerError as error:
            # Never echo the loopback URL/port back across the LAN listener.
            raise ApiError(
                502,
                "OpenCode chat is not reachable on the loopback port",
            ) from error
        return status, value

    def chat_status(self):
        self._require_lan_chat()
        return {
            "ok": True,
            "available": True,
            "started": bool(self._chat_ready and self.session is not None),
        }

    def chat_start(self):
        self._require_lan_chat()
        with self._chat_lock:
            if self._closed:
                raise ApiError(503, "Workshop is closing")
            if self._chat_ready and self.session is not None:
                return {"ok": True, "started": True}
            if self._chat_starting:
                raise ApiError(409, "Scoped chat is already starting")
            if self._chat_busy:
                raise ApiError(409, "Scoped chat is busy")
            if self.session is not None:
                raise ApiError(
                    503,
                    "The previous OpenCode container is still being cleaned up",
                )
            try:
                session = self._session_factory()
            except (opencode_local.RunnerError, OSError, ValueError) as error:
                raise ApiError(503, self.redact(error)) from error
            self._clear_proposal()
            self._chat_generation += 1
            generation = self._chat_generation
            self.session = session
            if hasattr(session, "proposal"):

                def proposal_callback(
                    arguments, *, session_id=None, generation=generation, expected_session=session
                ):
                    return self.propose_phone_write(
                        arguments,
                        expected_generation=generation,
                        expected_session=expected_session,
                        session_id=session_id,
                    )

                session.proposal = proposal_callback
            if self.author_web:
                session.author_tool = lambda name, arguments, *, session_id=None: (
                    self.author_tool(
                        name, arguments, generation, session, session_id=session_id
                    )
                )
            self._chat_starting = True
            self._chat_cancel.clear()
        try:
            session.start()
            with self._chat_lock:
                cancelled = self._closed or self._chat_cancel.is_set()
            if cancelled:
                raise ApiError(409, "Scoped chat start was cancelled")
            selected_model = AUTHOR_WEB_MODEL if self.author_web else CHAT_MODEL
            status, value = opencode_local.http_json(
                f"{session.url}api/session",
                method="POST",
                password=session.password,
                body={
                    "id": self._chat_id,
                    "title": "Crabit App Workshop",
                    "location": {"directory": "/workspace"},
                    "model": dict(selected_model),
                },
                timeout=CHAT_TIMEOUT,
            )
            data = value.get("data") if isinstance(value, dict) else None
            model = data.get("model") if isinstance(data, dict) else None
            if (
                status != 200
                or not isinstance(data, dict)
                or data.get("id") != self._chat_id
                or not isinstance(model, dict)
                or model.get("id") != selected_model["id"]
                or model.get("providerID") != selected_model["providerID"]
            ):
                raise ApiError(
                    502,
                    "OpenCode did not create the scoped chat with the requested model",
                )
            with self._chat_lock:
                cancelled = self._closed or self._chat_cancel.is_set()
                if not cancelled:
                    self._chat_ready = True
            if cancelled:
                raise ApiError(409, "Scoped chat start was cancelled")
            return {"ok": True, "started": True}
        except BaseException as error:
            with self._chat_lock:
                self._chat_ready = False
                self._chat_generation += 1
                self._clear_proposal()
            cleanup = {"ok": True}
            try:
                cleanup = session.close()
            except Exception as close_error:  # noqa: BLE001 - keep the first error
                cleanup = {"ok": False, "error": self.redact(close_error)}
            with self._chat_lock:
                if cleanup.get("ok"):
                    if self.session is session:
                        self.session = None
                else:
                    self.session = session
            if isinstance(error, ApiError) and not cleanup.get("ok"):
                raise ApiError(
                    502,
                    f"{error.message}; OpenCode cleanup failed: "
                    f"{cleanup.get('error')}",
                ) from error
            if isinstance(error, ApiError):
                raise
            if not cleanup.get("ok"):
                raise ApiError(
                    503,
                    self.redact(
                        f"{error}; OpenCode cleanup failed: {cleanup.get('error')}"
                    ),
                ) from error
            raise ApiError(503, self.redact(error)) from error
        finally:
            with self._chat_lock:
                self._chat_starting = False

    def chat_stop(self):
        self._require_lan_chat()
        with self._chat_lock:
            session = self.session
            self._chat_ready = False
            self._chat_generation += 1
            self._chat_cancel.set()
            self._clear_proposal()
            self._web_tickets.clear()
            self._web_clients.clear()
            if session is None:
                return {"ok": True, "started": False}
        try:
            cleanup = session.close()
        except Exception as error:  # noqa: BLE001 - report without secrets
            cleanup = {"ok": False, "error": self.redact(error)}
        if not cleanup.get("ok"):
            with self._chat_lock:
                if self.session is None:
                    self.session = session
            raise ApiError(
                502,
                self.redact(
                    f"OpenCode did not stop: {cleanup.get('error')}"
                ),
            )
        with self._chat_lock:
            if self.session is session:
                self.session = None
        return {"ok": True, "started": False}

    def chat_send(self, text):
        self._require_chat_started()
        if not isinstance(text, str):
            raise ApiError(400, "message text is required")
        text = text.strip()
        if not 1 <= len(text) <= CHAT_MESSAGE_LIMIT:
            raise ApiError(
                400,
                f"message text must be 1-{CHAT_MESSAGE_LIMIT} characters",
            )
        with self._chat_lock:
            self._require_chat_started()
            if self._chat_busy:
                raise ApiError(409, "OpenCode is busy")
            session = self.session
            self._chat_busy = True
        try:
            status, _ = self._opencode_chat(
                f"session/{self._chat_id}/prompt",
                method="POST",
                body={"text": text},
                session=session,
            )
        finally:
            with self._chat_lock:
                self._chat_busy = False
        if status == 409:
            raise ApiError(409, "OpenCode is busy")
        if status == 404:
            raise ApiError(409, "Scoped chat is no longer available")
        if status != 200:
            raise ApiError(502, "OpenCode rejected the message")
        return {"ok": True}

    def chat_messages(self):
        with self._chat_lock:
            self._require_chat_started()
            session = self.session
        status, value = self._opencode_chat(
            f"session/{self._chat_id}/message?limit={CHAT_PAGE_LIMIT}&order=desc",
            session=session,
        )
        if status == 404:
            raise ApiError(409, "Scoped chat is no longer available")
        if status != 200 or not isinstance(value, dict):
            raise ApiError(502, "OpenCode did not return the chat messages")
        records = value.get("data")
        if not isinstance(records, list):
            raise ApiError(502, "OpenCode chat messages have an unexpected shape")
        messages = []
        for record in reversed(records[:CHAT_PAGE_LIMIT]):
            if not isinstance(record, dict):
                continue
            kind = record.get("type")
            if kind == "user":
                text = record.get("text")
            elif kind == "assistant":
                content = record.get("content")
                if not isinstance(content, list):
                    continue
                text = "\n".join(
                    part["text"]
                    for part in content
                    if isinstance(part, dict)
                    and part.get("type") == "text"
                    and isinstance(part.get("text"), str)
                    and part["text"].strip()
                )
            else:
                continue
            if not isinstance(text, str) or not text.strip():
                continue
            messages.append(
                {
                    "role": kind,
                    # A model could echo a container secret it read.  The
                    # phone still cannot reach the loopback API, but never
                    # hand it the session password either.
                    "text": self.redact(text)[:CHAT_TEXT_LIMIT],
                }
            )
        return {"ok": True, "messages": messages}

    # -- phone-write proposal ------------------------------------------

    @staticmethod
    def _public_proposal(proposal):
        return {
            "id": proposal["id"],
            "tag": proposal["tag"],
            "manifest_sha256": proposal["manifest_sha256"],
            "created_at": proposal["created_at"],
        }

    @staticmethod
    def _verify_release_archive(payload, tag, manifest_sha256):
        """Re-verify one cached bundle before it can reach the phone.

        The release was verified when it was built.  This second check keeps a
        tampered or partially removed cache from becoming a write proposal.
        """
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                infos = archive.infolist()
                names = [info.filename for info in infos]
                if (
                    len(names) != len(RELEASE_FILES)
                    or sorted(names) != sorted(RELEASE_FILES)
                    or any(info.is_dir() for info in infos)
                ):
                    raise ValueError("unexpected release archive contents")
                files = {info.filename: archive.read(info) for info in infos}
        except (OSError, RuntimeError, zipfile.BadZipFile) as error:
            raise ValueError("The cached local release archive is invalid") from error
        manifest_bytes = files["manifest.json"]
        if not secrets.compare_digest(
            hashlib.sha256(manifest_bytes).hexdigest(), manifest_sha256
        ):
            raise ValueError("The cached local release manifest changed")
        try:
            manifest = json.loads(manifest_bytes)
        except (TypeError, ValueError) as error:
            raise ValueError("The cached local release manifest is invalid") from error
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema") != 1
            or not isinstance(manifest.get("version"), str)
        ):
            raise ValueError("The cached local release manifest is invalid")
        if f"local-{manifest['version']}" != tag:
            raise ValueError("The cached local release tag does not match its manifest")

    def _cached_release(self, candidate_id, tag, manifest_sha256=None):
        with self._lock:
            candidate = self.candidates.get(candidate_id)
            if not isinstance(candidate, dict):
                raise ValueError("The proposed release is no longer available")
            release = candidate.get("release")
            if not isinstance(release, dict):
                raise ValueError("The proposed release is not built")
            release = dict(release)
        if release.get("tag") != tag:
            raise ValueError("The proposed release tag changed")
        digest = release.get("manifest_sha256")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("The proposed release has no manifest digest")
        if manifest_sha256 is not None and not secrets.compare_digest(
            digest, manifest_sha256
        ):
            raise ValueError("The proposed release manifest SHA-256 does not match")
        encoded = release.get("zip_b64")
        if not isinstance(encoded, str):
            raise ValueError("The proposed release has no cached bundle")
        try:
            payload = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError("The proposed release bundle is not valid base64") from error
        if not payload or len(payload) > MAX_RELEASE_JSON_BYTES * 3 // 4:
            raise ValueError("The proposed release bundle is outside its size limit")
        self._verify_release_archive(payload, tag, digest)
        return release, payload

    def _proposal_live_locked(self, proposal):
        """Check one proposal while ``_proposal_lock`` is held."""
        with self._lock:
            candidate = self.candidates.get(proposal["candidate_id"])
            release = None if not isinstance(candidate, dict) else candidate.get("release")
            if not isinstance(release, dict):
                return False
            return (
                release.get("tag") == proposal["tag"]
                and release.get("manifest_sha256") == proposal["manifest_sha256"]
            )

    def _clear_proposal(self):
        with self._proposal_lock:
            self._proposal = None
            self._author_preview = None

    def issue_author_web(self, origin, scope="local", listener=None):
        if not self.author_web:
            raise ApiError(404, "Shared web authoring is not enabled")
        self.chat_start()
        if self.single_owner and scope == "lan":
            with self._lan_lock:
                if listener is None or self._lan_server is not listener:
                    raise ApiError(404, "LAN sharing is closed")
                return self._issue_author_web(origin, scope)
        return self._issue_author_web(origin, scope)

    def _issue_author_web(self, origin, scope):
        with self._chat_lock:
            self._require_chat_started()
            now = time.monotonic()
            self._web_tickets = {
                token: entry for token, entry in self._web_tickets.items()
                if entry[0] > now and entry[1] == self._chat_generation
            }
            if sum(entry[2] == scope for entry in self._web_tickets.values()) >= 16:
                raise ApiError(429, "Too many pending authoring links")
            token = secrets.token_urlsafe(32)
            self._web_tickets[token] = (now + 60, self._chat_generation, scope)
        base = str(origin).rstrip("/")
        return {"ok": True, "url": f"{base}/author/open/{token}"}

    def redeem_author_web(self, token, scope="local"):
        with self._chat_lock:
            if not self.author_web or not self._chat_ready:
                raise ApiError(404, "Authoring link is unavailable")
            entry = self._web_tickets.get(token)
            if (
                entry is None
                or entry[0] <= time.monotonic()
                or entry[1] != self._chat_generation
                or entry[2] != scope
            ):
                raise ApiError(404, "Authoring link expired; open it again in Crabit")
            self._web_tickets.pop(token, None)
            self._web_clients = {
                key: value for key, value in self._web_clients.items()
                if value[0] == self._chat_generation
            }
            scoped_clients = [
                key for key, value in self._web_clients.items() if value[1] == scope
            ]
            if len(scoped_clients) >= 32:
                self._web_clients.pop(scoped_clients[0])
            cookie = secrets.token_urlsafe(32)
            self._web_clients[cookie] = (self._chat_generation, scope)
            return cookie, self.session, self._chat_id

    def author_web_session(self, token, scope=None):
        with self._chat_lock:
            if (
                self.author_web and self._chat_ready and not self._closed and token
                and (entry := self._web_clients.get(token)) is not None
                and entry[0] == self._chat_generation
                and (scope is None or entry[1] == scope)
            ):
                return self.session, self._chat_id
            return None

    def open_local_author_setup(self):
        if not self.author_web or os.name != "nt":
            return
        try:
            self.chat_start()
            with self._chat_lock:
                self._require_chat_started()
                session = self.session
            value = session.new_pair_url()
            if value.get("ok") and self.author_web_is_live(session):
                os.startfile(value["pair_url"])
        except (ApiError, OSError, opencode_local.RunnerError):
            sys.stderr.write("Could not open the local workshop provider setup page.\n")

    def author_web_is_live(self, session):
        with self._chat_lock:
            return self._chat_ready and not self._closed and self.session is session

    def author_tool(self, name, arguments, generation, session, *, session_id=None):
        with self._lifecycle_lock:
            if self._quiescing:
                raise ValueError("The workshop is shutting down")
            self._active_author_tools += 1
        try:
            return self._author_tool(
                name, arguments, generation, session, session_id=session_id
            )
        finally:
            with self._lifecycle_lock:
                if self._active_author_tools > 0:
                    self._active_author_tools -= 1

    def _author_tool(self, name, arguments, generation, session, *, session_id=None):
        def live():
            if (
                self._closed or not self._chat_ready
                or self._chat_generation != generation or self.session is not session
            ):
                raise ValueError("The workshop authoring session is no longer running")

        allowed = {
            "preview": {"actions"},
            "render_ui": {"actions"},
            "package_release": set(),
            "list_clients": set(),
            "check_watches": set(),
            "save_release": {"tag", "manifest_sha256"},
            "request_flash": {"tag", "manifest_sha256", "client_id", "device_serial"},
            "task_status": {"id"},
            "list_saved_releases": set(),
            "list_local_scripts": {"client_id"},
            "read_local_script": {"client_id", "script_id"},
            "save_local_script": {"client_id", "mode", "script_id", "title", "body"},
        }
        if (
            not self.author_web or name not in allowed
            or not isinstance(arguments, dict)
            or set(arguments) - allowed[name]
        ):
            raise ValueError("Unknown workshop operation")
        actions = arguments.get("actions", [])
        if (
            name in ("preview", "render_ui")
            and (
                not isinstance(actions, list) or len(actions) > MAX_ACTION_COUNT
                or any(action not in ACTION_KEYS for action in actions)
            )
        ):
            raise ValueError("Invalid virtual demo actions")
        with self._chat_lock:
            live()
        if name not in ("preview", "render_ui", "package_release"):
            return self._shared_author_tool(name, arguments, session, session_id)
        version = self.freeze(
            from_author_tool=True,
            supersede_author_preview=name == "preview",
        )["version"]["id"]
        failed = True
        try:
            with self._chat_lock:
                live()
                if name == "preview":
                    with self._lock:
                        self.candidates[version]["author_actions"] = tuple(actions)
                    with self._proposal_lock:
                        self._author_preview = version
                    self._reclaim_candidates()
            if name == "preview":
                message = (
                    "Crabit has the snapshot for the NanoUI virtual demo (UI preview). "
                    "The SDK preview renders the selected screen on the host; it does not "
                    "run STM32 or BW16 firmware. This tool returned no image; you have "
                    "not visually inspected the frame. No watch was accessed."
                )
            elif name == "render_ui":
                with self._lock:
                    snapshot = Path(self.candidates[version]["snapshot"])
                pixels = self.render_ui_frame(snapshot, actions)
                with self._chat_lock:
                    live()
                message = [
                    {"type": "text", "text": (
                        "Final NanoUI preview frame from the current frozen draft. "
                        "This is a host UI render, not a hardware or firmware test."
                    )},
                    {"type": "image", "mimeType": "image/png",
                     "data": base64.b64encode(_preview_png(pixels)).decode("ascii")},
                ]
            else:
                try:
                    result = self.build_local_release(version)
                except CliDiagnosticError as error:
                    raise WorkshopBuildDiagnostic(self.redact(error)) from error
                with self._chat_lock:
                    live()
                message = (
                    f"Local STM32 and BW16 release packaged: {result['tag']} "
                    f"(manifest SHA-256 {result['manifest_sha256']}). No watch was written."
                )
                self.candidates.mark_handed_out(version)
            failed = False
        finally:
            self.candidates.unpin(version)
            if failed or name == "render_ui":
                try:
                    self.release(version)
                except BaseException:
                    pass
        return message

    def _shared_release(self, tag, manifest_sha256=None):
        if not isinstance(tag, str) or not PROPOSAL_TAG.fullmatch(tag):
            raise ValueError("A valid release tag is required")
        saved = self.shared.find_release(tag)
        if saved is not None:
            if manifest_sha256 is not None and not secrets.compare_digest(
                saved["manifest_sha256"], manifest_sha256
            ):
                raise ValueError("The saved release manifest SHA-256 does not match")
            return saved
        if manifest_sha256 is not None and not DIGEST.fullmatch(manifest_sha256):
            raise ValueError("manifest_sha256 must be 64 lowercase hex characters")
        with self._lock:
            matches = [
                candidate_id
                for candidate_id, candidate in self.candidates.items()
                if isinstance(candidate.get("release"), dict)
                and candidate["release"].get("tag") == tag
            ]
        if not matches:
            raise ValueError("No built or saved release has that exact tag")
        if len(matches) != 1:
            raise ValueError("More than one cached release has that tag; rebuild one")
        _release, payload = self._cached_release(matches[0], tag, manifest_sha256)
        return self.shared.save_release(tag, _release["manifest_sha256"], payload)

    def _shared_client_lines(self):
        clients = self.shared.public_clients()["clients"]
        if not clients:
            return ["No paired Flutter client has registered with this workshop."]
        lines = []
        for client in clients:
            device = client["device"]
            state = device.get("state", "unknown")
            serial = device.get("serial") or "no watch"
            age = device.get("age_seconds")
            freshness = "never checked" if age is None else f"{age}s old"
            online = "online" if client["online"] else "offline"
            lines.append(
                f"{client['name']} ({client['platform']}, {online}): {state}, "
                f"{serial}, check {freshness}"
            )
        return lines

    def _shared_wait_inspections(self, task_ids):
        deadline = time.monotonic() + max(0.0, float(self.inspect_wait_seconds))
        pending = set(task_ids)
        while pending and time.monotonic() < deadline:
            for task_id in list(pending):
                try:
                    task = self.shared.public_task(task_id)["task"]
                except shared_tasks.SharedWorkshopError:
                    pending.discard(task_id)
                    continue
                if task["status"] not in shared_tasks.ACTIVE_STATES:
                    pending.discard(task_id)
            if pending:
                time.sleep(0.1)
        return sorted(pending)

    def _shared_author_tool(self, name, arguments, session, session_id):
        if name == "list_clients":
            return "\n".join(self._shared_client_lines())
        if name == "check_watches":
            tasks = self.shared.request_checks()
            pending = self._shared_wait_inspections([task["id"] for task in tasks])
            lines = ["USB/OTG check requested from online paired clients."]
            lines.extend(self._shared_client_lines())
            if pending:
                lines.append(
                    f"{len(pending)} client check(s) are still pending; the client stays "
                    "responsible for its own OS USB authorization."
                )
            return "\n".join(lines)
        if name == "list_saved_releases":
            releases = self.shared.list_releases()
            if not releases:
                return "The persistent firmware library is empty."
            return "\n".join(
                f"{release['tag']} · manifest {release['manifest_sha256']} · "
                f"{release['bytes']} bytes"
                for release in releases[:20]
            )
        if name == "list_local_scripts":
            try:
                return self._list_local_scripts(arguments.get("client_id"))
            except script_store_module.ScriptError as error:
                raise ValueError(str(error)) from error
        if name == "read_local_script":
            try:
                return self._read_local_script(
                    arguments.get("client_id"), arguments.get("script_id")
                )
            except script_store_module.ScriptError as error:
                raise ValueError(str(error)) from error
        if name == "save_local_script":
            try:
                return self._save_local_script(arguments)
            except script_store_module.ScriptError as error:
                raise ValueError(str(error)) from error
        if name == "save_release":
            release = self._shared_release(
                arguments.get("tag"), arguments.get("manifest_sha256")
            )
            return (
                f"Saved {release['tag']} to the persistent firmware library "
                f"(manifest SHA-256 {release['manifest_sha256']}, bundle SHA-256 "
                f"{release['bundle_sha256']}). No watch was accessed."
            )
        if name == "task_status":
            task_id = arguments.get("id")
            if task_id is None:
                tasks = self.shared.list_tasks()["tasks"]
                if not tasks:
                    return "No shared device task has been created."
                return "\n".join(
                    f"{task['id']} {task['kind']} {task['status']} · "
                    f"{task['client_name']} · {task.get('device_serial') or 'no watch'} · "
                    f"{task.get('tag') or ''}"
                    for task in tasks[:10]
                )
            task = self.shared.public_task(task_id)["task"]
            return self._shared_task_text(task)
        if name == "request_flash":
            tag = arguments.get("tag")
            if session_id is None or not PROPOSAL_SESSION_ID.fullmatch(session_id):
                raise ValueError("Cannot verify the proposing OpenCode session")
            if not isinstance(tag, str) or not PROPOSAL_TAG.fullmatch(tag):
                raise ValueError("A valid release tag is required")
            self._require_author_session(session_id, session)
            try:
                task = self.device_tasks.request_flash(arguments)
            except device_task_service.DeviceTaskTargetAmbiguous as error:
                return f"Need the user to choose a target. {error}"
            except device_task_service.DeviceTaskError as error:
                raise ValueError(str(error)) from error
            return (
                f"Created write request {task['id']} for {task['tag']} on watch "
                f"{task['device_serial']} via {task['client_name']} "
                f"({task['platform']}). The executing Flutter client must re-check the "
                "watch and the user must confirm there once. No watch was written."
            )
        raise ValueError("Unknown workshop operation")

    @staticmethod
    def _shared_task_text(task):
        lines = [
            f"{task['kind']} task {task['id']}: {task['status']}",
            f"client: {task['client_name']} ({task['platform']})",
            f"watch: {task.get('device_serial') or 'not bound'}",
        ]
        if task.get("tag"):
            lines.append(
                f"release: {task['tag']} · manifest {task['manifest_sha256']}"
            )
        if task.get("detail"):
            lines.append(f"detail: {task['detail']}")
        if task.get("readback"):
            lines.append(f"readback: {task['readback']}")
        return "\n".join(lines)

    def author_preview(self):
        self._require_lan_chat()
        if not self.author_web:
            raise ApiError(404, "Shared web authoring is not enabled")
        with self._proposal_lock:
            return {"ok": True, "version": self._author_preview if self._chat_ready else None}

    def _require_author_session(self, session_id, session):
        try:
            status, payload = self._opencode_chat(
                f"session/{session_id}/message?limit={CHAT_PAGE_LIMIT}&order=desc",
                session=session,
            )
        except ApiError as error:
            raise ValueError("Cannot verify the proposing OpenCode session") from error
        messages = payload.get("data") if status == 200 and isinstance(payload, dict) else None
        if not isinstance(messages, list):
            raise ValueError("Cannot verify the proposing OpenCode session")

    def _require_author_user_tag(self, tag, session, session_id):
        try:
            status, payload = self._opencode_chat(
                f"session/{session_id}/message?limit={CHAT_PAGE_LIMIT}&order=desc",
                session=session,
            )
        except ApiError as error:
            raise ValueError("Cannot verify the release tag in the conversation") from error
        messages = payload.get("data") if status == 200 and isinstance(payload, dict) else None
        if isinstance(messages, list):
            for entry in messages[:CHAT_PAGE_LIMIT]:
                if not isinstance(entry, dict) or entry.get("type") != "user":
                    continue
                text = entry.get("text")
                if isinstance(text, str) and re.search(
                    rf"(?<![A-Za-z0-9_.+-]){re.escape(tag)}(?![A-Za-z0-9_.+-])", text
                ):
                    return
                break
        raise ValueError("The latest user message must name the exact release tag")

    def _require_legacy_proposal(self):
        if self.author_web:
            raise ApiError(
                404,
                "Phone-write proposals are only available in the legacy "
                "scoped chat, not the shared authoring page",
            )

    def propose_phone_write(
        self, arguments, expected_generation=None, expected_session=None, *, session_id=None
    ):
        """Record one phone-write proposal; never build, plan or write.

        This callback is invoked from the container's bounded MCP relay while
        the chat prompt request is in flight, so it deliberately does not take
        ``_chat_lock``.
        """
        self._require_legacy_proposal()
        if not isinstance(arguments, dict):
            raise ValueError("propose_phone_write needs an object")
        tag = arguments.get("tag")
        if not isinstance(tag, str) or not PROPOSAL_TAG.fullmatch(tag):
            raise ValueError("propose_phone_write needs a valid release tag")
        manifest = arguments.get("manifest_sha256")
        if manifest is not None and (
            not isinstance(manifest, str) or not DIGEST.fullmatch(manifest)
        ):
            raise ValueError("manifest_sha256 must be 64 lowercase hex characters")
        session = self.session
        if not self._chat_ready or session is None:
            raise ValueError("The scoped chat is not running")
        if self.author_web:
            if session_id is None and not self.single_owner:
                session_id = self._chat_id
            if (
                not isinstance(session_id, str)
                or not PROPOSAL_SESSION_ID.fullmatch(session_id)
                or (not self.single_owner and session_id != self._chat_id)
            ):
                raise ValueError("Cannot verify the proposing OpenCode session")
            self._require_author_user_tag(tag, session, session_id)
        with self._proposal_lock:
            if (
                not self._chat_ready
                or self.session is not session
                or (
                    expected_generation is not None
                    and expected_generation != self._chat_generation
                )
                or (
                    expected_session is not None
                    and self.session is not expected_session
                )
            ):
                raise ValueError("The scoped chat is not running")
            if self._proposal is not None:
                raise ValueError(
                    "A phone-write proposal is already pending; open or reject it first"
                )
            with self._lock:
                matches = [
                    candidate_id
                    for candidate_id, candidate in self.candidates.items()
                    if isinstance(candidate.get("release"), dict)
                    and candidate["release"].get("tag") == tag
                ]
            if not matches:
                raise ValueError(
                    "No cached local release in this backend has that exact tag"
                )
            if len(matches) != 1:
                raise ValueError(
                    "More than one cached local release has that tag; rebuild one"
                )
            candidate_id = matches[0]
            _release, payload = self._cached_release(candidate_id, tag, manifest)
            digest = hashlib.sha256(payload).hexdigest()
            proposal = {
                "id": secrets.token_hex(16),
                "candidate_id": candidate_id,
                "tag": tag,
                "manifest_sha256": manifest or _release["manifest_sha256"],
                "created_at": _utc_now(),
            }
            self._proposal = proposal
        return (
            f"Recorded a phone-write proposal for {tag} "
            f"(manifest SHA-256 {proposal['manifest_sha256']}, bundle SHA-256 "
            f"{digest}). The phone user must open the OTG flow and confirm on "
            "the device; no watch was written and the host did not plan, stage "
            "or approve anything."
        )

    def chat_proposal(self):
        self._require_legacy_proposal()
        self._require_lan_chat()
        if not self._chat_ready or self.session is None:
            return {"ok": True, "proposal": None}
        with self._proposal_lock:
            proposal = self._proposal
            if proposal is None:
                return {"ok": True, "proposal": None}
            if not self._proposal_live_locked(proposal):
                self._proposal = None
                return {"ok": True, "proposal": None}
            return {"ok": True, "proposal": self._public_proposal(proposal)}

    def open_chat_proposal(self, proposal_id):
        self._require_legacy_proposal()
        self._require_chat_started()
        if not isinstance(proposal_id, str) or not PROPOSAL_ID.fullmatch(proposal_id):
            raise ApiError(400, "proposal id is required")
        with self._proposal_lock:
            proposal = self._proposal
            if proposal is None or not secrets.compare_digest(
                proposal["id"], proposal_id
            ):
                raise ApiError(409, "No matching phone-write proposal is pending")
            if not self._proposal_live_locked(proposal):
                self._proposal = None
                raise ApiError(409, "The phone-write proposal is stale")
            try:
                _release, payload = self._cached_release(
                    proposal["candidate_id"],
                    proposal["tag"],
                    proposal["manifest_sha256"],
                )
            except ValueError as error:
                self._proposal = None
                raise ApiError(409, str(error)) from error
            self._proposal = None
            return {
                "ok": True,
                "tag": proposal["tag"],
                "manifest_sha256": proposal["manifest_sha256"],
                "bytes": len(payload),
                "zip_b64": base64.b64encode(payload).decode("ascii"),
            }

    def reject_chat_proposal(self, proposal_id):
        self._require_legacy_proposal()
        self._require_chat_started()
        if not isinstance(proposal_id, str) or not PROPOSAL_ID.fullmatch(proposal_id):
            raise ApiError(400, "proposal id is required")
        with self._proposal_lock:
            proposal = self._proposal
            if proposal is None or not secrets.compare_digest(
                proposal["id"], proposal_id
            ):
                raise ApiError(409, "No matching phone-write proposal is pending")
            self._proposal = None
            return {"ok": True}

    # -- shared device clients and tasks --------------------------------

    @staticmethod
    def _shared_payload(payload, allowed):
        if not isinstance(payload, dict) or set(payload) - set(allowed):
            raise ApiError(400, "unexpected request fields")
        return payload

    @staticmethod
    def _device_api_error(error):
        if isinstance(error, device_task_service.DeviceTaskRequestError):
            status = 400
        elif isinstance(error, device_task_service.DeviceTaskIdentityError):
            status = 403
        elif isinstance(error, device_task_service.DeviceTaskNotFoundError):
            status = 404
        else:
            status = 409
        return ApiError(status, str(error))

    def _device_call(self, operation, *arguments):
        try:
            return operation(*arguments)
        except device_task_service.DeviceTaskError as error:
            raise self._device_api_error(error) from error

    def register_shared_client(self, header, payload):
        return self._device_call(self.device_tasks.register_client, header, payload)

    def shared_client_heartbeat(self, header, payload):
        return self._device_call(self.device_tasks.heartbeat, header, payload)

    def shared_clients(self):
        return self._device_call(self.device_tasks.clients)

    def shared_tasks_for_client(self, header):
        return self._device_call(self.device_tasks.tasks_for_client, header)

    def shared_task_release(self, header, task_id):
        return self._device_call(self.device_tasks.task_release, header, task_id)

    def shared_accept_task(self, header, task_id, payload):
        return self._device_call(self.device_tasks.accept_task, header, task_id, payload)

    def shared_report_task(self, header, task_id, payload):
        return self._device_call(self.device_tasks.report_task, header, task_id, payload)

    def shared_reject_task(self, header, task_id, payload):
        return self._device_call(self.device_tasks.reject_task, header, task_id, payload)

    def shared_tasks(self):
        return self._device_call(self.device_tasks.tasks)

    def shared_check(self, payload):
        return self._device_call(self.device_tasks.check, payload)

    def shared_request_flash(self, payload):
        task = self._device_call(self.device_tasks.request_flash, payload)
        return {"ok": True, "task": task}

    def shared_library(self):
        return {
            "ok": True,
            "releases": self._device_call(self.device_tasks.library),
        }

    def shared_library_release(self, release_id):
        record, payload = self._device_call(self.device_tasks.library_release, release_id)
        return {
            "ok": True,
            "release": record,
            "zip_b64": base64.b64encode(payload).decode("ascii"),
        }

    # -- local USB script libraries -------------------------------------

    def register_script_client(self, header, payload):
        self._shared_payload(
            payload, {"client_id", "name", "platform", "app_version"}
        )
        try:
            return self.script_store.register_client(
                payload.get("client_id"),
                payload.get("name"),
                payload.get("platform"),
                payload.get("app_version", ""),
                current_secret=_header_secret(header),
            )
        except script_store_module.ScriptIdentityConflict as error:
            raise ApiError(409, str(error)) from error
        except script_store_module.ScriptError as error:
            raise ApiError(400, str(error)) from error

    def script_client_sync(self, header, payload):
        self._shared_payload(payload, {"scripts"})
        try:
            client = self.script_store.authenticate_header(header)
            return self.script_store.sync_library(client, payload.get("scripts"))
        except script_store_module.ScriptError as error:
            raise ApiError(403, str(error)) from error

    def script_client_result(self, header, task_id, payload):
        self._shared_payload(
            payload, {"status", "detail", "revision", "body_sha256"}
        )
        try:
            client = self.script_store.authenticate_header(header)
            return self.script_store.complete_task(
                client,
                task_id,
                payload.get("status"),
                payload.get("detail", ""),
                payload.get("revision"),
                payload.get("body_sha256"),
            )
        except script_store_module.ScriptError as error:
            raise ApiError(409, str(error)) from error

    def script_clients(self):
        return self.script_store.public_clients()

    def _script_client_lines(self):
        clients = self.script_store.public_clients()["clients"]
        if not clients:
            return ["No USB script page has registered with this workshop."]
        return [
            f"{client['name']} ({client['platform']}, "
            f"{'online' if client['online'] else 'offline'}, "
            f"{client['script_count']} scripts): {client['client_id']}"
            for client in clients
        ]

    def _list_local_scripts(self, client_id):
        if client_id is None:
            return "\n".join(self._script_client_lines())
        client = self.script_store.client_by_id(client_id)
        scripts = self.script_store.list_scripts(client)["scripts"]
        if not scripts:
            return f"{client['name']} has no saved USB scripts."
        return "\n".join(
            f"{script['id']} · {script['title']} · revision {script['revision']} · "
            f"{script['bytes']} bytes"
            for script in scripts
        )

    def _read_local_script(self, client_id, script_id):
        client = (
            self.script_store.client_by_id(client_id)
            if client_id is not None
            else self.script_store.choose_client()
        )
        script = self.script_store.read_script(client, script_id)["script"]
        previous = script.get("previous_body")
        text = (
            f"{script['title']} (id {script['id']}, revision {script['revision']}, "
            f"{script['bytes']} bytes)\n{script['body']}"
        )
        if previous:
            text += f"\n\nPrevious body:\n{previous}"
        return text

    def _save_local_script(self, arguments):
        client = self.script_store.choose_client(arguments.get("client_id"))
        task = self.script_store.create_task(
            client,
            arguments.get("mode"),
            arguments.get("title"),
            arguments.get("body"),
            arguments.get("script_id"),
        )
        done = self.script_store.wait_task(task["id"], self.script_wait_seconds)
        if done["status"] == "pending":
            return (
                f"Queued script edit {done['id']} for {client['name']}. "
                "Open the USB script page on that client to apply it. Nothing was "
                "sent to a watch."
            )
        if done["status"] != "applied":
            raise ValueError(
                f"The USB script page did not apply the edit: "
                f"{done.get('detail') or done['status']}"
            )
        return (
            f"Saved script {done['script_id']} to {client['name']} "
            f"(revision {done.get('revision')}). The previous version is kept "
            "on the same record. Nothing was sent to a watch or executed."
        )

    def _require_image(self):
        if not isinstance(self.image, str) or not IMAGE_ID.fullmatch(self.image):
            raise ApiError(
                409,
                "The backend has no pinned SDK image; start it with "
                "--image sha256:<64 hex> or CRABIT_WORKSHOP_SDK_IMAGE",
            )
        return self.image

    def versions(self):
        image = self._require_image()
        with self._work_lock:
            return {"versions": self._list_records(image)}

    def _list_records(self, image):
        """Validate one archive listing; the caller holds ``_work_lock``."""
        value = self.cli.versions(image)
        if not isinstance(value, dict) or set(value) != {"versions"}:
            raise ApiError(502, "Version archive list has an unexpected shape")
        records = value["versions"]
        if not isinstance(records, list):
            raise ApiError(502, "Version archive list is not an array")
        for record in records:
            self._check_record(record, image)
        return records

    def _new_stage(self):
        self.output_root.mkdir(parents=True, exist_ok=True)
        for _attempt in range(32):
            stage = self.output_root / f"version-{secrets.token_hex(6)}"
            try:
                stage.mkdir(mode=0o700)
            except FileExistsError:
                continue
            return stage
        raise ApiError(500, "Cannot allocate a fresh workshop staging folder")

    def freeze(self, *, from_author_tool=False, supersede_author_preview=False):
        image = self._require_image()
        with self._work_lock:
            protected = self._ensure_candidate_capacity(
                supersede_author_preview=supersede_author_preview
            )
            stage = self._new_stage()
            snapshot = stage / "snapshot"
            try:
                if from_author_tool and (self.lan_mode or self.single_owner):
                    result = self._lan_freeze_call(snapshot, image)
                elif self.lan_mode:
                    with self._chat_lock:
                        session = (
                            self.session
                            if self._chat_ready and self.session is not None
                            else None
                        )
                    if session is not None:
                        result = session.freeze(snapshot, image)
                    else:
                        result = self._lan_freeze_call(snapshot, image)
                else:
                    if self.session is None:
                        raise ApiError(503, "OpenCode session is not running")
                    result = self.session.freeze(snapshot, image)
                if not isinstance(result, dict) or result.get("ok") is not True:
                    detail = result.get("error") if isinstance(result, dict) else None
                    raise ApiError(409, self.redact(detail or "Freeze failed"))
                digest = result.get("app_sha256")
                if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                    raise ApiError(502, "Freeze did not report a valid App digest")
                if result.get("sdk_image_id") != image:
                    raise ApiError(502, "Freeze used a different SDK image")
                if not snapshot.is_dir():
                    raise ApiError(502, "Freeze produced no snapshot")
            except BaseException:
                shutil.rmtree(stage, ignore_errors=True)
                raise
            candidate = {
                "id": secrets.token_hex(16),
                "app_sha256": digest,
                "sdk_image_id": image,
                "snapshot": str(snapshot),
                "stage": str(stage),
                "created_at": _utc_now(),
                "receipt": None,
                "published": None,
                "archived": None,
            }
            self._add_candidate(
                candidate,
                handed_out=not from_author_tool,
                protected=protected,
                retain=from_author_tool,
                supersede_author_preview=supersede_author_preview,
            )
            return {"version": self._public_candidate(candidate)}

    @staticmethod
    def _public_candidate(candidate):
        return {
            "id": candidate["id"],
            "app_sha256": candidate["app_sha256"],
            "sdk_image_id": candidate["sdk_image_id"],
            "created_at": candidate["created_at"],
        }

    def _candidate_protection_locked(self, *, supersede_author_preview=False):
        protected = set()
        if isinstance(self._author_preview, str) and not supersede_author_preview:
            protected.add(self._author_preview)
        if isinstance(self._proposal, dict):
            protected.add(self._proposal["candidate_id"])
        return protected

    def _add_candidate(
        self,
        candidate,
        *,
        handed_out=True,
        protected=None,
        retain=False,
        supersede_author_preview=False,
    ):
        with self._proposal_lock:
            previous_preview = self._author_preview
            current = self._candidate_protection_locked(
                supersede_author_preview=supersede_author_preview
            )
            allowed = set(current)
            if protected is not None:
                allowed.update(protected)
            allowed.add(candidate["id"])
            with self._lock:
                self.candidates[candidate["id"]] = candidate
                if retain:
                    self.candidates.pin(candidate["id"])
                if handed_out:
                    self.candidates.mark_handed_out(candidate["id"])
                self.candidates.reclaim(protected=allowed)
                if len(self.candidates) > self.candidates.limit:
                    cleaned = self.candidates.discard(candidate["id"])
                    if supersede_author_preview and previous_preview not in self.candidates:
                        self._author_preview = None
                    if cleaned:
                        raise ApiError(
                            409,
                            "Too many frozen versions are still open; release one before freezing again",
                        )
                    raise ApiError(
                        409,
                        "Too many frozen versions are still open; a discarded staging folder is pending cleanup",
                    )
                if supersede_author_preview:
                    self._author_preview = candidate["id"]

    def _ensure_candidate_capacity(self, *, supersede_author_preview=False):
        with self._proposal_lock:
            self.candidates.retry_pending_cleanup()
            if self.candidates.pending_cleanup_count():
                raise ApiError(
                    409,
                    "A discarded workshop staging folder is still pending cleanup; retry once it can be removed",
                )
            protected = self._candidate_protection_locked(
                supersede_author_preview=supersede_author_preview
            )
            if not self.candidates.can_admit(protected=protected):
                raise ApiError(
                    409,
                    "Too many frozen versions are still open; release one before freezing again",
                )
            return protected

    def _reclaim_candidates(self):
        with self._proposal_lock:
            protected = self._candidate_protection_locked()
            with self._lock:
                return self.candidates.reclaim(protected=protected)

    @contextlib.contextmanager
    def _pinned_candidate(self, version):
        pinned = self.candidates.pin(version)
        try:
            yield
        finally:
            if pinned:
                self.candidates.unpin(version)

    def _lan_freeze_call(self, snapshot, image):
        """Freeze the LAN draft without a container, under the work lock.

        The default path reuses the workshop helper's ``project-freeze`` (or
        ``freeze`` for a flat draft), which hashes the source before and after
        the copy and validates the receipt.  LAN mode has no OpenCode session,
        so there is no idle wait, pause or unpause here.
        """
        freeze = self._lan_freeze
        try:
            if freeze is not None:
                return freeze(snapshot, image)
            result = opencode_local.freeze_snapshot(
                self.draft,
                snapshot,
                image,
                repo_root=self.repo_root,
                timeout=HOST_FREEZE_TIMEOUT,
            )
        except (opencode_local.RunnerError, OSError) as error:
            return {"ok": False, "error": self.redact(str(error))}
        return {"ok": True, **result}

    def build(self, version, *, publish=True):
        image = self._require_image()
        if not isinstance(version, str) or not VERSION_ID.fullmatch(version):
            raise ApiError(400, "version must be a 32-character lowercase hex ID")
        with self._pinned_candidate(version), self._work_lock:
            with self._lock:
                candidate = self.candidates.get(version)
                released = version in self.released
            if candidate is None:
                if released:
                    raise ApiError(404, "This version candidate was released")
                raise ApiError(404, "Unknown frozen version; freeze the draft first")
            if candidate.get("archived") is not None:
                raise ApiError(409, "An opened archived version cannot be rebuilt")
            receipt = candidate["receipt"]
            if receipt is not None and (not publish or candidate["published"] is not None):
                return {"receipt": receipt}
            stage = Path(candidate["stage"])
            snapshot = Path(candidate["snapshot"])
            if receipt is None:
                export = stage / "export"
                if export.exists():
                    shutil.rmtree(export)
                export.mkdir()
                try:
                    receipt = self.cli.build(snapshot, export)
                    self._check_receipt(receipt, candidate, image)
                    self.cli.stage_receipt(stage, receipt)
                except BaseException:
                    self._clear_export(stage)
                    raise
                with self._lock:
                    candidate["receipt"] = receipt
            if not publish:
                return {"receipt": receipt}
            try:
                record = self.cli.publish(image, stage)
                self._check_record(record, image)
                if (
                    record["app_sha256"] != candidate["app_sha256"]
                    or record["elf_sha256"] != receipt["sha256"]
                ):
                    raise ApiError(502, "Published version does not match the trial build")
            except BaseException:
                # A failed publish also discards the staged trial, so a retry
                # rebuilds instead of silently reusing it.
                with self._lock:
                    candidate["receipt"] = None
                self._clear_export(stage)
                raise
            with self._lock:
                candidate["published"] = record
            return {"receipt": receipt}

    def _clear_export(self, stage):
        for path in (stage / "export",):
            shutil.rmtree(path, ignore_errors=True)
        for name in ("build-receipt.json", "build-receipt.tmp"):
            try:
                (stage / name).unlink()
            except OSError:
                pass

    def build_local_release(self, version):
        """Build both chips and return the flat six-file ZIP for the phone.

        This is the phone's ② step. The backend owns the pinned Docker image,
        so it runs the same two container builds and bundler as the Windows
        workshop and exchanges only the verified archive and its manifest
        digest. Nothing here opens or writes a watch.
        """
        image = self._require_image()
        if not isinstance(version, str) or not VERSION_ID.fullmatch(version):
            raise ApiError(400, "version must be a 32-character lowercase hex ID")
        with self._pinned_candidate(version), self._work_lock:
            with self._lock:
                candidate = self.candidates.get(version)
                released = version in self.released
                cached = None if candidate is None else candidate.get("release")
            if candidate is None:
                if released:
                    raise ApiError(404, "This version candidate was released")
                raise ApiError(404, "Unknown frozen version; freeze the draft first")
            if candidate.get("archived") is not None:
                raise ApiError(409, "An opened archived version cannot be rebuilt")
            if cached is not None:
                return dict(cached)
            snapshot = Path(candidate["snapshot"])
            stage = Path(candidate["stage"])
            work = stage / "local-release"
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir()
            try:
                app = work / "app"
                bw16 = work / "bw16"
                app.mkdir()
                bw16.mkdir()
                receipt = self.cli.build(snapshot, app)
                self._check_receipt(receipt, candidate, image)
                built = self.cli.build_bw16(snapshot, bw16)
                if (
                    not isinstance(built, dict)
                    or built.get("ok") is not True
                    or built.get("written") is not False
                    or built.get("target") != "bw16-experience"
                    or built.get("app_sha256") != candidate["app_sha256"]
                    or built.get("sdk_image_id") != image
                ):
                    raise ApiError(502, "BW16 build receipt does not match the frozen version")
                # The BW16 pair has no build-ID field of its own; the verified
                # A7 receipt names this frozen version and is what the release
                # manifest carries, so use it for the local version suffix.
                build_id = receipt["build_id"]
                release_version = f"0.3.0-local.{build_id[:8]}"
                tag = f"local-{release_version}"
                bundle_dir = work / "bundle"
                bundle = self.cli.local_release(app, bw16, release_version, bundle_dir)
                if (
                    not isinstance(bundle, dict)
                    or bundle.get("ok") is not True
                    or bundle.get("tag") != tag
                ):
                    raise ApiError(502, "Local release bundler returned an unexpected receipt")
                manifest = (bundle_dir / "manifest.json").read_bytes()
                payload = release_zip(bundle_dir)
            finally:
                shutil.rmtree(work, ignore_errors=True)
            if len(payload) > MAX_RELEASE_JSON_BYTES * 3 // 4:
                raise ApiError(502, "Local release archive is unexpectedly large")
            result = {
                "ok": True,
                "version": release_version,
                "tag": tag,
                "build_id": build_id,
                "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
                "bytes": len(payload),
                "zip_b64": base64.b64encode(payload).decode("ascii"),
            }
            with self._lock:
                if self.candidates.get(version) is candidate:
                    candidate["release"] = result
            return dict(result)

    def bundle(self, version):
        image = self._require_image()
        if not isinstance(version, str) or not VERSION_ID.fullmatch(version):
            raise ApiError(400, "version must be a 32-character lowercase hex ID")
        with self._lock:
            candidate = self.candidates.get(version)
            released = version in self.released
            if candidate is None and released:
                raise ApiError(404, "This version candidate was released")
            if candidate is not None:
                if candidate.get("archived") is not None:
                    version = candidate["archived"]["id"]
                elif candidate["published"] is None:
                    raise ApiError(409, "Build this frozen version before downloading it")
                else:
                    version = candidate["published"]["id"]
        with self._work_lock:
            value = self.cli.bundle(image, version)
        self._check_bundle(value, image)
        return value

    def open_build(self, version):
        """Restore one archived build into a new temporary preview candidate."""
        image = self._require_image()
        if not isinstance(version, str) or not VERSION_ID.fullmatch(version):
            raise ApiError(400, "version must be a 32-character lowercase hex ID")
        with self._work_lock:
            protected = self._ensure_candidate_capacity()
            record = next(
                (item for item in self._list_records(image) if item["id"] == version),
                None,
            )
            if record is None:
                raise ApiError(404, "Unknown archived version; list /api/versions first")
            stage = self._new_stage()
            restored = stage / "restored"
            try:
                value = self.cli.restore(image, version, restored)
                self._check_record(value, image)
                if dict(value) != record:
                    raise ApiError(502, "Archived version changed while opening it")
                if not (restored / "snapshot").is_dir():
                    raise ApiError(502, "Restore produced no snapshot")
            except BaseException:
                shutil.rmtree(stage, ignore_errors=True)
                raise
            candidate = {
                "id": secrets.token_hex(16),
                "app_sha256": value["app_sha256"],
                "sdk_image_id": image,
                "snapshot": str(restored / "snapshot"),
                "stage": str(stage),
                "created_at": _utc_now(),
                "receipt": None,
                "published": None,
                "archived": dict(value),
            }
            self._add_candidate(candidate, protected=protected)
        return {
            "version": {
                "id": candidate["id"],
                "digest": candidate["app_sha256"],
                "app_id": candidate["archived"]["app_id"],
                "build_id": candidate["archived"]["build_id"],
                "built_at": candidate["archived"]["built_at"],
                "archived": True,
            }
        }

    def release(self, version):
        """Remove one temporary candidate stage; the archive is untouched."""
        if not isinstance(version, str) or not VERSION_ID.fullmatch(version):
            raise ApiError(400, "id must be a 32-character lowercase hex ID")
        with self._work_lock, self._proposal_lock:
            candidate, reason = self.candidates.begin_release(version)
            if candidate is None:
                if reason == "pinned":
                    raise ApiError(
                        409,
                        "This version is still previewing; close the preview before releasing it",
                    )
                if reason == "releasing":
                    raise ApiError(409, "This version is already being released")
                raise ApiError(404, "Unknown version candidate; freeze or open it first")
            stage = Path(candidate["stage"])
            if stage.parent != self.output_root or not STAGE_NAME.fullmatch(stage.name):
                self.candidates.abort_release(version)
                raise ApiError(500, "Refusing to remove a folder outside the workshop stage")
            try:
                shutil.rmtree(stage)
            except FileNotFoundError:
                pass
            except OSError as error:
                self.candidates.abort_release(version)
                raise ApiError(
                    500,
                    self.redact(f"Cannot remove the workshop stage: {error}"),
                ) from error
            self.candidates.finish_release(version)
            self.released.add(version)
            if self._author_preview == version:
                self._author_preview = None
            if self._proposal is not None and self._proposal["candidate_id"] == version:
                self._proposal = None
        return {"ok": True}

    def _check_record(self, record, image):
        if not isinstance(record, dict) or set(record) != RECORD_KEYS:
            raise ApiError(502, "Build record has an unexpected shape")
        if (
            not isinstance(record["id"], str)
            or not VERSION_ID.fullmatch(record["id"])
            or not isinstance(record["sdk_image_id"], str)
            or record["sdk_image_id"] != image
            or not isinstance(record["app_sha256"], str)
            or not DIGEST.fullmatch(record["app_sha256"])
            or not isinstance(record["build_id"], str)
            or not VERSION_ID.fullmatch(record["build_id"])
            or not isinstance(record["built_at"], str)
            or any(
                not isinstance(record[key], str) or not DIGEST.fullmatch(record[key])
                for key in ("elf_sha256", "artifact_sha256", "receipt_sha256")
            )
            or any(
                type(record[key]) is not int
                for key in ("payload_bytes", "capacity_bytes", "spare_raw_bytes")
            )
            or record["payload_bytes"] <= 0
            or record["capacity_bytes"] <= 0
            or record["spare_raw_bytes"] < 0
            or record["payload_bytes"] + record["spare_raw_bytes"] != record["capacity_bytes"]
        ):
            raise ApiError(502, "Build record is not valid for this SDK image")

    def _check_receipt(self, receipt, candidate, image):
        required = {
            "ok",
            "written",
            "app_sha256",
            "sdk_image_id",
            "target",
            "layout",
            "sha256",
            "app_id",
            "build_id",
            "payload_bytes",
            "capacity_bytes",
            "spare_raw_bytes",
        }
        if not isinstance(receipt, dict) or not required <= set(receipt):
            raise ApiError(502, "A7 build receipt has an unexpected shape")
        if (
            receipt.get("ok") is not True
            or receipt.get("written") is not False
            or receipt.get("app_sha256") != candidate["app_sha256"]
            or receipt.get("sdk_image_id") != image
            or receipt.get("target") != BUILD_TARGET
            or receipt.get("layout") != BUILD_LAYOUT
            or not isinstance(receipt.get("sha256"), str)
            or not DIGEST.fullmatch(receipt["sha256"])
            or not isinstance(receipt.get("build_id"), str)
            or not VERSION_ID.fullmatch(receipt["build_id"])
            or any(
                type(receipt.get(key)) is not int
                for key in ("payload_bytes", "capacity_bytes", "spare_raw_bytes")
            )
        ):
            raise ApiError(502, "A7 build receipt does not match the frozen version")

    def _check_bundle(self, value, image):
        if not isinstance(value, dict) or set(value) != BUNDLE_KEYS:
            raise ApiError(502, "Version bundle has an unexpected shape")
        record = value["version"]
        self._check_record(record, image)
        try:
            artifact = base64.b64decode(value["artifact_b64"], validate=True)
            elf = base64.b64decode(value["elf_b64"], validate=True)
        except (TypeError, ValueError) as error:
            raise ApiError(502, "Version bundle is not valid base64") from error
        if hashlib.sha256(artifact).hexdigest() != record["artifact_sha256"]:
            raise ApiError(502, "Bundled artifact digest does not match the record")
        if hashlib.sha256(elf).hexdigest() != record["elf_sha256"]:
            raise ApiError(502, "Bundled ELF digest does not match the record")

    # -- preview -------------------------------------------------------

    def render_ui_frame(self, snapshot, actions):
        session = self.begin_preview()
        process = None
        source = None

        def read_frame(timeout):
            deadline = time.monotonic() + timeout
            while not session.stop.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PreviewTimeout("UI render produced no frame in time")
                try:
                    return source.read_frame(min(0.25, remaining))
                except PreviewTimeout:
                    pass
            raise PreviewClosed("UI render was stopped")

        try:
            if session.stop.is_set():
                raise PreviewClosed("UI render was stopped")
            process = subprocess.Popen(
                self._preview_command(snapshot),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            source = _FrameSource(process.stdout)
            pixels = read_frame(PREVIEW_FIRST_FRAME_TIMEOUT)
            for action in actions:
                if session.stop.is_set():
                    raise PreviewClosed("UI render was stopped")
                process.stdin.write((action + "\n").encode("ascii"))
                process.stdin.flush()
                pixels = read_frame(PREVIEW_FRAME_TIMEOUT)
            return pixels
        except OSError as error:
            raise PreviewClosed(self.redact(f"UI render process failed: {error}")) from error
        finally:
            try:
                _stop_preview_process(process)
                if source is not None:
                    source.close()
            finally:
                self.end_preview(session)

    def preview_candidate(self, version):
        if not isinstance(version, str) or not VERSION_ID.fullmatch(version):
            raise ApiError(400, "version must be a 32-character lowercase hex ID")
        with self._lock:
            candidate = self.candidates.get(version)
            released = version in self.released
        if candidate is None:
            if released:
                raise ApiError(404, "This version candidate was released")
            raise ApiError(404, "Unknown frozen version; freeze the draft first")
        if not self.candidates.pin(version):
            raise ApiError(409, "The version candidate is being released")
        if not Path(candidate["snapshot"]).is_dir():
            self.candidates.unpin(version)
            raise ApiError(409, "The frozen snapshot is no longer available")
        return candidate

    def begin_preview(self):
        """Reserve one bounded preview slot or refuse while stopping."""
        with self._preview_condition:
            if self._preview_close.is_set():
                raise ApiError(503, "previews are stopping")
            if len(self._preview_sessions) >= MAX_PREVIEW_CLIENTS:
                raise ApiError(503, "too many previews are active")
            session = _PreviewSession()
            self._preview_sessions.add(session)
            return session

    def end_preview(self, session):
        with self._preview_condition:
            self._preview_sessions.discard(session)
            self._preview_condition.notify_all()

    def preview_count(self):
        with self._preview_condition:
            return len(self._preview_sessions)

    def stop_preview(self, timeout=PREVIEW_STOP_TIMEOUT):
        """Refuse new previews, close every client and wait for their cleanup.

        Every client owns its own emulator child.  The handler threads are
        daemon threads, so without this sweep ``server_close`` would leave
        those children running.  Each session's finally block closes its own
        child; an empty registry tells us all of them ran.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        with self._preview_condition:
            self._preview_close.set()
            sessions = list(self._preview_sessions)
        for session in sessions:
            session.stop.set()
        for session in sessions:
            session.request_stop()
        with self._preview_condition:
            while self._preview_sessions:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._preview_condition.wait(remaining)
        return True

    def serve_preview(self, websocket, candidate, session=None, started=None):
        """Run one independent emulator child for one preview client."""
        owned = session is None
        if owned:
            try:
                session = self.begin_preview()
            except ApiError:
                websocket.close()
                return
        process = None
        source = None
        reader = None
        done = threading.Event()
        version = candidate.get("id")
        pinned = self.candidates.pin(version)
        events = deque((action, None) for action in candidate.get("author_actions", ()))
        events_lock = threading.Lock()

        def release_started():
            nonlocal started
            if started is not None:
                callback = started
                started = None
                callback()

        def stopped():
            return (
                done.is_set()
                or self._preview_close.is_set()
                or session.stop.is_set()
            )

        try:
            session.attach(websocket)
            if stopped():
                return
            command = self._preview_command(Path(candidate["snapshot"]))
            try:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as error:
                raise ApiError(
                    502, self.redact(f"Cannot start the preview: {error}")
                ) from error

            source = _FrameSource(process.stdout)
            _discard_stderr(process.stderr)

            def read_client():
                try:
                    while not stopped():
                        try:
                            kind, payload = websocket.receive(0.5)
                        except socket.timeout:
                            continue
                        if kind != "text":
                            break
                        try:
                            text = payload.decode("utf-8")
                        except UnicodeDecodeError:
                            break
                        event = preview_event(text)
                        if event is None:
                            break
                        with events_lock:
                            if len(events) < PREVIEW_QUEUE_LIMIT:
                                events.append(event)
                except (OSError, PreviewClosed, ValueError):
                    pass
                finally:
                    done.set()

            reader = threading.Thread(target=read_client, daemon=True)
            reader.start()
            busy = True
            previous = None
            first_frame_deadline = time.monotonic() + PREVIEW_FIRST_FRAME_TIMEOUT
            while True:
                if stopped():
                    return
                try:
                    pixels = source.read_frame(0.25)
                    break
                except PreviewTimeout:
                    if time.monotonic() >= first_frame_deadline:
                        return
            release_started()
            websocket.send_binary(pixels)
            previous = pixels
            busy = False
            next_tick = time.monotonic() + FRAME_INTERVAL
            while not stopped():
                delay = next_tick - time.monotonic()
                if delay > 0 and done.wait(delay):
                    break
                if stopped():
                    break
                now = time.monotonic()
                if now - next_tick >= FRAME_INTERVAL:
                    next_tick = now + FRAME_INTERVAL
                else:
                    next_tick += FRAME_INTERVAL
                if busy:
                    continue
                if process.poll() is not None:
                    break
                busy = True
                try:
                    with events_lock:
                        event, ack = events.popleft() if events else ("TICK", None)
                    activity = event != "TICK" or ack is not None
                    if activity and not self.begin_preview_activity():
                        break
                    try:
                        process.stdin.write((event + "\n").encode("ascii"))
                        process.stdin.flush()
                        pixels = source.read_frame(PREVIEW_FRAME_TIMEOUT)
                        if pixels != previous:
                            websocket.send_binary(pixels)
                            previous = pixels
                        if ack is not None:
                            websocket.send_text(f"ack:{ack}")
                    finally:
                        if activity:
                            self.end_preview_operation()
                except (OSError, ValueError, PreviewClosed, PreviewTimeout):
                    break
                finally:
                    busy = False
        except (OSError, PreviewClosed, ValueError):
            pass
        finally:
            release_started()
            done.set()
            try:
                _stop_preview_process(process)
                if source is not None:
                    source.close()
                websocket.close()
                if reader is not None:
                    reader.join(timeout=1.0)
            finally:
                try:
                    if pinned:
                        self.candidates.unpin(version)
                        self._reclaim_candidates()
                finally:
                    if owned:
                        self.end_preview(session)


def _stop_preview_process(process):
    if process is None:
        return
    try:
        process.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        process.wait(timeout=1.0)
    except (OSError, subprocess.TimeoutExpired):
        try:
            process.kill()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _preview_png(frame):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    scale = 3
    rows = bytearray()
    for start in range(0, FRAME_BYTES, 16):
        row = bytes(255 if byte & (0x80 >> bit) else 0
                    for byte in frame[start:start + 16] for bit in range(8))
        rows.extend((b"\0" + bytes(level for level in row for _ in range(scale))) * scale)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 128 * scale, 64 * scale, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _discard_stderr(stream):
    """Drain child diagnostics without keeping or echoing them."""

    def drain():
        try:
            while stream.read1(4096):
                pass
        except (OSError, ValueError):
            pass

    threading.Thread(target=drain, daemon=True).start()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CrabitWorkshop"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 - fixed stdlib signature
        # Request paths carry the access code; never write them to a log.
        return

    @property
    def backend(self):
        return self.server.backend

    @property
    def scope(self):
        return getattr(self.server, "scope", "local")

    def _public_origin(self):
        origin = getattr(self.server, "public_api", None)
        if isinstance(origin, str) and origin:
            return origin.rstrip("/")
        return self.backend.start_line(self.server.server_address[1])["api"].rstrip("/")

    def do_GET(self):  # noqa: N802 - stdlib name
        self._dispatch("GET")

    def do_POST(self):  # noqa: N802 - stdlib name
        self._dispatch("POST")

    def do_PUT(self):  # noqa: N802 - stdlib name
        self._dispatch("PUT")

    def do_DELETE(self):  # noqa: N802 - stdlib name
        self._dispatch("DELETE")

    def do_PATCH(self):  # noqa: N802 - stdlib name
        self._dispatch("PATCH")

    def do_HEAD(self):  # noqa: N802 - stdlib name
        self._dispatch("HEAD")

    def do_OPTIONS(self):  # noqa: N802 - stdlib name
        self._dispatch("OPTIONS")

    def _author_browser_session(self):
        if not self.backend.author_web:
            return None
        headers = self.headers.get_all("Cookie", [])
        if len(headers) != 1 or len(headers[0]) > 4096:
            return None
        try:
            cookie = SimpleCookie(headers[0]).get("crabit_author")
        except CookieError:
            return None
        if cookie is None or not re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie.value):
            return None
        return self.backend.author_web_session(cookie.value, self.scope)

    def _author_browser_origin(self):
        origin = self._public_origin()
        expected_host = urlsplit(origin).netloc
        origins = self.headers.get_all("Origin", [])
        if (
            self.headers.get_all("Host", []) != [expected_host]
            or (origins and origins != [origin])
            or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")
        ):
            raise ApiError(403, "Authoring requests must use the workshop origin")
        return origin

    def _author_gateway(self, session, origin):
        from opencode_web import WebGateway

        return WebGateway.from_session(
            session,
            origin=origin,
            native_web=True,
            max_body=32 * 1024 * 1024,
        )

    def _serve_author_web(self, method, session):
        from opencode_web import WebGatewayError, write_response

        self.close_connection = True
        lengths = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get_all("Transfer-Encoding", [])
            or len(lengths) > 1
            or (method in ("GET", "HEAD") and lengths not in ([], ["0"]))
        ):
            raise ApiError(400, "Unsupported authoring request framing")
        try:
            gateway = self._author_gateway(session, self._author_browser_origin())
            route = gateway.route(method, self.path)
        except (ApiError, WebGatewayError) as error:
            try:
                self._read_body()
            except ApiError:
                pass
            if isinstance(error, ApiError):
                raise
            raise ApiError(error.status, error.message) from error
        try:
            body = self._read_body(limit=route.max_body)
            response = gateway.forward(method, self.path, headers=self.headers, body=body)
        except WebGatewayError as error:
            raise ApiError(error.status, error.message) from error
        self._upgraded = True
        registered = self.scope == "lan" and response.stream is not None
        if registered and not self.backend.register_lan_stream(self.server, response):
            response.close()
            return
        try:
            write_response(self, response)
        finally:
            if registered:
                self.backend.unregister_lan_stream(response)

    def _dispatch(self, method):
        self._upgraded = False
        self._body = b""
        self._retry_after = None
        operation_started = False
        try:
            if not allowed_client(self.client_address):
                raise ApiError(403, "forbidden")
            parts = urlsplit(self.path)
            path = parts.path
            if (
                self.headers.get("x-crabit-code") is None
                and not path.startswith("/author/open/")
            ):
                browser = self._author_browser_session()
                if browser is not None:
                    try:
                        operation_started = self.backend.begin_author_proxy(method)
                    except ApiError:
                        # Mirror the mutation path: drain the declared body
                        # before refusing so the client reads 423 instead of
                        # a connection reset.
                        try:
                            self._read_body()
                        except ApiError:
                            pass
                        raise
                    self._serve_author_web(method, browser[0])
                    return
            if method in ("POST", "PUT", "PATCH", "DELETE"):
                # Drain the body even when the request is later refused, so a
                # closing socket does not reset the client before it reads the
                # 403/404 response.
                self._body = self._read_body()
            if self.backend.author_web and path.startswith("/author/open/"):
                origin = self._author_browser_origin()
                if method != "GET" or not re.fullmatch(
                    r"/author/open/[A-Za-z0-9_-]{43}", self.path
                ):
                    raise ApiError(404, "Authoring link is unavailable")
                cookie, session, session_id = self.backend.redeem_author_web(
                    path.rsplit("/", 1)[1], self.scope
                )
                entry = self._author_gateway(session, origin).entry_path(session_id)
                self.send_response(303)
                self.send_header("Location", entry)
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Set-Cookie", f"crabit_author={cookie}; Path=/; HttpOnly; SameSite=Strict"
                    + ("; Secure" if self.backend.scheme == "https" else ""),
                )
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/preview":
                if method != "GET":
                    raise ApiError(405, "method not allowed")
                self._serve_preview(parts)
                return
            if path == "/api/health":
                if method != "GET":
                    raise ApiError(405, "method not allowed")
                # Health stays reachable without a code so a client can tell
                # which server answered. A client that does send one gets it
                # checked, which lets the phone reject a wrong pairing code at
                # connect time instead of failing every later call.
                supplied = self.headers.get("x-crabit-code")
                if supplied is not None:
                    self._require_code(supplied)
                self._send_json(200, self.backend.health())
                return
            self._require_code(self.headers.get("x-crabit-code"))
            if self.scope == "lan" and self.backend.single_owner:
                dynamic = re.fullmatch(
                    r"/api/(?:clients/tasks/[0-9a-f]{32}/(?:release|accept|status|reject)"
                    r"|script-clients/tasks/[0-9a-f]{32}"
                    r"|firmware/library/[0-9a-f]{64})",
                    path,
                )
                if path not in SINGLE_OWNER_LAN_PATHS and dynamic is None:
                    raise ApiError(404, "not found")
            operation_started = self.backend.begin_request_operation(path, method)
            if path == "/api/shutdown/prepare" and method == "POST":
                body = self.backend.prepare_shutdown()
                if not body.get("ok"):
                    self._send_json(409, body)
                    return
            elif path == "/api/shutdown/cancel" and method == "POST":
                body = self.backend.cancel_shutdown()
            elif path == "/api/session" and method == "GET":
                body = self.backend.session_info()
            elif path == "/api/pair" and method == "POST":
                body = self.backend.pair()
            elif path == "/api/owner/lan" and method == "GET":
                body = self.backend.lan_status()
            elif path == "/api/chat/status" and method == "GET":
                body = self.backend.chat_status()
            elif path == "/api/chat/start" and method == "POST":
                body = self.backend.chat_start()
            elif path == "/api/chat/web" and method == "POST":
                body = self.backend.issue_author_web(
                    self._public_origin(), self.scope, self.server
                )
            elif path == "/api/chat/messages" and method == "GET":
                if self.backend.author_web:
                    raise ApiError(404, "Open the shared authoring page")
                body = self.backend.chat_messages()
            elif path == "/api/chat/message" and method == "POST":
                if self.backend.author_web:
                    raise ApiError(404, "Open the shared authoring page")
                payload = self._read_json()
                body = self.backend.chat_send(payload.get("text"))
            elif path == "/api/chat/stop" and method == "POST":
                if self.backend.author_web:
                    raise ApiError(404, "Close the LAN workshop on the computer")
                body = self.backend.chat_stop()
            elif path == "/api/chat/proposal" and method == "GET":
                body = self.backend.chat_proposal()
            elif path == "/api/chat/author-preview" and method == "GET":
                body = self.backend.author_preview()
            elif path == "/api/chat/proposal/open" and method == "POST":
                payload = self._read_json()
                if set(payload) != {"id"}:
                    raise ApiError(400, "proposal id is required")
                body = self.backend.open_chat_proposal(payload.get("id"))
            elif path == "/api/chat/proposal/reject" and method == "POST":
                payload = self._read_json()
                if set(payload) != {"id"}:
                    raise ApiError(400, "proposal id is required")
                body = self.backend.reject_chat_proposal(payload.get("id"))
            elif path == "/api/script-clients/register" and method == "POST":
                body = self.backend.register_script_client(
                    self.headers.get("x-crabit-client"), self._read_json()
                )
            elif path == "/api/script-clients/sync" and method == "POST":
                body = self.backend.script_client_sync(
                    self.headers.get("x-crabit-client"), self._read_json()
                )
            elif path == "/api/script-clients" and method == "GET":
                body = self.backend.script_clients()
            elif (
                match := re.fullmatch(
                    r"/api/script-clients/tasks/([0-9a-f]{32})", path
                )
            ) is not None:
                if method != "POST":
                    raise ApiError(405, "method not allowed")
                body = self.backend.script_client_result(
                    self.headers.get("x-crabit-client"),
                    match.group(1),
                    self._read_json(),
                )
            elif path == "/api/clients/register" and method == "POST":
                body = self.backend.register_shared_client(
                    self.headers.get("x-crabit-client"), self._read_json()
                )
            elif path == "/api/clients/heartbeat" and method == "POST":
                body = self.backend.shared_client_heartbeat(
                    self.headers.get("x-crabit-client"), self._read_json()
                )
            elif path == "/api/clients" and method == "GET":
                body = self.backend.shared_clients()
            elif path == "/api/clients/tasks" and method == "GET":
                body = self.backend.shared_tasks_for_client(
                    self.headers.get("x-crabit-client")
                )
            elif (
                match := re.fullmatch(
                    r"/api/clients/tasks/([0-9a-f]{32})/(release|accept|status|reject)",
                    path,
                )
            ) is not None:
                action = match.group(2)
                if action == "release" and method == "GET":
                    body = self.backend.shared_task_release(
                        self.headers.get("x-crabit-client"), match.group(1)
                    )
                elif action == "accept" and method == "POST":
                    body = self.backend.shared_accept_task(
                        self.headers.get("x-crabit-client"),
                        match.group(1),
                        self._read_json(),
                    )
                elif action == "status" and method == "POST":
                    body = self.backend.shared_report_task(
                        self.headers.get("x-crabit-client"),
                        match.group(1),
                        self._read_json(),
                    )
                elif action == "reject" and method == "POST":
                    body = self.backend.shared_reject_task(
                        self.headers.get("x-crabit-client"),
                        match.group(1),
                        self._read_json(),
                    )
                else:
                    raise ApiError(405, "method not allowed")
            elif path == "/api/shared/check" and method == "POST":
                body = self.backend.shared_check(self._read_json())
            elif path == "/api/shared/tasks" and method == "GET":
                body = self.backend.shared_tasks()
            elif path == "/api/shared/tasks/flash" and method == "POST":
                body = self.backend.shared_request_flash(self._read_json())
            elif path == "/api/firmware/library" and method == "GET":
                body = self.backend.shared_library()
            elif (
                match := re.fullmatch(r"/api/firmware/library/([0-9a-f]{64})", path)
            ) is not None:
                if method != "GET":
                    raise ApiError(405, "method not allowed")
                body = self.backend.shared_library_release(match.group(1))
            elif path == "/api/versions" and method == "GET":
                body = self.backend.versions()
            elif path == "/api/freeze" and method == "POST":
                body = self.backend.freeze()
            elif path == "/api/open" and method == "POST":
                payload = self._read_json()
                body = self.backend.open_build(payload.get("version"))
            elif path == "/api/release" and method == "POST":
                payload = self._read_json()
                body = self.backend.release(payload.get("id"))
            elif path == "/api/build" and method == "POST":
                payload = self._read_json()
                publish = payload.get("publish", True)
                if type(publish) is not bool:
                    raise ApiError(400, "publish must be true or false")
                body = self.backend.build(payload.get("version"), publish=publish)
            elif path == "/api/local-release" and method == "POST":
                payload = self._read_json()
                body = self.backend.build_local_release(payload.get("version"))
            elif path == "/api/bundle" and method == "GET":
                version = parse_qs(parts.query).get("version", [None])[0]
                if version is None:
                    raise ApiError(400, "version is required")
                body = self.backend.bundle(version)
            elif path in {
                "/api/session",
                "/api/pair",
                "/api/owner/lan",
                "/api/chat/status",
                "/api/chat/start",
                "/api/chat/web",
                "/api/chat/messages",
                "/api/chat/message",
                "/api/chat/stop",
                "/api/chat/proposal",
                "/api/chat/proposal/open",
                "/api/chat/proposal/reject",
                "/api/chat/author-preview",
                "/api/clients",
                "/api/clients/register",
                "/api/clients/heartbeat",
                "/api/clients/tasks",
                "/api/script-clients",
                "/api/script-clients/register",
                "/api/script-clients/sync",
                "/api/shared/check",
                "/api/shared/tasks",
                "/api/shared/tasks/flash",
                "/api/firmware/library",
                "/api/versions",
                "/api/freeze",
                "/api/open",
                "/api/release",
                "/api/build",
                "/api/local-release",
                "/api/bundle",
                "/api/shutdown/prepare",
                "/api/shutdown/cancel",
            }:
                raise ApiError(405, "method not allowed")
            else:
                raise ApiError(404, "not found")
            self._send_json(200, body)
        except ApiError as error:
            if not self._upgraded:
                self._send_json(error.status, {"ok": False, "error": error.message})
        except (BrokenPipeError, ConnectionResetError):
            return
        except (opencode_local.RunnerError, CliError, OSError, ValueError) as error:
            if not self._upgraded:
                self._send_json(502, {"ok": False, "error": self.backend.redact(error)})
        except Exception:  # noqa: BLE001 - never leak an internal traceback
            if not self._upgraded:
                self._send_json(500, {"ok": False, "error": "internal error"})
        finally:
            self.backend.end_request_operation(operation_started)

    def _require_code(self, supplied):
        client_ip = self.client_address[0] if self.client_address else ""
        status, retry_after = self.backend.code_status(
            client_ip, supplied, self.scope
        )
        if status == 200:
            return
        if status == 429:
            self._retry_after = retry_after
            raise ApiError(429, "too many attempts")
        raise ApiError(403, "forbidden")

    def _read_body(self, *, limit=MAX_BODY_BYTES):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            count = int(length)
        except ValueError as error:
            raise ApiError(400, "invalid Content-Length") from error
        if count < 0 or count > limit:
            raise ApiError(413, "request body is too large")
        return self.rfile.read(count) if count else b""

    def _read_json(self):
        if not self._body:
            raise ApiError(400, "expected a JSON body")
        try:
            payload = json.loads(self._body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ApiError(400, "request body is not JSON") from error
        if not isinstance(payload, dict):
            raise ApiError(400, "request body must be a JSON object")
        return payload

    def _serve_preview(self, parts):
        backend = self.backend
        params = parse_qs(parts.query)
        if params.get("code"):
            # A URL query lands in proxy logs, browser history and shell
            # history. The header is the only accepted place for the code.
            raise ApiError(400, "send the access code in the x-crabit-code header")
        self._require_code(self.headers.get("x-crabit-code"))
        # Keep the bridge's browser protection: an Origin makes this a web page.
        if self.headers.get("Origin") is not None:
            raise ApiError(403, "forbidden")
        if self.headers.get("Upgrade", "").lower() != "websocket":
            raise ApiError(400, "expected a WebSocket upgrade")
        if "upgrade" not in self.headers.get("Connection", "").lower():
            raise ApiError(400, "expected a WebSocket upgrade")
        if self.headers.get("Sec-WebSocket-Version") != "13":
            raise ApiError(400, "unsupported WebSocket version")
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            raise ApiError(400, "missing Sec-WebSocket-Key")
        backend.begin_preview_operation()
        session = None
        candidate = None
        operation_released = False

        def release_preview_operation():
            nonlocal operation_released
            if operation_released:
                return
            operation_released = True
            backend.end_preview_operation()

        try:
            candidate = backend.preview_candidate(params.get("version", [None])[0])
            session = backend.begin_preview()
            try:
                accept = base64.b64encode(
                    hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
                ).decode("ascii")
                self.send_response_only(101)
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept)
                self.end_headers()
                try:
                    self.wfile.flush()
                except (OSError, ValueError):
                    return
                self._upgraded = True
                self.close_connection = True
                websocket = _WebSocket(self.connection)
                closer = websocket.close
                registered = self.scope == "lan"
                if registered and not backend.register_lan_preview(self.server, closer):
                    closer()
                    return
                try:
                    backend.serve_preview(
                        websocket,
                        candidate,
                        session,
                        started=release_preview_operation,
                    )
                except (BrokenPipeError, ConnectionResetError, OSError, PreviewClosed):
                    pass
                except Exception as error:  # noqa: BLE001 - report one redacted line
                    sys.stderr.write(f"preview ended: {backend.redact(error)}\n")
                    sys.stderr.flush()
                finally:
                    if registered:
                        backend.unregister_lan_preview(closer)
            finally:
                if session is not None:
                    backend.end_preview(session)
        finally:
            try:
                if candidate is not None:
                    backend.candidates.unpin(candidate["id"])
                    backend._reclaim_candidates()
            finally:
                release_preview_operation()

    def _send_json(self, status, value):
        body = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 429:
                self.send_header(
                    "Retry-After",
                    str(self._retry_after or CODE_LOCKOUT_SECONDS),
                )
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, backend, scope=None):
        self.backend = backend
        self.scope = scope or "local"
        self.public_api = None
        super().__init__(address, _Handler)

    def server_bind(self):
        # Do not let a stale Windows listener silently share the port.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request_thread(self, request, client_address):
        if self.scope != "lan" or not self.backend.single_owner:
            return super().process_request_thread(request, client_address)
        connections = self.backend._lan_connections
        if not self.backend._register_lan_connection(self, connections, request):
            self.shutdown_request(request)
            return
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.backend._lan_streams_lock:
                connections.discard(request)


class _ServerV6(_Server):
    address_family = socket.AF_INET6


def _emit(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def _terminate(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True)
    serve = actions.add_parser("serve", help="run the LAN development backend")
    serve.add_argument(
        "--draft", required=True, type=Path, help="workshop session or project draft"
    )
    serve.add_argument(
        "--lan",
        action="store_true",
        help=(
            "Windows App one-click mode: bind exactly one explicit private "
            "--host, keep OpenCode on loopback and hide the authoring routes"
        ),
    )
    serve.add_argument(
        "--single-owner",
        action="store_true",
        help=(
            "keep one loopback workshop owner and one shared OpenCode web "
            "session for the desktop; attach or detach the optional private "
            "LAN listener over the private stdin control pipe"
        ),
    )
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to bind; a wildcard address advertises the primary LAN address",
    )
    serve.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTP port (default: 8770)")
    serve.add_argument(
        "--advertise",
        default=None,
        help=(
            "address printed for clients and used for the OpenCode URL "
            "(default: the primary LAN address for a wildcard --host)"
        ),
    )
    serve.add_argument(
        "--pair-code",
        default=None,
        help=(
            "access code clients must send; dev generates six digits, --lan "
            "generates a strong hidden token; avoid argv for a real token"
        ),
    )
    serve.add_argument(
        "--pair-code-stdin",
        action="store_true",
        help=(
            "read one bounded JSON line {\"pair_code\":\"...\"} from stdin; "
            "the private pipe for an App-generated token"
        ),
    )
    serve.add_argument(
        "--authoring",
        action="store_true",
        help=(
            "with --lan, explicitly expose this draft's scoped OpenCode "
            "authoring pane on the same private address; default LAN stays "
            "preview/freeze/local-release only"
        ),
    )
    serve.add_argument(
        "--author-web",
        action="store_true",
        help="use the restricted shared OpenCode web page with --lan --authoring",
    )
    serve.add_argument(
        "--hide-code",
        action="store_true",
        help=(
            "print *** instead of the access code and one-time pairing link; "
            "--lan hides the code by default"
        ),
    )
    serve.add_argument(
        "--tls-cert",
        type=Path,
        default=None,
        help="PEM certificate for serving HTTPS directly (needs --tls-key)",
    )
    serve.add_argument(
        "--tls-key",
        type=Path,
        default=None,
        help="PEM private key for --tls-cert",
    )
    serve.add_argument(
        "--image",
        default=os.environ.get("CRABIT_WORKSHOP_SDK_IMAGE") or None,
        help="pinned SDK image ID (default: CRABIT_WORKSHOP_SDK_IMAGE)",
    )
    args = parser.parse_args(argv)
    if args.action != "serve":
        parser.error("unknown action")
    if args.single_owner and args.lan:
        parser.error("--single-owner and --lan are different listener modes")
    if args.authoring and not args.lan:
        parser.error("--authoring is only available with --lan")
    if args.author_web and not (args.authoring or args.single_owner):
        parser.error("--author-web requires --lan --authoring or --single-owner")
    if args.authoring and args.tls_cert is not None:
        parser.error(
            "--authoring does not support a direct TLS backend yet; keep the "
            "scoped chat on HTTP or terminate TLS at a trusted reverse proxy"
        )
    if args.single_owner and args.tls_cert is not None:
        parser.error("--single-owner is a loopback HTTP owner; do not add TLS")
    if args.single_owner and not is_loopback_host(args.host):
        parser.error("--single-owner binds one loopback --host")
    if args.lan:
        try:
            bind_host = lan_bind_host(args.host)
        except ValueError as error:
            parser.error(str(error))
        if args.image is None:
            parser.error("--lan needs --image sha256:<64 hex>")
        if args.advertise is not None:
            try:
                advertised = lan_bind_host(args.advertise)
            except ValueError as error:
                parser.error(f"--lan --advertise: {error}")
            if advertised != bind_host:
                parser.error("--lan --advertise must equal --host")
    else:
        bind_host = args.host
    if args.single_owner:
        if args.image is None:
            parser.error("--single-owner needs --image sha256:<64 hex>")
        if args.advertise is not None and not is_loopback_host(args.advertise):
            parser.error("--single-owner advertises its loopback --host")
    if args.pair_code is not None and args.pair_code_stdin:
        parser.error("--pair-code and --pair-code-stdin cannot be used together")
    minimum_code = PAIR_CODE_MIN_LAN if (args.lan or args.single_owner) else 1
    if args.pair_code_stdin:
        try:
            code = read_pair_code_stdin(sys.stdin)
        except ValueError as error:
            parser.error(str(error))
    elif args.pair_code is not None:
        code = args.pair_code
    elif args.lan or args.single_owner:
        code = secrets.token_urlsafe(32)
    else:
        code = f"{secrets.randbelow(1_000_000):06d}"
    problem = pair_code_problem(code, minimum=minimum_code)
    if problem is not None:
        parser.error(f"pair code {problem}")
    shutdown = threading.Event()
    # The dev mode keeps printing its short convenience code.  A LAN or owner
    # token is a credential; stdin is the private-pipe form, so neither echoes it.
    print_code = (
        not args.hide_code
        and not args.lan
        and not args.single_owner
        and not args.pair_code_stdin
    )
    if args.image is not None and not IMAGE_ID.fullmatch(args.image):
        parser.error("--image must be the full sha256:<64 hex> local image ID")
    if (args.tls_cert is None) != (args.tls_key is None):
        parser.error("--tls-cert and --tls-key must be used together")
    if args.tls_cert is not None:
        for path in (args.tls_cert, args.tls_key):
            if not path.is_file():
                parser.error(f"TLS file not found: {path}")
    repo_root = Path(__file__).resolve().parents[2]
    try:
        draft = opencode_local.validate_draft(Path(args.draft), repo_root)
    except opencode_local.RunnerError as error:
        _emit({"ok": False, "error": str(error)})
        return 1
    workspace, _output = session_layout(draft)
    if args.single_owner:
        advertise = bind_host
    elif args.lan:
        advertise = bind_host
    else:
        advertise = args.advertise or advertised_host(args.host)
    session = None
    session_factory = None
    scoped_backend = {}
    if (args.lan and args.authoring) or args.single_owner:
        def session_factory():
            backend = scoped_backend.get("backend")
            if backend is None:
                raise opencode_local.RunnerError(
                    "The scoped workshop backend is not ready"
                )
            return opencode_local.Session(
                workspace,
                host="127.0.0.1",
                tools=False,
                proposal=backend.propose_phone_write,
            )
    elif not args.lan:
        try:
            session = opencode_local.Session(
                workspace,
                host=advertise,
                tools=True,
            )
        except opencode_local.RunnerError as error:
            _emit({"ok": False, "error": str(error)})
            return 1

    backend = None
    server = None
    announced = False
    try:
        try:
            signal.signal(signal.SIGTERM, _terminate)
            signal.signal(signal.SIGINT, _terminate)
        except (ValueError, OSError):
            # Signal handlers are only available on the main thread.
            pass
        backend = WorkshopBackend(
            draft=draft,
            host=bind_host,
            port=args.port,
            code=code,
            image=args.image,
            session=session,
            session_factory=session_factory,
            advertise=advertise,
            repo_root=repo_root,
            print_code=print_code,
            scheme="https" if args.tls_cert is not None else "http",
            lan_mode=args.lan,
            lan_authoring=args.authoring,
            author_web=args.author_web,
            single_owner=args.single_owner,
        )
        scoped_backend["backend"] = backend
        backend.start()
        server = backend.make_server(bind_host, args.port)
        if args.tls_cert is not None:
            server.socket = tls_context(args.tls_cert, args.tls_key).wrap_socket(
                server.socket, server_side=True
            )
        if args.pair_code_stdin:
            threading.Thread(
                target=watch_shutdown_stdin,
                args=(
                    sys.stdin,
                    shutdown,
                    backend.open_local_author_setup,
                    backend if args.single_owner else None,
                    backend,
                ),
                daemon=True,
            ).start()
        _emit(backend.start_line(server.server_address[1]))
        announced = True
        threading.Thread(
            target=_shutdown_when_requested,
            args=(shutdown, server),
            daemon=True,
        ).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    except KeyboardInterrupt:
        pass
    except Exception as error:  # noqa: BLE001 - one JSON line, no traceback
        text = (
            backend.redact(error)
            if backend is not None
            else session.redact(error)
            if session is not None
            else opencode_local.redact(error)
        )
        if announced:
            sys.stderr.write(f"workshop backend stopped: {text}\n")
            sys.stderr.flush()
        else:
            _emit({"ok": False, "error": text})
        return 1
    finally:
        # Both halves are attempted even when the other one fails; a lost
        # Docker daemon must not keep the API socket or the server thread alive.
        try:
            if server is not None:
                server.server_close()
        finally:
            try:
                if backend is not None:
                    try:
                        cleanup = backend.close_for_exit()
                    except Exception:  # noqa: BLE001 - retry the close below
                        cleanup = backend.close()
                elif session is not None:
                    cleanup = session.close()
                else:
                    cleanup = {"ok": True}
            except Exception as error:  # noqa: BLE001 - shutdown must keep going
                cleanup = {"ok": False, "error": str(error)}
            if not cleanup.get("ok"):
                detail = opencode_local.redact(
                    cleanup.get("error") or "OpenCode container cleanup failed"
                )
                active = [
                    opencode_local.redact(str(item))
                    for item in cleanup.get("active", [])
                ]
                if active:
                    detail = f"{detail} Still active: {', '.join(active)}"
                sys.stderr.write(f"workshop cleanup failed: {detail}\n")
                sys.stderr.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
