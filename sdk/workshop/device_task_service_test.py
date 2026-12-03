import pytest

import device_task_service
import shared_tasks

CLIENT = {"client_id": "1" * 32, "name": "Phone", "platform": "android"}
HEADER = f"{'1' * 32}.{'s' * 24}"
TASK = {"id": "2" * 32, "status": "pending"}
RELEASE = {"id": "a" * 64, "manifest_sha256": "a" * 64}
TARGET = {"client_id": "1" * 32, "device_serial": "208F398D4834"}


class FakeStore:
    def __init__(self):
        self.calls = []
        self.failures = {}
        self.client = dict(CLIENT)
        self.clients = {"ok": True, "clients": [dict(CLIENT)]}
        self.tasks = {"ok": True, "tasks": [dict(TASK)]}
        self.task = dict(TASK)
        self.checks = [dict(TASK)]
        self.target = dict(TARGET)
        self.created = dict(TASK)
        self.releases = [dict(RELEASE)]
        self.payload = b"zip-bytes"

    def _call(self, name, *arguments):
        self.calls.append((name, arguments))
        failure = self.failures.get(name)
        if failure is not None:
            raise failure

    def register_client(self, client_id, name, platform, app_version="", secret=None):
        self._call("register_client", client_id, name, platform, app_version, secret)
        return {"ok": True, "client_id": client_id}

    def authenticate_header(self, header):
        self._call("authenticate_header", header)
        return self.client

    def heartbeat(self, client, device):
        self._call("heartbeat", client, device)
        return {"ok": True}

    def public_clients(self):
        self._call("public_clients")
        return self.clients

    def list_tasks(self):
        self._call("list_tasks")
        return self.tasks

    def tasks_for_client(self, client):
        self._call("tasks_for_client", client)
        return self.tasks

    def task_release(self, client, task_id):
        self._call("task_release", client, task_id)
        return self.task

    def accept_task(self, client, task_id, device_serial, manifest_sha256):
        self._call("accept_task", client, task_id, device_serial, manifest_sha256)
        return {"ok": True, "task": dict(self.task)}

    def report_task(self, client, task_id, status, detail="", readback=None):
        self._call("report_task", client, task_id, status, detail, readback)
        return {"ok": True, "task": dict(self.task)}

    def reject_task(self, client, task_id, detail=""):
        self._call("reject_task", client, task_id, detail)
        return {"ok": True, "task": dict(self.task)}

    def request_checks(self, client_ids=None):
        self._call("request_checks", client_ids)
        return [dict(task) for task in self.checks]

    def choose_target(self, client_id=None, device_serial=None):
        self._call("choose_target", client_id, device_serial)
        return dict(self.target)

    def create_flash_task(self, release, target):
        self._call("create_flash_task", release, target)
        return dict(self.created)

    def list_releases(self):
        self._call("list_releases")
        return [dict(release) for release in self.releases]

    def get_release(self, release_id):
        self._call("get_release", release_id)
        return dict(RELEASE), self.payload


class Resolver:
    def __init__(self):
        self.calls = []
        self.result = dict(RELEASE)
        self.error = None

    def __call__(self, tag, manifest_sha256=None):
        self.calls.append((tag, manifest_sha256))
        if self.error is not None:
            raise self.error
        return dict(self.result)


@pytest.fixture
def service():
    store = FakeStore()
    resolver = Resolver()
    return device_task_service.DeviceTaskService(store, resolver), store, resolver


def test_registration_validates_fields_and_passes_the_header_secret(service):
    service, store, _ = service
    result = service.register_client(
        HEADER,
        {
            "client_id": "1" * 32,
            "name": "Phone",
            "platform": "android",
            "app_version": "1",
        },
    )
    assert result == {"ok": True, "client_id": "1" * 32}
    assert store.calls == [
        (
            "register_client",
            ("1" * 32, "Phone", "android", "1", "s" * 24),
        )
    ]

    store.calls.clear()
    with pytest.raises(device_task_service.DeviceTaskRequestError):
        service.register_client(HEADER, {"client_id": "1" * 32, "extra": True})
    assert store.calls == []


