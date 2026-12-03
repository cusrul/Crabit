"""Probe, plan, stage and flash one published firmware release.

This is the Windows host side of the workshop firmware library.  It discovers
the single Crabit CDC port, reads the read-only identity, downloads release
artifacts into a fresh staging directory, and hands the staged files to the
existing guarded CLI.  It never invents a write path:

* ``app``  -> ``crabit_sdk.py flash --a7-protocol``
* ``bw16`` -> ``crabit_sdk.py flash`` with the pinned main/extension/report
  triple, which forwards to ``flash_bw16.py --auto-bridge``
* ``full`` -> ``crabit_sdk.py flash`` with the SWD writer and an operator-pinned
  installed-layout digest

Subcommands print one JSON object on stdout.  Expected failures print one line
on stderr and exit nonzero.  ``probe`` and ``plan`` never write; every write
subcommand is explicit and never retries.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))

import firmware_catalog as catalog  # noqa: E402
import firmware_release as release_spec  # noqa: E402
from tools import crabit_sdk as sdk_cli  # noqa: E402
from tools import crabit_windows_cdc as windows_cdc  # noqa: E402
from tools import enter_stm32_dfu as dfu  # noqa: E402
from tools import workshop_usb_guidance as usb_guidance  # noqa: E402

CRABIT_VID = 0x0483
CRABIT_PID = 0x5740
A7_ELF_NAME = "crabit_st_a7_update.elf"
A7_TARGET = "stm32-watch-a7"
FULL_ELF_NAME = "crabit_st.elf"
FULL_TARGET = "stm32l432cb-swd"
BW16_TARGET = "bw16-experience"


class UpdateError(RuntimeError):
    """A staged or live firmware operation was refused."""


def workspace() -> Path:
    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    profile = (os.environ.get("USERPROFILE") or "").strip()
    base = local or (str(Path(profile) / "AppData" / "Local") if profile else "")
    if not base:
        raise UpdateError("无法确定本机用户本地目录。")
    return Path(base) / "Crabit" / "SdkWorkshop" / "firmware"


def receipts_dir() -> Path:
    """Local write receipts; the only record of what this machine wrote."""
    return workspace() / "receipts"


def _crabit_ports() -> list[Any]:
    from serial.tools import list_ports

    return [
        port
        for port in list_ports.comports()
        if (port.vid, port.pid) == (CRABIT_VID, CRABIT_PID)
    ]


def _windows_dfu_help() -> str:
    return usb_guidance.dfu_help(ROOT)


def _single_port() -> tuple[str, str]:
    ports = _crabit_ports()
    if len(ports) == 1:
        port = ports[0]
    elif len(ports) > 1 and sys.platform == "win32":
        port = windows_cdc.unique_crabit_port(ports)
        if port is None:
            raise UpdateError(
                f"发现 {len(ports)} 个共用 STM32 USB ID 的串口，无法唯一确认 Crabit 手表。"
            )
    else:
        message = f"需要恰好一个 Crabit CDC 设备，当前检测到 {len(ports)} 个。"
        if not ports and sys.platform == "win32":
            message += usb_guidance.cdc_help(ROOT)
        raise UpdateError(message)
    serial = (port.serial_number or "").strip()
    if not serial:
        raise UpdateError("Crabit CDC 设备没有序列号，拒绝写入。")
    return port.device, serial


def probe() -> dict[str, Any]:
    """Read the installed identity without ARM, ENTER or any Flash write."""
    try:
        port, serial = _single_port()
    except UpdateError as error:
        return {"status": "unreachable", "detail": str(error)}
    try:
        if dfu.connected_dfu():
            # A second DFU board makes the handshake fail before the watch is
            # opened; never turn that into a destructive full-flash prompt.
            return {
                "status": "unknown",
                "port": port,
                "serial": serial,
                "detail": "检测到其他 STM32 ROM DFU 设备；请只连接这块表后重试。",
            }
    except (OSError, AttributeError):
        pass
    info_error: Exception
    try:
        info = dfu.read_info_without_proof(port, serial)
        return {"status": "ok", **info}
    except (OSError, ValueError) as error:
        info_error = error
    try:
        # Firmware that does implement the BREAK handshake gets the stronger
        # read-only path; stock firmware never reaches this branch.
        info = dfu.enter(port, serial, prove_normal_mode=True, info_only=True)
        return {"status": "ok", **info}
    except (OSError, ValueError) as error:
        info_error = error
    try:
        protocol = dfu.enter(
            port, serial, prove_normal_mode=True, protocol_only=True
        )
        return {
            "status": "version_unknown",
            "port": port,
            "serial": serial,
            "protocol": protocol,
            "scheme": "a7",
            "layout_id": 3,
            "detail": str(info_error),
        }
    except OSError as protocol_error:
        return {
            "status": "unknown",
            "port": port,
            "serial": serial,
            "detail": f"{info_error}; {protocol_error}",
        }
    except ValueError as protocol_error:
        # The CDC port opened but the watch answered neither the identity
        # nor the A7 protocol request: an old, non-A7 firmware. The
        # workshop routes this to a manual ROM-DFU full flash instead of
        # pretending it can do an incremental update.
        return {
            "status": "legacy",
            "port": port,
            "serial": serial,
            "detail": f"{info_error}; {protocol_error}",
        }


FIRST_FLASH_ELF = ROOT / "build" / "first-flash" / "crabit_st.elf"
FIRST_FLASH_SUMS = ROOT / "build" / "first-flash" / "SHA256SUMS.txt"
A7_FIRST_FLASH_ELF = ROOT / "build" / "a7-first-flash" / "image" / "crabit_a7_st.elf"
A7_FIRST_FLASH_SUMS = ROOT / "build" / "a7-first-flash" / "image" / "SHA256SUMS.txt"
_FULL_SUM_LINE = re.compile(r"^([0-9a-f]{64})\s+\*?(.+)$")


def _pinned_local_image(elf: Path, sums: Path, *, source: str, label: str):
    """Return one locally pinned whole-chip image, or None when it is absent.

    The digest is read from the adjacent ``SHA256SUMS.txt``, never computed
    from the file being authorized. A missing or mismatched entry is refused.
    """
    if not elf.is_file() or not sums.is_file():
        return None
    try:
        lines = sums.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        match = _FULL_SUM_LINE.fullmatch(line.strip())
        if match is None or match.group(2).strip() != elf.name:
            continue
        digest = match.group(1)
        if _sha256(elf) != digest:
            raise UpdateError(f"{elf} 与 SHA256SUMS.txt 不一致，拒绝使用。")
        return {
            "available": True,
            "source": source,
            "label": label,
            "path": str(elf),
            "sha256": digest,
            "bytes": elf.stat().st_size,
        }
    raise UpdateError(f"SHA256SUMS.txt 没有登记 {elf.name}，拒绝使用本机整机镜像。")


def _first_flash_image() -> dict[str, Any] | None:
    """Return the best checked local whole-chip image, or None when absent.

    The A7 image is preferred: a watch flashed with it reports ``a7`` and can
    take normal incremental updates afterwards. The stock first-flash image
    stays as an explicit fallback for restoring an old flat-layout watch.
    """
    for elf, sums, source, label in (
        (
            A7_FIRST_FLASH_ELF,
            A7_FIRST_FLASH_SUMS,
            "a7-first-flash",
            "本机 A7 整机镜像（刷完可用工坊增量更新）",
        ),
        (
            FIRST_FLASH_ELF,
            FIRST_FLASH_SUMS,
            "first-flash",
            "本机 first-flash 整机镜像（stock 布局，刷完仍需整板更新）",
        ),
    ):
        image = _pinned_local_image(elf, sums, source=source, label=label)
        if image is not None:
            return image
    return None


def resolve_full_image(
    repo: str | None = None,
    tag: str | None = None,
    local: str | Path | None = None,
) -> dict[str, Any]:
    """Choose the whole-chip image for a legacy full flash; never writes."""
    if repo and (tag or local):
        release = _resolve_release(repo, tag, local)
        full = next(
            (a for a in release.manifest["artifacts"] if a["role"] == "full"), None
        )
        if full is not None:
            return {
                "available": True,
                "source": "release",
                "label": f"{release.version} 整机镜像",
                "tag": release.tag,
                "version": release.version,
                "file": full["file"],
                "sha256": full["sha256"],
                "bytes": full["bytes"],
            }
    image = _first_flash_image()
    if image is None:
        raise UpdateError(
            "当前没有可用的整机镜像：所选版本没有 full 产物，本机也没有 "
            "build/a7-first-flash 或 build/first-flash 下的整机镜像。"
        )
    return image


def _fresh_dir(base: Path) -> Path:
    # Create only the missing parents; the leaf itself must be the new stage.
    base.parent.mkdir(parents=True, exist_ok=True)
    candidate = base
    number = 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{number}")
        number += 1
    candidate.mkdir()
    return candidate


def _github_token() -> str | None:
    return (os.environ.get("CRABIT_GITHUB_TOKEN") or "").strip() or None


def _resolve_release(
    repo: str, tag: str | None = None, local: str | Path | None = None
):
    """Return one release from GitHub, or from one local bundle folder."""
    if local is not None:
        found = catalog.load_local_bundle(local)
        if tag:
            return found.by_tag(tag)
        if len(found.releases) != 1:
            raise UpdateError("本地包里有多个版本，请用 --tag 指定。")
        return found.releases[0]
    if not tag:
        raise UpdateError("从 GitHub 读取版本需要 --tag。")
    return catalog.fetch_catalog(repo, token=_github_token(), limit=50).by_tag(tag)


def _asset_fetcher(release, repo: str, local: str | Path | None):
    if local is not None:
        return lambda artifact, destination: catalog.download_local(
            release, artifact, local, destination
        )
    token = _github_token()
    return lambda artifact, destination: catalog.download_artifact(
        release, artifact, destination, repo=repo, token=token
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_sha256(manifest: dict[str, Any]) -> str:
    canonical = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def flashloader_path(override: str | None = None) -> Path:
    if override:
        return Path(override)
    from tools import flash_bw16

    return flash_bw16.default_flashloader()


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _release_record(release, role: str, artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    manifest = release.manifest
    record = {
        "tag": release.tag,
        "version": release.version,
        "channel": manifest["channel"],
        "layout": manifest["layout"],
        "layout_id": manifest["layout_id"],
        "role": role,
        "artifacts": [
            {
                "role": artifact["role"],
                "file": artifact["file"],
                "sha256": artifact["sha256"],
                "bytes": artifact["bytes"],
            }
            for artifact in artifacts
        ],
    }
    if role == "bw16":
        record["flashloader_sha256"] = manifest["bw16"]["flashloader_sha256"]
    return record


# --- staging ---------------------------------------------------------------


def _stage_app(release, destination: Path, fetch) -> dict[str, Any]:
    artifact = release.artifact("app")
    if artifact["target"] != A7_TARGET:
        raise UpdateError(f"{release.tag} 的 app artifact 目标不是 {A7_TARGET}。")
    downloaded = fetch(artifact, destination)
    firmware = destination / A7_ELF_NAME
    if downloaded != firmware:
        downloaded.replace(firmware)
    spec = {
        "schema_version": 1,
        "target": A7_TARGET,
        "app_id": artifact["app"]["id"],
        "elf": A7_ELF_NAME,
        "sha256": artifact["sha256"],
        "build_id": artifact["build_id"],
    }
    return {
        "artifact": spec,
        "record": _release_record(release, "app", [artifact]),
        "files": {"firmware": str(firmware)},
        "summary": {
            "app_id": artifact["app"]["id"],
            "build_id": artifact["build_id"],
            "sha256": artifact["sha256"],
            "bytes": artifact["bytes"],
        },
    }


def _stage_full(release, destination: Path, fetch) -> dict[str, Any]:
    artifact = release.artifact("full")
    if artifact["target"] != FULL_TARGET:
        raise UpdateError(f"{release.tag} 的 full artifact 目标不是 {FULL_TARGET}。")
    downloaded = fetch(artifact, destination)
    firmware = destination / FULL_ELF_NAME
    if downloaded != firmware:
        downloaded.replace(firmware)
    app = next(
        (a for a in release.manifest["artifacts"] if a["role"] == "app"), None
    )
    spec = {
        "schema_version": 1,
        "target": FULL_TARGET,
        "app_id": app["app"]["id"] if app else "crabit",
        "elf": FULL_ELF_NAME,
        "sha256": artifact["sha256"],
    }
    return {
        "artifact": spec,
        "record": _release_record(release, "full", [artifact]),
        "files": {"firmware": str(firmware)},
        "summary": {
            "elf": FULL_ELF_NAME,
            "sha256": artifact["sha256"],
            "bytes": artifact["bytes"],
        },
    }


def _stage_bw16(release, destination: Path, fetch, pair: str | None) -> dict[str, Any]:
    pairs = sorted(
        {a["pair"] for a in release.manifest["artifacts"] if a.get("pair")}
    )
    if not pairs:
        raise UpdateError(f"{release.tag} 没有 BW16 主/扩展/report 配对。")
    if pair is None:
        if len(pairs) != 1:
            raise UpdateError(f"{release.tag} 有多个 BW16 配对，请用 --pair 指定。")
        pair = pairs[0]
    if pair not in pairs:
        raise UpdateError(f"{release.tag} 没有 BW16 配对 {pair}。")
    members = release_spec.pair_artifacts(release.manifest, pair)
    downloaded = {
        name: fetch(artifact, destination)
        for name, artifact in members.items()
    }
    (destination / "stock-pack").mkdir()
    downloaded["main"].replace(destination / "stock-pack" / "km0_km4_image2.bin")
    downloaded["extension"].replace(destination / "games-extension.bin")
    downloaded["inputs"].replace(destination / "sketch-inputs.json")
    downloaded["report"].replace(destination / "report.json")
    report = json.loads((destination / "report.json").read_text(encoding="utf-8-sig"))
    app_id = sdk_cli.bw16_report_app_id(report)
    checked = sdk_cli.bw16_build_receipt(destination, app_id)
    return {
        "artifact": checked,
        "record": _release_record(release, "bw16", list(members.values())),
        "files": {
            "firmware": str(destination / "report.json"),
            "folder": str(destination),
        },
        "summary": {
            "pair": pair,
            "app_id": app_id,
            "main_sha256": checked["main"]["sha256"],
            "extension_sha256": checked["extension"]["sha256"],
            "report_sha256": checked["report"]["sha256"],
        },
    }


_STAGERS = {
    "app": _stage_app,
    "full": _stage_full,
    "bw16": _stage_bw16,
}


def stage(
    repo: str,
    tag: str | None,
    role: str,
    output: str | None = None,
    pair: str | None = None,
    local: str | Path | None = None,
    expected_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Copy one release unit into a fresh staging directory."""
    if role not in _STAGERS:
        raise UpdateError(f"未知的暂存类型 {role}，可用：{sorted(_STAGERS)}。")
    release = _resolve_release(repo, tag, local)
    if expected_manifest_sha256 is not None:
        if not re.fullmatch(r"[0-9a-f]{64}", expected_manifest_sha256):
            raise UpdateError("期望的版本清单 SHA-256 无效，拒绝暂存。")
        if _manifest_sha256(release.manifest) != expected_manifest_sha256:
            raise UpdateError("版本清单已变化，拒绝暂存；请重新检查版本。")
    fetch = _asset_fetcher(release, repo, local)
    base = Path(output) if output else workspace() / release.tag
    destination = _fresh_dir(base / role)
    try:
        if role == "bw16":
            result = _stage_bw16(release, destination, fetch, pair)
        else:
            result = _STAGERS[role](release, destination, fetch)
        artifact_path = destination / "artifact.json"
        record_path = destination / "release.json"
        _write_json(artifact_path, result["artifact"])
        _write_json(record_path, result["record"])
    except BaseException:
        # A partial download must not look like a usable stage.
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return {
        "ok": True,
        "stage": str(destination),
        "artifact": str(artifact_path),
        "release": str(record_path),
        "tag": release.tag,
        "version": release.version,
        "role": role,
        **result["files"],
        **result["summary"],
    }


