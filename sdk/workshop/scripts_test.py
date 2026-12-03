import json

import pytest

import scripts


class Clock:
    def __init__(self, value=1_700_000_000.0):
        self.value = value

    def __call__(self):
        return self.value


def register(store, clock, client_id="1" * 32, name="Android 手机"):
    result = store.register_client(client_id, name, "android", "1")
    return store.authenticate_header(f"{client_id}.{result['client_secret']}")


def record(script_id, title="脚本", body="STRING Hello", revision=1, updated=1_700_000_000_000):
    return {
        "id": script_id,
        "title": title,
        "body": body,
        "revision": revision,
        "updated_at": updated,
    }


def test_body_limits_match_the_app_protocol():
    value = scripts.validate_script_body(
        "STRING Hello!\r\nDELAY 100\nCTRL c\nGUI ENTER\nUP"
    )
    assert value["body"] == "STRING Hello!\nDELAY 100\nCTRL c\nGUI ENTER\nUP"
    assert value["actions"] == 10
    assert value["total_duration_ms"] == 460

    for body in (
        "STRING 你好",
        "DELAY 30001",
        "DELAY 20000\nDELAY 10001",
        "MOUSE MOVE",
        "CTRL CTRL x",
        "GUI NOT_A_KEY",
        "STRING",
    ):
        with pytest.raises(scripts.ScriptError):
            scripts.validate_script_body(body)

    with pytest.raises(scripts.ScriptError):
        scripts.validate_script_body("STRING " + "a" * 506)
    assert len(scripts.validate_script_body("STRING " + "a" * 121)["body"]) == 128
    with pytest.raises(scripts.ScriptError):
        scripts.validate_script_body("STRING " + "a" * 122)
    assert scripts.validate_script_body("\n".join(["UP"] * 128))["actions"] == 128
    with pytest.raises(scripts.ScriptError):
        scripts.validate_script_body("\n".join(["UP"] * 129))
    assert scripts.validate_script_body("DELAY 29960\nCTRL a")["total_duration_ms"] == 30000
    with pytest.raises(scripts.ScriptError):
        scripts.validate_script_body("DELAY 29961\nCTRL a")


def test_keyboard_capabilities():
    for body in ("GUI", "WIN", "CTRL ALT x", "F12", "KP_ENTER"):
        assert scripts.validate_script_body(body)["actions"] == 1
        with pytest.raises(scripts.ScriptError):
            scripts.validate_script_body(body, capability="legacy")
    for body in ("WIN GUI", "CTRL++x", "F13", "x y"):
        with pytest.raises(scripts.ScriptError):
            scripts.validate_script_body(body)


