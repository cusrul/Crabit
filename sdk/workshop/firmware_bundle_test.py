"""Tests for the local release bundle builder; no network, no device."""

import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import firmware_bundle as bundle  # noqa: E402
import firmware_catalog as catalog  # noqa: E402
import firmware_release as release_spec  # noqa: E402
import firmware_update as update  # noqa: E402

ELF = b"\x7fELF" + b"a7" * 64
FULL = b"\x7fELF" + b"full" * 64
MAIN = b"m" * 64
EXTENSION = b"e" * 64
INPUTS = b'{"inputs": []}\n'
LOADER = b"loader" * 8
BUILD_ID = "0" * 32


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _report():
    return {
        "status": "PASS",
        "strict_range_check": "PASS",
        "extension_checks": "PASS",
        "original_sdk_archive_unchanged": True,
        "hardware": "NOT TESTED",
        "flashable": False,
        "sdk_app": {"id": "timer", "folder": "../timer", "entry_linked": "PASS"},
        "main_bytes": len(MAIN),
        "extension_bytes": len(EXTENSION),
        "main_sha256": _digest(MAIN),
        "extension_sha256": _digest(EXTENSION),
        "sketch_manifest_sha256": _digest(INPUTS),
        "main_physical_end": 0x08006000 - 0x08000000 + len(MAIN),
        "extension_offset": 0x08107000 - 0x08000000,
        "extension_end": 0x08107000 - 0x08000000 + len(EXTENSION),
    }


def _app_build(tmp_path: Path) -> Path:
    app = tmp_path / "app-build"
    app.mkdir(exist_ok=True)
    (app / "crabit_st_a7_update.elf").write_bytes(ELF)
    (app / "artifact.json").write_text(json.dumps({
        "schema_version": 1,
        "target": "stm32-watch-a7",
        "app_id": "timer",
        "elf": "crabit_st_a7_update.elf",
        "sha256": _digest(ELF),
        "build_id": BUILD_ID,
    }), encoding="utf-8")
    return app


def _bw16_build(tmp_path: Path) -> Path:
    out = tmp_path / "bw16-build"
    (out / "stock-pack").mkdir(parents=True)
    (out / "stock-pack" / "km0_km4_image2.bin").write_bytes(MAIN)
    (out / "games-extension.bin").write_bytes(EXTENSION)
    (out / "sketch-inputs.json").write_bytes(INPUTS)
    (out / "report.json").write_text(json.dumps(_report()), encoding="utf-8")
    (out / "artifact.json").write_text(json.dumps({
        "schema_version": 1,
        "target": "bw16-experience",
        "app_id": "timer",
        "hardware": "NOT TESTED",
        "flashable": False,
    }), encoding="utf-8")
    return out


def _loader(tmp_path: Path) -> Path:
    loader = tmp_path / "loader.bin"
    loader.write_bytes(LOADER)
    return loader


def _full(tmp_path: Path) -> Path:
    path = tmp_path / "crabit_st.elf"
    path.write_bytes(FULL)
    return path


def _bundle(tmp_path: Path, **kwargs) -> Path:
    out = tmp_path / "bundle"
    bundle.build(
        app=_app_build(tmp_path),
        out=out,
        version="0.3.0",
        channel="dev",
        layout="stm32-a7-three-page-v3",
        layout_id=3,
        bw16=_bw16_build(tmp_path),
        full=_full(tmp_path),
        flashloader=_loader(tmp_path),
        **kwargs,
    )
    return out


def test_bundle_carries_the_flat_asset_names_and_a_valid_manifest(tmp_path):
    out = _bundle(tmp_path)
    names = sorted(path.name for path in out.iterdir())
    assert names == [
        "bw16-extension.bin",
        "bw16-inputs.json",
        "bw16-main.bin",
        "bw16-report.json",
        "manifest.json",
        "stm32-app.elf",
        "stm32-full.elf",
    ]
    manifest = release_spec.load_manifest(out / "manifest.json")
    assert manifest["version"] == "0.3.0"
    assert manifest["bw16"]["flashloader_sha256"] == _digest(LOADER)
    roles = {artifact["role"]: artifact for artifact in manifest["artifacts"]}
    assert roles["app"]["sha256"] == _digest(ELF)
    assert roles["app"]["build_id"] == BUILD_ID
    assert roles["full"]["write"] == {"scheme": "swd", "address": "0x08000000"}
    assert roles["bw16-main"]["bytes"] == len(MAIN)
    assert roles["bw16-inputs"]["pair"] == "bw16-1"