# --- planning --------------------------------------------------------------


def plan(repo: str, tag: str | None = None, *, device: dict[str, Any] | None = None,
         release=None, local: str | Path | None = None) -> dict[str, Any]:
    """Describe what one release would write to the connected watch; no writes."""
    if release is None:
        release = _resolve_release(repo, tag, local)
    live = device is None
    device = probe() if live else device
    manifest = release.manifest
    status = device.get("status")
    device_scheme = device.get("scheme")
    device_layout = device.get("layout_id")
    warnings: list[str] = []
    steps: list[dict[str, Any]] = []

    app = next((a for a in manifest["artifacts"] if a["role"] == "app"), None)
    non_a7 = status == "legacy" or (status == "ok" and device_scheme != "a7")
    if non_a7:
        # A stock/old watch cannot take an A7 app update. The shop offers one
        # explicit path instead: manual ROM DFU, whole-chip erase, one image.
        full = next((a for a in manifest["artifacts"] if a["role"] == "full"), None)
        if full is not None:
            image: dict[str, Any] | None = {
                "available": True,
                "source": "release",
                "label": f"{release.version} 整机镜像",
                "tag": release.tag,
                "version": release.version,
                "file": full["file"],
                "sha256": full["sha256"],
                "bytes": full["bytes"],
            }
        else:
            image = _first_flash_image()
        if image is None:
            reason = (
                "这块表不是 A7 格式；所选版本没有 full 整机镜像，本机也没有 "
                "build/a7-first-flash 或 build/first-flash 下的整机镜像，无法整板烧录。"
            )
            return {
                "ok": False,
                "tag": release.tag,
                "version": release.version,
                "layout_id": manifest["layout_id"],
                "device": device,
                "steps": [{"role": "full", "action": "blocked", "reason": reason}],
                "warnings": ["这块表不是 A7 格式，不能做增量更新。"],
                "full_available": False,
                "full_image": None,
                "full_flash_receipt": None,
                "needs_full_flash": True,
                "up_to_date": False,
                "blocked": reason,
            }
        previous = last_full_dfu_write(device.get("serial"), image["sha256"])
        step: dict[str, Any] = {
            "role": "full",
            "action": "write",
            "sha256": image["sha256"],
            "source": image["source"],
            "summary": "手工进入 DFU 后整片擦除，再写入完整镜像（会清空设置和存储）",
        }
        if previous is not None:
            step = {
                "role": "full",
                "action": "skip",
                "sha256": image["sha256"],
                "source": image["source"],
                "summary": "已用同一镜像整板烧录过这块表，跳过",
                "reason": f"本机写入记录显示 {previous['written_at']} 已整板烧录过。",
            }
        return {
            "ok": False,
            "tag": release.tag,
            "version": release.version,
            "layout_id": manifest["layout_id"],
            "device": device,
            "steps": [step],
            "warnings": ["这块表不是 A7 格式，不能做增量更新；只能整板烧录。"],
            "full_available": True,
            "full_image": image,
            "full_flash_receipt": previous,
            "needs_full_flash": True,
            "up_to_date": previous is not None,
            "blocked": None,
        }
    if app is not None:
        if status in {"unreachable", "unknown"}:
            steps.append(
                {
                    "role": "app",
                    "action": "blocked",
                    "reason": "无法读取设备身份，停止；请检查 USB、端口和驱动后重试。",
                }
            )
        elif status == "version_unknown":
            warnings.append("设备没有版本回读，按 A7 增量写入。")
            steps.append(
                {
                    "role": "app",
                    "action": "write",
                    "scheme": "a7",
                    "app_id": app["app"]["id"],
                    "build_id": app["build_id"],
                    "summary": f"App 窗口 {app['sha256'][:12]}",
                }
            )
        elif device_scheme != "a7" or device_layout != manifest["layout_id"]:
            steps.append(
                {
                    "role": "app",
                    "action": "blocked",
                    "reason": (
                        f"设备是 {device_scheme or '未知'}/布局 {device_layout}，"
                        f"版本需要 a7/布局 {manifest['layout_id']}；"
                        "请先用整板 SWD 入口迁移。"
                    ),
                }
            )
        else:
            current = status == "ok" and device.get("build") == app["build_id"]
            steps.append(
                {
                    "role": "app",
                    "action": "skip" if current else "write",
                    "scheme": "a7",
                    "app_id": app["app"]["id"],
                    "build_id": app["build_id"],
                    "summary": (
                        "App 已是这个版本，跳过"
                        if current
                        else f"App 窗口 {app['sha256'][:12]}"
                    ),
                    **(
                        {"reason": "手表当前运行的就是这个版本。"}
                        if current
                        else {}
                    ),
                }
            )

    app_preflight_error = None
    app_step = next((step for step in steps if step["action"] == "write"), None)
    if live and sys.platform == "win32" and app_step is not None:
        from tools import crabit_stm32_a7_deploy as a7

        try:
            a7.check_protocol_programmer()
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            app_preflight_error = f"STM32CubeProgrammer 未通过启动检查，尚未写入：{exc}"
        else:
            try:
                a7.check_protocol_target(device.get("serial"))
            except (ValueError, OSError) as exc:
                app_preflight_error = f"未能确认手表的 USB 位置，尚未写入：{exc}"
        if app_preflight_error is not None:
            app_step.update(action="blocked", reason=app_preflight_error)

    pairs = sorted({a["pair"] for a in manifest["artifacts"] if a.get("pair")})
    for pair in pairs:
        members = release_spec.pair_artifacts(manifest, pair)
        step = {
            "role": "bw16",
            "pair": pair,
            "action": "write" if status in {"ok", "version_unknown"} else "blocked",
            "files": {name: member["file"] for name, member in members.items()},
            "summary": "BW16 主 + 扩展 + report（整对写入，无 A/B 回退）",
        }
        if step["action"] == "blocked":
            step["reason"] = "写 BW16 需要先通过同一个 CDC 建立桥接，设备当前不可达。"
        else:
            previous = last_bw16_write(
                device.get("serial"),
                members["main"]["sha256"],
                members["extension"]["sha256"],
            )
            if previous is not None:
                step["action"] = "skip"
                step["summary"] = "BW16 主 + 扩展已写入过，跳过"
                step["reason"] = (
                    "本机写入记录显示蓝牙芯片已是这套"
                    f"（{previous['written_at']}）。"
                )
        steps.append(step)
        pinned = manifest["bw16"]["flashloader_sha256"]
        loader = flashloader_path()
        loader_error = None
        if not loader.is_file():
            loader_error = f"缺少 Realtek RAM loader：{loader}"
        elif _sha256(loader) != pinned:
            loader_error = (
                "本机 Realtek 工具的 loader 与版本固定的 SHA-256 不一致；"
                "请安装对应版本后重试。"
            )
        if loader_error is not None:
            if step["action"] == "write":
                step["action"] = "blocked"
                step["reason"] = loader_error
            elif step["action"] == "skip":
                # The pair is current, but a forced rewrite must not start with
                # a loader this release does not pin.
                step["loader_error"] = loader_error

    writable = [step for step in steps if step["action"] == "write"]
    blocked_steps = [step for step in steps if step["action"] == "blocked"]
    up_to_date = bool(steps) and not writable and not blocked_steps
    blocked = app_preflight_error
    if not writable and blocked is None:
        if blocked_steps:
            blocked = blocked_steps[0].get("reason") or "计划被阻断。"
        elif not up_to_date:
            blocked = "这个版本没有可写入的产物。"
    full = next((a for a in manifest["artifacts"] if a["role"] == "full"), None)
    return {
        "ok": blocked is None,
        "tag": release.tag,
        "version": release.version,
        "manifest_sha256": _manifest_sha256(manifest),
        "layout_id": manifest["layout_id"],
        "device": device,
        "steps": steps,
        "warnings": warnings,
        "full_available": full is not None,
        "up_to_date": up_to_date,
        "blocked": blocked,
    }


