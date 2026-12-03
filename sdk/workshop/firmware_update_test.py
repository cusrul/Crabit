"""Tests for the Windows firmware probe/plan/stage/flash host; no USB, no network."""

import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import firmware_catalog as catalog  # noqa: E402
import firmware_release as release_spec  # noqa: E402
import firmware_update as update  # noqa: E402

ELF = b"\x7fELF" + b"a7" * 32
SHA = hashlib.sha256(ELF).hexdigest()
TAG = "v1.2.3"
MAIN = b"m" * 32
EXTENSION = b"e" * 32
INPUTS = b'{"inputs": []}\n'
LOADER = b"loader" * 8


def test_windows_missing_cdc_shows_packaged_driver_guidance(monkeypatch, tmp_path):
    runtime = tmp_path / "workshop-runtime"
    folder = tmp_path / "workshop-dfu-driver"
    folder.mkdir()
    (folder / "STM32Bootloader.inf").write_text("fixture")
    monkeypatch.setattr(update, "ROOT", runtime)
    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(update, "_crabit_ports", lambda: [])
    result = update.probe()
    assert result["status"] == "unreachable"
    assert "usbser" in result["detail"]
    assert "VID_0483&PID_DF11" in result["detail"]
    assert str(folder) in result["detail"]
    assert "不一定是驱动问题" in result["detail"]


def test_run_cli_decodes_structured_error_without_truncating_unicode_path(monkeypatch):
    path = "C:\\安装 文件夹\\" + "很长" * 2200 + "\\workshop-dfu-driver"
    message = "Windows：" + path
    result = SimpleNamespace(returncode=1, stdout=json.dumps({"error": message}), stderr="")
    calls = []
    monkeypatch.setattr(update.subprocess, "run", lambda *a, **kw: calls.append(kw) or result)
    with pytest.raises(update.UpdateError) as error:
        update._run_cli([])
    assert str(error.value) == message
    assert calls[0]["encoding"] == "utf-8"
    assert calls[0]["env"]["PYTHONIOENCODING"] == "utf-8"


@pytest.fixture(autouse=True)
def _isolated_receipts(monkeypatch, tmp_path):
    """Never read the developer's real write receipts or USB devices."""
    monkeypatch.setattr(update, "receipts_dir", lambda: tmp_path / "receipts")
    monkeypatch.setattr(update.dfu, "connected_dfu", lambda: set())
    # The real checkout may contain a built A7 image; tests opt in explicitly.
    monkeypatch.setattr(
        update, "A7_FIRST_FLASH_ELF", tmp_path / "a7-absent" / "crabit_a7_st.elf"
    )
    monkeypatch.setattr(
        update, "A7_FIRST_FLASH_SUMS", tmp_path / "a7-absent" / "SHA256SUMS.txt"
    )

    def no_direct_info(*args, **kwargs):
        raise ValueError("no direct INFO reply")

    monkeypatch.setattr(update.dfu, "read_info_without_proof", no_direct_info)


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


REPORT = _report()
REPORT_BYTES = json.dumps(REPORT).encode()


def _manifest(with_bw16: bool = True):
    artifacts = [
        {
            "role": "app",
            "target": "stm32-watch-a7",
            "file": "stm32-app.elf",
            "sha256": SHA,
            "bytes": len(ELF),
            "build_id": "0" * 32,
            "app": {"id": "timer", "title": "Timer"},
            "write": {
                "scheme": "a7",
                "writes": ["app", "commit"],
                "preserves": ["boot", "identity", "kv", "store", "settings"],
            },
        },
        {
            "role": "full",
            "target": "stm32l432cb-swd",
            "file": "stm32-full.elf",
            "sha256": SHA,
            "bytes": len(ELF),
            "write": {"scheme": "swd", "address": "0x08000000"},
        },
    ]
    if with_bw16:
        artifacts += [
            {
                "role": "bw16-main",
                "target": "bw16-experience",
                "file": "bw16-main.bin",
                "sha256": _digest(MAIN),
                "bytes": len(MAIN),
                "pair": "bw16-1",
                "write": {"scheme": "bw16-pair", "address": "0x08006000",
                          "length": 0xF4000},
            },
            {
                "role": "bw16-extension",
                "target": "bw16-experience",
                "file": "bw16-extension.bin",
                "sha256": _digest(EXTENSION),
                "bytes": len(EXTENSION),
                "pair": "bw16-1",
                "write": {"scheme": "bw16-pair", "address": "0x08107000",
                          "length": 0xF2000},
            },
            {
                "role": "bw16-report",
                "target": "bw16-experience",
                "file": "bw16-report.json",
                "sha256": _digest(REPORT_BYTES),
                "bytes": len(REPORT_BYTES),
                "pair": "bw16-1",
            },
            {
                "role": "bw16-inputs",
                "target": "bw16-experience",
                "file": "bw16-inputs.json",
                "sha256": _digest(INPUTS),
                "bytes": len(INPUTS),
                "pair": "bw16-1",
            },
        ]
    manifest = {
        "schema": 1,
        "version": "1.2.3",
        "channel": "stable",
        "flash_scheme": "a7",
        "layout": "stm32-a7-three-page-v3",
        "layout_id": 3,
        "artifacts": artifacts,
    }
    if with_bw16:
        manifest["bw16"] = {"flashloader_sha256": _digest(LOADER)}
    return release_spec.validate_manifest(manifest)