def test_bundle_refuses_to_overwrite(tmp_path):
    out = _bundle(tmp_path)
    with pytest.raises(bundle.BundleError, match="输出目录已存在"):
        bundle.build(
            app=_app_build(tmp_path),
            out=out,
            version="0.3.1",
            channel="dev",
            layout="stm32-a7-three-page-v3",
            layout_id=3,
        )


def test_bundle_refuses_a_build_record_that_does_not_match_its_elf(tmp_path):
    app = _app_build(tmp_path)
    receipt = json.loads((app / "artifact.json").read_text(encoding="utf-8"))
    receipt["sha256"] = "a" * 64
    (app / "artifact.json").write_text(json.dumps(receipt), encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="SHA-256"):
        bundle.build(
            app=app,
            out=tmp_path / "out",
            version="0.3.0",
            channel="dev",
            layout="stm32-a7-three-page-v3",
            layout_id=3,
        )


def test_a_bundle_lists_like_a_release_and_stages_locally(tmp_path):
    out = _bundle(tmp_path)
    found = catalog.load_local_bundle(out)
    assert len(found.releases) == 1
    release = found.releases[0]
    assert release.tag == "local-0.3.0"
    staged = update.stage(
        "cusrul/Crabit", None, "app", str(tmp_path / "stage"), local=out
    )
    stage = Path(staged["stage"])
    assert (stage / "crabit_st_a7_update.elf").read_bytes() == ELF
    spec = json.loads((stage / "artifact.json").read_text(encoding="utf-8"))
    assert spec["app_id"] == "timer"
    assert spec["build_id"] == BUILD_ID


def test_local_stage_rejects_changed_planned_manifest(tmp_path):
    out = _bundle(tmp_path)
    release = catalog.load_local_bundle(out).releases[0]
    device = {"status": "ok", "serial": "208F398D4834", "scheme": "a7",
              "layout_id": 3, "build": "f" * 32}
    digest = update.plan("cusrul/Crabit", device=device, release=release)["manifest_sha256"]
    manifest_path = out / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_path.write_text(json.dumps(manifest, indent=3), encoding="utf-8")
    assert update.stage("cusrul/Crabit", None, "app", str(tmp_path / "same"),
                        local=out, expected_manifest_sha256=digest)["ok"]
    manifest["channel"] = "preview"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(update.UpdateError, match="版本清单已变化"):
        update.stage("cusrul/Crabit", None, "app", str(tmp_path / "stage"),
                     local=out, expected_manifest_sha256=digest)
    assert not (tmp_path / "stage").exists()


def test_a_tampered_local_asset_is_refused_before_it_is_staged(tmp_path):
    out = _bundle(tmp_path)
    (out / "stm32-app.elf").write_bytes(ELF + b"x")
    with pytest.raises(Exception, match="does not match manifest"):
        update.stage(
            "cusrul/Crabit", None, "app", str(tmp_path / "stage"), local=out
        )
    assert not (tmp_path / "stage" / "app").exists()


COMMIT = "a" * 40
IMAGE = "sha256:" + "b" * 64


def _source_bundle(tmp_path: Path, name: str = "bundle", **kwargs) -> Path:
    out = tmp_path / name
    bundle.build(
        app=_app_build(tmp_path),
        out=out,
        version="0.3.0",
        channel="dev",
        layout="stm32-a7-three-page-v3",
        layout_id=3,
        **kwargs,
    )
    return out


def test_a_bundle_without_source_keeps_the_legacy_shape(tmp_path):
    out = _bundle(tmp_path)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert "source" not in manifest


def test_a_bundle_records_a_complete_declared_source(tmp_path):
    out = _source_bundle(
        tmp_path,
        source_commit=COMMIT,
        sdk_image_id=IMAGE,
        source_tag="v0.3.0",
    )
    manifest = release_spec.load_manifest(out / "manifest.json", require_source=True)
    assert manifest["source"] == {"commit": COMMIT, "sdk_image": IMAGE, "tag": "v0.3.0"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"source_commit": COMMIT},
        {"sdk_image_id": IMAGE},
        {"source_tag": "v0.3.0"},
        {"source_commit": COMMIT, "sdk_image_id": IMAGE, "source_tag": ""},
    ],
)
def test_a_bundle_refuses_a_partial_source_declaration(tmp_path, kwargs):
    out = tmp_path / "bundle"
    with pytest.raises(bundle.BundleError, match="来源"):
        bundle.build(
            app=_app_build(tmp_path),
            out=out,
            version="0.3.0",
            channel="dev",
            layout="stm32-a7-three-page-v3",
            layout_id=3,
            **kwargs,
        )
    assert not out.exists()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"source_commit": "a" * 7, "sdk_image_id": IMAGE},
        {"source_commit": COMMIT.upper(), "sdk_image_id": IMAGE},
        {"source_commit": 123, "sdk_image_id": IMAGE},
        {"source_commit": COMMIT, "sdk_image_id": "crabit-sdk-a7:local"},
        {"source_commit": COMMIT, "sdk_image_id": 5},
    ],
)
def test_a_bundle_refuses_an_invalid_source(tmp_path, kwargs):
    out = tmp_path / "bundle"
    with pytest.raises(bundle.BundleError, match="来源"):
        bundle.build(
            app=_app_build(tmp_path),
            out=out,
            version="0.3.0",
            channel="dev",
            layout="stm32-a7-three-page-v3",
            layout_id=3,
            **kwargs,
        )
    assert not out.exists()


