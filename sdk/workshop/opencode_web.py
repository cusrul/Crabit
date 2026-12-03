"""Same-origin gateway for the official OpenCode V2 web UI.

Native web mode forwards authenticated browsers to the dedicated workbench
instance without filtering its features. OpenCode's own pairing endpoints stay
private. The legacy restricted mode is described below.

The upstream is fixed when the gateway is constructed.  The caller passes the
one loopback ``Session`` (``tools=False``) owned by the workshop backend; this
module never accepts an upstream host, port, workspace or password from a
request.  It injects the upstream Basic credential, removes the client's
credential and cookie, and never returns an upstream ``Set-Cookie``.

The caller owns the browser ticket, cookie and same-origin checks.  A typical
call is::

    response = gateway.forward(
        handler.command,
        handler.path,
        headers=handler.headers,
        body=body,
    )
    opencode_web.write_response(handler, response)

``write_response`` handles a buffered body and the event stream.  A streamed
response is delimited by ``Connection: close`` because the workshop handler is
HTTP/1.1, and every chunk is flushed so the browser sees an event promptly.

The stock UI opens ``/server/<key>/session/<id>`` where ``key`` is the upper-
unpadded URL-safe base64 of ``location.origin``.  ``entry_path`` builds that
path for the one backend-owned session.

Allowed browser routes are deliberately narrower than the OpenCode client:
no pairing page, PTY, shell, terminal, plugin, MCP, worktree mutation, debug,
upstream RPC or config, filesystem read or write, session move, environment
write or revert, or model/agent switch outside the fixed pair. The official
provider credential/integration connect routes are kept so the shared page can
connect a model account; they require the same-origin pairing cookie and their
responses are redacted. Only the dedicated shared owner can create root
sessions.
Static files are limited to the official UI asset
directories and the few root files named by its index/manifest.

Reads are further confined:

* API query keys are an explicit allowlist; unknown keys, path selectors and
  locations outside the fixed workspace are refused.
* The gateway can be bound to one expected workshop session.  Then the session
  list contains only that session, the active map has at most that key, every
  session path and session query selector must name it, and event frames that
  name another session are dropped.  A session-scoped event without a session
  ID is dropped rather than forwarded unscoped.
* The provider, model and config sources are parsed; their ``settings`` objects
  and credential-shaped fields are removed before they reach the browser.
  Single-provider inspection is denied.
* The event stream is parsed frame by frame.  Session, message, permission,
  form, inbox, agent, command, reference and skill events plus the initial
  ``server.connected`` are forwarded; credential, config, integration, plugin,
  MCP, provider, model and other server events are dropped.
* Prompt bodies are rebuilt from ``id``, ``text`` and ``delivery`` only.
  Attachments, mentions, metadata, resume and model/agent overrides are not
  forwarded.
* The stock composer selects its fixed model and agent before every prompt.
  Those two switch bodies are rebuilt from the one fixed pair; any other model
  or agent is refused instead of being forwarded.
"""

from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import re
import socket
from dataclasses import dataclass
from typing import Iterator, Mapping
from urllib.parse import parse_qs, unquote, urlencode, urlsplit


WEB_FEATURE = "author-web"
DEFAULT_MAX_BODY = 8 * 1024 * 1024
DEFAULT_MAX_BUFFER = 8 * 1024 * 1024
MAX_PROMPT_TEXT = 1024 * 1024
STATIC_ROOT_FILES = frozenset(
    {
        "/",
        "/index.html",
        "/sw.js",
        "/site.webmanifest",
        "/oc-theme-preload.js",
        "/social-share.png",
        "/social-share-zen.png",
        "/favicon.ico",
        "/favicon.svg",
        "/favicon-v3.ico",
        "/favicon-v3.svg",
        "/favicon-96x96.png",
        "/favicon-96x96-v3.png",
        "/apple-touch-icon.png",
        "/apple-touch-icon-v3.png",
        "/web-app-manifest-192x192.png",
        "/web-app-manifest-512x512.png",
    }
)
SPA_EXACT = frozenset({"/settings", "/new-session"})
ASSET_FILE = re.compile(
    r"/_assets/[A-Za-z0-9._~-]+\.(?:js|css|woff2|woff|ttf|aac|png|jpe?g|gif|svg|webp|ico|wasm)\Z"
)
FONT_FILE = re.compile(
    r"/assets/[A-Za-z0-9._~-]+\.(?:woff2|woff|ttf)\Z"
)
ICON_FILE = re.compile(
    r"/icons/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*\.(?:png|ico|svg|webp)\Z"
)
SPA_SERVER_SESSION = re.compile(
    r"/server/[A-Za-z0-9._~-]+/session/[A-Za-z0-9._~-]+\Z"
)

ID = r"[A-Za-z0-9_-]{1,128}"
READ_METHODS = frozenset({"GET"})
STATIC_METHODS = frozenset({"GET", "HEAD"})
WORKTREE_LIST_PATH = "/api/worktree"
WORKTREE_REFRESH_PATH = "/api/worktree/refresh"
_SESSION_AGENT = re.compile(rf"/api/session/{ID}/agent\Z")
_SESSION_MODEL = re.compile(rf"/api/session/{ID}/model\Z")


def _picker_path(path: str) -> str | None:
    if _SESSION_AGENT.fullmatch(path):
        return "agent"
    if _SESSION_MODEL.fullmatch(path):
        return "model"
    return None


_PROMPT_FIELDS = frozenset(
    {"id", "text", "files", "agents", "skills", "metadata", "delivery", "resume"}
)
_DELIVERY = frozenset({"steer", "queue"})
_ALLOWED_EVENT_PREFIXES = (
    "session.",
    "message.",
    "permission.",
    "form.",
    "inbox.",
    "agent.",
    "command.",
    "reference.",
    "skill.",
)
_ALLOWED_EVENT_TYPES = frozenset({"server.connected"})
_SCOPED_EVENT_PREFIXES = (
    "session.",
    "message.",
    "permission.",
    "form.",
    "inbox.",
)
_SCOPED_READ_KINDS = frozenset(
    {"session_list", "session_active", "session_records"}
)
_SECRET_FIELDS = frozenset(
    {
        "apikey",
        "password",
        "secret",
        "token",
        "accesstoken",
        "refreshtoken",
        "authorization",
        "clientsecret",
        "privatekey",
        "credential",
        "credentials",
    }
)
_QUERY_KEYS = frozenset(
    {
        "location[directory]",
        "directory",
        "subpath",
        "limit",
        "lines",
        "order",
        "cursor",
        "after",
        "follow",
        "search",
        "parentID",
        "project",
        "provider",
        "sessionID",
        "type",
        "types",
        "archived",
        "untracked",
        "tools",
        "resume",
        "mode",
        "base",
        "from",
        "to",
        "context",
        "name",
        "timezone",
    }
)


@dataclass(frozen=True)
class WebRoute:
    """One allowlisted route and the methods the gateway will forward."""

    kind: str
    methods: frozenset[str]
    max_body: int = 0
    redact: bool = False