def _release(with_bw16: bool = True):
    return catalog.FirmwareRelease(
        tag=TAG,
        name="Crabit 1.2.3",
        prerelease=False,
        published_at="2026-11-25T00:00:00Z",
        html_url="",
        manifest=_manifest(with_bw16),
        assets={},
    )


class Port:
    device = "COM9"
    serial_number = "ABC123"


def _fake_download(release, artifact, destination, **kwargs):
    payload = {
        "stm32-app.elf": ELF,
        "stm32-full.elf": ELF,
        "bw16-main.bin": MAIN,
        "bw16-extension.bin": EXTENSION,
        "bw16-report.json": REPORT_BYTES,
        "bw16-inputs.json": INPUTS,
    }[artifact["file"]]
    path = Path(destination) / artifact["file"]
    path.write_bytes(payload)
    return path


def _stage_env(monkeypatch, tmp_path, *, release=None):
    release = release or _release()
    monkeypatch.setattr(
        update, "_resolve_release", lambda repo, tag=None, local=None: release
    )
    monkeypatch.setattr(update.catalog, "download_artifact", _fake_download)
    return release


def _bw16_stage(monkeypatch, tmp_path):
    _stage_env(monkeypatch, tmp_path)
    result = update.stage("cusrul/Crabit", TAG, "bw16", str(tmp_path))
    return Path(result["stage"]), result


@pytest.mark.parametrize("role", ["app", "bw16"])
def test_stage_binds_to_planned_manifest_before_fetch_or_directory(
    monkeypatch, tmp_path, role
):
    release = _stage_env(monkeypatch, tmp_path)
    device = {"status": "ok", "serial": "208F398D4834", "scheme": "a7",
              "layout_id": 3, "build": "f" * 32}
    planned = update.plan("cusrul/Crabit", TAG, device=device, release=release)
    digest = planned["manifest_sha256"]
    assert digest == update._manifest_sha256(release.manifest)
    release.manifest["channel"] = "preview"
    monkeypatch.setattr(
        update, "_asset_fetcher",
        lambda *args: pytest.fail("must not fetch assets on mismatch"),
    )
    with pytest.raises(update.UpdateError, match="版本清单已变化"):
        update.stage("cusrul/Crabit", TAG, role, str(tmp_path / "stage"),
                     expected_manifest_sha256=digest)
    assert not (tmp_path / "stage").exists()


def test_stage_accepts_matching_manifest_and_rejects_invalid_digest(monkeypatch, tmp_path):
    release = _stage_env(monkeypatch, tmp_path)
    digest = update._manifest_sha256(release.manifest)
    result = update.stage("cusrul/Crabit", TAG, "app", str(tmp_path),
                          expected_manifest_sha256=digest)
    assert Path(result["stage"]).is_dir()
    with pytest.raises(update.UpdateError, match="SHA-256 无效"):
        update.stage("cusrul/Crabit", TAG, "app", str(tmp_path / "invalid"),
                     expected_manifest_sha256="")
    assert not (tmp_path / "invalid").exists()