@pytest.mark.parametrize("tag", ["v0.3.0\n", "../v0.3.0", "a" * 129, 7])
def test_a_bundle_refuses_an_unsafe_source_tag(tmp_path, tag):
    out = tmp_path / "bundle"
    with pytest.raises(bundle.BundleError, match="tag"):
        bundle.build(
            app=_app_build(tmp_path),
            out=out,
            version="0.3.0",
            channel="dev",
            layout="stm32-a7-three-page-v3",
            layout_id=3,
            source_commit=COMMIT,
            sdk_image_id=IMAGE,
            source_tag=tag,
        )
    assert not out.exists()


@pytest.mark.parametrize(
    "value",
    ["2026-11-24T00:00:00", "2026-11-24", "2026-02-30T00:00:00Z", "not-a-date", 20261124, ""],
)
def test_a_bundle_refuses_an_unusable_published_at(tmp_path, value):
    out = tmp_path / "bundle"
    with pytest.raises(bundle.BundleError, match="published_at"):
        bundle.build(
            app=_app_build(tmp_path),
            out=out,
            version="0.3.0",
            channel="dev",
            layout="stm32-a7-three-page-v3",
            layout_id=3,
            published_at=value,
        )
    assert not out.exists()


def test_a_bundle_normalizes_published_at_to_utc_z(tmp_path):
    out = _source_bundle(tmp_path, published_at="2026-11-24T08:00:00+08:00")
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["published_at"] == "2026-11-24T00:00:00Z"


def test_a_fixed_published_at_makes_the_manifest_bytes_stable(tmp_path):
    first = _source_bundle(
        tmp_path, "first", published_at="2026-11-24T00:00:00Z"
    )
    second = _source_bundle(
        tmp_path, "second", published_at="2026-11-24T00:00:00Z"
    )
    first_bytes = (first / "manifest.json").read_bytes()
    second_bytes = (second / "manifest.json").read_bytes()
    assert first_bytes == second_bytes
    assert _digest(first_bytes) == _digest(second_bytes)


A7_MEMBERS = ("artifact.json", "crabit_st_a7_update.elf")
BW16_MEMBERS = (
    "artifact.json",
    "stock-pack/km0_km4_image2.bin",
    "games-extension.bin",
    "report.json",
    "sketch-inputs.json",
)
RECEIPT_APP = "c" * 64


def _write_receipt(
    folder: Path,
    *,
    action: str,
    target: str,
    members: tuple[str, ...],
    app_sha256: str = RECEIPT_APP,
    sdk_image_id: str = IMAGE,
    sources_sha256: str | None = None,
    overrides: dict | None = None,
) -> dict:
    record = {
        "schema_version": 1,
        "action": action,
        "target": target,
        "app_sha256": app_sha256,
        "sdk_image_id": sdk_image_id,
        "members": {name: _digest((folder / name).read_bytes()) for name in members},
    }
    if sources_sha256 is not None:
        record["sources_sha256"] = sources_sha256
    record.update(overrides or {})
    (folder / "build-receipt.json").write_text(json.dumps(record), encoding="utf-8")
    return record


def _receipts(tmp_path: Path, **bw16_overrides):
    app = _app_build(tmp_path)
    bw16 = _bw16_build(tmp_path)
    _write_receipt(app, action="build-a7", target="stm32-watch-a7", members=A7_MEMBERS)
    _write_receipt(
        bw16,
        action="build-bw16",
        target="bw16-experience",
        members=BW16_MEMBERS,
        **bw16_overrides,
    )
    return app, bw16


def _build_with(tmp_path: Path, app: Path, bw16: Path | None = None, **kwargs):
    return bundle.build(
        app=app,
        out=tmp_path / "bundle",
        version="0.3.0",
        channel="dev",
        layout="stm32-a7-three-page-v3",
        layout_id=3,
        bw16=bw16,
        **kwargs,
    )