# --- writing ---------------------------------------------------------------


def _run_cli(args: list[str], *, timeout: int = 900) -> dict[str, Any]:
    command = [sys.executable, str(ROOT / "tools" / "crabit_sdk.py"), "flash", *args]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        try:
            structured = json.loads(completed.stdout)
            if isinstance(structured, dict) and isinstance(structured.get("error"), str):
                raise UpdateError(structured["error"])
        except json.JSONDecodeError:
            pass
        raise UpdateError(detail[-4000:] or f"写入进程退出码 {completed.returncode}")
    text = completed.stdout.strip()
    try:
        return json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {"cli_stdout": text[-2000:]}


def _new_receipt(tag: str, role: str, output: str | None) -> Path:
    if output:
        receipt = Path(output)
        if receipt.exists():
            raise UpdateError(f"回执已存在，拒绝覆盖：{receipt}")
        return receipt
    receipts = receipts_dir()
    receipts.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return receipts / f"{stamp}-{tag}-{role}.jsonl"


def last_bw16_write(
    serial: str | None, main_sha256: str, extension_sha256: str
) -> dict[str, Any] | None:
    """Return the last successful BW16 pair write of this exact pair to a watch.

    Only this machine's receipts are consulted, and only a finished write with
    verified checksums counts.  The caller treats a match as "no rewrite
    needed", never as proof of what the watch runs.
    """
    if not serial:
        return None
    directory = receipts_dir()
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob("*-bw16.jsonl"), reverse=True):
        start: dict[str, Any] | None = None
        finish: dict[str, Any] | None = None
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("event") == "start":
                start = event
            elif event.get("event") == "finish":
                finish = event
        if start is None or finish is None:
            continue
        if finish.get("status") != "pass":
            continue
        if finish.get("checksums_verified") is not True:
            continue
        if start.get("serial") != serial:
            continue
        if start.get("main_sha256") != main_sha256:
            continue
        if start.get("extension_sha256") != extension_sha256:
            continue
        return {
            "receipt": str(path),
            "written_at": path.name.split("-", 1)[0],
        }
    return None


