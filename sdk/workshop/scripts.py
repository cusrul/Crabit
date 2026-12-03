"""Persistent local USB-script libraries and bounded AI edit tasks.

Each paired Flutter client owns its own on-device script library.  The backend
keeps a validated snapshot so the shared authoring tools can list and modify
the same library the USB page shows.  Editing a library never uploads a script
to the watch and never runs it; execution stays on the Flutter page behind its
own confirmation dialog.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

try:
    from .usb_keyboard_vocabulary import STANDARD_KEYS, STANDARD_MODIFIERS
except ImportError:
    from usb_keyboard_vocabulary import STANDARD_KEYS, STANDARD_MODIFIERS

CLIENT_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
SCRIPT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
TASK_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
CLIENT_HEADER_RE = re.compile(r"([0-9a-f]{32})\.([A-Za-z0-9_-]{24,128})\Z")

PLATFORMS = frozenset({"windows", "android", "linux", "macos", "other"})
TASK_MODES = frozenset({"add", "modify"})
TERMINAL_STATES = frozenset({"applied", "failed", "expired"})

CLIENT_ONLINE_SECONDS = 15.0
CLIENT_RETENTION_SECONDS = 7 * 24 * 3600
MAX_CLIENTS = 128
SCRIPT_TASK_SECONDS = 120.0
MAX_SCRIPTS = 200
MAX_TASKS = 200
MAX_TITLE_CHARS = 60
MAX_BODY_BYTES = 512
MAX_LINE_BYTES = 128
MAX_ACTIONS = 128
MAX_TOTAL_MS = 30000
KEY_RUNTIME_MS = 40
MAX_DETAIL_CHARS = 512

SIMPLE_KEYS = frozenset(
    {
        "ENTER",
        "TAB",
        "ESC",
        "BACKSPACE",
        "SPACE",
        "UP",
        "DOWN",
        "LEFT",
        "RIGHT",
        "DELETE",
        "HOME",
        "END",
    }
)
MODIFIERS = frozenset({"CTRL", "ALT", "SHIFT", "GUI"})


class ScriptError(ValueError):
    pass


class ScriptIdentityConflict(ScriptError):
    pass


class ScriptTargetAmbiguous(ScriptError):
    pass


def _atomic_write(path, payload):
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    with open(temporary, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _bounded_text(value, name, limit, *, allow_empty=False):
    if not isinstance(value, str):
        raise ScriptError(f"{name} must be a string")
    value = value.strip()
    if (not value and not allow_empty) or len(value) > limit:
        raise ScriptError(f"{name} is invalid")
    if any(character in value for character in "\x00\r\n"):
        raise ScriptError(f"{name} is invalid")
    return value


def _body_sha256(body):
    return hashlib.sha256(body.encode("ascii")).hexdigest()


def _secret_hash(secret):
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def _script_id(value):
    if not isinstance(value, str) or not SCRIPT_ID_RE.fullmatch(value):
        raise ScriptError("script_id must be a stable 1-64 character id")
    return value


def validate_script_body(body, *, capability="standard-v1"):
    """Mirror the app's ASCII USB-script limits before anything is stored."""
    if capability not in ("legacy", "standard-v1"):
        raise ScriptError("unknown keyboard capability")
    if not isinstance(body, str):
        raise ScriptError("script body must be a string")
    for character in body:
        code = ord(character)
        if code > 0x7F or (code < 0x20 and character not in "\n\r"):
            raise ScriptError("script may only contain ASCII text and newlines")
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized:
        raise ScriptError("script cannot be empty")
    if len(normalized) > MAX_BODY_BYTES:
        raise ScriptError("script exceeds 512 bytes")
    actions = 0
    total_ms = 0
    for index, line in enumerate(normalized.split("\n"), start=1):
        if len(line) > MAX_LINE_BYTES:
            raise ScriptError(f"line {index} exceeds 128 bytes")
        if not line:
            continue
        line_actions = 1
        line_ms = KEY_RUNTIME_MS
        if line.startswith("STRING "):
            payload = line[len("STRING ") :]
            if not payload or any(
                ord(character) < 0x20 or ord(character) > 0x7E
                for character in payload
            ):
                raise ScriptError(
                    f"line {index} STRING requires printable ASCII text"
                )
            line_actions = len(payload)
            line_ms = line_actions * KEY_RUNTIME_MS
        elif line.startswith("DELAY "):
            value = line[len("DELAY ") :]
            if not re.fullmatch(r"\d{1,5}", value):
                raise ScriptError(f"line {index} DELAY is invalid")
            delay = int(value)
            if delay > MAX_TOTAL_MS:
                raise ScriptError(f"line {index} DELAY exceeds 30000")
            line_ms = delay
        elif capability == "standard-v1":
            modifiers = 0
            has_key = False
            for token in re.split(r"[ +]", line):
                modifier = STANDARD_MODIFIERS.get(token)
                if modifier is not None:
                    if has_key or modifiers & modifier:
                        raise ScriptError(f"line {index} modifier is invalid")
                    modifiers |= modifier
                else:
                    if has_key or not (
                        token in STANDARD_KEYS
                        or (len(token) == 1 and 0x21 <= ord(token) <= 0x7E and token != "+")
                    ):
                        raise ScriptError(f"line {index} key is invalid")
                    has_key = True
            if not has_key and not modifiers:
                raise ScriptError(f"line {index} command is not supported")
        elif line in SIMPLE_KEYS:
            pass
        else:
            match = re.fullmatch(r"(CTRL|ALT|SHIFT|GUI) (\S+)", line)
            if match is None or match.group(1) not in MODIFIERS:
                raise ScriptError(f"line {index} command is not supported")
            key = match.group(2)
            one_printable = (
                len(key) == 1 and 0x21 <= ord(key) <= 0x7E
            )
            if not one_printable and key not in SIMPLE_KEYS:
                raise ScriptError(
                    f"line {index} combination needs one supported key"
                )
        actions += line_actions
        if actions > MAX_ACTIONS:
            raise ScriptError("script exceeds 128 actions")
        total_ms += line_ms
        if total_ms > MAX_TOTAL_MS:
            raise ScriptError("script estimated duration exceeds 30 seconds")
    if actions == 0:
        raise ScriptError("script needs at least one action")
    return {
        "body": normalized,
        "bytes": len(normalized),
        "actions": actions,
        "total_duration_ms": total_ms,
    }


