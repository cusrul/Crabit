"""Persistent firmware library and cross-client device task ledger.

The workshop backend owns the releases. A paired Flutter client only executes
work that is assigned to its own registered client identity; the ledger never
moves a task to another client after a disconnect.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

CLIENT_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
CLIENT_SECRET_RE = re.compile(r"[A-Za-z0-9_-]{24,128}\Z")
TASK_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
SERIAL_RE = re.compile(r"[A-Za-z0-9:_-]{1,64}\Z")
CLIENT_HEADER_RE = re.compile(r"([0-9a-f]{32})\.([A-Za-z0-9_-]{24,128})\Z")

PLATFORMS = frozenset({"windows", "android", "linux", "macos", "other"})
DEVICE_STATES = frozenset({"ready", "absent", "unauthorized", "error", "unknown"})
TASK_KINDS = frozenset({"inspect", "flash"})
TERMINAL_STATES = frozenset(
    {"succeeded", "failed", "stopped", "rejected", "expired", "interrupted"}
)
ACTIVE_STATES = frozenset({"pending", "accepted", "running"})

CLIENT_ONLINE_SECONDS = 15.0
DEVICE_FRESH_SECONDS = 60.0
CLIENT_LOST_SECONDS = 30.0
INSPECT_TASK_SECONDS = 120.0
FLASH_TASK_SECONDS = 180.0
RUNNING_TASK_SECONDS = 45 * 60
CLIENT_RETENTION_SECONDS = 7 * 24 * 3600
MAX_CLIENTS = 128
MAX_TASKS = 200
MAX_LIBRARY = 100


class SharedWorkshopError(ValueError):
    pass


class ClientIdentityConflict(SharedWorkshopError):
    pass


class TargetAmbiguous(SharedWorkshopError):
    pass


def _utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _utc_from_epoch(value):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))


def _clean_text(value, name, limit, *, allow_empty=False):
    if not isinstance(value, str):
        raise SharedWorkshopError(f"{name} must be a string")
    value = " ".join(
        "".join(
            character if character.isprintable() and character not in "\x00\r\n" else " "
            for character in value
        ).split()
    )
    if not value and not allow_empty:
        raise SharedWorkshopError(f"{name} is invalid")
    return value[:limit]


def _bounded(value, name, limit, *, allow_empty=False):
    if not isinstance(value, str):
        raise SharedWorkshopError(f"{name} must be a string")
    value = value.strip()
    if (not value and not allow_empty) or len(value) > limit:
        raise SharedWorkshopError(f"{name} is invalid")
    if any(character in value for character in "\x00\r\n"):
        raise SharedWorkshopError(f"{name} is invalid")
    return value


def _serial(value):
    value = _bounded(value, "device serial", 64)
    if not SERIAL_RE.fullmatch(value):
        raise SharedWorkshopError("device serial is invalid")
    if re.fullmatch(r"[0-9A-Fa-f]{12}", value):
        return value.upper()
    return value


def _digest(value, name):
    if not isinstance(value, str) or not DIGEST_RE.fullmatch(value):
        raise SharedWorkshopError(f"{name} must be 64 lowercase hex characters")
    return value


def _atomic_write(path, payload):
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        with open(temporary, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


class SharedWorkshopStore:
    def __init__(self, root, *, clock=time.time):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self._library_dir = self.root / "releases"
        self._library_dir.mkdir(parents=True, exist_ok=True)
        self._library_path = self.root / "library.json"
        self._tasks_path = self.root / "tasks.json"
        self._clients = {}
        self._tasks = {}
        self._releases = {}
        self.load_issues = []
        self._load()

    def _read_json(self, path, label):
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            backup = path.with_name(
                f"{path.name}.corrupt-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
                f"-{secrets.token_hex(3)}"
            )
            try:
                os.replace(path, backup)
                self.load_issues.append(f"{label} was corrupt and kept as {backup.name}")
            except OSError:
                self.load_issues.append(f"{label} is unreadable; it was not overwritten")
            return None

    def _load(self):
        with self._lock:
            value = self._read_json(self._library_path, "library.json")
            if value is not None and not (
                isinstance(value, dict) and value.get("schema") == 1
            ):
                self.load_issues.append("library.json has an unsupported schema")
                value = None
            if isinstance(value, dict):
                records = value.get("releases")
                if isinstance(records, list):
                    for record in records:
                        if not isinstance(record, dict):
                            continue
                        release_id = record.get("id")
                        tag = record.get("tag")
                        manifest = record.get("manifest_sha256")
                        bundle = record.get("bundle_sha256")
                        size = record.get("bytes")
                        if (
                            isinstance(release_id, str)
                            and DIGEST_RE.fullmatch(release_id)
                            and isinstance(tag, str)
                            and TAG_RE.fullmatch(tag)
                            and isinstance(manifest, str)
                            and DIGEST_RE.fullmatch(manifest)
                            and isinstance(bundle, str)
                            and DIGEST_RE.fullmatch(bundle)
                            and isinstance(size, int)
                            and 0 < size <= 64 * 1024 * 1024
                            and (self._library_dir / f"{release_id}.zip").is_file()
                        ):
                            self._releases[release_id] = dict(record)
            value = self._read_json(self._tasks_path, "tasks.json")
            if value is not None and not (
                isinstance(value, dict) and value.get("schema") == 1
            ):
                self.load_issues.append("tasks.json has an unsupported schema")
                value = None
            if isinstance(value, dict):
                records = value.get("tasks")
                if isinstance(records, list):
                    for record in records:
                        if isinstance(record, dict) and TASK_ID_RE.fullmatch(
                            str(record.get("id", ""))
                        ):
                            self._tasks[record["id"]] = self._normalise_loaded_task(record)
            self._tasks = dict(
                sorted(self._tasks.items(), key=lambda item: item[1].get("created", 0))[
                    -MAX_TASKS:
                ]
            )
            self._expire_locked(self._clock())

    @staticmethod
    def _normalise_loaded_task(record):
        task = dict(record)
        status = task.get("status")
        if status in ("pending", "accepted", "running"):
            task["status"] = "interrupted" if status != "pending" else "expired"
            task["detail"] = (
                "The workshop backend restarted before the client reported a result."
            )
            task["updated_at"] = _utc_now()
        return task

    def _save_library_locked(self, releases=None):
        records = sorted(
            (self._releases if releases is None else releases).values(),
            key=lambda item: item.get("saved_at", ""),
            reverse=True,
        )
        payload = json.dumps(
            {"schema": 1, "releases": records}, ensure_ascii=True, separators=(",", ":")
        ).encode("ascii")
        _atomic_write(self._library_path, payload)

    def _active_release_ids_locked(self):
        return {
            task.get("release_id")
            for task in self._tasks.values()
            if task.get("status") in ACTIVE_STATES and task.get("release_id")
        }

    def _trim_library_locked(self, releases, keep):
        protected = self._active_release_ids_locked()
        excess = len(releases) - MAX_LIBRARY
        evicted = []
        if excess <= 0:
            return evicted
        for release_id, record in sorted(
            releases.items(), key=lambda item: item[1].get("saved_at", "")
        ):
            if excess <= 0:
                break
            if release_id == keep or release_id in protected:
                continue
            evicted.append(release_id)
            excess -= 1
        if excess > 0:
            raise SharedWorkshopError(
                "The firmware library is full of releases still needed by active tasks"
            )
        for release_id in evicted:
            releases.pop(release_id, None)
        return evicted

    def _save_tasks_locked(self):
        records = sorted(
            self._tasks.values(), key=lambda item: item.get("created", 0)
        )[-MAX_TASKS:]
        payload = json.dumps(
            {"schema": 1, "tasks": records}, ensure_ascii=True, separators=(",", ":")
        ).encode("ascii")
        _atomic_write(self._tasks_path, payload)

    def _online_locked(self, now):
        return {
            client_id: client
            for client_id, client in self._clients.items()
            if now - client["last_seen"] <= CLIENT_ONLINE_SECONDS
        }

    def _client_public(self, client, now):
        device = dict(client["device"])
        checked = device.get("checked_at", 0)
        age = max(0, int(now - checked)) if isinstance(checked, int) and checked else None
        device["age_seconds"] = age
        device["fresh"] = bool(age is not None and age <= DEVICE_FRESH_SECONDS)
        return {
            "client_id": client["client_id"],
            "name": client["name"],
            "platform": client["platform"],
            "app_version": client["app_version"],
            "online": now - client["last_seen"] <= CLIENT_ONLINE_SECONDS,
            "last_seen_seconds": max(0, int(now - client["last_seen"])),
            "device": device,
        }

    def _expire_locked(self, now):
        changed = False
        for task in self._tasks.values():
            if task["status"] not in ACTIVE_STATES:
                continue
            client = self._clients.get(task.get("client_id"))
            if task["status"] in ("accepted", "running") and (
                client is None or now - client["last_seen"] > CLIENT_LOST_SECONDS
            ):
                task["status"] = "interrupted"
                task["detail"] = (
                    "The executing client stopped reporting before it returned a result. "
                    "No success was recorded and the task was not moved."
                )
                task["updated_at"] = _utc_now()
                changed = True
                continue
            if task["status"] == "running" and now >= task.get(
                "running_deadline_epoch", float("inf")
            ):
                task["status"] = "interrupted"
                task["detail"] = (
                    "The running write exceeded its conservative deadline without a "
                    "result. No success was recorded; inspect the watch before retrying."
                )
                task["updated_at"] = _utc_now()
                changed = True
                continue
            if task["status"] == "pending" and now >= task.get("expires_epoch", 0):
                task["status"] = "expired"
                task["detail"] = "The request expired before the executing client confirmed."
                task["updated_at"] = _utc_now()
                changed = True
        if changed:
            self._save_tasks_locked()

    def _task_public(self, task):
        return {
            "id": task["id"],
            "kind": task["kind"],
            "status": task["status"],
            "client_id": task["client_id"],
            "client_name": task["client_name"],
            "platform": task["platform"],
            "device_serial": task.get("device_serial"),
            "tag": task.get("tag"),
            "manifest_sha256": task.get("manifest_sha256"),
            "bundle_sha256": task.get("bundle_sha256"),
            "created_at": task["created_at"],
            "updated_at": task["updated_at"],
            "expires_at": task.get("expires_at"),
            "detail": task.get("detail", ""),
            "readback": task.get("readback"),
            "device": task.get("device"),
        }

    # -- firmware library ------------------------------------------------

    def find_release(self, tag):
        if not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
            raise SharedWorkshopError("release tag is invalid")
        with self._lock:
            matches = [
                record
                for record in self._releases.values()
                if record["tag"] == tag
            ]
            if len(matches) > 1:
                raise SharedWorkshopError(
                    "More than one saved release has that tag; remove or rebuild one"
                )
            return dict(matches[0]) if matches else None

    def list_releases(self):
        with self._lock:
            return [
                dict(record)
                for record in sorted(
                    self._releases.values(),
                    key=lambda item: item.get("saved_at", ""),
                    reverse=True,
                )
            ]

    def save_release(self, tag, manifest_sha256, payload):
        if not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
            raise SharedWorkshopError("release tag is invalid")
        manifest = _digest(manifest_sha256, "manifest_sha256")
        if not isinstance(payload, (bytes, bytearray)) or not payload:
            raise SharedWorkshopError("release bundle is empty")
        if len(payload) > 64 * 1024 * 1024:
            raise SharedWorkshopError("release bundle is too large")
        payload = bytes(payload)
        bundle = hashlib.sha256(payload).hexdigest()
        with self._lock:
            existing = [r for r in self._releases.values() if r["tag"] == tag]
            for record in existing:
                if record["manifest_sha256"] == manifest:
                    return dict(record)
            if existing:
                raise SharedWorkshopError(
                    "A saved release already uses that tag with another manifest; "
                    "build a new tag instead"
                )
            release_id = manifest
            if release_id in self._releases:
                raise SharedWorkshopError(
                    "A saved release already uses that manifest under another tag"
                )
            path = self._library_dir / f"{release_id}.zip"
            record = {
                "id": release_id,
                "tag": tag,
                "manifest_sha256": manifest,
                "bundle_sha256": bundle,
                "bytes": len(payload),
                "saved_at": _utc_now(),
            }
            releases = dict(self._releases)
            releases[release_id] = record
            evicted = self._trim_library_locked(releases, release_id)
            _atomic_write(path, payload)
            try:
                self._save_library_locked(releases)
            except BaseException:
                try:
                    path.unlink()
                except OSError:
                    pass
                raise
            self._releases = releases
            for old_id in evicted:
                try:
                    (self._library_dir / f"{old_id}.zip").unlink()
                except OSError:
                    pass
            return dict(record)

    def get_release(self, release_id):
        if not isinstance(release_id, str) or not DIGEST_RE.fullmatch(release_id):
            raise SharedWorkshopError("release id is invalid")
        with self._lock:
            record = self._releases.get(release_id)
            if record is None:
                raise SharedWorkshopError("The saved release does not exist")
            path = self._library_dir / f"{release_id}.zip"
            try:
                payload = path.read_bytes()
            except OSError as error:
                raise SharedWorkshopError("The saved release file is unavailable") from error
            if (
                len(payload) != record["bytes"]
                or hashlib.sha256(payload).hexdigest() != record["bundle_sha256"]
            ):
                raise SharedWorkshopError("The saved release file changed")
            return dict(record), payload

    # -- clients ---------------------------------------------------------

    def register_client(self, client_id, name, platform, app_version="", secret=None):
        if not isinstance(client_id, str) or not CLIENT_ID_RE.fullmatch(client_id):
            raise SharedWorkshopError("client_id must be 32 lowercase hex characters")
        name = _bounded(name, "client name", 64)
        if platform not in PLATFORMS:
            raise SharedWorkshopError("platform is not supported")
        app_version = _bounded(app_version or "", "app_version", 32, allow_empty=True)
        supplied = None
        if secret is not None:
            if not isinstance(secret, str) or not CLIENT_SECRET_RE.fullmatch(secret):
                raise SharedWorkshopError("client credentials are invalid")
            supplied = secret
        fresh = secrets.token_urlsafe(24)
        now = self._clock()
        with self._lock:
            existing = self._clients.get(client_id)
            if existing is not None:
                if supplied is None or not secrets.compare_digest(
                    existing["secret"], supplied
                ):
                    raise ClientIdentityConflict(
                        "client_id is already registered; open a new client identity "
                        "instead of replacing it with the shared code"
                    )
            self._clients[client_id] = {
                "client_id": client_id,
                "secret": fresh,
                "name": name,
                "platform": platform,
                "app_version": app_version,
                "last_seen": now,
                "device": {
                    "state": "unknown",
                    "checked_at": 0,
                    "detail": "The client has not checked its USB/OTG connection yet.",
                },
            }
            self._prune_clients_locked(now)
        return {"ok": True, "client_id": client_id, "client_secret": fresh}

    def _prune_clients_locked(self, now):
        active = {
            task["client_id"]
            for task in self._tasks.values()
            if task.get("status") in ACTIVE_STATES
        }
        stale = [
            client_id
            for client_id, client in self._clients.items()
            if client_id not in active
            and now - client["last_seen"] > CLIENT_RETENTION_SECONDS
        ]
        for client_id in stale:
            self._clients.pop(client_id, None)
        if len(self._clients) > MAX_CLIENTS:
            oldest = sorted(
                (
                    (client["last_seen"], client_id)
                    for client_id, client in self._clients.items()
                    if client_id not in active
                )
            )
            for _, client_id in oldest[: len(self._clients) - MAX_CLIENTS]:
                self._clients.pop(client_id, None)

    def authenticate_client(self, client_id, secret):
        if (
            not isinstance(client_id, str)
            or not CLIENT_ID_RE.fullmatch(client_id)
            or not isinstance(secret, str)
            or not CLIENT_SECRET_RE.fullmatch(secret)
        ):
            raise SharedWorkshopError("client credentials are invalid")
        with self._lock:
            client = self._clients.get(client_id)
            if client is None or not secrets.compare_digest(client["secret"], secret):
                raise SharedWorkshopError("client credentials are invalid")
            return client

    def authenticate_header(self, header):
        if not isinstance(header, str):
            raise SharedWorkshopError("client credentials are required")
        match = CLIENT_HEADER_RE.fullmatch(header)
        if match is None:
            raise SharedWorkshopError("client credentials are invalid")
        return self.authenticate_client(match.group(1), match.group(2))

    def _device_snapshot(self, value, now):
        if not isinstance(value, dict):
            raise SharedWorkshopError("device must be an object")
        extra = set(value) - {
            "state",
            "serial",
            "scheme",
            "layout",
            "build",
            "checked_at",
            "detail",
        }
        if extra:
            raise SharedWorkshopError("device has unexpected fields")
        state = value.get("state")
        if state not in DEVICE_STATES:
            raise SharedWorkshopError("device state is invalid")
        checked = value.get("checked_at")
        if (
            not isinstance(checked, int)
            or isinstance(checked, bool)
            or checked <= 0
            or checked > int(now) + 60
            or checked < int(now) - 86400
        ):
            raise SharedWorkshopError("device checked_at is invalid")
        snapshot = {"state": state, "checked_at": checked}
        serial = value.get("serial")
        if serial is not None:
            snapshot["serial"] = _serial(serial)
        if state == "ready" and "serial" not in snapshot:
            raise SharedWorkshopError("a ready device needs a serial")
        scheme = value.get("scheme")
        if scheme is not None:
            snapshot["scheme"] = _clean_text(scheme, "device scheme", 16)
        layout = value.get("layout")
        if layout is not None:
            if not isinstance(layout, int) or isinstance(layout, bool) or layout < 0:
                raise SharedWorkshopError("device layout is invalid")
            snapshot["layout"] = layout
        build = value.get("build")
        if build is not None:
            snapshot["build"] = _clean_text(build, "device build", 64)
        detail = value.get("detail")
        if detail is not None:
            snapshot["detail"] = _clean_text(
                detail, "device detail", 256, allow_empty=True
            )
        return snapshot

    def heartbeat(self, client, device):
        now = self._clock()
        snapshot = self._device_snapshot(device, now)
        with self._lock:
            client["last_seen"] = now
            client["device"] = snapshot
            self._expire_locked(now)
        return {"ok": True}

    def public_clients(self):
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            clients = [
                self._client_public(client, now) for client in self._clients.values()
            ]
        clients.sort(
            key=lambda value: (
                not value["online"],
                value["platform"],
                value["client_id"],
            )
        )
        return {"ok": True, "clients": clients}

    # -- target selection ------------------------------------------------

    def _fresh_ready_locked(self, now):
        result = []
        for client in self._online_locked(now).values():
            device = client["device"]
            if device.get("state") != "ready" or not device.get("serial"):
                continue
            if now - device.get("checked_at", 0) > DEVICE_FRESH_SECONDS:
                continue
            result.append(client)
        return result

    def _target(self, client, now):
        device = dict(client["device"])
        return {
            "client_id": client["client_id"],
            "client_name": client["name"],
            "platform": client["platform"],
            "device_serial": device["serial"],
            "device": device,
            "last_seen": now - client["last_seen"],
        }

    def choose_target(self, client_id=None, device_serial=None):
        if client_id is not None and (
            not isinstance(client_id, str) or not CLIENT_ID_RE.fullmatch(client_id)
        ):
            raise SharedWorkshopError("client_id must be 32 lowercase hex characters")
        if device_serial is not None:
            device_serial = _serial(device_serial)
        now = self._clock()
        with self._lock:
            online = self._online_locked(now)
            if client_id is not None:
                client = online.get(client_id)
                if client is None:
                    raise SharedWorkshopError(
                        "That client is not online. Open Crabit on it and keep the workshop attached."
                    )
                device = client["device"]
                if (
                    device.get("state") != "ready"
                    or not device.get("serial")
                    or now - device.get("checked_at", 0) > DEVICE_FRESH_SECONDS
                ):
                    raise SharedWorkshopError(self._device_hint(client))
                if device_serial and device["serial"] != device_serial:
                    raise SharedWorkshopError(
                        "That client reports a different connected watch serial"
                    )
                return self._target(client, now)
            ready = self._fresh_ready_locked(now)
            if device_serial:
                matches = [c for c in ready if c["device"]["serial"] == device_serial]
                if len(matches) == 1:
                    return self._target(matches[0], now)
                if len(matches) > 1:
                    names = ", ".join(
                        f"{c['name']} ({c['platform']})" for c in matches
                    )
                    raise TargetAmbiguous(
                        "That watch is reported by more than one online client: "
                        f"{names}. Ask the user which client owns the USB/OTG connection."
                    )
                raise SharedWorkshopError(
                    "No online client reports that exact watch serial. Check the USB/OTG "
                    "connection and authorization on the computer or phone."
                )
            if not ready:
                hints = [self._device_hint(c) for c in online.values()]
                if hints:
                    raise SharedWorkshopError(" ".join(hints[:3]))
                raise SharedWorkshopError(
                    "No paired Flutter client is online. Open Crabit on the computer or "
                    "phone and keep the workshop connected."
                )
            by_serial = {}
            for client in ready:
                by_serial.setdefault(client["device"]["serial"], []).append(client)
            if len(by_serial) == 1:
                return self._target(ready[0], now)
            names = ", ".join(
                f"{client['device']['serial']} on {client['name']} ({client['platform']})"
                for client in ready
            )
            raise TargetAmbiguous(
                "More than one connected watch is available: "
                f"{names}. Ask the user which watch and executing client to use."
            )

    @staticmethod
    def _device_hint(client):
        device = client["device"]
        state = device.get("state")
        name = f"{client['name']} ({client['platform']})"
        if state == "unauthorized":
            return (
                f"{name} reports that USB/OTG access is not authorized; the user must "
                "allow the watch on that client before a check can be trusted."
            )
        if state == "absent":
            return f"{name} reports no connected watch."
        if state == "error":
            return f"{name} could not read the watch: {device.get('detail', 'unknown error')}"
        if state == "ready":
            return f"{name} has an expired device check; run the check again there."
        return f"{name} has not completed a USB/OTG check yet."

    # -- tasks -----------------------------------------------------------

    def request_checks(self, client_ids=None):
        now = self._clock()
        created = []
        with self._lock:
            online = self._online_locked(now)
            if client_ids is None:
                selected = list(online.values())
            else:
                selected = []
                for client_id in client_ids:
                    client = online.get(client_id)
                    if client is not None:
                        selected.append(client)
            for client in selected:
                duplicate = [
                    task
                    for task in self._tasks.values()
                    if task["kind"] == "inspect"
                    and task["client_id"] == client["client_id"]
                    and task["status"] in ACTIVE_STATES
                ]
                if duplicate:
                    created.extend(dict(task) for task in duplicate)
                    continue
                task = {
                    "id": secrets.token_hex(16),
                    "kind": "inspect",
                    "status": "pending",
                    "client_id": client["client_id"],
                    "client_name": client["name"],
                    "platform": client["platform"],
                    "created": now,
                    "created_at": _utc_now(),
                    "updated_at": _utc_now(),
                    "expires_epoch": now + INSPECT_TASK_SECONDS,
                    "expires_at": _utc_from_epoch(now + INSPECT_TASK_SECONDS),
                    "detail": "",
                }
                self._tasks[task["id"]] = task
                created.append(dict(task))
            if created:
                self._save_tasks_locked()
        return [self._task_public(task) for task in created]

    def create_flash_task(self, release, target):
        now = self._clock()
        release_id = release.get("id")
        manifest = release["manifest_sha256"]
        with self._lock:
            saved = self._releases.get(release_id)
            if (
                saved is None
                or saved.get("manifest_sha256") != manifest
                or saved.get("bundle_sha256") != release.get("bundle_sha256")
                or not (self._library_dir / f"{release_id}.zip").is_file()
            ):
                raise SharedWorkshopError("The saved release is no longer available; save it again")
            tag = saved["tag"]
            for task in self._tasks.values():
                if (
                    task["kind"] == "flash"
                    and task["status"] in ACTIVE_STATES
                    and task["client_id"] == target["client_id"]
                    and task.get("device_serial") == target["device_serial"]
                    and task.get("manifest_sha256") == manifest
                ):
                    raise SharedWorkshopError(
                        "An active write request for this client, watch and release is "
                        "already pending; wait for it to finish or expire"
                    )
            task = {
                "id": secrets.token_hex(16),
                "kind": "flash",
                "status": "pending",
                "client_id": target["client_id"],
                "client_name": target["client_name"],
                "platform": target["platform"],
                "device_serial": target["device_serial"],
                "device": target.get("device"),
                "tag": tag,
                "manifest_sha256": manifest,
                "bundle_sha256": saved["bundle_sha256"],
                "release_id": saved["id"],
                "created": now,
                "created_at": _utc_now(),
                "updated_at": _utc_now(),
                "expires_epoch": now + FLASH_TASK_SECONDS,
                "expires_at": _utc_from_epoch(now + FLASH_TASK_SECONDS),
                "detail": "",
            }
            self._tasks[task["id"]] = task
            self._save_tasks_locked()
            return self._task_public(task)

    def invalidate_pending(self, detail=None):
        detail = _clean_text(
            detail or "The workshop is shutting down before this request was confirmed.",
            "detail",
            512,
        )
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            invalidated = 0
            for task in self._tasks.values():
                if task["status"] != "pending":
                    continue
                task["status"] = "expired"
                task["detail"] = detail
                task["finished_at"] = _utc_now()
                task["updated_at"] = _utc_now()
                invalidated += 1
            if invalidated:
                self._save_tasks_locked()
            return invalidated

    def list_tasks(self):
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            tasks = [self._task_public(task) for task in self._tasks.values()]
        tasks.sort(key=lambda task: task["created_at"], reverse=True)
        return {"ok": True, "tasks": tasks}

    def tasks_for_client(self, client):
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            tasks = [
                self._task_public(task)
                for task in self._tasks.values()
                if task["client_id"] == client["client_id"]
                and (task["status"] in ACTIVE_STATES or task["status"] in TERMINAL_STATES)
            ]
        tasks.sort(key=lambda task: task["created_at"], reverse=True)
        active = [task for task in tasks if task["status"] in ACTIVE_STATES]
        recent = [task for task in tasks if task["status"] not in ACTIVE_STATES][:8]
        return {"ok": True, "tasks": active + recent}

    def _task_for_client(self, client, task_id):
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
            raise SharedWorkshopError("task id is required")
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task["client_id"] != client["client_id"]:
                raise SharedWorkshopError("No matching task is assigned to this client")
            return task

    def task_release(self, client, task_id):
        now = self._clock()
        with self._lock:
            task = self._task_for_client(client, task_id)
            self._expire_locked(now)
            if task["kind"] != "flash" or task["status"] not in ("pending", "accepted"):
                raise SharedWorkshopError("That task has no release to fetch")
            record, payload = self.get_release(task["release_id"])
            if record["manifest_sha256"] != task["manifest_sha256"]:
                raise SharedWorkshopError("The saved release no longer matches this task")
            return {
                "ok": True,
                "id": task["id"],
                "tag": task["tag"],
                "manifest_sha256": task["manifest_sha256"],
                "bundle_sha256": task["bundle_sha256"],
                "bytes": len(payload),
                "zip_b64": base64.b64encode(payload).decode("ascii"),
            }

    def accept_task(self, client, task_id, device_serial, manifest_sha256):
        now = self._clock()
        device_serial = _serial(device_serial)
        manifest = _digest(manifest_sha256, "manifest_sha256")
        with self._lock:
            task = self._task_for_client(client, task_id)
            self._expire_locked(now)
            if task["status"] != "pending":
                raise SharedWorkshopError("That task is not waiting for confirmation")
            if now - client["last_seen"] > CLIENT_ONLINE_SECONDS:
                raise SharedWorkshopError("The client heartbeat is stale; check the watch again")
            if device_serial != task["device_serial"]:
                raise SharedWorkshopError(
                    "The connected watch is not the watch this task is bound to"
                )
            if manifest != task["manifest_sha256"]:
                raise SharedWorkshopError("The release digest does not match this task")
            device = client["device"]
            if (
                device.get("state") != "ready"
                or device.get("serial") != device_serial
                or now - device.get("checked_at", 0) > DEVICE_FRESH_SECONDS
            ):
                raise SharedWorkshopError(
                    "The executing client must re-check the same watch immediately before "
                    "confirmation"
                )
            task["status"] = "accepted"
            task["accepted_at"] = _utc_now()
            task["updated_at"] = _utc_now()
            self._save_tasks_locked()
            return {"ok": True, "task": self._task_public(task)}

    def report_task(self, client, task_id, status, detail="", readback=None):
        if status not in ("running", "succeeded", "failed", "stopped"):
            raise SharedWorkshopError("task status is invalid")
        detail = _clean_text(detail or "", "detail", 512, allow_empty=True)
        if readback is not None:
            readback = _clean_text(readback, "readback", 1024, allow_empty=True)
        now = self._clock()
        with self._lock:
            task = self._task_for_client(client, task_id)
            self._expire_locked(now)
            current = task["status"]
            if current in TERMINAL_STATES:
                raise SharedWorkshopError("That task has already finished")
            if status == "running":
                if current != "accepted":
                    raise SharedWorkshopError(
                        "A write task can only run after its client accepted it"
                    )
                task["status"] = "running"
                task["started_at"] = _utc_now()
                task["started_epoch"] = now
                task["running_deadline_epoch"] = now + RUNNING_TASK_SECONDS
            elif current == "pending":
                if status not in ("stopped", "failed"):
                    raise SharedWorkshopError(
                        "A pending task cannot report that status before confirmation"
                    )
                task["status"] = status
                task["finished_at"] = _utc_now()
            else:
                task["status"] = status
                task["finished_at"] = _utc_now()
            if detail:
                task["detail"] = detail
            if readback is not None:
                task["readback"] = readback
            task["updated_at"] = _utc_now()
            self._save_tasks_locked()
            return {"ok": True, "task": self._task_public(task)}

    def reject_task(self, client, task_id, detail=""):
        detail = _clean_text(
            detail or "Rejected by the executing client", "detail", 512
        )
        now = self._clock()
        with self._lock:
            task = self._task_for_client(client, task_id)
            self._expire_locked(now)
            if task["status"] != "pending":
                raise SharedWorkshopError("That task is not waiting for confirmation")
            task["status"] = "rejected"
            task["detail"] = detail
            task["finished_at"] = _utc_now()
            task["updated_at"] = _utc_now()
            self._save_tasks_locked()
            return {"ok": True, "task": self._task_public(task)}

    def public_task(self, task_id):
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
            raise SharedWorkshopError("task id is required")
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            task = self._tasks.get(task_id)
            if task is None:
                raise SharedWorkshopError("Unknown task")
            return {"ok": True, "task": self._task_public(task)}