def test_matching_wrapper_receipts_are_validated_and_not_copied(tmp_path):
    app, bw16 = _receipts(tmp_path)
    _build_with(tmp_path, app, bw16, full=_full(tmp_path), flashloader=_loader(tmp_path))
    out = tmp_path / "bundle"
    assert not (out / "build-receipt.json").exists()
    assert "source" not in json.loads((out / "manifest.json").read_text(encoding="utf-8"))


def test_a_single_sided_receipt_is_refused(tmp_path):
    app = _app_build(tmp_path)
    bw16 = _bw16_build(tmp_path)
    _write_receipt(app, action="build-a7", target="stm32-watch-a7", members=A7_MEMBERS)
    with pytest.raises(bundle.BundleError, match="同时存在或同时缺失"):
        _build_with(tmp_path, app, bw16)
    assert not (tmp_path / "bundle").exists()


def test_require_build_receipts_rejects_legacy_exports(tmp_path):
    app = _app_build(tmp_path)
    bw16 = _bw16_build(tmp_path)
    with pytest.raises(bundle.BundleError, match="构建回执"):
        _build_with(tmp_path, app, bw16, require_build_receipts=True)
    assert not (tmp_path / "bundle").exists()


def test_require_build_receipts_accepts_a_matching_pair(tmp_path):
    app, bw16 = _receipts(tmp_path)
    _build_with(tmp_path, app, bw16, require_build_receipts=True)
    assert (tmp_path / "bundle" / "manifest.json").is_file()


def test_receipts_from_different_images_are_refused(tmp_path):
    app, bw16 = _receipts(tmp_path, sdk_image_id="sha256:" + "e" * 64)
    with pytest.raises(bundle.BundleError, match="sdk_image_id"):
        _build_with(tmp_path, app, bw16)


def test_receipts_with_different_app_digests_are_refused(tmp_path):
    app, bw16 = _receipts(tmp_path, app_sha256="d" * 64)
    with pytest.raises(bundle.BundleError, match="app_sha256"):
        _build_with(tmp_path, app, bw16)


@pytest.mark.parametrize(
    "bw16_sources",
    ["d" * 64, None],
)
def test_receipts_with_mismatched_sources_are_refused(tmp_path, bw16_sources):
    app, bw16 = _receipts(tmp_path, sources_sha256=bw16_sources)
    a7 = json.loads((app / "build-receipt.json").read_text(encoding="utf-8"))
    a7["sources_sha256"] = "c" * 64
    (app / "build-receipt.json").write_text(json.dumps(a7), encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="sources_sha256"):
        _build_with(tmp_path, app, bw16)


def test_receipts_without_source_digests_on_both_sides_are_accepted(tmp_path):
    app, bw16 = _receipts(tmp_path)
    _build_with(tmp_path, app, bw16)
    assert (tmp_path / "bundle" / "manifest.json").is_file()


def test_a_source_digest_on_one_side_only_is_refused(tmp_path):
    app = _app_build(tmp_path)
    bw16 = _bw16_build(tmp_path)
    _write_receipt(
        app,
        action="build-a7",
        target="stm32-watch-a7",
        members=A7_MEMBERS,
        sources_sha256="c" * 64,
    )
    _write_receipt(
        bw16,
        action="build-bw16",
        target="bw16-experience",
        members=BW16_MEMBERS,
    )
    with pytest.raises(bundle.BundleError, match="sources_sha256"):
        _build_with(tmp_path, app, bw16)


@pytest.mark.parametrize("nulls", ["a7", "bw16", "both"])
def test_explicit_null_source_digests_are_refused(tmp_path, nulls):
    app = _app_build(tmp_path)
    bw16 = _bw16_build(tmp_path)
    _write_receipt(
        app,
        action="build-a7",
        target="stm32-watch-a7",
        members=A7_MEMBERS,
        overrides={"sources_sha256": None} if nulls in ("a7", "both") else None,
    )
    _write_receipt(
        bw16,
        action="build-bw16",
        target="bw16-experience",
        members=BW16_MEMBERS,
        overrides={"sources_sha256": None} if nulls in ("bw16", "both") else None,
    )
    with pytest.raises(bundle.BundleError, match="sources_sha256"):
        _build_with(tmp_path, app, bw16)


def test_a_declared_image_must_match_the_receipt(tmp_path):
    app, bw16 = _receipts(tmp_path)
    with pytest.raises(bundle.BundleError, match="--sdk-image-id"):
        _build_with(
            tmp_path,
            app,
            bw16,
            source_commit=COMMIT,
            sdk_image_id="sha256:" + "e" * 64,
        )


