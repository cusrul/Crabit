"""Tests for the workshop firmware release manifest; no network and no device."""

import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import firmware_release as release  # noqa: E402


def _artifact(role, file_name, **extra):
    data = {
        "role": role,
        "target": "stm32-watch-a7",
        "file": file_name,
        "sha256": "a" * 64,
        "bytes": 1024,
    }
    data.update(extra)
    return data


def _manifest():
    return {
        "schema": 1,
        "version": "0.3.0",
        "channel": "preview",
        "published_at": "2026-11-24T00:00:00Z",
        "source": {"commit": "0123456789abcdef", "tag": "v0.3.0"},
        "flash_scheme": "a7",
        "layout": "stm32-a7-three-page-v3",
        "layout_id": 3,
        "artifacts": [
            _artifact(
                "app",
                "stm32-app.elf",
                app={"id": "timer", "title": "Timer"},
                build_id="0" * 32,
                write={
                    "scheme": "a7",
                    "writes": ["app", "commit"],
                    "preserves": ["boot", "identity", "kv", "store", "settings"],
                },
                compat={"layout_id": 3},
            ),
            _artifact(
                "full",
                "stm32-full.elf",
                target="stm32l432cb-swd",
                bytes=466336,
                write={"scheme": "swd", "address": "0x08000000"},
            ),
            _artifact(
                "bw16-main",
                "bw16-main.bin",
                target="bw16-experience",
                bytes=958464,
                pair="bw16-1",
                write={"scheme": "bw16-pair", "address": "0x08006000", "length": 0xF4000},
            ),
            _artifact(
                "bw16-extension",
                "bw16-extension.bin",
                target="bw16-experience",
                pair="bw16-1",
                write={"scheme": "bw16-pair", "address": "0x08107000", "length": 0xF2000},
            ),
            _artifact(
                "bw16-report",
                "bw16-report.json",
                target="bw16-experience",
                pair="bw16-1",
            ),
            _artifact(
                "bw16-inputs",
                "bw16-inputs.json",
                target="bw16-experience",
                pair="bw16-1",
            ),
        ],
        "bw16": {"flashloader_sha256": "b" * 64},
    }


def test_accepts_a_complete_release():
    manifest = release.validate_manifest(_manifest())
    assert manifest["version"] == "0.3.0"
    assert release.select_artifacts(manifest, role="app")[0]["app"]["id"] == "timer"
    pair = release.pair_artifacts(manifest, "bw16-1")
    assert set(pair) == {"main", "extension", "report", "inputs"}
    assert pair["main"]["file"] == "bw16-main.bin"


def test_rejects_duplicate_file_names():
    data = _manifest()
    data["artifacts"].append(_artifact("full", "stm32-app.elf",
                                       write={"scheme": "swd", "address": "0x08000000"}))
    with pytest.raises(release.ManifestError, match="duplicates"):
        release.validate_manifest(data)


def test_rejects_a_pair_without_its_build_inputs():
    manifest = _manifest()
    manifest["artifacts"] = [
        artifact for artifact in manifest["artifacts"]
        if artifact["role"] != "bw16-inputs"
    ]
    with pytest.raises(release.ManifestError, match="exactly"):
        release.validate_manifest(manifest)


def test_bw16_images_need_the_loader_pin():
    manifest = _manifest()
    del manifest["bw16"]
    with pytest.raises(release.ManifestError, match="bw16"):
        release.validate_manifest(manifest)


def test_a_release_without_bw16_needs_no_loader_pin():
    manifest = _manifest()
    manifest["artifacts"] = [
        artifact for artifact in manifest["artifacts"]
        if not artifact["role"].startswith("bw16-")
    ]
    del manifest["bw16"]
    release.validate_manifest(manifest)


def test_rejects_incomplete_bw16_pair():
    data = _manifest()
    data["artifacts"] = [a for a in data["artifacts"] if a["role"] != "bw16-report"]
    with pytest.raises(release.ManifestError, match="exactly"):
        release.validate_manifest(data)