def _script_record(value):
    if not isinstance(value, dict):
        raise ScriptError("script record must be an object")
    extra = set(value) - {
        "id",
        "title",
        "body",
        "revision",
        "previous_body",
        "previous_title",
        "updated_at",
    }
    if extra:
        raise ScriptError("script record has unexpected fields")
    script_id = _script_id(value.get("id"))
    title = _bounded_text(value.get("title"), "title", MAX_TITLE_CHARS)
    validated = validate_script_body(value.get("body"))
    revision = value.get("revision")
    if (
        not isinstance(revision, int)
        or isinstance(revision, bool)
        or revision < 1
        or revision > 1_000_000
    ):
        raise ScriptError("revision must be a positive integer")
    updated = value.get("updated_at")
    if (
        not isinstance(updated, int)
        or isinstance(updated, bool)
        or updated <= 0
        or updated > 4_102_444_800_000
    ):
        raise ScriptError("updated_at must be epoch milliseconds")
    record = {
        "id": script_id,
        "title": title,
        "body": validated["body"],
        "revision": revision,
        "updated_at": updated,
    }
    for field in ("previous_body", "previous_title"):
        previous = value.get(field)
        if previous is None:
            continue
        if field == "previous_body":
            record[field] = validate_script_body(previous)["body"]
        else:
            record[field] = _bounded_text(previous, "previous_title", MAX_TITLE_CHARS)
    return record


def _public_script(record, include_body=False):
    value = {
        "id": record["id"],
        "title": record["title"],
        "revision": record["revision"],
        "updated_at": record["updated_at"],
        "bytes": len(record["body"]),
    }
    if include_body:
        value["body"] = record["body"]
        if "previous_body" in record:
            value["previous_body"] = record["previous_body"]
        if "previous_title" in record:
            value["previous_title"] = record["previous_title"]
    return value