def test_a_matching_declared_image_is_accepted(tmp_path):
    app, bw16 = _receipts(tmp_path)
    _build_with(
        tmp_path, app, bw16, source_commit=COMMIT, sdk_image_id=IMAGE
    )
    manifest = json.loads(
        (tmp_path / "bundle" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["source"]["sdk_image"] == IMAGE


def test_a_tampered_receipt_member_is_refused(tmp_path):
    app = _app_build(tmp_path)
    _write_receipt(app, action="build-a7", target="stm32-watch-a7", members=A7_MEMBERS)
    with (app / "artifact.json").open("a", encoding="utf-8") as stream:
        stream.write(" ")
    with pytest.raises(bundle.BundleError, match="成员与导出内容不一致"):
        _build_with(tmp_path, app)
    assert not (tmp_path / "bundle").exists()


def test_a_receipt_member_must_exist(tmp_path):
    app = _app_build(tmp_path)
    _write_receipt(app, action="build-a7", target="stm32-watch-a7", members=A7_MEMBERS)
    (app / "crabit_st_a7_update.elf").unlink()
    with pytest.raises(bundle.BundleError, match="成员缺失"):
        _build_with(tmp_path, app)


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"schema_version": 2}, "schema_version"),
        ({"schema_version": True}, "schema_version"),
        ({"action": "build-bw16"}, "action"),
        ({"target": "bw16-experience"}, "target"),
        ({"app_sha256": "C" * 64}, "app_sha256"),
        ({"app_sha256": 7}, "app_sha256"),
        ({"sdk_image_id": "crabit-sdk-a7:local"}, "sdk_image_id"),
        ({"sources_sha256": "short"}, "sources_sha256"),
        ({"sources_sha256": None}, "sources_sha256"),
    ],
)
def test_a_receipt_with_a_bad_field_is_refused(tmp_path, overrides, message):
    app = _app_build(tmp_path)
    _write_receipt(
        app,
        action="build-a7",
        target="stm32-watch-a7",
        members=A7_MEMBERS,
        overrides=overrides,
    )
    with pytest.raises(bundle.BundleError, match=message):
        _build_with(tmp_path, app)


@pytest.mark.parametrize("extra", [False, True])
def test_a_receipt_must_name_exactly_the_exported_members(tmp_path, extra):
    app = _app_build(tmp_path)
    record = _write_receipt(
        app, action="build-a7", target="stm32-watch-a7", members=A7_MEMBERS
    )
    members = dict(record["members"])
    if extra:
        members["unexpected.bin"] = "c" * 64
    else:
        del members["crabit_st_a7_update.elf"]
    record["members"] = members
    (app / "build-receipt.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="固定导出成员"):
        _build_with(tmp_path, app)


def test_a_symlinked_receipt_member_is_refused(tmp_path):
    app = _app_build(tmp_path)
    expected = _digest(ELF)
    target = app / "real.elf"
    target.write_bytes(ELF)
    member = app / "crabit_st_a7_update.elf"
    try:
        member.unlink()
        member.symlink_to(target)
    except OSError:
        pytest.skip("Host cannot create symbolic links")
    record = {
        "schema_version": 1,
        "action": "build-a7",
        "target": "stm32-watch-a7",
        "app_sha256": RECEIPT_APP,
        "sdk_image_id": IMAGE,
        "members": {"artifact.json": _digest((app / "artifact.json").read_bytes()),
                    "crabit_st_a7_update.elf": expected},
    }
    (app / "build-receipt.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(bundle.BundleError, match="不是普通文件"):
        _build_with(tmp_path, app)


def test_a_fixed_time_stays_stable_with_receipts(tmp_path):
    app, bw16 = _receipts(tmp_path)
    outputs = []
    for name in ("first", "second"):
        out = tmp_path / name
        bundle.build(
            app=app,
            out=out,
            version="0.3.0",
            channel="dev",
            layout="stm32-a7-three-page-v3",
            layout_id=3,
            bw16=bw16,
            published_at="2026-11-24T00:00:00Z",
        )
        outputs.append((out / "manifest.json").read_bytes())
    assert outputs[0] == outputs[1]


def test_cli_require_build_receipts(tmp_path):
    app = _app_build(tmp_path)
    arguments = [
        "--app", str(app), "--version", "0.3.0", "--channel", "dev",
        "--out", str(tmp_path / "bundle"),
    ]
    assert bundle.main([*arguments, "--require-build-receipts"]) == 1
    assert not (tmp_path / "bundle").exists()
    _write_receipt(app, action="build-a7", target="stm32-watch-a7", members=A7_MEMBERS)
    assert bundle.main([*arguments, "--require-build-receipts"]) == 0