def last_full_dfu_write(serial: str | None, elf_sha256: str) -> dict[str, Any] | None:
    """Return the last successful full-flash of this exact image to a watch.

    Only a receipt that reached ``application_cdc_returned`` counts. This is
    local evidence of what this machine wrote, not proof of what the watch
    currently runs.
    """
    if not serial:
        return None
    directory = receipts_dir()
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob("*-full-dfu.jsonl"), reverse=True):
        planned: dict[str, Any] | None = None
        returned = False
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("stage") == "planned":
                planned = event
            elif event.get("stage") == "application_cdc_returned":
                returned = True
        if planned is None or not returned:
            continue
        if planned.get("mode") != "erase_all":
            continue
        if planned.get("serial") != serial:
            continue
        if planned.get("elf_sha256") != elf_sha256:
            continue
        return {
            "receipt": str(path),
            "written_at": path.name.split("-", 1)[0],
        }
    return None


def wait_for_rom_dfu(serial: str, seconds: float = 120) -> str:
    """Wait for exactly one matching ROM DFU; refuse a different board."""
    expected = dfu.DFU_PREFIX + serial.upper()
    deadline = time.monotonic() + seconds
    last = "尚未看到 STM32 ROM DFU"
    while time.monotonic() < deadline:
        try:
            devices = dfu.connected_dfu()
        except OSError as error:
            last = str(error)
            time.sleep(0.5)
            continue
        if expected in devices:
            if len(devices) != 1:
                raise UpdateError(
                    "检测到多个 STM32 ROM DFU 设备；请只连接要刷的这块表。"
                )
            return expected
        if devices:
            raise UpdateError(
                "检测到另一块 STM32 ROM DFU 设备，序列号与这块表不一致；拒绝写入。"
            )
        time.sleep(0.5)
    raise UpdateError(
        f"等待手表进入 DFU 超时（{int(seconds)} 秒）：{last}。"
        "请确认已手动进入 ROM DFU 后重试；不会自动重试。" + _windows_dfu_help()
    )


