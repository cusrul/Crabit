"""Orchestration for paired device clients and their firmware tasks."""

from __future__ import annotations

import shared_tasks

REGISTER_FIELDS = frozenset({"client_id", "name", "platform", "app_version"})
HEARTBEAT_FIELDS = frozenset({"device"})
ACCEPT_FIELDS = frozenset({"device_serial", "manifest_sha256"})
REPORT_FIELDS = frozenset({"status", "detail", "readback"})
REJECT_FIELDS = frozenset({"detail"})
CHECK_FIELDS = frozenset({"client_id"})
FLASH_FIELDS = frozenset({"tag", "manifest_sha256", "client_id", "device_serial"})


class DeviceTaskError(Exception):
    pass


class DeviceTaskRequestError(DeviceTaskError):
    pass


class DeviceTaskIdentityError(DeviceTaskError):
    pass


class DeviceTaskConflictError(DeviceTaskError):
    pass


class DeviceTaskTargetAmbiguous(DeviceTaskConflictError):
    pass


class DeviceTaskNotFoundError(DeviceTaskConflictError):
    pass


def header_secret(header):
    if not isinstance(header, str):
        return None
    match = shared_tasks.CLIENT_HEADER_RE.fullmatch(header)
    return match.group(2) if match is not None else None


class DeviceTaskService:
    def __init__(self, store, resolve_release):
        self.store = store
        self._resolve_release = resolve_release

    @staticmethod
    def _payload(payload, allowed):
        if not isinstance(payload, dict) or set(payload) - set(allowed):
            raise DeviceTaskRequestError("unexpected request fields")
        return payload

    def register_client(self, header, payload):
        payload = self._payload(payload, REGISTER_FIELDS)
        try:
            return self.store.register_client(
                payload.get("client_id"),
                payload.get("name"),
                payload.get("platform"),
                payload.get("app_version", ""),
                secret=header_secret(header),
            )
        except shared_tasks.ClientIdentityConflict as error:
            raise DeviceTaskConflictError(str(error)) from error
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskRequestError(str(error)) from error

    def heartbeat(self, header, payload):
        payload = self._payload(payload, HEARTBEAT_FIELDS)
        try:
            client = self.store.authenticate_header(header)
            return self.store.heartbeat(client, payload.get("device"))
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskIdentityError(str(error)) from error

    def clients(self):
        return self.store.public_clients()

    def tasks(self):
        return self.store.list_tasks()

    def tasks_for_client(self, header):
        try:
            client = self.store.authenticate_header(header)
            return self.store.tasks_for_client(client)
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskIdentityError(str(error)) from error

    def task_release(self, header, task_id):
        try:
            client = self.store.authenticate_header(header)
            return self.store.task_release(client, task_id)
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskConflictError(str(error)) from error

    def accept_task(self, header, task_id, payload):
        payload = self._payload(payload, ACCEPT_FIELDS)
        try:
            client = self.store.authenticate_header(header)
            return self.store.accept_task(
                client,
                task_id,
                payload.get("device_serial"),
                payload.get("manifest_sha256"),
            )
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskConflictError(str(error)) from error

    def report_task(self, header, task_id, payload):
        payload = self._payload(payload, REPORT_FIELDS)
        try:
            client = self.store.authenticate_header(header)
            return self.store.report_task(
                client,
                task_id,
                payload.get("status"),
                payload.get("detail", ""),
                payload.get("readback"),
            )
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskConflictError(str(error)) from error

    def reject_task(self, header, task_id, payload):
        payload = self._payload(payload, REJECT_FIELDS)
        try:
            client = self.store.authenticate_header(header)
            return self.store.reject_task(client, task_id, payload.get("detail", ""))
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskConflictError(str(error)) from error

    def check(self, payload):
        payload = self._payload(payload, CHECK_FIELDS)
        client_id = payload.get("client_id")
        try:
            tasks = self.store.request_checks(None if client_id is None else [client_id])
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskRequestError(str(error)) from error
        return {"ok": True, "tasks": tasks, **self.store.public_clients()}

    def request_flash(self, payload):
        payload = self._payload(payload, FLASH_FIELDS)
        try:
            release = self._resolve_release(payload.get("tag"), payload.get("manifest_sha256"))
            target = self.store.choose_target(
                payload.get("client_id"), payload.get("device_serial")
            )
            return self.store.create_flash_task(release, target)
        except shared_tasks.TargetAmbiguous as error:
            raise DeviceTaskTargetAmbiguous(str(error)) from error
        except (shared_tasks.SharedWorkshopError, ValueError) as error:
            raise DeviceTaskConflictError(str(error)) from error

    def library(self):
        return self.store.list_releases()

    def library_release(self, release_id):
        try:
            return self.store.get_release(release_id)
        except shared_tasks.SharedWorkshopError as error:
            raise DeviceTaskNotFoundError(str(error)) from error