def test_stage_cli_forwards_manifest_digest(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(update, "stage", lambda *args, **kwargs:
                        calls.append(kwargs) or {"ok": True})
    assert update.main(["stage", "--role", "app", "--expect-manifest-sha256",
                        "a" * 64]) == 0
    assert calls == [{"expected_manifest_sha256": "a" * 64}]
    assert json.loads(capsys.readouterr().out)["ok"]


@pytest.mark.parametrize(
    "serials,products,selected",
    [
        (
            ("205E327E4230", "208F398D4834"),
            ("STM32F407ZG CDC in FS Mode", "Crabit CDC + Keyboard"),
            ("COM4", "208F398D4834"),
        ),
        (("BOARD", "WATCH"), ("Crabit CDC + Keyboard", "Crabit CDC + Keyboard"), None),
        (("BOARD", "WATCH"), (None, "Crabit CDC + Keyboard"), None),
        (("BOARD", "WATCH"), ("Board", "Other board"), None),
        (("WATCH", "watch"), ("Crabit CDC + Keyboard", "Board"), None),
        (("", "WATCH"), ("Board", "Crabit CDC + Keyboard"), None),
    ],
)
def test_windows_probe_distinguishes_shared_usb_ids(
    monkeypatch, serials, products, selected
):
    from types import SimpleNamespace

    ports = [
        SimpleNamespace(device=f"COM{index}", serial_number=serial)
        for index, serial in enumerate(serials, start=3)
    ]
    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(update, "_crabit_ports", lambda: ports)
    monkeypatch.setattr(update.windows_cdc, "_windows_usb_product", dict(zip(serials, products)).get)
    monkeypatch.setattr(update.dfu, "connected_dfu", lambda: [])
    opened = []

    def read_identity(port, serial):
        opened.append((port, serial))
        return {"serial": serial, "port": port, "scheme": "a7", "layout_id": 3}

    monkeypatch.setattr(update.dfu, "read_info_without_proof", read_identity)
    result = update.probe()
    if selected is None:
        assert result["status"] == "unreachable"
        assert opened == []
    else:
        assert result["status"] == "ok"
        assert opened == [selected]


def test_probe_reports_the_read_identity(monkeypatch):
    monkeypatch.setattr(update, "_crabit_ports", lambda: [Port()])
    monkeypatch.setattr(
        update.dfu, "enter",
        lambda *args, **kwargs: {
            "serial": "ABC123", "port": "COM9", "protocol": 1,
            "scheme": "a7", "layout_id": 3, "build": "a" * 32,
        },
    )
    result = update.probe()
    assert result["status"] == "ok"
    assert result["scheme"] == "a7"


def test_probe_reads_stock_info_without_the_break_handshake(monkeypatch):
    monkeypatch.setattr(update, "_crabit_ports", lambda: [Port()])
    monkeypatch.setattr(
        update.dfu,
        "read_info_without_proof",
        lambda *args, **kwargs: {
            "serial": "206E31835234", "port": "COM16", "protocol": 1,
            "scheme": "stock", "layout_id": 1, "build": "unknown",
        },
    )
    monkeypatch.setattr(
        update.dfu, "enter", lambda *args, **kwargs: pytest.fail("BREAK path used")
    )
    result = update.probe()
    assert result["status"] == "ok"
    assert result["scheme"] == "stock"
    assert result["layout_id"] == 1


def test_probe_distinguishes_an_old_a7_from_no_device(monkeypatch):
    monkeypatch.setattr(update, "_crabit_ports", lambda: [Port()])
    calls = []

    def enter(*args, **kwargs):
        calls.append(kwargs)
        if kwargs.get("info_only"):
            raise ValueError("No device INFO reply")
        return 1

    monkeypatch.setattr(update.dfu, "enter", enter)
    result = update.probe()
    assert result["status"] == "version_unknown"
    assert result["protocol"] == 1
    assert calls[0]["info_only"] is True

    monkeypatch.setattr(update, "_crabit_ports", lambda: [])
    assert update.probe()["status"] == "unreachable"


def test_stage_writes_the_a7_layout_expected_by_the_cli(monkeypatch, tmp_path):
    _stage_env(monkeypatch, tmp_path)
    result = update.stage("cusrul/Crabit", TAG, "app", str(tmp_path))
    stage = Path(result["stage"])
    assert (stage / "crabit_st_a7_update.elf").read_bytes() == ELF
    spec = json.loads((stage / "artifact.json").read_text(encoding="utf-8"))
    assert spec == {
        "schema_version": 1,
        "target": "stm32-watch-a7",
        "app_id": "timer",
        "elf": "crabit_st_a7_update.elf",
        "sha256": SHA,
        "build_id": "0" * 32,
    }
    record = json.loads((stage / "release.json").read_text(encoding="utf-8"))
    assert record["tag"] == TAG
    assert record["role"] == "app"


def test_stage_bw16_builds_the_folder_the_guarded_cli_checks(monkeypatch, tmp_path):
    stage, result = _bw16_stage(monkeypatch, tmp_path)
    assert (stage / "stock-pack" / "km0_km4_image2.bin").read_bytes() == MAIN
    assert (stage / "games-extension.bin").read_bytes() == EXTENSION
    assert (stage / "sketch-inputs.json").read_bytes() == INPUTS
    assert (stage / "report.json").read_bytes() == REPORT_BYTES
    spec = json.loads((stage / "artifact.json").read_text(encoding="utf-8"))
    assert spec["target"] == "bw16-experience"
    assert spec["app_id"] == "timer"
    assert spec["flashable"] is False
    assert spec["main"]["sha256"] == _digest(MAIN)
    record = json.loads((stage / "release.json").read_text(encoding="utf-8"))
    assert record["flashloader_sha256"] == _digest(LOADER)
    assert result["pair"] == "bw16-1"


def test_stage_bw16_rejects_a_report_that_does_not_match_the_bins(
    monkeypatch, tmp_path
):
    _stage_env(monkeypatch, tmp_path)

    def tampered(release, artifact, destination, **kwargs):
        payload = {
            "stm32-app.elf": ELF,
            "stm32-full.elf": ELF,
            "bw16-main.bin": MAIN + b"zzzz",
            "bw16-extension.bin": EXTENSION,
            "bw16-report.json": REPORT_BYTES,
            "bw16-inputs.json": INPUTS,
        }[artifact["file"]]
        path = Path(destination) / artifact["file"]
        path.write_bytes(payload)
        return path

    monkeypatch.setattr(update.catalog, "download_artifact", tampered)
    with pytest.raises(ValueError):
        update.stage("cusrul/Crabit", TAG, "bw16", str(tmp_path))


def test_flash_uses_the_guarded_protocol_path(monkeypatch, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "crabit_st_a7_update.elf").write_bytes(ELF)
    (stage / "artifact.json").write_text(json.dumps({
        "schema_version": 1,
        "target": "stm32-watch-a7",
        "app_id": "timer",
        "elf": "crabit_st_a7_update.elf",
        "sha256": SHA,
        "build_id": "0" * 32,
    }), encoding="utf-8")
    (stage / "release.json").write_text(json.dumps({"tag": TAG}), encoding="utf-8")
    monkeypatch.setattr(update, "_single_port", lambda: ("COM9", "ABC123"))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(update.subprocess, "run", run)
    result = update.flash_a7(str(stage), str(tmp_path / "receipt.jsonl"))
    assert result["ok"] is True
    command = calls[0]
    assert command[1].endswith("crabit_sdk.py")
    assert command[2] == "flash"
    assert "--a7-protocol" in command
    assert command[command.index("--serial") + 1] == "ABC123"
    assert Path(result["receipt"]).name == "receipt.jsonl"


def test_flash_refuses_a_changed_stage(monkeypatch, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "crabit_st_a7_update.elf").write_bytes(ELF + b"x")
    (stage / "artifact.json").write_text(json.dumps({
        "schema_version": 1,
        "target": "stm32-watch-a7",
        "app_id": "timer",
        "elf": "crabit_st_a7_update.elf",
        "sha256": SHA,
        "build_id": "0" * 32,
    }), encoding="utf-8")
    with pytest.raises(update.UpdateError, match="SHA-256"):
        update.flash_a7(str(stage))


def test_flash_bw16_pins_all_three_images_and_the_loader(monkeypatch, tmp_path):
    stage, _ = _bw16_stage(monkeypatch, tmp_path)
    loader = tmp_path / "loader.bin"
    loader.write_bytes(LOADER)
    monkeypatch.setattr(update, "_single_port", lambda: ("COM9", "ABC123"))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout='{"written": true}', stderr="")

    monkeypatch.setattr(update.subprocess, "run", run)
    result = update.flash_bw16(
        str(stage), str(tmp_path / "bw16.jsonl"), str(loader)
    )
    command = calls[0]
    assert command[2] == "flash"
    assert "--execute" in command
    assert "--serial" in command
    assert command[command.index("--serial") + 1] == "ABC123"
    assert "--retire-ota2" in command
    assert "--bw16-fast" in command
    assert command[command.index("--expect-loader-sha256") + 1] == _digest(LOADER)
    assert command[command.index("--expect-main-sha256") + 1] == _digest(MAIN)
    assert result["main_sha256"] == _digest(MAIN)
    assert result["receipt"].endswith("bw16.jsonl")