def flash_dfu_full(
    *,
    repo: str,
    serial: str,
    sha256: str,
    tag: str | None = None,
    local: str | Path | None = None,
    wait_seconds: float = 120,
    output: str | None = None,
    programmer: str | None = None,
) -> dict[str, Any]:
    """Erase the whole STM32 Flash and write one complete image from ROM DFU."""
    if not re.fullmatch(r"[0-9A-F]{12}", serial or ""):
        raise UpdateError("整板烧录需要 12 位大写十六进制 USB 序列号。")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
        raise UpdateError("整板烧录需要完整的镜像 SHA-256。")
    image = resolve_full_image(repo, tag, local)
    if image["sha256"] != sha256:
        raise UpdateError("整机镜像 SHA-256 与确认时不一致，拒绝写入。")
    elf = Path(image["path"]) if image.get("path") else None
    label = image.get("tag") or image.get("source") or "local"
    if elf is None:
        staged = stage(repo, image["tag"], "full", None, None, local)
        elf = Path(staged["firmware"])
        if staged.get("sha256") != sha256:
            raise UpdateError("暂存的整机镜像 SHA-256 与确认时不一致，拒绝写入。")
    receipt = _new_receipt(label, "full-dfu", output)
    wait_for_rom_dfu(serial, wait_seconds)
    command = [
        sys.executable,
        str(ROOT / "tools" / "flash_stm32_dfu.py"),
        str(elf),
        "--execute",
        "--from-rom-dfu",
        "--erase-all",
        "--serial",
        serial,
        "--sha256",
        sha256,
        "--receipt",
        str(receipt),
        *(["--programmer", programmer] if programmer else []),
    ]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise UpdateError(detail[-4000:] or f"整板烧录进程退出码 {completed.returncode}")
    return {
        "ok": True,
        "serial": serial,
        "source": image["source"],
        "tag": image.get("tag"),
        "sha256": sha256,
        "bytes": image["bytes"],
        "receipt": str(receipt),
        "cli_stdout": completed.stdout.strip()[-4000:],
    }