def test_registration_maps_identity_conflicts_and_invalid_fields(service):
    service, store, _ = service
    store.failures["register_client"] = shared_tasks.ClientIdentityConflict(
        "identity is already registered"
    )
    with pytest.raises(device_task_service.DeviceTaskConflictError):
        service.register_client(HEADER, {"client_id": "1" * 32, "name": "x", "platform": "android"})

    store.failures["register_client"] = shared_tasks.SharedWorkshopError(
        "client_id must be 32 lowercase hex characters"
    )
    with pytest.raises(device_task_service.DeviceTaskRequestError):
        service.register_client(HEADER, {"client_id": "bad"})


@pytest.mark.parametrize(
    "method,payload",
    [
        ("heartbeat", {"device": {}, "extra": True}),
        ("accept_task", {"device_serial": "1", "extra": True}),
        ("report_task", {"status": "running", "extra": True}),
        ("reject_task", {"detail": "x", "extra": True}),
        ("check", {"client_id": "1" * 32, "extra": True}),
        ("request_flash", {"tag": "local.1", "extra": True}),
    ],
)
def test_request_fields_are_rejected_before_the_store_is_used(service, method, payload):
    service, store, _ = service
    if method in ("accept_task", "report_task", "reject_task"):
        arguments = [HEADER, "2" * 32, payload]
    elif method == "heartbeat":
        arguments = [HEADER, payload]
    else:
        arguments = [payload]
    with pytest.raises(device_task_service.DeviceTaskRequestError):
        getattr(service, method)(*arguments)
    assert store.calls == []


def test_heartbeat_and_client_task_reads_map_authentication_to_identity(service):
    service, store, _ = service
    assert service.heartbeat(HEADER, {"device": {"state": "absent"}}) == {"ok": True}
    assert service.tasks_for_client(HEADER) == store.tasks
    failure = shared_tasks.SharedWorkshopError("client credentials are invalid")
    store.failures["authenticate_header"] = failure
    with pytest.raises(device_task_service.DeviceTaskIdentityError):
        service.heartbeat(HEADER, {"device": {}})
    with pytest.raises(device_task_service.DeviceTaskIdentityError):
        service.tasks_for_client(HEADER)

    store.failures.pop("authenticate_header")
    store.failures["heartbeat"] = shared_tasks.SharedWorkshopError("device is invalid")
    with pytest.raises(device_task_service.DeviceTaskIdentityError):
        service.heartbeat(HEADER, {"device": {}})


def test_task_release_and_results_pass_the_authenticated_client_and_payload(service):
    service, store, _ = service
    store.calls.clear()
    service.accept_task(
        HEADER,
        "2" * 32,
        {"device_serial": "208F398D4834", "manifest_sha256": "a" * 64},
    )
    service.report_task(
        HEADER,
        "2" * 32,
        {"status": "running", "detail": "writing", "readback": "serial=1"},
    )
    service.reject_task(HEADER, "2" * 32, {"detail": "user declined"})
    service.task_release(HEADER, "2" * 32)

    assert store.calls == [
        ("authenticate_header", (HEADER,)),
        (
            "accept_task",
            (store.client, "2" * 32, "208F398D4834", "a" * 64),
        ),
        ("authenticate_header", (HEADER,)),
        (
            "report_task",
            (store.client, "2" * 32, "running", "writing", "serial=1"),
        ),
        ("authenticate_header", (HEADER,)),
        ("reject_task", (store.client, "2" * 32, "user declined")),
        ("authenticate_header", (HEADER,)),
        ("task_release", (store.client, "2" * 32)),
    ]


@pytest.mark.parametrize(
    "method,arguments",
    [
        ("task_release", (HEADER, "2" * 32)),
        ("accept_task", (HEADER, "2" * 32, {})),
        ("report_task", (HEADER, "2" * 32, {"status": "running"})),
        ("reject_task", (HEADER, "2" * 32, {})),
    ],
)
def test_task_result_authentication_failures_are_conflicts(service, method, arguments):
    service, store, _ = service
    store.failures["authenticate_header"] = shared_tasks.SharedWorkshopError(
        "client credentials are invalid"
    )
    with pytest.raises(device_task_service.DeviceTaskConflictError):
        getattr(service, method)(*arguments)