def test_flash_bw16_refuses_a_swapped_watch_between_checks(monkeypatch, tmp_path):
    stage, _ = _bw16_stage(monkeypatch, tmp_path)
    loader = tmp_path / "loader.bin"
    loader.write_bytes(LOADER)
    ports = iter([("COM9", "ABC123"), ("COM9", "DEF456")])
    monkeypatch.setattr(update, "_single_port", lambda: next(ports))
    called = []
    monkeypatch.setattr(
        update.subprocess,
        "run",
        lambda command, **kwargs: called.append(command),
    )
    with pytest.raises(update.UpdateError, match="序列号"):
        update.flash_bw16(
            str(stage), str(tmp_path / "bw16.jsonl"), str(loader), "ABC123"
        )
    assert called == []


def test_flash_bw16_refuses_a_changed_loader(monkeypatch, tmp_path):
    stage, _ = _bw16_stage(monkeypatch, tmp_path)
    loader = tmp_path / "loader.bin"
    loader.write_bytes(LOADER + b"x")
    with pytest.raises(update.UpdateError, match="loader"):
        update.flash_bw16(str(stage), str(tmp_path / "bw16.jsonl"), str(loader))


def test_flash_full_requires_the_operator_pins(monkeypatch, tmp_path):
    _stage_env(monkeypatch, tmp_path)
    result = update.stage("cusrul/Crabit", TAG, "full", str(tmp_path))
    stage = Path(result["stage"])
    monkeypatch.setattr(update, "_single_port", lambda: ("COM9", "ABC123"))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(update.subprocess, "run", run)
    pinned = "c" * 64
    update.flash_full(
        str(stage), "STLINK123", pinned, str(tmp_path / "full.jsonl")
    )
    command = calls[0]
    assert command[command.index("--probe") + 1] == "STLINK123"
    assert command[command.index("--installed-layout-sha256") + 1] == pinned
    with pytest.raises(update.UpdateError, match="ST-LINK"):
        update.flash_full(str(stage), " ", pinned, str(tmp_path / "x.jsonl"))