def test_library_is_persistent_and_secret_is_not_plaintext(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    result = store.register_client("1" * 32, "Android 手机", "android", "1")
    secret = result["client_secret"]
    header = f"{'1' * 32}.{secret}"
    client = store.authenticate_header(header)
    store.sync_library(client, [record("a" * 32)])
    assert store.list_scripts(client)["scripts"][0]["title"] == "脚本"

    reopened = scripts.ScriptStore(tmp_path, clock=clock)
    assert reopened.authenticate_header(header) is not None
    raw = (tmp_path / "scripts.json").read_text(encoding="utf-8")
    assert secret not in raw
    assert "client_secret" not in raw


def test_add_uses_a_stable_id_and_keeps_one_previous_version(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    client = register(store, clock)
    task = store.create_task(client, "add", "新脚本", "STRING one")
    assert len(task["script_id"]) == 32
    assert task["status"] == "pending"
    applied = store.complete_task(client, task["id"], "applied", revision=1)
    assert applied["status"] == "applied"
    listed = store.list_scripts(client)["scripts"]
    assert listed[0]["id"] == task["script_id"]
    assert listed[0]["revision"] == 1

    second = store.create_task(
        client, "modify", "改名", "STRING two", task["script_id"]
    )
    store.complete_task(client, second["id"], "applied", revision=2)
    script = store.read_script(client, task["script_id"])["script"]
    assert script["id"] == task["script_id"]
    assert script["revision"] == 2
    assert script["title"] == "改名"
    assert script["body"] == "STRING two"
    assert script["previous_title"] == "新脚本"
    assert script["previous_body"] == "STRING one"

    with pytest.raises(scripts.ScriptError):
        store.create_task(client, "modify", "x", "UP", "b" * 32)
    with pytest.raises(scripts.ScriptError):
        store.create_task(client, "add", "x", "UP", task["script_id"])
    with pytest.raises(scripts.ScriptError):
        store.complete_task(client, second["id"], "applied", revision=3)


def test_multiple_online_libraries_need_an_explicit_client(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    first = register(store, clock)
    assert store.choose_client()["client_id"] == "1" * 32
    second = register(store, clock, client_id="2" * 32, name="Windows 电脑")
    with pytest.raises(scripts.ScriptTargetAmbiguous):
        store.choose_client()
    assert store.choose_client("2" * 32)["client_id"] == "2" * 32
    clock.value += scripts.CLIENT_ONLINE_SECONDS + 1
    with pytest.raises(scripts.ScriptError):
        store.choose_client("2" * 32)


def test_another_client_cannot_read_or_finish_a_script_task(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    first = register(store, clock)
    second = register(store, clock, client_id="2" * 32, name="Windows 电脑")
    task = store.create_task(first, "add", "脚本", "UP")
    with pytest.raises(scripts.ScriptError):
        store.complete_task(second, task["id"], "applied", revision=1)
    with pytest.raises(scripts.ScriptError):
        store.read_script(second, task["script_id"])


def test_pending_edits_expire_and_restart_never_marks_them_applied(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    client = register(store, clock)
    task = store.create_task(client, "add", "脚本", "UP")
    clock.value += scripts.SCRIPT_TASK_SECONDS + 1
    assert store.task(task["id"])["status"] == "expired"
    with pytest.raises(scripts.ScriptError):
        store.complete_task(client, task["id"], "applied", revision=1)

    pending = store.create_task(client, "add", "另一个", "DOWN")
    reopened = scripts.ScriptStore(tmp_path, clock=clock)
    value = reopened.task(pending["id"])
    assert value["status"] == "pending"
    applied = reopened.complete_task(client, pending["id"], "applied", revision=1)
    assert applied["status"] == "applied"
    assert reopened.task(pending["id"])["status"] == "applied"

    stale = store.create_task(client, "add", "第三个", "LEFT")
    clock.value += scripts.SCRIPT_TASK_SECONDS + 1
    assert store.task(stale["id"])["status"] == "expired"


def test_library_sync_rejects_paths_and_duplicate_ids(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    client = register(store, clock)
    with pytest.raises(scripts.ScriptError):
        store.sync_library(client, [record("a" * 32), record("a" * 32)])
    with pytest.raises(scripts.ScriptError):
        store.sync_library(client, [dict(record("a" * 32), path="/tmp/secret")])
    with pytest.raises(scripts.ScriptError):
        store.create_task(client, "add", "脚本", "STRING 你好")
    with pytest.raises(scripts.ScriptError):
        store.create_task(client, "add", "x" * 61, "UP")


def test_register_refuses_to_replace_an_existing_library_without_its_secret(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    first = store.register_client("1" * 32, "Android 手机", "android", "1")
    with pytest.raises(scripts.ScriptIdentityConflict):
        store.register_client("1" * 32, "Hijacker", "android", "1")
    with pytest.raises(scripts.ScriptIdentityConflict):
        store.register_client(
            "1" * 32, "Hijacker", "android", "1", current_secret="x" * 24
        )
    rotated = store.register_client(
        "1" * 32,
        "Android 手机",
        "android",
        "1",
        current_secret=first["client_secret"],
    )
    store.authenticate_header(f"{'1' * 32}.{rotated['client_secret']}")
    with pytest.raises(scripts.ScriptError):
        store.authenticate_header(f"{'1' * 32}.{first['client_secret']}")


def test_corrupt_script_store_is_kept_instead_of_silently_lost(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    register(store, clock)
    (tmp_path / "scripts.json").write_text("{not json", encoding="utf-8")
    reopened = scripts.ScriptStore(tmp_path, clock=clock)
    backups = list(tmp_path.glob("scripts.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"
    assert any("corrupt" in issue for issue in reopened.load_issues)


def test_modify_task_checks_the_base_revision_and_body_hash(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    client = register(store, clock)
    store.sync_library(
        client,
        [{"id": "a" * 32, "title": "旧", "body": "STRING old",
          "revision": 3, "updated_at": 1}],
    )
    task = store.create_task(client, "modify", "新", "STRING new", "a" * 32)
    assert task["base_revision"] == 3
    assert task["base_sha256"] == scripts._body_sha256("STRING old")
    store.sync_library(
        client,
        [{"id": "a" * 32, "title": "本地改过", "body": "STRING local",
          "revision": 4, "updated_at": 2}],
    )
    with pytest.raises(scripts.ScriptError, match="changed"):
        store.complete_task(
            client, task["id"], "applied", revision=4,
            body_sha256=scripts._body_sha256("STRING new"),
        )


def test_applied_task_replay_is_idempotent_and_keeps_one_record(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    client = register(store, clock)
    task = store.create_task(client, "add", "脚本", "STRING one")
    first = store.complete_task(client, task["id"], "applied", revision=1)
    again = store.complete_task(client, task["id"], "applied", revision=1)
    assert again["status"] == "applied"
    assert again["result"] == first["result"]
    assert len(store.list_scripts(client)["scripts"]) == 1
    with pytest.raises(scripts.ScriptError, match="already finished"):
        store.complete_task(client, task["id"], "applied", revision=2)


def test_lost_receipt_after_a_local_sync_still_finalizes_once(tmp_path):
    clock = Clock()
    store = scripts.ScriptStore(tmp_path, clock=clock)
    client = register(store, clock)
    store.sync_library(
        client,
        [{"id": "a" * 32, "title": "旧", "body": "STRING old",
          "revision": 1, "updated_at": 1}],
    )
    task = store.create_task(client, "modify", "新", "STRING new", "a" * 32)
    store.sync_library(
        client,
        [{"id": "a" * 32, "title": "新", "body": "STRING new",
          "revision": 2, "updated_at": 2, "previous_title": "旧",
          "previous_body": "STRING old"}],
    )
    applied = store.complete_task(
        client, task["id"], "applied", revision=2,
        body_sha256=scripts._body_sha256("STRING new"),
    )
    assert applied["status"] == "applied"
    again = store.complete_task(
        client, task["id"], "applied", revision=2,
        body_sha256=scripts._body_sha256("STRING new"),
    )
    assert again["status"] == "applied"
    script = store.read_script(client, "a" * 32)["script"]
    assert script["revision"] == 2
    assert script["previous_body"] == "STRING old"