def _read_stage(stage_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        spec = json.loads((stage_dir / "artifact.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise UpdateError(f"暂存目录缺少有效的 artifact.json：{error}") from error
    record: dict[str, Any] = {}
    record_path = stage_dir / "release.json"
    if record_path.is_file():
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise UpdateError(f"暂存 release.json 无效：{error}") from error
    if spec.get("schema_version") != 1:
        raise UpdateError("暂存 artifact.json 的 schema_version 不是 1。")
    return spec, record


def _verify_stage(stage_dir: Path) -> dict[str, Any]:
    spec, _ = _read_stage(stage_dir)
    if spec.get("target") != A7_TARGET or spec.get("elf") != A7_ELF_NAME:
        raise UpdateError("暂存 artifact.json 不是 A7 更新记录。")
    firmware = stage_dir / A7_ELF_NAME
    if not firmware.is_file():
        raise UpdateError("暂存目录缺少 A7 ELF。")
    if _sha256(firmware) != spec.get("sha256"):
        raise UpdateError("暂存 ELF 的 SHA-256 与记录不一致。")
    return spec


def _normalised_serial(value: str) -> str:
    return value.strip().upper()


def _require_serial(actual: str, expected: str | None) -> None:
    if expected is None:
        return
    if not isinstance(expected, str) or not re.fullmatch(
        r"[A-Za-z0-9:_-]{1,64}", expected.strip()
    ):
        raise UpdateError("期望的手表序列号无效，拒绝写入。")
    if _normalised_serial(actual) != _normalised_serial(expected):
        raise UpdateError(
            "连接的 Crabit 手表与请求绑定的序列号不一致，拒绝写入；请重新检查。"
        )


def flash_a7(
    stage_path: str, output: str | None = None, expected_serial: str | None = None
) -> dict[str, Any]:
    """Write one staged A7 app update through the existing protocol handoff."""
    stage_dir = Path(stage_path)
    spec = _verify_stage(stage_dir)
    port, serial = _single_port()
    _require_serial(serial, expected_serial)
    receipt = _new_receipt("a7", spec["app_id"], output)
    _port_again, serial_again = _single_port()
    _require_serial(serial_again, expected_serial or serial)
    result = _run_cli(
        [
            str(stage_dir / "artifact.json"),
            "--execute",
            "--a7-protocol",
            "--serial",
            serial,
            "--sha256",
            spec["sha256"],
            "--output",
            str(receipt),
        ]
    )
    return {
        "ok": True,
        "stage": str(stage_dir),
        "port": port,
        "serial": serial,
        "receipt": str(receipt),
        "app_id": spec["app_id"],
        "build_id": spec["build_id"],
        "sha256": spec["sha256"],
        "cli": result,
    }


def flash_bw16(
    stage_path: str,
    output: str | None = None,
    flashloader: str | None = None,
    expected_serial: str | None = None,
) -> dict[str, Any]:
    """Write one staged BW16 pair; the pinned triple is re-hashed first."""
    stage_dir = Path(stage_path)
    spec, record = _read_stage(stage_dir)
    if spec.get("target") != BW16_TARGET:
        raise UpdateError("暂存 artifact.json 不是 BW16 记录。")
    checked = sdk_cli.bw16_build_receipt(stage_dir, spec.get("app_id"))
    if spec != checked:
        raise UpdateError("暂存 BW16 记录与文件不一致，拒绝写入。")
    loader = flashloader_path(flashloader)
    if not loader.is_file():
        raise UpdateError(f"缺少 Realtek RAM loader：{loader}")
    loader_digest = _sha256(loader)
    pinned = record.get("flashloader_sha256")
    if loader_digest != pinned:
        raise UpdateError(
            "本机 Realtek 工具的 loader 与版本固定的 SHA-256 不一致，拒绝写入。"
        )
    port, serial = _single_port()
    _require_serial(serial, expected_serial)
    receipt = _new_receipt(record.get("tag", "bw16"), "bw16", output)
    _port_again, serial_again = _single_port()
    _require_serial(serial_again, expected_serial or serial)
    result = _run_cli(
        [
            str(stage_dir / "artifact.json"),
            "--execute",
            "--serial",
            serial,
            "--bw16-flashloader",
            str(loader),
            "--bw16-fast",
            "--expect-main-sha256",
            checked["main"]["sha256"],
            "--expect-extension-sha256",
            checked["extension"]["sha256"],
            "--expect-loader-sha256",
            loader_digest,
            "--retire-ota2",
            "--receipt",
            str(receipt),
        ],
        timeout=1200,
    )
    return {
        "ok": True,
        "stage": str(stage_dir),
        "port": port,
        "serial": serial,
        "receipt": str(receipt),
        "app_id": spec["app_id"],
        "main_sha256": checked["main"]["sha256"],
        "extension_sha256": checked["extension"]["sha256"],
        "loader_sha256": loader_digest,
        "cli": result,
    }


def flash_full(
    stage_path: str,
    stlink: str,
    installed_layout_sha256: str,
    output: str | None = None,
    programmer: str | None = None,
) -> dict[str, Any]:
    """Write one staged full image over SWD; the CLI re-checks the installed pages."""
    stage_dir = Path(stage_path)
    spec, record = _read_stage(stage_dir)
    if spec.get("target") != FULL_TARGET or spec.get("elf") != FULL_ELF_NAME:
        raise UpdateError("暂存 artifact.json 不是整机 SWD 记录。")
    firmware = stage_dir / FULL_ELF_NAME
    if not firmware.is_file() or _sha256(firmware) != spec.get("sha256"):
        raise UpdateError("暂存整机 ELF 缺失或 SHA-256 不一致。")
    if not stlink.strip():
        raise UpdateError("整机 SWD 写入需要 ST-LINK 序列号。")
    if not installed_layout_sha256.strip():
        raise UpdateError("整机 SWD 写入需要已核准的布局 SHA-256。")
    receipt = _new_receipt(record.get("tag", "full"), "full", output)
    result = _run_cli(
        [
            str(stage_dir / "artifact.json"),
            "--execute",
            "--probe",
            stlink.strip(),
            "--installed-layout-sha256",
            installed_layout_sha256.strip(),
            *(["--programmer", programmer] if programmer else []),
        ],
        timeout=1200,
    )
    return {
        "ok": True,
        "stage": str(stage_dir),
        "stlink": stlink.strip(),
        "receipt": str(receipt),
        "sha256": spec["sha256"],
        "cli": result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Workshop firmware device operations")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("probe", help="read the installed identity; never writes")

    planning = commands.add_parser("plan", help="describe the write for one release")
    planning.add_argument("--repo", default="cusrul/Crabit")
    planning.add_argument("--tag")
    planning.add_argument("--local", help="read one local release bundle instead")

    staging = commands.add_parser("stage", help="copy one release unit")
    staging.add_argument("--repo", default="cusrul/Crabit")
    staging.add_argument("--tag")
    staging.add_argument("--local", help="read one local release bundle instead")
    staging.add_argument("--role", choices=sorted(_STAGERS), default="app")
    staging.add_argument("--pair")
    staging.add_argument("--output")
    staging.add_argument("--expect-manifest-sha256")

    flash_app = commands.add_parser("flash-a7", help="write one staged A7 app update")
    flash_app.add_argument("--stage", required=True)
    flash_app.add_argument("--expect-serial")
    flash_app.add_argument("--output")

    flash_pair = commands.add_parser("flash-bw16", help="write one staged BW16 pair")
    flash_pair.add_argument("--stage", required=True)
    flash_pair.add_argument("--expect-serial")
    flash_pair.add_argument("--flashloader")
    flash_pair.add_argument("--output")

    flash_image = commands.add_parser("flash-full", help="write one staged full image over SWD")
    flash_image.add_argument("--stage", required=True)
    flash_image.add_argument("--stlink", required=True)
    flash_image.add_argument("--installed-layout-sha256", required=True)
    flash_image.add_argument("--programmer")
    flash_image.add_argument("--output")

    image_info = commands.add_parser(
        "full-image", help="describe the whole-chip image a legacy full flash would write"
    )
    image_info.add_argument("--repo", default="cusrul/Crabit")
    image_info.add_argument("--tag")
    image_info.add_argument("--local", help="read one local release bundle instead")
    image_info.add_argument("--serial", help="report a local successful full flash for this watch")

    dfu_full = commands.add_parser(
        "flash-dfu-full",
        help="manual ROM DFU: erase the whole Flash and write one complete image",
    )
    dfu_full.add_argument("--repo", default="cusrul/Crabit")
    dfu_full.add_argument("--tag")
    dfu_full.add_argument("--local", help="read one local release bundle instead")
    dfu_full.add_argument("--serial", required=True)
    dfu_full.add_argument("--sha256", required=True)
    dfu_full.add_argument("--wait-seconds", type=float, default=120)
    dfu_full.add_argument("--programmer")
    dfu_full.add_argument("--output")

    args = parser.parse_args(argv)
    try:
        if args.command == "probe":
            result = probe()
        elif args.command == "plan":
            result = plan(args.repo, args.tag, local=args.local)
        elif args.command == "stage":
            result = stage(
                args.repo, args.tag, args.role, args.output, args.pair, args.local,
                expected_manifest_sha256=args.expect_manifest_sha256,
            )
        elif args.command == "flash-a7":
            result = flash_a7(args.stage, args.output, args.expect_serial)
        elif args.command == "flash-bw16":
            result = flash_bw16(
                args.stage, args.output, args.flashloader, args.expect_serial
            )
        elif args.command == "full-image":
            result = resolve_full_image(args.repo, args.tag, args.local)
            previous = last_full_dfu_write(args.serial, result["sha256"])
            result["last_flashed_at"] = previous["written_at"] if previous else None
            result["last_receipt"] = previous["receipt"] if previous else None
        elif args.command == "flash-dfu-full":
            result = flash_dfu_full(
                repo=args.repo,
                serial=args.serial,
                sha256=args.sha256,
                tag=args.tag,
                local=args.local,
                wait_seconds=args.wait_seconds,
                output=args.output,
                programmer=args.programmer,
            )
        else:
            result = flash_full(
                args.stage,
                args.stlink,
                args.installed_layout_sha256,
                args.output,
                args.programmer,
            )
    except (UpdateError, catalog.CatalogError, release_spec.ManifestError, OSError,
            ValueError) as error:
        print(f"firmware {args.command} failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