def test_plan_allows_an_old_a7_device(monkeypatch, tmp_path):
    loader = tmp_path / "loader.bin"
    loader.write_bytes(LOADER)
    monkeypatch.setattr(update, "flashloader_path", lambda override=None: loader)
    device = {"status": "version_unknown", "serial": "ABC123", "scheme": "a7",
              "layout_id": 3}
    result = update.plan("cusrul/Crabit", TAG, device=device, release=_release())
    assert result["ok"] is True
    assert [step["role"] for step in result["steps"]] == ["app", "bw16"]
    assert all(step["action"] == "write" for step in result["steps"])
    assert result["warnings"]


@pytest.mark.parametrize("failure", [None, "programmer", "location"])
def test_live_a7_plan_checks_programmer_before_allowing_either_write(
    monkeypatch, tmp_path, failure
):
    from tools import crabit_stm32_a7_deploy as a7

    loader = tmp_path / "loader.bin"
    loader.write_bytes(LOADER)
    monkeypatch.setattr(update, "flashloader_path", lambda: loader)
    monkeypatch.setattr(update.sys, "platform", "win32")
    monkeypatch.setattr(update, "probe", lambda: {
        "status": "ok", "serial": "ABC123", "scheme": "a7",
        "layout_id": 3, "build": "a" * 32,
    })
    checks = []

    def check():
        checks.append(True)
        if failure == "programmer":
            raise FileNotFoundError("bundled CLI missing")

    monkeypatch.setattr(a7, "check_protocol_programmer", check)

    def check_target(serial):
        checks.append(serial)
        if failure == "location":
            raise ValueError("ambiguous")

    monkeypatch.setattr(a7, "check_protocol_target", check_target)
    result = update.plan("cusrul/Crabit", TAG, release=_release())
    assert checks == ([True] if failure == "programmer" else [True, "ABC123"])
    assert result["ok"] is (failure is None)
    assert result["steps"][0]["action"] == ("write" if failure is None else "blocked")
    assert result["steps"][1]["action"] == "write"
    if failure == "programmer":
        assert "bundled CLI missing" in result["blocked"]
    elif failure == "location":
        assert "ambiguous" in result["blocked"]


def test_plan_stops_when_the_device_cannot_be_read(monkeypatch):
    result = update.plan(
        "cusrul/Crabit", TAG,
        device={"status": "unknown", "detail": "no reply"},
        release=_release(with_bw16=False),
    )
    assert result["ok"] is False
    assert result["blocked"]
    assert result["steps"][0]["action"] == "blocked"


def test_plan_blocks_a_layout_mismatch_and_names_the_full_entry(monkeypatch):
    device = {"status": "ok", "serial": "ABC123", "scheme": "a7", "layout_id": 9,
              "build": "a" * 32}
    result = update.plan(
        "cusrul/Crabit", TAG, device=device, release=_release(with_bw16=False)
    )
    assert result["ok"] is False
    assert result["full_available"] is True
    assert "整板" in result["blocked"]


