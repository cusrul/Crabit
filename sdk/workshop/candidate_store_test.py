from pathlib import Path

import pytest

import candidate_store


def candidate(root, index, **extra):
    stage = Path(root) / f"version-{index:012x}"
    stage.mkdir(parents=True)
    value = {
        "id": f"{index:032x}",
        "stage": str(stage),
        "created_at": f"2026-11-30T00:00:{index:02d}Z",
    }
    value.update(extra)
    return value


def test_capacity_evicts_oldest_temporary_stage_and_keeps_protected(tmp_path):
    store = candidate_store.CandidateStore(tmp_path, limit=3)
    first = candidate(tmp_path, 1)
    second = candidate(tmp_path, 2)
    third = candidate(tmp_path, 3)
    fourth = candidate(tmp_path, 4)
    for item in (first, second, third):
        store[item["id"]] = item

    store[fourth["id"]] = fourth
    assert store.reclaim(protected={third["id"]}) == [first["id"]]

    assert first["id"] not in store
    assert not Path(first["stage"]).exists()
    assert {second["id"], third["id"], fourth["id"]} <= set(store)
    assert Path(second["stage"]).is_dir()
    assert Path(third["stage"]).is_dir()
    assert Path(fourth["stage"]).is_dir()


@pytest.mark.parametrize("key", ["receipt", "published", "archived", "release"])
def test_returned_candidate_survives_a_referenced_internal_one(tmp_path, key):
    store = candidate_store.CandidateStore(tmp_path, limit=1)
    old = candidate(tmp_path, 1, **{key: {"kept": True}})
    new = candidate(tmp_path, 2)
    store[old["id"]] = old
    store[new["id"]] = new
    assert store.mark_handed_out(new["id"]) is True

    assert store.reclaim() == [old["id"]]
    assert new["id"] in store
    assert Path(new["stage"]).is_dir()
    assert not Path(old["stage"]).exists()


def test_every_returned_candidate_survives_and_capacity_is_reported(tmp_path):
    store = candidate_store.CandidateStore(tmp_path, limit=3)
    items = [candidate(tmp_path, index) for index in (1, 2, 3)]
    for item in items:
        store[item["id"]] = item
        assert store.mark_handed_out(item["id"]) is True

    assert store.can_admit() is False
    assert store.reclaim() == []
    assert all(item["id"] in store for item in items)
    assert all(Path(item["stage"]).is_dir() for item in items)

    released, reason = store.begin_release(items[0]["id"])
    assert reason is None
    assert released is items[0]
    store.finish_release(items[0]["id"])
    assert store.can_admit() is True


def test_release_is_refused_while_pinned_and_cannot_reuse_the_id(tmp_path):
    store = candidate_store.CandidateStore(tmp_path, limit=1)
    item = candidate(tmp_path, 1)
    store[item["id"]] = item
    assert store.pin(item["id"]) is True

    assert store.begin_release(item["id"]) == (None, "pinned")
    assert store.pinned(item["id"]) is True
    store.unpin(item["id"])
    released, reason = store.begin_release(item["id"])
    assert reason is None and released is item
    assert store.pin(item["id"]) is False
    store.abort_release(item["id"])
    assert store.pin(item["id"]) is True


def test_pinned_candidate_survives_until_the_preview_releases_it(tmp_path):
    store = candidate_store.CandidateStore(tmp_path, limit=1)
    old = candidate(tmp_path, 1)
    new = candidate(tmp_path, 2)
    store[old["id"]] = old
    assert store.pin(old["id"]) is True

    store[new["id"]] = new
    assert store.reclaim() == [new["id"]]
    assert old["id"] in store
    assert not Path(new["stage"]).exists()

    store.unpin(old["id"])
    replacement = candidate(tmp_path, 3)
    store[replacement["id"]] = replacement
    assert store.reclaim() == [old["id"]]
    assert old["id"] not in store
    assert not Path(old["stage"]).exists()
    assert replacement["id"] in store


def test_shared_preview_pin_keeps_the_candidate_until_the_last_client_ends(
    tmp_path,
):
    store = candidate_store.CandidateStore(tmp_path, limit=1)
    old = candidate(tmp_path, 1)
    replacement = candidate(tmp_path, 2)
    store[old["id"]] = old
    assert store.pin(old["id"]) is True
    assert store.pin(old["id"]) is True
    store[replacement["id"]] = replacement

    store.unpin(old["id"])
    assert store.reclaim() == [replacement["id"]]
    assert old["id"] in store

    store.unpin(old["id"])
    later = candidate(tmp_path, 3)
    store[later["id"]] = later
    assert store.reclaim() == [old["id"]]


def test_non_owned_stage_is_never_deleted(tmp_path):
    root = tmp_path / "owned"
    root.mkdir()
    outside = tmp_path / "version-000000000001"
    outside.mkdir()
    misleading = root / "not-a-stage"
    misleading.mkdir()
    store = candidate_store.CandidateStore(root, limit=0)
    store["1" * 32] = {
        "id": "1" * 32,
        "stage": str(outside),
        "created_at": "2026-11-30T00:00:01Z",
    }
    store["2" * 32] = {
        "id": "2" * 32,
        "stage": str(misleading),
        "created_at": "2026-11-30T00:00:02Z",
    }

    assert sorted(store.reclaim()) == ["1" * 32, "2" * 32]
    assert outside.is_dir()
    assert misleading.is_dir()
    assert not store


def test_discard_all_only_removes_owned_stages_and_empties_the_index(tmp_path):
    root = tmp_path / "owned"
    root.mkdir()
    owned = [candidate(root, index) for index in (1, 2)]
    outside = tmp_path / "version-000000000003"
    outside.mkdir()
    store = candidate_store.CandidateStore(root, limit=8)
    for item in owned:
        store[item["id"]] = item
    store["3" * 32] = {"id": "3" * 32, "stage": str(outside)}

    removed = store.discard_all()

    assert sorted(removed) == sorted(
        [item["id"] for item in owned] + ["3" * 32]
    )
    assert store == {}
    assert all(not Path(item["stage"]).exists() for item in owned)
    assert outside.is_dir()