class WebGatewayError(RuntimeError):
    """A client-safe gateway refusal or upstream failure."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)


class _RouteTable:
    def __init__(self) -> None:
        self._api: list[tuple[re.Pattern[str], WebRoute]] = []
        self._add(r"/api/info\Z", "api", READ_METHODS)
        self._add(r"/api/location\Z", "api", READ_METHODS)
        self._add(r"/api/session\Z", "session_list", READ_METHODS)
        self._add(r"/api/session/active\Z", "session_active", READ_METHODS)
        self._add(rf"/api/session/{ID}\Z", "api", frozenset({"GET", "PATCH"}), 64 * 1024)
        self._add(
            rf"/api/session/{ID}/agent\Z",
            "api",
            frozenset({"POST"}),
            64 * 1024,
        )
        self._add(
            rf"/api/session/{ID}/model\Z",
            "api",
            frozenset({"POST"}),
            64 * 1024,
        )
        self._add(rf"/api/session/{ID}/message\Z", "api", READ_METHODS)
        self._add(
            rf"/api/session/{ID}/message/{ID}\Z",
            "api",
            READ_METHODS,
        )
        self._add(rf"/api/session/{ID}/context\Z", "api", READ_METHODS)
        self._add(rf"/api/session/{ID}/diff\Z", "api", READ_METHODS)
        self._add(rf"/api/session/{ID}/inbox\Z", "api", READ_METHODS)
        self._add(rf"/api/session/{ID}/form\Z", "api", READ_METHODS)
        self._add(rf"/api/session/{ID}/form/{ID}\Z", "api", READ_METHODS)
        self._add(rf"/api/session/{ID}/permission\Z", "api", READ_METHODS)
        self._add(
            rf"/api/session/{ID}/permission/{ID}\Z",
            "api",
            READ_METHODS,
        )
        self._add(
            rf"/api/session/{ID}/prompt\Z",
            "api",
            frozenset({"POST"}),
            8 * 1024 * 1024,
        )
        self._add(
            rf"/api/session/{ID}/interrupt\Z",
            "api",
            frozenset({"POST"}),
            64 * 1024,
        )
        self._add(
            rf"/api/session/{ID}/view\Z",
            "api",
            frozenset({"POST"}),
            64 * 1024,
        )
        self._add(
            rf"/api/session/{ID}/form/{ID}/reply\Z",
            "api",
            frozenset({"POST"}),
            2 * 1024 * 1024,
        )
        self._add(
            rf"/api/session/{ID}/permission/{ID}/reply\Z",
            "api",
            frozenset({"POST"}),
            64 * 1024,
        )
        self._add(r"/api/agent\Z", "api", READ_METHODS)
        self._add(r"/api/model\Z", "api", READ_METHODS, redact=True)
        self._add(r"/api/model/default\Z", "api", READ_METHODS, redact=True)
        self._add(r"/api/provider\Z", "api", READ_METHODS, redact=True)
        self._add(rf"/api/provider/{ID}\Z", "api", READ_METHODS, redact=True)
        self._add(r"/api/websearch/provider\Z", "api", READ_METHODS, redact=True)
        self._add(r"/api/websearch\Z", "api", frozenset({"POST"}), 64 * 1024)
        self._add(r"/api/integration\Z", "api", READ_METHODS, redact=True)
        self._add(rf"/api/integration/{ID}\Z", "api", READ_METHODS, redact=True)
        for method in ("oauth", "command", "key", "external"):
            self._add(
                rf"/api/integration/{ID}/connect/{method}\Z",
                "api",
                frozenset({"POST"}),
                64 * 1024,
                redact=True,
            )
        self._add(
            rf"/api/integration/{ID}/connect/(?:oauth|command)/{ID}\Z",
            "api",
            frozenset({"GET", "DELETE"}),
            redact=True,
        )
        self._add(
            rf"/api/integration/{ID}/connect/oauth/{ID}/complete\Z",
            "api",
            frozenset({"POST"}),
            64 * 1024,
            redact=True,
        )
        self._add(
            r"/api/credential\Z",
            "api",
            frozenset({"GET", "POST"}),
            64 * 1024,
            redact=True,
        )
        self._add(
            rf"/api/credential/{ID}\Z",
            "api",
            frozenset({"PATCH", "DELETE"}),
            64 * 1024,
            redact=True,
        )
        self._add(
            rf"/api/credential/{ID}/activate\Z",
            "api",
            frozenset({"POST"}),
            64 * 1024,
            redact=True,
        )
        self._add(r"/api/command\Z", "api", READ_METHODS)
        self._add(r"/api/skill\Z", "api", READ_METHODS)
        self._add(r"/api/reference\Z", "api", READ_METHODS)
        self._add(r"/api/config\Z", "empty_config", READ_METHODS)
        self._add(
            r"/api/rpc/opencode\.goal/get\Z",
            "empty_goal",
            frozenset({"POST"}),
            1024,
        )
        self._add(r"/api/project\Z", "api", READ_METHODS)
        self._add(r"/api/form\Z", "session_records", READ_METHODS)
        self._add(r"/api/permission/request\Z", "session_records", READ_METHODS)
        self._add(r"/api/vcs\Z", "api", READ_METHODS)
        self._add(r"/api/vcs/base\Z", "api", READ_METHODS)
        self._add(r"/api/vcs/status\Z", "api", READ_METHODS)
        self._add(r"/api/vcs/branch\Z", "api", READ_METHODS)
        self._add(r"/api/vcs/diff\Z", "api", READ_METHODS)
        self._add(r"/api/event\Z", "stream", READ_METHODS)

    def _add(
        self,
        pattern: str,
        kind: str,
        methods: frozenset[str],
        max_body: int = 0,
        *,
        redact: bool = False,
    ) -> None:
        self._api.append(
            (re.compile(pattern), WebRoute(kind, methods, max_body, redact))
        )

    def match(self, path: str) -> WebRoute | None:
        for pattern, route in self._api:
            if pattern.fullmatch(path):
                return route
        return None

    def describe(self) -> tuple[str, ...]:
        return tuple(
            f"{'/'.join(sorted(route.methods))} {pattern.pattern}"
            for pattern, route in self._api
        )


_ROUTES = _RouteTable()

_FORWARD_REQUEST_HEADERS = (
    "accept",
    "accept-language",
    "cache-control",
    "content-type",
    "if-modified-since",
    "if-none-match",
    "if-range",
    "last-event-id",
    "pragma",
    "range",
    "user-agent",
)
_FORWARD_RESPONSE_HEADERS = frozenset(
    {
        "accept-ranges",
        "allow",
        "cache-control",
        "content-disposition",
        "content-encoding",
        "content-language",
        "content-length",
        "content-range",
        "content-security-policy",
        "content-type",
        "cross-origin-embedder-policy",
        "cross-origin-opener-policy",
        "cross-origin-resource-policy",
        "etag",
        "expires",
        "last-modified",
        "location",
        "permissions-policy",
        "referrer-policy",
        "retry-after",
        "service-worker-allowed",
        "vary",
        "x-content-type-options",
        "x-frame-options",
    }
)
_RANGE_HEADERS = frozenset({"range", "if-range"})
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_MAX_HEADER_VALUE = 8192
_MAX_TARGET = 16 * 1024
_STREAM_CHUNK = 64 * 1024
_VERSION_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/~^-]{0,199}\Z")
_CURSOR = re.compile(r"[A-Za-z0-9._~=+/-]{0,512}\Z")
_MODE = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")
_TYPES = re.compile(r"[A-Za-z0-9_,.-]{1,512}\Z")
_NAME = re.compile(r"[A-Za-z0-9._~-]{0,200}\Z")
_TIMEZONE = re.compile(r"[A-Za-z0-9_+/-]{0,64}\Z")
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}\Z")


def _model_id(value) -> bool:
    return isinstance(value, str) and bool(_MODEL_ID.fullmatch(value))


def _canonical_origin(parts) -> str | None:
    if parts.scheme not in ("http", "https"):
        return None
    if parts.username or parts.password:
        return None
    host = parts.hostname
    if not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = host.lower()
    default = 80 if parts.scheme == "http" else 443
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port in (None, default) else f"{host}:{port}"
    return f"{parts.scheme}://{netloc}"


def _loopback_literal(host: str) -> bool:
    try:
        address = ipaddress.ip_address(str(host).strip("[]"))
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_loopback


def _valid_container_path(workspace: str) -> bool:
    if not isinstance(workspace, str) or not workspace.startswith("/"):
        return False
    if workspace == "/" or "\\" in workspace or "\x00" in workspace:
        return False
    return not any(part in ("", ".", "..") for part in workspace.split("/")[1:])


def _normalise_inside(workspace: str, value: str) -> str | None:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        return None
    if value.startswith("~"):
        return None
    decoded = unquote(value)
    if "\x00" in decoded or "\\" in decoded or decoded.startswith("~"):
        return None
    absolute = decoded.startswith("/")
    parts: list[str] = []
    for part in decoded.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if absolute:
        return "/" + "/".join(parts)
    return "/".join(parts)


def _inside(workspace: str, normalised: str | None, *, absolute_only: bool) -> bool:
    if normalised is None:
        return False
    if normalised.startswith("/"):
        return normalised == workspace or normalised.startswith(workspace + "/")
    return not absolute_only


def _header_value(headers: Mapping[str, str] | None, name: str) -> str | None:
    if headers is None:
        return None
    value = headers.get(name)
    if value is None:
        wanted = name.lower()
        for key in headers:
            if str(key).lower() == wanted:
                value = headers[key]
                break
    if value is None:
        return None
    value = str(value)
    if len(value) > _MAX_HEADER_VALUE or "\r" in value or "\n" in value:
        return None
    return value


def _secret_field(name: str) -> bool:
    normalised = name.lower().replace("_", "").replace("-", "")
    if normalised in _SECRET_FIELDS:
        return True
    if normalised.endswith(
        ("apikey", "accesskey", "secretkey", "token", "secret", "password", "authorization")
    ):
        return True
    return "credential" in normalised


def _redact(value):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            name = str(key).lower().replace("_", "").replace("-", "")
            if name == "settings":
                continue
            if _secret_field(name) and not isinstance(item, (int, float, bool, type(None))):
                continue
            if name == "env" and isinstance(item, dict):
                continue
            result[key] = _redact(item)
        return result
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _event_session_ids(value: dict) -> list[str]:
    found: list[str] = []

    def add(container) -> None:
        if not isinstance(container, dict):
            return
        session_id = container.get("sessionID")
        if isinstance(session_id, str) and session_id:
            found.append(session_id)

    add(value)
    for key in ("data", "properties"):
        container = value.get(key)
        add(container)
        if isinstance(container, dict):
            for nested in ("form", "message", "part", "info", "item"):
                add(container.get(nested))
    return found


class WebResponse:
    """One upstream response, buffered or streamed."""

    def __init__(
        self,
        status: int,
        reason: str,
        headers: tuple[tuple[str, str], ...],
        *,
        body: bytes | None = None,
        stream: Iterator[bytes] | None = None,
        close: object | None = None,
        omit_body: bool = False,
    ):
        self.status = int(status)
        self.reason = str(reason)
        self.headers = headers
        self.body = body
        self.stream = stream
        self.omit_body = bool(omit_body)
        self._closeable = close
        self._closed = False

    def header(self, name: str) -> str | None:
        wanted = name.lower()
        for key, value in self.headers:
            if key.lower() == wanted:
                return value
        return None

    def iter_bytes(self) -> Iterator[bytes]:
        if self.omit_body:
            return
        if self.body is not None:
            if self.body:
                yield self.body
            return
        if self.stream is not None:
            yield from self.stream

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._closeable is not None:
            try:
                self._closeable.close()
            except Exception:
                pass


class WebGateway:
    """Forward the allowlisted OpenCode browser routes to one fixed upstream."""

    def __init__(
        self,
        upstream: str,
        password: str,
        *,
        workspace: str = "/workspace",
        timeout: float = 120.0,
        stream_timeout: float = 3600.0,
        max_body: int = DEFAULT_MAX_BODY,
        max_buffer: int = DEFAULT_MAX_BUFFER,
        origin: str | None = None,
        model: Mapping[str, str] | None = None,
        agent: str | None = None,
        expected_session_id: str | None = None,
        shared_sessions: bool = False,
        native_web: bool = False,
        connection_factory=None,
    ):
        parts = urlsplit(str(upstream))
        if parts.scheme != "http" or not parts.hostname:
            raise ValueError("The OpenCode web upstream must be an HTTP loopback URL")
        if parts.username or parts.password:
            raise ValueError("The OpenCode web upstream must not contain credentials")
        if not _loopback_literal(parts.hostname):
            raise ValueError("The OpenCode web upstream must be a loopback IP literal")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("The OpenCode web upstream must not contain a path")
        port = parts.port
        if port is None or not 1 <= port <= 65535:
            raise ValueError("The OpenCode web upstream must contain a port")
        if not isinstance(password, str) or not password:
            raise ValueError("The OpenCode web upstream password is missing")
        if not _valid_container_path(workspace):
            raise ValueError("The OpenCode web workspace must be one absolute container path")
        if origin is not None:
            origin_parts = urlsplit(str(origin))
            canonical = _canonical_origin(origin_parts)
            if (
                canonical is None
                or origin_parts.path not in ("", "/")
                or origin_parts.query
                or origin_parts.fragment
            ):
                raise ValueError("The browser origin must be one scheme and host")
            self.origin = canonical
        else:
            self.origin = None
        self.model = self._fixed_model(model)
        self.agent = self._fixed_agent(agent)
        self.expected_session_id = self._fixed_session(expected_session_id)
        self.shared_sessions = shared_sessions
        self.native_web = native_web
        self.host = parts.hostname
        self.port = port
        self.upstream_origin = f"http://{self._netloc()}"
        self.workspace = workspace
        self.timeout = float(timeout)
        self.stream_timeout = float(stream_timeout)
        self.max_body = int(max_body)
        self.max_buffer = int(max_buffer)
        self._password = password
        self._connection_factory = connection_factory or self._new_connection

    @staticmethod
    def _fixed_model(model) -> dict[str, str] | None:
        if model is None:
            return None
        if not isinstance(model, Mapping):
            raise ValueError("The fixed model must be one mapping")
        model_id = model.get("id")
        provider_id = model.get("providerID")
        if not _model_id(model_id) or not _model_id(provider_id):
            raise ValueError("The fixed model needs one id and one providerID")
        return {"id": model_id, "providerID": provider_id}

    @staticmethod
    def _fixed_agent(agent) -> str | None:
        if agent is None:
            return None
        if not isinstance(agent, str) or not re.fullmatch(ID, agent):
            raise ValueError("The fixed agent must be one simple identifier")
        return agent

    @staticmethod
    def _fixed_session(session_id) -> str | None:
        if session_id is None:
            return None
        if not isinstance(session_id, str) or not re.fullmatch(ID, session_id):
            raise ValueError("The expected session must be one simple identifier")
        return session_id

    @classmethod
    def from_session(cls, session, **kwargs) -> "WebGateway":
        """Build a gateway only for one scoped loopback OpenCode session."""
        if session is None or getattr(session, "tools", None) is not False:
            raise ValueError("The OpenCode web gateway needs a scoped tools=False session")
        url = getattr(session, "url", None)
        password = getattr(session, "password", None)
        if not isinstance(url, str) or not url:
            raise ValueError("The OpenCode web session has no loopback URL")
        if not isinstance(password, str) or not password:
            raise ValueError("The OpenCode web session has no password")
        return cls(url, password, **kwargs)

    def __repr__(self) -> str:
        return f"WebGateway(upstream={self.upstream_origin!r}, workspace={self.workspace!r})"

    def _netloc(self) -> str:
        host = self.host
        if ":" in host:
            host = f"[{host}]"
        return f"{host}:{self.port}"

    def _new_connection(self, timeout: float):
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def describe(self) -> tuple[str, ...]:
        """Return the allowlisted API patterns for inspection and tests."""
        return _ROUTES.describe()

    def entry_path(self, session_id: str) -> str:
        """Return the stock UI route for one backend-owned session."""
        if self.origin is None:
            raise ValueError("The browser origin is needed for the stock UI route")
        if not isinstance(session_id, str) or not re.fullmatch(ID, session_id):
            raise ValueError("The session ID is invalid")
        key = base64.urlsafe_b64encode(self.origin.encode("utf-8")).decode("ascii")
        return f"/server/{key.rstrip('=')}/session/{session_id}"

    def route(self, method: str, raw_path: str) -> WebRoute:
        """Return the allowlisted route or raise a client-safe refusal."""
        if (
            not isinstance(raw_path, str)
            or len(raw_path) > _MAX_TARGET
            or any(ord(character) < 0x20 or ord(character) == 0x7F for character in raw_path)
        ):
            raise WebGatewayError(400, "Invalid request target")
        try:
            parts = urlsplit(raw_path)
        except ValueError as error:
            raise WebGatewayError(400, "Invalid request target") from error
        if parts.scheme or parts.netloc or parts.fragment:
            raise WebGatewayError(400, "Invalid request target")
        path = parts.path
        if (
            not path.startswith("/")
            or path.startswith("//")
            or "\\" in path
            or "\x00" in path
            or any(ord(character) < 0x20 for character in path)
        ):
            raise WebGatewayError(400, "Invalid request target")
        if any(part == ".." for part in path.split("/")):
            raise WebGatewayError(400, "Invalid request target")
        method = str(method or "GET").upper()
        if self.native_web:
            decoded = unquote(path)
            if (
                "%" in decoded or "\\" in decoded
                or "//" in decoded or any(ord(c) < 32 or ord(c) == 127 for c in decoded)
                or any(part in (".", "..") for part in decoded.split("/"))
            ):
                raise WebGatewayError(400, "Invalid request target")
            identity = decoded.rstrip("/").lower()
            if identity in ("/auth", "/api/pair") or identity.startswith(("/auth/", "/api/pair/")):
                raise WebGatewayError(404, "Not found")
            if method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                raise WebGatewayError(405, "Method not allowed")
            kind = "stream" if identity == "/api/event" else "native"
            return WebRoute(kind, frozenset({method}), self.max_body)
        route = self._static_route(path)
        if route is None and (self.shared_sessions or self.expected_session_id is not None):
            if self.shared_sessions and path == "/api/session" and method == "POST":
                route = WebRoute("session_create", frozenset({"POST"}), 64 * 1024)
            elif path == WORKTREE_LIST_PATH:
                route = WebRoute("empty_worktree", READ_METHODS)
            elif path == WORKTREE_REFRESH_PATH:
                route = WebRoute("noop_worktree_refresh", frozenset({"POST"}), 4096)
        if route is None:
            route = _ROUTES.match(path)
        if route is None:
            raise WebGatewayError(404, "Not found")
        picker = _picker_path(path)
        if (picker == "agent" and self.agent is None) or (
            picker == "model" and self.model is None
        ):
            raise WebGatewayError(404, "Not found")
        if method not in route.methods:
            raise WebGatewayError(405, "Method not allowed")
        self._check_session_path(path)
        self._check_query(route, self._workspace_read_query(parts.path, parts.query))
        return route

    def matches(self, method: str, raw_path: str) -> bool:
        try:
            self.route(method, raw_path)
        except WebGatewayError:
            return False
        return True

    def _static_route(self, path: str) -> WebRoute | None:
        if path in STATIC_ROOT_FILES:
            return WebRoute("index" if path in ("/", "/index.html") else "static", STATIC_METHODS)
        if path in SPA_EXACT or SPA_SERVER_SESSION.fullmatch(path):
            return WebRoute("index", STATIC_METHODS)
        if ASSET_FILE.fullmatch(path) or FONT_FILE.fullmatch(path):
            return WebRoute("static", STATIC_METHODS)
        if ICON_FILE.fullmatch(path):
            return WebRoute("static", STATIC_METHODS)
        return None

    def _check_session_path(self, path: str) -> None:
        if self.expected_session_id is None or path == "/api/session/active":
            return
        match = re.fullmatch(rf"/api/session/({ID})(?:/.*)?\Z", path)
        if match is not None and match.group(1) != self.expected_session_id:
            raise WebGatewayError(404, "Not found")

    def _check_query(self, route: WebRoute, query: str) -> None:
        if route.kind == "empty_worktree":
            value = parse_qs(query, keep_blank_values=True)
            if set(value) != {"projectID"} or len(value["projectID"]) != 1:
                raise WebGatewayError(400, "Invalid worktree query")
            self._check_project_id(value["projectID"][0])
            return
        if route.kind in ("session_create", "noop_worktree_refresh") and query:
            raise WebGatewayError(400, "Unexpected query")
        if not query or route.kind in ("static", "index"):
            return
        for pair in query.split("&"):
            if not pair or "=" not in pair or pair.startswith("="):
                raise WebGatewayError(400, "Invalid query")
        try:
            values = parse_qs(query, keep_blank_values=True, strict_parsing=True)
        except ValueError as error:
            raise WebGatewayError(400, "Invalid query") from error
        for key, items in values.items():
            if key not in _QUERY_KEYS:
                raise WebGatewayError(400, "Unsupported query parameter")
            for value in items:
                if route.kind == "session_list" and key == "parentID" and value == "null":
                    continue
                self._check_query_value(key, value)

    def _check_query_value(self, key: str, value: str) -> None:
        if value == "" and key not in ("location[directory]", "directory"):
            return
        if key in ("location[directory]", "directory"):
            normalised = _normalise_inside(self.workspace, value)
            if not _inside(self.workspace, normalised, absolute_only=True):
                raise WebGatewayError(400, "The location must be the workshop workspace")
            return
        if key == "subpath":
            normalised = _normalise_inside(self.workspace, value)
            if not _inside(self.workspace, normalised, absolute_only=False):
                raise WebGatewayError(400, "The subpath must stay inside the workshop workspace")
            return
        if key in ("parentID", "project", "provider", "sessionID", "type"):
            if not re.fullmatch(ID, value):
                raise WebGatewayError(400, "Invalid identifier")
            if (
                key in ("parentID", "sessionID")
                and self.expected_session_id is not None
                and value != self.expected_session_id
            ):
                raise WebGatewayError(404, "Not found")
            return
        if key in ("limit", "lines"):
            if not value.isdigit() or not 1 <= int(value) <= 10000:
                raise WebGatewayError(400, "Invalid limit")
            return
        if key == "order":
            if value not in ("asc", "desc"):
                raise WebGatewayError(400, "Invalid order")
            return
        if key in ("archived", "untracked", "tools", "resume"):
            if value not in ("true", "false"):
                raise WebGatewayError(400, "Invalid boolean")
            return
        if key == "mode":
            if not _MODE.fullmatch(value):
                raise WebGatewayError(400, "Invalid mode")
            return
        if key in ("base", "from", "to"):
            if not _VERSION_REF.fullmatch(value) or ".." in value.split("/"):
                raise WebGatewayError(400, "Invalid version reference")
            return
        if key == "context":
            if not _MODE.fullmatch(value) and not value.isdigit():
                raise WebGatewayError(400, "Invalid context")
            return
        if key in ("cursor", "after", "follow"):
            if not _CURSOR.fullmatch(value):
                raise WebGatewayError(400, "Invalid cursor")
            return
        if key == "search":
            if len(value) > 200 or any(ord(character) < 0x20 for character in value):
                raise WebGatewayError(400, "Invalid search")
            return
        if key == "types":
            if not _TYPES.fullmatch(value):
                raise WebGatewayError(400, "Invalid event types")
            return
        if key == "name":
            if not _NAME.fullmatch(value):
                raise WebGatewayError(400, "Invalid name")
            return
        if key == "timezone":
            if not _TIMEZONE.fullmatch(value):
                raise WebGatewayError(400, "Invalid timezone")
            return
        raise WebGatewayError(400, "Unsupported query parameter")

    def _authorization(self) -> str:
        token = base64.b64encode(f"opencode:{self._password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    def _check_origin(self, method: str, headers: Mapping[str, str] | None) -> None:
        if self.origin is None or method.upper() not in _UNSAFE_METHODS:
            return
        origin = _header_value(headers, "Origin")
        referer = _header_value(headers, "Referer")
        if origin is not None:
            if not self._origin_matches(origin):
                raise WebGatewayError(403, "Cross-origin request refused")
            return
        if referer is not None:
            if not self._origin_matches(referer):
                raise WebGatewayError(403, "Cross-origin request refused")
            return
        raise WebGatewayError(403, "Cross-origin request refused")

    def _origin_matches(self, value: str) -> bool:
        try:
            parts = urlsplit(value)
        except ValueError:
            return False
        return _canonical_origin(parts) == self.origin

    def _request_headers(
        self,
        method: str,
        headers: Mapping[str, str] | None,
        route: WebRoute,
    ) -> dict[str, str]:
        result: dict[str, str] = {}
        for name in _FORWARD_REQUEST_HEADERS:
            if name in _RANGE_HEADERS and route.kind not in ("static", "index", "native"):
                continue
            if route.kind in _SCOPED_READ_KINDS and name in (
                "if-none-match",
                "if-modified-since",
            ):
                continue
            value = _header_value(headers, name)
            if value is not None:
                result[name] = value
        result["Host"] = self._netloc()
        result["Authorization"] = self._authorization()
        result["Accept-Encoding"] = "identity"
        result["Connection"] = "close"
        if method.upper() in _UNSAFE_METHODS:
            result["Origin"] = self.upstream_origin
        if "accept" not in result:
            if route.kind == "stream":
                result["accept"] = "text/event-stream"
            elif route.kind == "api" or route.kind in _SCOPED_READ_KINDS:
                result["accept"] = "application/json"
        return result

    def _response_headers(self, response: http.client.HTTPResponse) -> tuple[tuple[str, str], ...]:
        result: list[tuple[str, str]] = []
        for name, value in response.getheaders():
            lower = name.lower()
            if lower not in _FORWARD_RESPONSE_HEADERS:
                continue
            if lower == "location":
                value = self._rewrite_location(value)
                if value is None:
                    continue
            result.append((name, value))
        return tuple(result)

    def _rewrite_location(self, value: str) -> str | None:
        if value == self.upstream_origin or value.startswith(self.upstream_origin + "/"):
            remainder = value[len(self.upstream_origin):]
            return remainder or "/"
        if value.startswith("/") and not value.startswith("//"):
            return value
        return None

    def _sanitise_body(
        self,
        route: WebRoute,
        method: str,
        path: str,
        body: bytes,
    ) -> bytes:
        if len(body) > min(self.max_body, route.max_body or self.max_body):
            raise WebGatewayError(413, "Request body is too large")
        if self.native_web:
            return body
        if route.kind == "session_create":
            return self._sanitise_session_create(body)
        if method.upper() == "PATCH" and re.fullmatch(rf"/api/session/{ID}\Z", path):
            try:
                value = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
                raise WebGatewayError(400, "Invalid session update") from error
            if not isinstance(value, dict) or not set(value) <= {"title", "archived"}:
                raise WebGatewayError(400, "Only session title and archive state can change")
            if "title" in value and (
                not isinstance(value["title"], str) or len(value["title"]) > 200
            ):
                raise WebGatewayError(400, "Invalid session title")
            if "archived" in value and type(value["archived"]) is not bool:
                raise WebGatewayError(400, "Invalid archive state")
            return body
        if method.upper() == "POST" and re.fullmatch(
            rf"/api/session/{ID}/prompt\Z", path
        ):
            return self._sanitise_prompt(body)
        picker = _picker_path(path)
        if method.upper() == "POST" and picker == "agent":
            return self._sanitise_agent(body)
        if method.upper() == "POST" and picker == "model":
            return self._sanitise_model(body)
        return body

    def _sanitise_session_create(self, body: bytes) -> bytes:
        try:
            value = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError) as error:
            raise WebGatewayError(400, "Invalid session creation") from error
        if not isinstance(value, dict) or set(value) - {
            "id", "title", "location", "agent", "model", "parentID",
        } or value.get("parentID") is not None:
            raise WebGatewayError(400, "Invalid session creation")
        session_id = value.get("id")
        title = value.get("title")
        if session_id is not None and (
            not isinstance(session_id, str) or not session_id.startswith("ses")
            or not re.fullmatch(ID, session_id)
        ):
            raise WebGatewayError(400, "Invalid session identifier")
        if title is not None and (not isinstance(title, str) or len(title) > 200):
            raise WebGatewayError(400, "Invalid session title")
        location = value.get("location")
        if location is not None and location != {"directory": self.workspace}:
            raise WebGatewayError(400, "The location must be the workshop workspace")
        if value.get("agent") is not None and value["agent"] != self.agent:
            raise WebGatewayError(400, "The workshop agent is fixed")
        model = value.get("model")
        if model is not None and self.model is None:
            raise WebGatewayError(400, "The workshop model is fixed")
        if model is not None:
            model_body = json.dumps({"model": model}).encode()
            model = json.loads(self._sanitise_model(model_body))["model"]
        created = {"location": {"directory": self.workspace}}
        if session_id is not None:
            created["id"] = session_id
        if title is not None:
            created["title"] = title
        if self.agent is not None:
            created["agent"] = self.agent
        if model is not None or self.model is not None:
            created["model"] = model or self.model
        return json.dumps(created, separators=(",", ":")).encode("utf-8")

    def _sanitise_agent(self, body: bytes) -> bytes:
        try:
            value = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise WebGatewayError(400, "Invalid agent selection") from error
        if (
            not isinstance(value, dict)
            or set(value) != {"agent"}
            or value["agent"] != self.agent
        ):
            raise WebGatewayError(400, "The workshop agent is fixed")
        return json.dumps(
            {"agent": self.agent}, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

    def _sanitise_model(self, body: bytes) -> bytes:
        try:
            value = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise WebGatewayError(400, "Invalid model selection") from error
        if not isinstance(value, dict) or set(value) != {"model"}:
            raise WebGatewayError(400, "The workshop model is fixed")
        model = value["model"]
        if not isinstance(model, dict) or not set(model) <= {
            "id",
            "providerID",
            "variant",
        }:
            raise WebGatewayError(400, "The workshop model is fixed")
        if (
            model.get("id") != self.model["id"]
            or model.get("providerID") != self.model["providerID"]
        ):
            raise WebGatewayError(400, "The workshop model is fixed")
        fixed = {
            "id": self.model["id"],
            "providerID": self.model["providerID"],
        }
        variant = model.get("variant")
        if variant is not None:
            if not _model_id(variant):
                raise WebGatewayError(400, "Invalid model variant")
            fixed["variant"] = variant
        return json.dumps(
            {"model": fixed}, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

    def _sanitise_prompt(self, body: bytes) -> bytes:
        try:
            value = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise WebGatewayError(400, "Invalid prompt") from error
        if not isinstance(value, dict):
            raise WebGatewayError(400, "Invalid prompt")
        if not set(value) <= _PROMPT_FIELDS:
            raise WebGatewayError(400, "Unsupported prompt field")
        text = value.get("text")
        if not isinstance(text, str) or len(text) > MAX_PROMPT_TEXT:
            raise WebGatewayError(400, "Invalid prompt text")
        files = value.get("files")
        if files:
            raise WebGatewayError(400, "Prompt attachments are not available")
        if files is not None and not isinstance(files, list):
            raise WebGatewayError(400, "Invalid prompt attachments")
        metadata = value.get("metadata")
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise WebGatewayError(400, "Invalid prompt metadata")
            if metadata.get("attachments"):
                raise WebGatewayError(400, "Prompt attachments are not available")
        for name in ("agents", "skills"):
            items = value.get(name)
            if items is not None and not isinstance(items, list):
                raise WebGatewayError(400, "Invalid prompt mention")
        delivery = value.get("delivery")
        if delivery is not None and delivery not in _DELIVERY:
            raise WebGatewayError(400, "Invalid prompt delivery")
        resume = value.get("resume")
        if resume is not None and type(resume) is not bool:
            raise WebGatewayError(400, "Invalid prompt resume")
        if resume:
            raise WebGatewayError(400, "Prompt resume is not available")
        message_id = value.get("id")
        if message_id is not None and (
            not isinstance(message_id, str) or not re.fullmatch(ID, message_id)
        ):
            raise WebGatewayError(400, "Invalid prompt identifier")
        result: dict[str, str] = {"text": text}
        if message_id is not None:
            result["id"] = message_id
        if delivery is not None:
            result["delivery"] = delivery
        return json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def forward(
        self,
        method: str,
        raw_path: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | None = None,
    ) -> WebResponse:
        """Forward one allowlisted request and return its upstream response."""
        method = str(method or "GET").upper()
        route = self.route(method, raw_path)
        path = urlsplit(raw_path).path
        try:
            self._check_origin(method, headers)
            payload = self._sanitise_body(route, method, path, bytes(body or b""))
            if route.kind == "noop_worktree_refresh":
                try:
                    value = json.loads(payload)
                except (ValueError, RecursionError) as error:
                    raise WebGatewayError(400, "Invalid worktree refresh") from error
                if not isinstance(value, dict) or set(value) != {"projectID"}:
                    raise WebGatewayError(400, "Invalid worktree refresh")
                self._check_project_id(value["projectID"])
                return WebResponse(204, "No Content", (("Cache-Control", "no-store"),), body=b"")
            if route.kind in ("empty_config", "empty_goal", "empty_worktree"):
                if route.kind == "empty_goal":
                    self._check_goal_query(payload)
                response_body = b'{"output":null}' if route.kind == "empty_goal" else b"[]"
                return WebResponse(
                    200,
                    "OK",
                    (
                        ("Content-Type", "application/json"),
                        ("Content-Length", str(len(response_body))),
                        ("Cache-Control", "no-store"),
                    ),
                    body=response_body,
                    omit_body=method == "HEAD",
                )
            target = self._target(route, raw_path)
            timeout = self.stream_timeout if route.kind == "stream" else self.timeout
            connection = self._connection_factory(timeout)
            sock = None
            try:
                connection.request(
                    method,
                    target,
                    body=payload if payload else None,
                    headers=self._request_headers(method, headers, route),
                )
                sock = getattr(connection, "sock", None)
                upstream = connection.getresponse()
            except BaseException:
                _shutdown_socket(sock)
                connection.close()
                raise
            try:
                return self._build_response(
                    method,
                    route,
                    connection,
                    sock,
                    upstream,
                )
            except BaseException:
                _shutdown_socket(sock)
                connection.close()
                raise
        except WebGatewayError:
            raise
        except (OSError, http.client.HTTPException, TimeoutError) as error:
            raise WebGatewayError(502, "OpenCode web is not reachable") from error
        except ValueError as error:
            raise WebGatewayError(400, "Invalid request") from error

    @staticmethod
    def _check_project_id(value: object) -> None:
        if not isinstance(value, str) or not re.fullmatch(ID, value):
            raise WebGatewayError(400, "Invalid project identifier")

    @staticmethod
    def _check_goal_query(payload: bytes) -> None:
        try:
            value = json.loads(payload)
        except (ValueError, RecursionError) as error:
            raise WebGatewayError(400, "Invalid goal query") from error
        if (
            not isinstance(value, dict)
            or set(value) != {"input"}
            or not isinstance(value["input"], dict)
            or set(value["input"]) != {"sessionID"}
            or not isinstance(value["input"]["sessionID"], str)
            or not re.fullmatch(ID, value["input"]["sessionID"])
        ):
            raise WebGatewayError(400, "Invalid goal query")

    @staticmethod
    def _workspace_read_query(path: str, query: str) -> str:
        if path in ("/api/location", "/api/vcs") and query.endswith("=") and "&" not in query:
            values = parse_qs(query, keep_blank_values=True)
            if values in ({"location[directory]": [""]}, {"directory": [""]}):
                return ""
        return query

    def _target(self, route: WebRoute, raw_path: str) -> str:
        if self.native_web:
            return raw_path
        if self.expected_session_id is not None and route.kind == "session_list":
            return f"/api/session/{self.expected_session_id}"
        parts = urlsplit(raw_path)
        query = self._workspace_read_query(parts.path, parts.query)
        if route.kind == "stream" and query:
            values = parse_qs(query, keep_blank_values=True, strict_parsing=False)
            values.pop("types", None)
            query = urlencode(values, doseq=True) if values else ""
        return parts.path + (f"?{query}" if query else "")

    def _build_response(
        self,
        method: str,
        route: WebRoute,
        connection: http.client.HTTPConnection,
        sock: socket.socket | None,
        upstream: http.client.HTTPResponse,
    ) -> WebResponse:
        headers = self._response_headers(upstream)
        closeable = _CloseBoth(upstream, connection, sock)
        if method == "HEAD":
            return WebResponse(
                upstream.status,
                upstream.reason,
                headers,
                body=b"",
                close=closeable,
                omit_body=True,
            )
        if route.redact:
            return self._redacted_response(upstream, headers, closeable)
        if (
            self.native_web and upstream.status == 200
            and upstream.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
            == "text/event-stream"
        ):
            return WebResponse(
                upstream.status,
                upstream.reason,
                tuple((name, value) for name, value in headers if name.lower() != "content-length"),
                stream=iter(lambda: upstream.read1(_STREAM_CHUNK), b""),
                close=closeable,
            )
        if self.native_web:
            return self._buffered_response(upstream, headers, closeable)
        if route.kind == "stream":
            encoding = upstream.getheader("Content-Encoding")
            content_type = upstream.getheader("Content-Type", "")
            if (
                upstream.status != 200
                or encoding not in (None, "", "identity")
                or content_type.split(";", 1)[0].strip().lower() != "text/event-stream"
            ):
                raise WebGatewayError(502, "OpenCode web returned an invalid event stream")
            return WebResponse(
                upstream.status,
                upstream.reason,
                tuple(
                    (name, value)
                    for name, value in headers
                    if name.lower() != "content-length"
                ),
                stream=self._event_stream(upstream),
                close=closeable,
            )
        if route.kind in _SCOPED_READ_KINDS and self.expected_session_id is not None:
            if route.kind == "session_records":
                return self._scoped_records_response(
                    upstream,
                    headers,
                    closeable,
                )
            return self._scoped_session_response(
                route.kind,
                upstream,
                headers,
                closeable,
            )
        return self._buffered_response(upstream, headers, closeable)

    def _buffered_response(
        self,
        upstream: http.client.HTTPResponse,
        headers: tuple[tuple[str, str], ...],
        closeable: _CloseBoth,
    ) -> WebResponse:
        length = upstream.getheader("Content-Length")
        try:
            length_value = int(length) if length is not None else None
        except ValueError:
            length_value = None
        if length_value is not None and length_value > self.max_buffer:
            return WebResponse(
                upstream.status,
                upstream.reason,
                headers,
                stream=self._stream(upstream),
                close=closeable,
            )
        data = upstream.read(self.max_buffer + 1)
        if len(data) > self.max_buffer:
            return WebResponse(
                upstream.status,
                upstream.reason,
                headers,
                stream=self._stream_with_prefix(data, upstream),
                close=closeable,
            )
        adjusted = self._buffered_headers(upstream.status, headers, len(data))
        return WebResponse(
            upstream.status,
            upstream.reason,
            adjusted,
            body=data,
            close=closeable,
        )

    def _scoped_records_response(
        self,
        upstream: http.client.HTTPResponse,
        headers: tuple[tuple[str, str], ...],
        closeable: _CloseBoth,
    ) -> WebResponse:
        if upstream.status in (204, 304):
            raise WebGatewayError(
                502, "OpenCode web returned an unexpected session response"
            )
        if upstream.status != 200:
            return self._buffered_response(upstream, headers, closeable)
        value = self._read_json_object(upstream)
        records = value.get("data")
        if not isinstance(records, list):
            raise WebGatewayError(
                502, "OpenCode web returned an unexpected session list"
            )
        result = dict(value)
        result["data"] = [
            item
            for item in records
            if isinstance(item, dict)
            and item.get("sessionID") == self.expected_session_id
        ]
        return self._json_response(result, headers, closeable)

    def _scoped_session_response(
        self,
        kind: str,
        upstream: http.client.HTTPResponse,
        headers: tuple[tuple[str, str], ...],
        closeable: _CloseBoth,
    ) -> WebResponse:
        if upstream.status in (204, 304):
            raise WebGatewayError(
                502, "OpenCode web returned an unexpected session response"
            )
        if kind == "session_list" and upstream.status == 404:
            return self._json_response(
                {"data": [], "cursor": {"previous": None, "next": None}},
                headers,
                closeable,
            )
        if upstream.status != 200:
            return self._buffered_response(upstream, headers, closeable)
        value = self._read_json_object(upstream)
        if kind == "session_list":
            session = value.get("data")
            if (
                not isinstance(session, dict)
                or session.get("id") != self.expected_session_id
            ):
                raise WebGatewayError(
                    502, "OpenCode web returned an unexpected session"
                )
            result = {
                "data": [session],
                "cursor": {"previous": None, "next": None},
            }
        else:
            active = value.get("data")
            if not isinstance(active, dict):
                raise WebGatewayError(
                    502, "OpenCode web returned an unexpected active map"
                )
            result = {"data": {}}
            if self.expected_session_id in active:
                entry = active[self.expected_session_id]
                if not isinstance(entry, dict):
                    raise WebGatewayError(
                        502, "OpenCode web returned an unexpected active entry"
                    )
                result["data"][self.expected_session_id] = entry
        return self._json_response(result, headers, closeable)

    def _read_json_object(self, upstream: http.client.HTTPResponse) -> dict:
        encoding = upstream.getheader("Content-Encoding")
        content_type = upstream.getheader("Content-Type", "")
        if (
            encoding not in (None, "", "identity")
            or content_type.split(";", 1)[0].strip().lower() != "application/json"
        ):
            raise WebGatewayError(502, "OpenCode web returned an unreadable response")
        data = upstream.read(self.max_buffer + 1)
        if len(data) > self.max_buffer:
            raise WebGatewayError(502, "OpenCode web returned an oversized response")
        try:
            value = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise WebGatewayError(
                502, "OpenCode web returned an invalid response"
            ) from error
        if not isinstance(value, dict):
            raise WebGatewayError(502, "OpenCode web returned an invalid response")
        return value

    def _json_response(
        self,
        value,
        headers: tuple[tuple[str, str], ...],
        closeable: _CloseBoth,
    ) -> WebResponse:
        body = json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        skipped = {
            "accept-ranges",
            "cache-control",
            "content-encoding",
            "content-length",
            "content-range",
            "content-type",
            "etag",
            "expires",
            "last-modified",
        }
        adjusted = tuple(
            (name, item) for name, item in headers if name.lower() not in skipped
        )
        return WebResponse(
            200,
            "OK",
            adjusted
            + (
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
            ),
            body=body,
            close=closeable,
        )

    def _buffered_headers(
        self,
        status: int,
        headers: tuple[tuple[str, str], ...],
        length: int,
    ) -> tuple[tuple[str, str], ...]:
        has_length = any(name.lower() == "content-length" for name, _ in headers)
        if status in (204, 304):
            return headers
        if has_length:
            return tuple(
                (name, str(length) if name.lower() == "content-length" else value)
                for name, value in headers
            )
        return headers + (("Content-Length", str(length)),)

    def _redacted_response(
        self,
        upstream: http.client.HTTPResponse,
        headers: tuple[tuple[str, str], ...],
        closeable: _CloseBoth,
    ) -> WebResponse:
        if upstream.status in (204, 304):
            return WebResponse(
                upstream.status,
                upstream.reason,
                headers,
                body=b"",
                close=closeable,
            )
        if upstream.status != 200:
            raise WebGatewayError(502, "OpenCode web could not provide metadata")
        encoding = upstream.getheader("Content-Encoding")
        content_type = upstream.getheader("Content-Type", "")
        if (
            encoding not in (None, "", "identity")
            or content_type.split(";", 1)[0].strip().lower() != "application/json"
        ):
            raise WebGatewayError(502, "OpenCode web returned an unreadable metadata response")
        data = upstream.read(self.max_buffer + 1)
        if len(data) > self.max_buffer:
            raise WebGatewayError(502, "OpenCode web returned an oversized metadata response")
        try:
            value = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise WebGatewayError(
                502,
                "OpenCode web returned an invalid metadata response",
            ) from error
        body = json.dumps(
            _redact(value),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        adjusted = tuple(
            (name, value) for name, value in headers if name.lower() != "content-length"
        )
        return WebResponse(
            upstream.status,
            upstream.reason,
            adjusted + (("Content-Length", str(len(body))),),
            body=body,
            close=closeable,
        )

    def _read(self, upstream: http.client.HTTPResponse, size: int) -> bytes:
        reader = getattr(upstream, "read1", None)
        if reader is None:
            return upstream.read(size)
        return reader(size)

    def _stream(self, upstream: http.client.HTTPResponse) -> Iterator[bytes]:
        while True:
            try:
                chunk = self._read(upstream, _STREAM_CHUNK)
            except (OSError, http.client.HTTPException):
                return
            if not chunk:
                return
            yield chunk

    def _stream_with_prefix(
        self,
        prefix: bytes,
        upstream: http.client.HTTPResponse,
    ) -> Iterator[bytes]:
        yield prefix
        yield from self._stream(upstream)

    def _event_stream(self, upstream: http.client.HTTPResponse) -> Iterator[bytes]:
        buffer = b""
        while True:
            try:
                chunk = self._read(upstream, _STREAM_CHUNK)
            except (OSError, http.client.HTTPException):
                return
            if not chunk:
                break
            buffer += chunk
            while True:
                frame = self._take_frame(buffer)
                if frame is None:
                    break
                buffer = frame[1]
                if self._event_allowed(frame[0]):
                    yield frame[0]
            if len(buffer) > self.max_buffer:
                return
        if buffer and self._event_allowed(buffer):
            yield buffer

    @staticmethod
    def _take_frame(buffer: bytes) -> tuple[bytes, bytes] | None:
        newline = buffer.find(b"\n\n")
        crlf = buffer.find(b"\r\n\r\n")
        if newline == -1 and crlf == -1:
            return None
        if crlf != -1 and (newline == -1 or crlf < newline):
            return buffer[: crlf + 4], buffer[crlf + 4:]
        return buffer[: newline + 2], buffer[newline + 2:]

    def _event_allowed(self, frame: bytes) -> bool:
        data: list[bytes] = []
        for line in frame.split(b"\n"):
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip())
        if not data:
            return True
        try:
            value = json.loads(b"\n".join(data))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            return False
        if not isinstance(value, dict):
            return False
        event_type = value.get("type")
        if not isinstance(event_type, str) or not event_type:
            return False
        if self.expected_session_id is not None:
            session_ids = _event_session_ids(value)
            if any(item != self.expected_session_id for item in session_ids):
                return False
            if not session_ids and any(
                event_type.startswith(prefix) for prefix in _SCOPED_EVENT_PREFIXES
            ):
                return False
        if event_type in _ALLOWED_EVENT_TYPES:
            return True
        return any(event_type.startswith(prefix) for prefix in _ALLOWED_EVENT_PREFIXES)


def _shutdown_socket(sock) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except (OSError, ValueError):
        pass
    try:
        sock.close()
    except OSError:
        pass


class _CloseBoth:
    def __init__(
        self,
        upstream: http.client.HTTPResponse,
        connection: http.client.HTTPConnection,
        sock=None,
    ):
        self.upstream = upstream
        self.connection = connection
        self.sock = sock

    def close(self) -> None:
        _shutdown_socket(self.sock)
        try:
            self.upstream.close()
        finally:
            self.connection.close()


def write_response(handler, response: WebResponse) -> None:
    """Write a gateway response through a BaseHTTPRequestHandler-like object."""
    headers = list(response.headers)
    if handler.close_connection or (
        not response.omit_body
        and response.stream is not None
        and response.header("Content-Length") is None
    ):
        headers.append(("Connection", "close"))
        handler.close_connection = True
    handler.send_response(response.status, response.reason)
    for name, value in headers:
        handler.send_header(name, value)
    handler.end_headers()
    flush = getattr(handler.wfile, "flush", None)
    try:
        if not response.omit_body:
            for chunk in response.iter_bytes():
                if chunk:
                    handler.wfile.write(chunk)
                    if flush is not None:
                        flush()
    except (BrokenPipeError, ConnectionResetError):
        return
    finally:
        response.close()