def test_plan_blocks_bw16_when_the_local_loader_differs(monkeypatch, tmp_path):
    loader = tmp_path / "loader.bin"
    loader.write_bytes(b"other")
    monkeypatch.setattr(update, "flashloader_path", lambda override=None: loader)
    device = {"status": "ok", "serial": "ABC123", "scheme": "a7", "layout_id": 3,
              "build": "a" * 32}
    result = update.plan("cusrul/Crabit", TAG, device=device, release=_release())
    bw16 = next(step for step in result["steps"] if step["role"] == "bw16")
    assert bw16["action"] == "blocked"
    assert "loader" in bw16["reason"]


def _bw16_receipt(*, serial="ABC123", status="pass", main_sha=None,
                  extension_sha=None) -> Path:
    directory = update.receipts_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "20261125T000000Z-v1.2.3-bw16.jsonl"
    start = {
        "schema": 1,
        "event": "start",
        "serial": serial,
        "main_sha256": main_sha or _digest(MAIN),
        "extension_sha256": extension_sha or _digest(EXTENSION),
        "loader_sha256": _digest(LOADER),
    }
    finish = {
        "schema": 1,
        "event": "finish",
        "status": status,
        "checksums_verified": status == "pass",
    }
    path.write_text(
        json.dumps(start) + "\n" + json.dumps(finish) + "\n", encoding="utf-8"
    )
    return path


def _plan_with_loader(monkeypatch, tmp_path, device, *, with_bw16=True):
    loader = tmp_path / "loader.bin"
    loader.write_bytes(LOADER)
    monkeypatch.setattr(update, "flashloader_path", lambda override=None: loader)
    return update.plan(
        "cusrul/Crabit", TAG, device=device, release=_release(with_bw16=with_bw16)
    )


def test_plan_skips_the_app_when_the_watch_reports_that_build(monkeypatch, tmp_path):
    device = {"status": "ok", "serial": "ABC123", "scheme": "a7",
              "layout_id": 3, "build": "0" * 32}
    result = _plan_with_loader(monkeypatch, tmp_path, device, with_bw16=False)
    assert result["ok"] is True
    assert result["up_to_date"] is True
    assert result["blocked"] is None
    assert result["steps"][0]["action"] == "skip"


def test_plan_skips_a_bw16_pair_this_machine_already_wrote(monkeypatch, tmp_path):
    _bw16_receipt()
    device = {"status": "ok", "serial": "ABC123", "scheme": "a7",
              "layout_id": 3, "build": "a" * 32}
    result = _plan_with_loader(monkeypatch, tmp_path, device)
    app, bw16 = result["steps"]
    assert app["action"] == "write"
    assert bw16["action"] == "skip"
    assert "本机写入记录" in bw16["reason"]
    assert [step["role"] for step in result["steps"]
            if step["action"] == "write"] == ["app"]


@pytest.mark.parametrize(
    "receipt",
    [
        {"status": "fail"},
        {"serial": "OTHER"},
        {"main_sha": "b" * 64},
        {"extension_sha": "b" * 64},
    ],
)
def test_plan_does_not_skip_bw16_on_weak_evidence(monkeypatch, tmp_path, receipt):
    _bw16_receipt(**receipt)
    device = {"status": "ok", "serial": "ABC123", "scheme": "a7",
              "layout_id": 3, "build": "a" * 32}
    result = _plan_with_loader(monkeypatch, tmp_path, device)
    bw16 = next(step for step in result["steps"] if step["role"] == "bw16")
    assert bw16["action"] == "write"
    assert result["up_to_date"] is False



def test_probe_classifies_a_watch_without_info_or_protocol_as_legacy(monkeypatch):
    monkeypatch.setattr(update, "_crabit_ports", lambda: [Port()])

    def enter(*args, **kwargs):
        raise ValueError("no handshake")

    monkeypatch.setattr(update.dfu, "enter", enter)
    result = update.probe()
    assert result["status"] == "legacy"
    assert result["serial"] == "ABC123"
    assert result["port"] == "COM9"


def test_probe_refuses_to_guess_with_another_dfu_board(monkeypatch):
    monkeypatch.setattr(update, "_crabit_ports", lambda: [Port()])
    monkeypatch.setattr(
        update.dfu,
        "connected_dfu",
        lambda: {r"USB\VID_0483&PID_DF11\DEADBEEF0000"},
    )
    monkeypatch.setattr(update.dfu, "enter", lambda *a, **k: pytest.fail("no handshake"))
    result = update.probe()
    assert result["status"] == "unknown"
    assert "DFU" in result["detail"]