def test_app_requires_app_id_and_exact_preservation_set():
    data = _manifest()
    del data["artifacts"][0]["app"]
    with pytest.raises(release.ManifestError, match=r"\.app"):
        release.validate_manifest(data)

    data = _manifest()
    data["artifacts"][0]["write"]["preserves"] = ["boot", "identity"]
    with pytest.raises(release.ManifestError, match="preserves"):
        release.validate_manifest(data)


def test_app_cannot_claim_another_scheme():
    data = _manifest()
    data["artifacts"][0]["write"]["scheme"] = "a8"
    with pytest.raises(release.ManifestError, match="scheme=a7"):
        release.validate_manifest(data)


def test_full_image_must_start_at_flash_base():
    data = _manifest()
    data["artifacts"][1]["write"]["address"] = "0x08004000"
    with pytest.raises(release.ManifestError, match="0x08000000"):
        release.validate_manifest(data)


def test_file_names_cannot_escape_the_asset_folder():
    data = _manifest()
    data["artifacts"][0]["file"] = "../stm32-app.elf"
    with pytest.raises(release.ManifestError, match="bare file name"):
        release.validate_manifest(data)


def test_unknown_role_is_rejected_instead_of_guessed():
    data = _manifest()
    data["artifacts"][0]["role"] = "firmware"
    with pytest.raises(release.ManifestError, match="role"):
        release.validate_manifest(data)


def test_verify_file_checks_size_and_hash(tmp_path):
    payload = b"firmware"
    path = tmp_path / "stm32-app.elf"
    path.write_bytes(payload)
    artifact = _artifact("app", "stm32-app.elf",
                         sha256=hashlib.sha256(payload).hexdigest(),
                         bytes=len(payload),
                         app={"id": "timer"}, write={
                             "scheme": "a7", "writes": ["app", "commit"],
                             "preserves": ["boot", "identity", "kv", "store", "settings"]})
    release.verify_file(artifact, path)

    artifact["bytes"] += 1
    with pytest.raises(release.ManifestError, match="size"):
        release.verify_file(artifact, path)
    artifact["bytes"] -= 1
    artifact["sha256"] = "b" * 64
    with pytest.raises(release.ManifestError, match="SHA-256"):
        release.verify_file(artifact, path)


def test_asset_url_is_tag_pinned():
    assert release.artifact_url(
        "cusrul/Crabit", "v0.3.0", "stm32-app.elf"
    ) == "https://github.com/cusrul/Crabit/releases/download/v0.3.0/stm32-app.elf"