@pytest.mark.parametrize("method", ["accept_task", "report_task", "reject_task"])
def test_task_results_for_another_client_are_reported_as_conflicts(service, method):
    service, store, _ = service
    store.failures[method] = shared_tasks.SharedWorkshopError(
        "No matching task is assigned to this client"
    )
    payload = {} if method != "report_task" else {"status": "running"}
    with pytest.raises(device_task_service.DeviceTaskConflictError):
        getattr(service, method)(HEADER, "2" * 32, payload)


def test_report_and_accept_defaults_are_not_rewritten(service):
    service, store, _ = service
    store.calls.clear()
    service.accept_task(HEADER, "2" * 32, {})
    service.report_task(HEADER, "2" * 32, {"status": "failed"})
    service.reject_task(HEADER, "2" * 32, {})
    assert ("accept_task", (store.client, "2" * 32, None, None)) in store.calls
    assert ("report_task", (store.client, "2" * 32, "failed", "", None)) in store.calls
    assert ("reject_task", (store.client, "2" * 32, "")) in store.calls


def test_check_requests_only_the_bound_client_and_merges_public_clients(service):
    service, store, _ = service
    result = service.check({"client_id": "1" * 32})
    assert store.calls[-2:] == [
        ("request_checks", (["1" * 32],)),
        ("public_clients", ()),
    ]
    assert result == {
        "ok": True,
        "tasks": [dict(TASK)],
        "clients": [dict(CLIENT)],
    }
    assert service.check({})["ok"] is True
    store.failures["request_checks"] = shared_tasks.SharedWorkshopError("client is not online")
    with pytest.raises(device_task_service.DeviceTaskRequestError):
        service.check({"client_id": "1" * 32})


def test_flash_request_resolves_release_then_target_then_creates_one_task(service):
    service, store, resolver = service
    result = service.request_flash(
        {
            "tag": "local.1",
            "manifest_sha256": "a" * 64,
            "client_id": "1" * 32,
            "device_serial": "208F398D4834",
        }
    )
    assert result == TASK
    assert resolver.calls == [("local.1", "a" * 64)]
    assert store.calls == [
        ("choose_target", ("1" * 32, "208F398D4834")),
        ("create_flash_task", (RELEASE, TARGET)),
    ]
    assert result is not store.created


def test_flash_request_maps_ambiguity_and_binding_failures(service):
    service, store, resolver = service
    store.failures["choose_target"] = shared_tasks.TargetAmbiguous("two watches are connected")
    with pytest.raises(device_task_service.DeviceTaskTargetAmbiguous):
        service.request_flash({"tag": "local.1"})

    store.failures.pop("choose_target")
    resolver.error = ValueError("No built or saved release has that exact tag")
    with pytest.raises(device_task_service.DeviceTaskConflictError):
        service.request_flash({"tag": "local.1"})

    resolver.error = None
    store.failures["create_flash_task"] = shared_tasks.SharedWorkshopError(
        "an active write request is already pending"
    )
    with pytest.raises(device_task_service.DeviceTaskConflictError):
        service.request_flash({"tag": "local.1"})


def test_library_reads_map_store_errors_to_not_found(service):
    service, store, _ = service
    assert service.library() == [dict(RELEASE)]
    record, payload = service.library_release("a" * 64)
    assert record == RELEASE
    assert payload == b"zip-bytes"

    store.failures["get_release"] = shared_tasks.SharedWorkshopError(
        "The saved release does not exist"
    )
    with pytest.raises(device_task_service.DeviceTaskNotFoundError):
        service.library_release("b" * 64)


def test_clients_and_all_tasks_are_read_through_the_service(service):
    service, store, _ = service
    assert service.clients() == store.clients
    assert service.tasks() == store.tasks


def test_header_secret_requires_the_client_header_shape():
    assert device_task_service.header_secret(HEADER) == "s" * 24
    assert device_task_service.header_secret(None) is None
    assert device_task_service.header_secret("not-a-client-header") is None
    assert device_task_service.header_secret("1" * 32) is None