def _first_flash(tmp_path, payload=ELF, digest=None):
    folder = tmp_path / "first-flash"
    folder.mkdir()
    elf = folder / "crabit_st.elf"
    elf.write_bytes(payload)
    sums = folder / "SHA256SUMS.txt"
    sums.write_text(
        f"{digest or _digest(payload)} *crabit_st.elf\n", encoding="utf-8"
    )
    return elf, sums


def _a7_first_flash(tmp_path, payload=ELF, digest=None):
    folder = tmp_path / "a7-first-flash"
    folder.mkdir()
    elf = folder / "crabit_a7_st.elf"
    elf.write_bytes(payload)
    sums = folder / "SHA256SUMS.txt"
    sums.write_text(
        f"{digest or _digest(payload)} *crabit_a7_st.elf\n", encoding="utf-8"
    )
    return elf, sums


def test_full_image_prefers_the_a7_image_over_the_stock_one(monkeypatch, tmp_path):
    a7_elf, a7_sums = _a7_first_flash(tmp_path)
    elf, sums = _first_flash(tmp_path)
    monkeypatch.setattr(update, "A7_FIRST_FLASH_ELF", a7_elf)
    monkeypatch.setattr(update, "A7_FIRST_FLASH_SUMS", a7_sums)
    monkeypatch.setattr(update, "FIRST_FLASH_ELF", elf)
    monkeypatch.setattr(update, "FIRST_FLASH_SUMS", sums)
    image = update.resolve_full_image()
    assert image["source"] == "a7-first-flash"
    assert image["sha256"] == _digest(ELF)

    a7_sums.write_text(f"{'0' * 64} *crabit_a7_st.elf\n", encoding="utf-8")
    with pytest.raises(update.UpdateError, match="SHA256SUMS"):
        update.resolve_full_image()
    # A mismatched A7 pin never silently falls back to the stock layout.
    assert update.FIRST_FLASH_ELF.is_file()


def test_full_image_falls_back_to_stock_when_a7_is_absent(monkeypatch, tmp_path):
    elf, sums = _first_flash(tmp_path)
    monkeypatch.setattr(update, "FIRST_FLASH_ELF", elf)
    monkeypatch.setattr(update, "FIRST_FLASH_SUMS", sums)
    assert update.resolve_full_image()["source"] == "first-flash"


def test_full_image_uses_the_adjacent_sum_not_the_file(monkeypatch, tmp_path):
    elf, sums = _first_flash(tmp_path)
    monkeypatch.setattr(update, "FIRST_FLASH_ELF", elf)
    monkeypatch.setattr(update, "FIRST_FLASH_SUMS", sums)
    image = update.resolve_full_image()
    assert image["source"] == "first-flash"
    assert image["sha256"] == _digest(ELF)
    assert image["bytes"] == len(ELF)

    sums.write_text(f"{'0' * 64} *crabit_st.elf\n", encoding="utf-8")
    with pytest.raises(update.UpdateError, match="SHA256SUMS"):
        update.resolve_full_image()


def test_legacy_plan_routes_a_stock_watch_to_a_full_flash(monkeypatch, tmp_path):
    elf, sums = _first_flash(tmp_path)
    monkeypatch.setattr(update, "FIRST_FLASH_ELF", elf)
    monkeypatch.setattr(update, "FIRST_FLASH_SUMS", sums)
    device = {"status": "ok", "serial": "ABC123", "scheme": "stock",
              "layout_id": 1, "build": "a" * 32}
    result = update.plan(
        "cusrul/Crabit", TAG, device=device, release=_release(with_bw16=False)
    )
    assert result["needs_full_flash"] is True
    assert result["ok"] is False
    assert result["full_image"]["source"] == "release"
    assert result["steps"] == [{
        "role": "full",
        "action": "write",
        "sha256": SHA,
        "source": "release",
        "summary": "手工进入 DFU 后整片擦除，再写入完整镜像（会清空设置和存储）",
    }]