class ScriptStore:
    def __init__(self, root, *, clock=time.time):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self._path = self.root / "scripts.json"
        self._clients = {}
        self._tasks = {}
        self.load_issues = []
        self._load()

    # -- persistence -----------------------------------------------------

    def _load(self):
        with self._lock:
            value = None
            if self._path.exists():
                try:
                    value = json.loads(self._path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    backup = self._path.with_name(
                        f"{self._path.name}.corrupt-"
                        f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-"
                        f"{secrets.token_hex(3)}"
                    )
                    try:
                        os.replace(self._path, backup)
                        self.load_issues.append(
                            f"scripts.json was corrupt and kept as {backup.name}"
                        )
                    except OSError:
                        self.load_issues.append(
                            "scripts.json is unreadable; it was not overwritten"
                        )
            if not isinstance(value, dict) or value.get("schema") != 1:
                if value is not None:
                    self.load_issues.append("scripts.json has an unsupported schema")
                return
            records = value.get("clients")
            if isinstance(records, list):
                for record in records:
                    if not isinstance(record, dict):
                        continue
                    client_id = record.get("client_id")
                    if not isinstance(client_id, str) or not CLIENT_ID_RE.fullmatch(
                        client_id
                    ):
                        continue
                    scripts = []
                    for script in record.get("scripts") or []:
                        try:
                            scripts.append(_script_record(script))
                        except ScriptError:
                            continue
                    secret_sha256 = record.get("secret_sha256")
                    if not isinstance(secret_sha256, str) or not re.fullmatch(
                        r"[0-9a-f]{64}", secret_sha256
                    ):
                        secret_sha256 = ""
                    last_seen = record.get("last_seen")
                    if (
                        not isinstance(last_seen, (int, float))
                        or isinstance(last_seen, bool)
                    ):
                        last_seen = 0
                    self._clients[client_id] = {
                        "client_id": client_id,
                        "secret_sha256": secret_sha256,
                        "name": record.get("name", "USB script library"),
                        "platform": record.get("platform", "other"),
                        "app_version": record.get("app_version", ""),
                        "last_seen": last_seen,
                        "scripts": scripts[-MAX_SCRIPTS:],
                    }
            tasks = value.get("tasks")
            if isinstance(tasks, list):
                for record in tasks:
                    if not isinstance(record, dict):
                        continue
                    task_id = record.get("id")
                    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(
                        task_id
                    ):
                        continue
                    self._tasks[task_id] = self._normalise_loaded_task(record)
            self._tasks = dict(
                sorted(self._tasks.items(), key=lambda item: item[1].get("created", 0))[
                    -MAX_TASKS:
                ]
            )
            self._expire_locked(self._clock())

    @staticmethod
    def _normalise_loaded_task(record):
        task = dict(record)
        if not isinstance(task.get("created"), (int, float)):
            task["created"] = 0
        if not isinstance(task.get("expires_at"), (int, float)):
            task["expires_at"] = 0
        if not isinstance(task.get("status"), str):
            task["status"] = "expired"
        if task.get("status") == "pending" and (
            task.get("mode") == "modify"
            and (
                not isinstance(task.get("base_revision"), int)
                or isinstance(task.get("base_revision"), bool)
                or not isinstance(task.get("base_sha256"), str)
            )
        ):
            task["status"] = "expired"
            task["detail"] = (
                "This pending edit was created by an older backend and cannot "
                "check the local base safely."
            )
            task["updated_at"] = int(time.time() * 1000)
        return task

    def _save_locked(self):
        now = self._clock()
        clients = []
        for client in self._clients.values():
            clients.append(
                {
                    "client_id": client["client_id"],
                    "secret_sha256": client["secret_sha256"],
                    "name": client["name"],
                    "platform": client["platform"],
                    "app_version": client["app_version"],
                    "last_seen": client["last_seen"],
                    "scripts": client["scripts"][-MAX_SCRIPTS:],
                }
            )
        tasks = sorted(
            self._tasks.values(), key=lambda item: item.get("created", 0)
        )[-MAX_TASKS:]
        payload = json.dumps(
            {"schema": 1, "clients": clients, "tasks": tasks, "saved_at": now},
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("ascii")
        _atomic_write(self._path, payload)

    def _expire_locked(self, now):
        changed = False
        for task in self._tasks.values():
            if task["status"] != "pending":
                continue
            if now >= task["expires_at"]:
                task["status"] = "expired"
                task["detail"] = (
                    "The USB script page did not collect this edit before it expired."
                )
                task["updated_at"] = int(now * 1000)
                changed = True
        if changed:
            self._save_locked()

    # -- clients ---------------------------------------------------------

    def register_client(
        self, client_id, name, platform, app_version="", current_secret=None
    ):
        if not isinstance(client_id, str) or not CLIENT_ID_RE.fullmatch(client_id):
            raise ScriptError("client_id must be 32 lowercase hex characters")
        name = _bounded_text(name, "client name", 64)
        if platform not in PLATFORMS:
            raise ScriptError("platform is not supported")
        app_version = _bounded_text(
            app_version or "", "app_version", 32, allow_empty=True
        )
        secret = secrets.token_urlsafe(24)
        now = self._clock()
        with self._lock:
            client = self._clients.get(client_id)
            if client is not None:
                if not current_secret or not client.get("secret_sha256") or not (
                    secrets.compare_digest(
                        client["secret_sha256"], _secret_hash(current_secret)
                    )
                ):
                    raise ScriptIdentityConflict(
                        "client_id is already registered; open a new client identity "
                        "instead of replacing it with the shared code"
                    )
            else:
                client = {
                    "client_id": client_id,
                    "name": name,
                    "platform": platform,
                    "app_version": app_version,
                    "last_seen": now,
                    "scripts": [],
                }
                self._clients[client_id] = client
            client.update(
                {
                    "secret_sha256": _secret_hash(secret),
                    "name": name,
                    "platform": platform,
                    "app_version": app_version,
                    "last_seen": now,
                }
            )
            self._prune_clients_locked(now)
            self._save_locked()
        return {"ok": True, "client_id": client_id, "client_secret": secret}

    def _prune_clients_locked(self, now):
        active = {
            task["client_id"]
            for task in self._tasks.values()
            if task.get("status") == "pending"
        }
        stale = [
            client_id
            for client_id, client in self._clients.items()
            if client_id not in active
            and now - client.get("last_seen", 0) > CLIENT_RETENTION_SECONDS
        ]
        for client_id in stale:
            self._clients.pop(client_id, None)
        if len(self._clients) > MAX_CLIENTS:
            oldest = sorted(
                (
                    (client.get("last_seen", 0), client_id)
                    for client_id, client in self._clients.items()
                    if client_id not in active
                )
            )
            for _, client_id in oldest[: len(self._clients) - MAX_CLIENTS]:
                self._clients.pop(client_id, None)

    def authenticate_header(self, header):
        if not isinstance(header, str):
            raise ScriptError("client credentials are required")
        match = CLIENT_HEADER_RE.fullmatch(header)
        if match is None:
            raise ScriptError("client credentials are invalid")
        client = self._clients.get(match.group(1))
        if client is None or not client.get("secret_sha256"):
            raise ScriptError("client credentials are invalid")
        if not secrets.compare_digest(
            client["secret_sha256"], _secret_hash(match.group(2))
        ):
            raise ScriptError("client credentials are invalid")
        return client

    def _touch(self, client):
        client["last_seen"] = self._clock()

    def _online(self, now):
        return {
            client_id: client
            for client_id, client in self._clients.items()
            if now - client["last_seen"] <= CLIENT_ONLINE_SECONDS
        }

    def choose_client(self, client_id=None):
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            if client_id is not None:
                if (
                    not isinstance(client_id, str)
                    or not CLIENT_ID_RE.fullmatch(client_id)
                ):
                    raise ScriptError(
                        "client_id must be 32 lowercase hex characters"
                    )
                client = self._clients.get(client_id)
                if client is None:
                    raise ScriptError("No USB script page has that client id")
                if now - client["last_seen"] > CLIENT_ONLINE_SECONDS:
                    raise ScriptError(
                        "That USB script page is offline; open it on the client first"
                    )
                return client
            online = list(self._online(now).values())
            if not online:
                raise ScriptError(
                    "No USB script page is online. Open the USB script page on a "
                    "paired Flutter client first."
                )
            if len(online) > 1:
                names = ", ".join(
                    f"{client['name']} ({client['client_id']})" for client in online
                )
                raise ScriptTargetAmbiguous(
                    f"More than one USB script library is online: {names}. "
                    "Ask the user which client to edit."
                )
            return online[0]

    def client_by_id(self, client_id):
        if not isinstance(client_id, str) or not CLIENT_ID_RE.fullmatch(client_id):
            raise ScriptError("client_id must be 32 lowercase hex characters")
        with self._lock:
            client = self._clients.get(client_id)
            if client is None:
                raise ScriptError("No USB script page has that client id")
            return client

    def public_clients(self):
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            clients = [
                {
                    "client_id": client["client_id"],
                    "name": client["name"],
                    "platform": client["platform"],
                    "app_version": client["app_version"],
                    "online": now - client["last_seen"] <= CLIENT_ONLINE_SECONDS,
                    "last_seen_seconds": max(0, int(now - client["last_seen"])),
                    "script_count": len(client["scripts"]),
                }
                for client in self._clients.values()
            ]
        clients.sort(
            key=lambda value: (not value["online"], value["platform"], value["client_id"])
        )
        return {"ok": True, "clients": clients}

    def sync_library(self, client, scripts):
        if not isinstance(scripts, list) or len(scripts) > MAX_SCRIPTS:
            raise ScriptError("scripts must be a list of at most 200 records")
        records = [_script_record(value) for value in scripts]
        seen = set()
        for record in records:
            if record["id"] in seen:
                raise ScriptError("script ids must be unique")
            seen.add(record["id"])
        now = self._clock()
        with self._lock:
            self._touch(client)
            client["scripts"] = records
            self._expire_locked(now)
            tasks = [
                self._public_task(task)
                for task in self._tasks.values()
                if task["client_id"] == client["client_id"] and task["status"] == "pending"
            ]
            self._save_locked()
        tasks.sort(key=lambda task: task["created_at"])
        return {"ok": True, "tasks": tasks, "scripts": len(records)}

    def list_scripts(self, client, *, include_body=False, limit=50):
        with self._lock:
            self._touch(client)
            records = client["scripts"][-max(1, min(int(limit), MAX_SCRIPTS)) :]
            return {
                "ok": True,
                "client_id": client["client_id"],
                "scripts": [
                    _public_script(record, include_body=include_body)
                    for record in records
                ],
            }

    def read_script(self, client, script_id):
        script_id = _script_id(script_id)
        with self._lock:
            self._touch(client)
            for record in client["scripts"]:
                if record["id"] == script_id:
                    return {"ok": True, "script": _public_script(record, include_body=True)}
        raise ScriptError("No local script has that id")

    # -- edit tasks ------------------------------------------------------

    def create_task(self, client, mode, title, body, script_id=None):
        if mode not in TASK_MODES:
            raise ScriptError("mode must be add or modify")
        title = _bounded_text(title, "title", MAX_TITLE_CHARS)
        validated = validate_script_body(body)
        now = self._clock()
        with self._lock:
            self._touch(client)
            self._expire_locked(now)
            existing = {record["id"]: record for record in client["scripts"]}
            base_revision = None
            base_sha256 = None
            if mode == "modify":
                script_id = _script_id(script_id)
                if script_id not in existing:
                    raise ScriptError(
                        "No local script has that id; read the library before modifying it"
                    )
                base = existing[script_id]
                base_revision = base["revision"]
                base_sha256 = _body_sha256(base["body"])
            else:
                if script_id is not None:
                    raise ScriptError("add does not accept a script_id")
                script_id = secrets.token_hex(16)
                while script_id in existing:
                    script_id = secrets.token_hex(16)
            task = {
                "id": secrets.token_hex(16),
                "client_id": client["client_id"],
                "mode": mode,
                "script_id": script_id,
                "title": title,
                "body": validated["body"],
                "body_sha256": _body_sha256(validated["body"]),
                "actions": validated["actions"],
                "duration_ms": validated["total_duration_ms"],
                "base_revision": base_revision,
                "base_sha256": base_sha256,
                "status": "pending",
                "detail": "",
                "created": now,
                "created_at": int(now * 1000),
                "updated_at": int(now * 1000),
                "expires_at": now + SCRIPT_TASK_SECONDS,
            }
            self._tasks[task["id"]] = task
            self._save_locked()
            return self._public_task(task)

    def complete_task(
        self,
        client,
        task_id,
        status,
        detail="",
        revision=None,
        body_sha256=None,
    ):
        if status not in ("applied", "failed"):
            raise ScriptError("status must be applied or failed")
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
            raise ScriptError("task id must be 32 lowercase hex characters")
        if detail is not None and not isinstance(detail, str):
            raise ScriptError("detail must be a string")
        detail = " ".join(
            "".join(
                character
                if character.isprintable() and character not in "\x00\r\n"
                else " "
                for character in (detail or "")
            ).split()
        )[:MAX_DETAIL_CHARS]
        if body_sha256 is not None and (
            not isinstance(body_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", body_sha256)
        ):
            raise ScriptError("body_sha256 must be 64 lowercase hex characters")
        now = self._clock()
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task["client_id"] != client["client_id"]:
                raise ScriptError("No such script edit task for this client")
            self._expire_locked(now)
            current_status = task["status"]
            if current_status == status:
                if status == "failed":
                    return self._public_task(task)
                stored = task.get("result") or {}
                if (
                    revision == stored.get("revision")
                    and (
                        body_sha256 is None
                        or body_sha256 == stored.get("body_sha256")
                    )
                ):
                    return self._public_task(task)
            if current_status != "pending":
                raise ScriptError("This script edit task is already finished")
            if status == "failed":
                task["status"] = "failed"
                task["detail"] = detail
                task["updated_at"] = int(now * 1000)
                self._touch(client)
                self._save_locked()
                return self._public_task(task)
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
                raise ScriptError("applied needs a positive revision")
            expected_sha256 = task["body_sha256"]
            if body_sha256 is not None and body_sha256 != expected_sha256:
                raise ScriptError("body_sha256 does not match the edit task")
            expected_revision = (
                1
                if task["mode"] == "add"
                else int(task["base_revision"]) + 1
            )
            if revision != expected_revision:
                raise ScriptError(
                    "revision does not match the edit task's base revision"
                )
            existing = {
                record["id"]: (index, record)
                for index, record in enumerate(client["scripts"])
            }
            found = existing.get(task["script_id"])
            already_local = (
                found is not None
                and found[1]["revision"] == revision
                and found[1]["body"] == task["body"]
            )
            if task["mode"] == "modify":
                if found is None:
                    raise ScriptError(
                        "The local script was removed before this edit was applied"
                    )
                index, current = found
                if not already_local and (
                    current["revision"] != task["base_revision"]
                    or _body_sha256(current["body"]) != task["base_sha256"]
                ):
                    raise ScriptError(
                        "The local script changed after the edit was prepared; "
                        "read it again before modifying"
                    )
                if not already_local:
                    record = {
                        "id": task["script_id"],
                        "title": task["title"],
                        "body": task["body"],
                        "revision": revision,
                        "updated_at": int(now * 1000),
                        "previous_title": current["title"],
                        "previous_body": current["body"],
                    }
                    client["scripts"][index] = record
            else:
                if found is not None and not already_local:
                    raise ScriptError(
                        "The local script id already exists; the add was not applied"
                    )
                if not already_local:
                    record = {
                        "id": task["script_id"],
                        "title": task["title"],
                        "body": task["body"],
                        "revision": 1,
                        "updated_at": int(now * 1000),
                    }
                    client["scripts"].append(record)
            task["status"] = "applied"
            task["detail"] = detail
            task["revision"] = revision
            task["updated_at"] = int(now * 1000)
            task["result"] = {
                "script_id": task["script_id"],
                "revision": revision,
                "body_sha256": expected_sha256,
            }
            self._touch(client)
            self._save_locked()
            return self._public_task(task)

    def task(self, task_id):
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
            raise ScriptError("task id must be 32 lowercase hex characters")
        with self._lock:
            self._expire_locked(self._clock())
            task = self._tasks.get(task_id)
            if task is None:
                raise ScriptError("No such script edit task")
            return self._public_task(task)

    def wait_task(self, task_id, timeout):
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            task = self.task(task_id)
            if task["status"] != "pending" or time.monotonic() >= deadline:
                return task
            time.sleep(0.05)

    @staticmethod
    def _public_task(task):
        value = {
            "id": task["id"],
            "client_id": task["client_id"],
            "mode": task["mode"],
            "script_id": task["script_id"],
            "title": task["title"],
            "body": task["body"],
            "status": task["status"],
            "detail": task.get("detail", ""),
            "created_at": task.get("created_at", 0),
            "updated_at": task.get("updated_at", 0),
        }
        if task.get("revision") is not None:
            value["revision"] = task["revision"]
        if task.get("base_revision") is not None:
            value["base_revision"] = task["base_revision"]
        if task.get("base_sha256") is not None:
            value["base_sha256"] = task["base_sha256"]
        if task.get("body_sha256") is not None:
            value["body_sha256"] = task["body_sha256"]
        if task.get("result") is not None:
            value["result"] = dict(task["result"])
        return value