def test_cli_prints_the_workshop_summary(tmp_path, capsys):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(_manifest()), encoding="utf-8")
    assert release.main([str(path), "--summary"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["flash_scheme"] == "a7"
    assert [a["role"] for a in printed["artifacts"][:2]] == ["app", "full"]

    broken = copy.deepcopy(_manifest())
    broken["schema"] = 2
    path.write_text(json.dumps(broken), encoding="utf-8")
    assert release.main([str(path)]) == 1
    assert "manifest rejected" in capsys.readouterr().err


COMMIT = "a" * 40
IMAGE = "sha256:" + "b" * 64


def _sourced():
    data = _manifest()
    data["source"] = {"commit": COMMIT, "sdk_image": IMAGE, "tag": "v0.3.0"}
    return data


def test_a_manifest_without_source_is_still_readable():
    data = _manifest()
    del data["source"]
    assert release.validate_manifest(data)["version"] == "0.3.0"


def test_a_manifest_without_a_timestamp_is_still_readable():
    data = _manifest()
    del data["published_at"]
    release.validate_manifest(data)


def test_a_short_commit_is_still_readable_without_strict_source():
    data = _manifest()
    data["source"]["commit"] = "0123456789abcdef"
    release.validate_manifest(data)


def test_strict_source_requires_the_field():
    data = _manifest()
    del data["source"]
    with pytest.raises(release.ManifestError, match="source"):
        release.validate_manifest(data, require_source=True)


def test_strict_source_requires_a_full_commit_and_image():
    data = _sourced()
    data["source"]["commit"] = "0123456789abcdef"
    with pytest.raises(release.ManifestError, match=r"source\.commit"):
        release.validate_manifest(data, require_source=True)

    data = _sourced()
    del data["source"]["sdk_image"]
    with pytest.raises(release.ManifestError, match=r"source\.sdk_image"):
        release.validate_manifest(data, require_source=True)


@pytest.mark.parametrize("source", [{}, None, [], "a" * 40, {"tag": "v0.3.0"}])
def test_strict_source_rejects_empty_or_wrong_shapes(source):
    data = _manifest()
    data["source"] = source
    with pytest.raises(release.ManifestError, match="source"):
        release.validate_manifest(data, require_source=True)


def test_strict_source_accepts_a_complete_declaration():
    manifest = release.validate_manifest(_sourced(), require_source=True)
    assert manifest["source"]["commit"] == COMMIT


@pytest.mark.parametrize("image", ["crabit-sdk-a7:local", "", "sha256:" + "B" * 64, 7, None])
def test_an_image_id_is_checked_wherever_it_appears(image):
    data = _manifest()
    data["source"]["sdk_image"] = image
    with pytest.raises(release.ManifestError, match=r"source\.sdk_image"):
        release.validate_manifest(data)


@pytest.mark.parametrize(
    "field, value",
    [
        ("commit", None),
        ("sdk_image", None),
        ("tag", None),
        ("commit", 7),
        ("tag", 7),
    ],
)
def test_a_present_source_field_must_not_be_null_or_wrong_type(field, value):
    data = _manifest()
    data["source"][field] = value
    with pytest.raises(release.ManifestError, match=f"source.{field}"):
        release.validate_manifest(data)


@pytest.mark.parametrize("tag", ["", "v0.3.0\n", "../v0.3.0", "a" * 129, 7])
def test_a_source_tag_must_be_a_safe_nonempty_string(tag):
    data = _manifest()
    data["source"]["tag"] = tag
    with pytest.raises(release.ManifestError, match=r"source\.tag"):
        release.validate_manifest(data)


def test_a_source_tag_is_not_required_in_strict_mode():
    data = _sourced()
    del data["source"]["tag"]
    release.validate_manifest(data, require_source=True)


@pytest.mark.parametrize(
    "timestamp",
    ["2026-11-24T00:00:00", "2026-11-24", "2026-02-30T00:00:00Z", "not-a-date", 20261124, ""],
)
def test_a_timestamp_needs_a_real_calendar_date_and_an_explicit_zone(timestamp):
    data = _manifest()
    data["published_at"] = timestamp
    with pytest.raises(release.ManifestError, match="published_at"):
        release.validate_manifest(data)


def test_strict_source_requires_a_valid_timestamp():
    data = _sourced()
    del data["published_at"]
    with pytest.raises(release.ManifestError, match="published_at"):
        release.validate_manifest(data, require_source=True)


def test_rejections_never_echo_the_rejected_value():
    data = _manifest()
    data["source"]["sdk_image"] = "sha256:" + "Z" * 64
    with pytest.raises(release.ManifestError) as error:
        release.validate_manifest(data)
    assert "ZZZZ" not in str(error.value)


def test_cli_require_source_accepts_a_complete_declaration_and_rejects_a_legacy_one(
    tmp_path, capsys
):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(_manifest()), encoding="utf-8")
    assert release.main([str(path), "--require-source"]) == 1
    assert "manifest rejected" in capsys.readouterr().err

    path.write_text(json.dumps(_sourced()), encoding="utf-8")
    assert release.main([str(path), "--require-source"]) == 0