def test_legacy_plan_skips_after_a_finished_full_flash_receipt(monkeypatch, tmp_path):
    elf, sums = _first_flash(tmp_path)
    monkeypatch.setattr(update, "FIRST_FLASH_ELF", elf)
    monkeypatch.setattr(update, "FIRST_FLASH_SUMS", sums)
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "20261125T000000Z-first-flash-full-dfu.jsonl").write_text(
        json.dumps({"stage": "planned", "mode": "erase_all",
                    "serial": "ABC123", "elf_sha256": _digest(ELF)}) + "\n"
        + json.dumps({"stage": "erase_issued"}) + "\n"
        + json.dumps({"stage": "application_cdc_returned"}) + "\n",
        encoding="utf-8",
    )
    device = {"status": "legacy", "serial": "ABC123", "port": "COM9"}
    result = update.plan(
        "cusrul/Crabit", TAG, device=device, release=_release(with_bw16=False)
    )
    assert result["up_to_date"] is True
    assert result["steps"][0]["action"] == "skip"
    assert result["full_flash_receipt"]["written_at"] == "20261125T000000Z"


def test_wait_for_rom_dfu_refuses_another_board(monkeypatch):
    monkeypatch.setattr(
        update.dfu, "connected_dfu", lambda: {r"USB\VID_0483&PID_DF11\DEADBEEF0000"}
    )
    with pytest.raises(update.UpdateError, match="另一块"):
        update.wait_for_rom_dfu("208F398D4834", seconds=0.1)


def test_flash_dfu_full_runs_the_erase_all_writer_and_pins_the_sha(monkeypatch, tmp_path):
    elf, sums = _first_flash(tmp_path)
    monkeypatch.setattr(update, "FIRST_FLASH_ELF", elf)
    monkeypatch.setattr(update, "FIRST_FLASH_SUMS", sums)
    monkeypatch.setattr(update, "wait_for_rom_dfu", lambda serial, seconds: serial)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="PASS\n", stderr="")

    monkeypatch.setattr(update.subprocess, "run", run)
    result = update.flash_dfu_full(
        repo="cusrul/Crabit",
        serial="208F398D4834",
        sha256=_digest(ELF),
        output=str(tmp_path / "full.jsonl"),
    )
    assert result["ok"] is True
    command = calls[0]
    assert command[1].endswith("flash_stm32_dfu.py")
    assert "--erase-all" in command
    assert "--from-rom-dfu" in command
    assert command[command.index("--serial") + 1] == "208F398D4834"
    assert command[command.index("--sha256") + 1] == _digest(ELF)

    with pytest.raises(update.UpdateError, match="不一致"):
        update.flash_dfu_full(
            repo="cusrul/Crabit",
            serial="208F398D4834",
            sha256="0" * 64,
            output=str(tmp_path / "other.jsonl"),
        )
    assert len(calls) == 1


def test_flash_a7_binds_the_expected_watch_serial(monkeypatch, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "crabit_st_a7_update.elf").write_bytes(ELF)
    (stage / "artifact.json").write_text(json.dumps({
        "schema_version": 1,
        "target": "stm32-watch-a7",
        "app_id": "timer",
        "elf": "crabit_st_a7_update.elf",
        "sha256": SHA,
        "build_id": "0" * 32,
    }), encoding="utf-8")
    (stage / "release.json").write_text(json.dumps({"tag": TAG}), encoding="utf-8")
    ports = iter([("COM9", "abc123"), ("COM9", "ABC123")])
    monkeypatch.setattr(update, "_single_port", lambda: next(ports))
    calls = []
    monkeypatch.setattr(
        update.subprocess,
        "run",
        lambda command, **kwargs: calls.append(command)
        or SimpleNamespace(returncode=0, stdout="{}", stderr=""),
    )
    result = update.flash_a7(
        str(stage), str(tmp_path / "receipt.jsonl"), "ABC123"
    )
    assert result["serial"] == "abc123"
    assert len(calls) == 1


def test_flash_a7_refuses_a_swapped_watch_between_checks(monkeypatch, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "crabit_st_a7_update.elf").write_bytes(ELF)
    (stage / "artifact.json").write_text(json.dumps({
        "schema_version": 1,
        "target": "stm32-watch-a7",
        "app_id": "timer",
        "elf": "crabit_st_a7_update.elf",
        "sha256": SHA,
        "build_id": "0" * 32,
    }), encoding="utf-8")
    (stage / "release.json").write_text(json.dumps({"tag": TAG}), encoding="utf-8")
    ports = iter([("COM9", "ABC123"), ("COM9", "DEF456")])
    monkeypatch.setattr(update, "_single_port", lambda: next(ports))
    called = []
    monkeypatch.setattr(
        update.subprocess,
        "run",
        lambda command, **kwargs: called.append(command),
    )
    with pytest.raises(update.UpdateError, match="序列号"):
        update.flash_a7(
            str(stage), str(tmp_path / "receipt.jsonl"), "ABC123"
        )
    assert called == []
