import hashlib
import json
from pathlib import Path
import threading
import time
import zipfile
import io

import pytest

import shared_tasks


class Clock:
    def __init__(self, value=1_700_000_000.0):
        self.value = value

    def __call__(self):
        return self.value


def payload(version="0.3.0-local.1a2b3c4d"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"schema": 1, "version": version}, separators=(",", ":")),
        )
        for name in ("app.bin", "bw16.bin", "bw16-extension.bin", "receipt.json", "README.txt"):
            archive.writestr(name, b"x")
    return buffer.getvalue()


def saved(store, tag="local-0.3.0-local.1a2b3c4d"):
    body = payload()
    release = store.save_release(tag, hashlib.sha256(b'{"schema":1}').hexdigest(), body)
    return release


def ready(clock, serial="208F398D4834", **extra):
    value = {
        "state": "ready",
        "serial": serial,
        "scheme": "a7",
        "layout": 3,
        "build": "a" * 32,
        "checked_at": int(clock.value),
    }
    value.update(extra)
    return value


def register(store, clock, client_id="1" * 32, name="Android 手机", platform="android"):
    result = store.register_client(client_id, name, platform, "1")
    client = store.authenticate_client(client_id, result["client_secret"])
    return client, result["client_secret"]


def test_library_survives_a_new_store_and_rejects_tampering(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    release = saved(store)
    assert release["tag"] == "local-0.3.0-local.1a2b3c4d"

    reopened = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    assert reopened.find_release(release["tag"])["manifest_sha256"] == release["manifest_sha256"]
    record, body = reopened.get_release(release["id"])
    assert record["bytes"] == len(body)

    path = tmp_path / "releases" / f"{release['id']}.zip"
    path.write_bytes(path.read_bytes() + b"tampered")
    with pytest.raises(shared_tasks.SharedWorkshopError):
        reopened.get_release(release["id"])


def test_clients_report_fresh_and_stale_checks_with_authorization_state(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, secret = register(store, clock)
    store.heartbeat(client, ready(clock, serial="208F398D4834"))
    listed = store.public_clients()["clients"]
    assert listed[0]["online"] is True
    assert listed[0]["device"]["fresh"] is True
    assert listed[0]["device"]["serial"] == "208F398D4834"

    clock.value += shared_tasks.DEVICE_FRESH_SECONDS + 1
    store.heartbeat(client, ready(clock, serial="208F398D4834"))
    assert store.public_clients()["clients"][0]["device"]["fresh"] is True

    other, _ = register(store, clock, client_id="2" * 32)
    store.heartbeat(
        other,
        {
            "state": "unauthorized",
            "checked_at": int(clock.value),
            "detail": "需要允许 USB 访问",
        },
    )
    clients = {item["client_id"]: item for item in store.public_clients()["clients"]}
    assert clients["2" * 32]["device"]["state"] == "unauthorized"
    with pytest.raises(shared_tasks.SharedWorkshopError) as error:
        store.choose_target(client_id="2" * 32)
    assert "authoriz" in str(error.value).lower() or "授权" in str(error.value)


def test_one_fresh_watch_is_selected_but_two_require_a_user_choice(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    first, _ = register(store, clock)
    store.heartbeat(first, ready(clock, serial="208F398D4834"))
    target = store.choose_target()
    assert target["client_id"] == first["client_id"]
    assert target["device_serial"] == "208F398D4834"

    second, _ = register(store, clock, client_id="2" * 32, name="Windows 电脑", platform="windows")
    store.heartbeat(second, ready(clock, serial="108F398D4834"))
    with pytest.raises(shared_tasks.TargetAmbiguous):
        store.choose_target()
    assert store.choose_target(device_serial="108F398D4834")["client_id"] == second["client_id"]
    assert store.choose_target(client_id=first["client_id"])["device_serial"] == "208F398D4834"


def test_flash_task_is_bound_and_cannot_be_replayed_or_confirmed_by_ai(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, secret = register(store, clock)
    store.heartbeat(client, ready(clock))
    release = saved(store)
    target = store.choose_target()
    task = store.create_flash_task(release, target)
    assert task["status"] == "pending"
    assert task["device_serial"] == "208F398D4834"

    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.accept_task(client, task["id"], "999999999999", release["manifest_sha256"])
    clock.value += 1
    store.heartbeat(client, ready(clock))
    accepted = store.accept_task(
        client, task["id"], "208F398D4834", release["manifest_sha256"]
    )
    assert accepted["task"]["status"] == "accepted"
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.accept_task(
            client, task["id"], "208F398D4834", release["manifest_sha256"]
        )
    store.report_task(client, task["id"], "running", "writing")
    store.report_task(client, task["id"], "succeeded", "done", "serial=208F398D4834")
    assert store.public_task(task["id"])["task"]["status"] == "succeeded"
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.report_task(client, task["id"], "succeeded", "again")


def test_disconnected_client_interrupts_an_active_write_without_success(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, secret = register(store, clock)
    store.heartbeat(client, ready(clock))
    release = saved(store)
    task = store.create_flash_task(release, store.choose_target())
    store.accept_task(client, task["id"], "208F398D4834", release["manifest_sha256"])
    store.report_task(client, task["id"], "running", "writing")

    clock.value += shared_tasks.CLIENT_LOST_SECONDS + 1
    status = store.public_task(task["id"])["task"]
    assert status["status"] == "interrupted"
    assert "success" in status["detail"].lower()
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.accept_task(client, task["id"], "208F398D4834", release["manifest_sha256"])


def test_pending_task_expires_and_another_client_cannot_read_it(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    first, first_secret = register(store, clock)
    store.heartbeat(first, ready(clock))
    second, second_secret = register(
        store, clock, client_id="2" * 32, name="Windows 电脑", platform="windows"
    )
    release = saved(store)
    task = store.create_flash_task(release, store.choose_target(client_id=first["client_id"]))
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.task_release(second, task["id"])
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.accept_task(second, task["id"], "208F398D4834", release["manifest_sha256"])
    clock.value += shared_tasks.FLASH_TASK_SECONDS + 1
    assert store.public_task(task["id"])["task"]["status"] == "expired"


def test_restart_never_reports_an_unfinished_task_as_success(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    release = saved(store)
    task = store.create_flash_task(release, store.choose_target())
    store.accept_task(client, task["id"], "208F398D4834", release["manifest_sha256"])

    reopened = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    status = reopened.public_task(task["id"])["task"]
    assert status["status"] == "interrupted"
    assert "restarted" in status["detail"].lower()


def test_register_refuses_to_replace_an_existing_client_without_its_secret(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, secret = register(store, clock)
    with pytest.raises(shared_tasks.ClientIdentityConflict):
        store.register_client(
            client["client_id"], "Hijacker", "android", "1"
        )
    with pytest.raises(shared_tasks.ClientIdentityConflict):
        store.register_client(
            client["client_id"], "Hijacker", "android", "1", secret="x" * 24
        )
    rotated = store.register_client(
        client["client_id"],
        "Android 手机",
        "android",
        "1",
        secret=secret,
    )
    store.authenticate_client(client["client_id"], rotated["client_secret"])
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.authenticate_client(client["client_id"], secret)


def test_serial_case_is_normalised_for_binding_and_targeting(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock, serial="208f398d4834"))
    assert store.public_clients()["clients"][0]["device"]["serial"] == "208F398D4834"
    assert (
        store.choose_target(device_serial="208F398D4834")["client_id"]
        == client["client_id"]
    )
    release = saved(store)
    task = store.create_flash_task(release, store.choose_target())
    store.accept_task(
        client, task["id"], "208f398d4834", release["manifest_sha256"]
    )


def test_long_multiline_results_are_cleaned_instead_of_sticking_running(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(
        client,
        ready(clock, detail="授权失败\n第二行\r\n" + "x" * 400),
    )
    release = saved(store)
    task = store.create_flash_task(release, store.choose_target())
    store.accept_task(client, task["id"], "208F398D4834", release["manifest_sha256"])
    store.report_task(client, task["id"], "running", "开始\n写入\r\n" + "y" * 900)
    running = store.public_task(task["id"])["task"]
    assert running["status"] == "running"
    assert "\n" not in running["detail"] and len(running["detail"]) <= 512
    store.report_task(
        client,
        task["id"],
        "succeeded",
        "完成\n回读\n" + "z" * 900,
        "serial=208F398D4834\n" + "r" * 2000,
    )
    succeeded = store.public_task(task["id"])["task"]
    assert succeeded["status"] == "succeeded"
    assert "\n" not in succeeded["detail"] and len(succeeded["detail"]) <= 512
    assert "\r" not in succeeded["readback"] and len(succeeded["readback"]) <= 1024


def test_running_write_gets_a_conservative_deadline(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    release = saved(store)
    task = store.create_flash_task(release, store.choose_target())
    store.accept_task(client, task["id"], "208F398D4834", release["manifest_sha256"])
    store.report_task(client, task["id"], "running", "writing")
    clock.value += shared_tasks.RUNNING_TASK_SECONDS + 1
    store.heartbeat(client, ready(clock))
    status = store.public_task(task["id"])["task"]
    assert status["status"] == "interrupted"
    assert "deadline" in status["detail"].lower()


def test_corrupt_tasks_file_is_kept_instead_of_silently_lost(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    release = saved(store)
    task = store.create_flash_task(release, store.choose_target())
    (tmp_path / "tasks.json").write_text("{not json", encoding="utf-8")
    reopened = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    backups = list(tmp_path.glob("tasks.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"
    assert any("corrupt" in issue for issue in reopened.load_issues)
    assert reopened.list_tasks()["tasks"] == []


def test_find_release_is_locked_and_returns_a_copy(tmp_path):
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=Clock())
    release = saved(store)
    found = store.find_release(release["tag"])
    found["tag"] = "changed"
    assert store.find_release(release["tag"])["tag"] == release["tag"]

    store._lock.acquire()
    outcome = {}

    def lookup():
        outcome["release"] = store.find_release(release["tag"])

    thread = threading.Thread(target=lookup)
    try:
        thread.start()
        thread.join(0.2)
        assert thread.is_alive()
    finally:
        store._lock.release()
    thread.join(2.0)
    assert not thread.is_alive()
    assert outcome["release"]["id"] == release["id"]


def test_library_capacity_evicts_the_oldest_unreferenced_release(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(shared_tasks, "MAX_LIBRARY", 3)
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    releases = [
        store.save_release(
            f"local-capacity.{index}",
            f"{index + 1:064x}",
            payload(version=f"0.3.0-local.capacity{index}"),
        )
        for index in range(3)
    ]
    fourth = store.save_release(
        "local-capacity.4", f"{4:064x}", payload(version="0.3.0-local.capacity4")
    )

    kept = {record["id"] for record in store.list_releases()}
    assert len(kept) == 3
    assert releases[0]["id"] not in kept
    assert fourth["id"] in kept
    assert not (tmp_path / "releases" / f"{releases[0]['id']}.zip").exists()
    assert (tmp_path / "releases" / f"{fourth['id']}.zip").is_file()
    index = json.loads((tmp_path / "library.json").read_text(encoding="utf-8"))
    assert {record["id"] for record in index["releases"]} == kept


def test_library_capacity_keeps_a_release_needed_by_an_active_task(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(shared_tasks, "MAX_LIBRARY", 3)
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    releases = [
        store.save_release(
            f"local-protect.{index}",
            f"{index + 11:064x}",
            payload(version=f"0.3.0-local.protect{index}"),
        )
        for index in range(3)
    ]
    task = store.create_flash_task(releases[0], store.choose_target())
    fourth = store.save_release(
        "local-protect.4", f"{14:064x}", payload(version="0.3.0-local.protect4")
    )

    kept = {record["id"] for record in store.list_releases()}
    assert releases[0]["id"] in kept
    assert releases[1]["id"] not in kept
    assert fourth["id"] in kept
    assert (tmp_path / "releases" / f"{releases[0]['id']}.zip").is_file()
    assert task["manifest_sha256"] == releases[0]["manifest_sha256"]
    store.task_release(client, task["id"])


def test_create_flash_task_refuses_a_release_trimmed_after_lookup(tmp_path, monkeypatch):
    monkeypatch.setattr(shared_tasks, "MAX_LIBRARY", 1)
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    first = saved(store)
    lookup = store.find_release(first["tag"])
    target = store.choose_target()
    trimmed = store.save_release(
        "local-0.3.0-local.trimmed",
        "f" * 64,
        payload(version="0.3.0-local.trimmed"),
    )
    assert trimmed["id"] in {record["id"] for record in store.list_releases()}
    assert first["id"] not in {record["id"] for record in store.list_releases()}

    with pytest.raises(shared_tasks.SharedWorkshopError, match="no longer available"):
        store.create_flash_task(lookup, target)


def test_create_flash_task_refuses_a_release_with_a_missing_zip(tmp_path, monkeypatch):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    release = saved(store)
    target = store.choose_target()
    (tmp_path / "releases" / f"{release['id']}.zip").unlink()

    with pytest.raises(shared_tasks.SharedWorkshopError, match="no longer available"):
        store.create_flash_task(release, target)


def test_get_release_holds_the_lock_while_reading_the_zip(tmp_path, monkeypatch):
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=Clock())
    release = saved(store)
    entered = threading.Event()
    proceed = threading.Event()
    real_read = Path.read_bytes

    def slow_read(path):
        if path.name == f"{release['id']}.zip":
            entered.set()
            assert proceed.wait(5.0)
        return real_read(path)

    monkeypatch.setattr(Path, "read_bytes", slow_read)
    outcome = {}

    def read_release():
        outcome["release"] = store.get_release(release["id"])

    reader = threading.Thread(target=read_release)
    reader.start()
    assert entered.wait(2.0)

    monkeypatch.setattr(shared_tasks, "MAX_LIBRARY", 1)

    def save_another():
        outcome["saved"] = store.save_release(
            "local-0.3.0-local.while-reading",
            "e" * 64,
            payload(version="0.3.0-local.while-reading"),
        )

    saver = threading.Thread(target=save_another)
    saver.start()
    try:
        time.sleep(0.2)
        assert saver.is_alive()
    finally:
        proceed.set()
    reader.join(2.0)
    saver.join(2.0)

    assert not reader.is_alive()
    assert not saver.is_alive()
    record, body = outcome["release"]
    assert record["id"] == release["id"]
    assert hashlib.sha256(body).hexdigest() == release["bundle_sha256"]
    assert outcome["saved"]["id"] in {item["id"] for item in store.list_releases()}


def test_library_refuses_to_evict_releases_still_needed_by_active_tasks(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(shared_tasks, "MAX_LIBRARY", 2)
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    releases = [
        store.save_release(
            f"local-full.{index}",
            f"{index + 21:064x}",
            payload(version=f"0.3.0-local.full{index}"),
        )
        for index in range(2)
    ]
    tasks = [
        store.create_flash_task(release, store.choose_target())
        for release in releases
    ]
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.save_release(
            "local-full.4", f"{24:064x}", payload(version="0.3.0-local.full4")
        )
    kept = {record["id"] for record in store.list_releases()}
    assert kept == {release["id"] for release in releases}
    assert len(kept) == 2
    assert {task["manifest_sha256"] for task in tasks} == {
        release["manifest_sha256"] for release in releases
    }
    assert not (tmp_path / "releases" / f"{24:064x}.zip").exists()
    assert len(list((tmp_path / "releases").glob("*.zip"))) == 2


def test_library_index_failure_keeps_new_zip_out_and_memory_consistent(
    tmp_path, monkeypatch
):
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=Clock())
    first = saved(store)
    original = shared_tasks._atomic_write

    def fail_index(path, body):
        if Path(path).name == "library.json":
            raise OSError("index unavailable")
        return original(path, body)

    monkeypatch.setattr(shared_tasks, "_atomic_write", fail_index)
    with pytest.raises(OSError):
        store.save_release(
            "local-index-failure.1",
            "d" * 64,
            payload(version="0.3.0-local.indexfailure"),
        )

    assert [record["id"] for record in store.list_releases()] == [first["id"]]
    assert store.find_release(first["tag"])["id"] == first["id"]
    assert not (tmp_path / "releases" / f"{'d' * 64}.zip").exists()
    assert not list(tmp_path.glob("*.tmp"))
    reopened = shared_tasks.SharedWorkshopStore(tmp_path, clock=Clock())
    assert [record["id"] for record in reopened.list_releases()] == [first["id"]]


def test_saving_the_same_manifest_is_idempotent_and_keeps_one_zip(tmp_path):
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=Clock())
    first = saved(store)
    second = store.save_release(
        first["tag"], first["manifest_sha256"], payload()
    )
    assert second == first
    assert len(store.list_releases()) == 1
    assert len(list((tmp_path / "releases").glob("*.zip"))) == 1

    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.save_release(
            "local-0.3.0-local.other",
            first["manifest_sha256"],
            payload(version="0.3.0-local.other"),
        )
    assert [record["id"] for record in store.list_releases()] == [first["id"]]


def test_invalidate_pending_expires_only_unconfirmed_tasks(tmp_path):
    clock = Clock()
    store = shared_tasks.SharedWorkshopStore(tmp_path, clock=clock)
    client, _ = register(store, clock)
    store.heartbeat(client, ready(clock))
    first = saved(store)
    pending = store.create_flash_task(first, store.choose_target())
    second = store.save_release(
        "local-0.3.0-local.second",
        "e" * 64,
        payload(version="0.3.0-local.second"),
    )
    accepted = store.create_flash_task(second, store.choose_target())
    store.accept_task(
        client, accepted["id"], "208F398D4834", second["manifest_sha256"]
    )

    assert store.invalidate_pending("shutdown") == 1
    assert store.public_task(pending["id"])["task"]["status"] == "expired"
    assert store.public_task(accepted["id"])["task"]["status"] == "accepted"
    with pytest.raises(shared_tasks.SharedWorkshopError):
        store.accept_task(
            client, pending["id"], "208F398D4834", first["manifest_sha256"]
        )
