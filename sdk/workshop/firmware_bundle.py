"""Build one local workshop release bundle from existing build outputs.

The bundle is exactly what a GitHub Release would carry: a flat folder with
``manifest.json`` and the stable asset names from ``firmware-release.md``.
Nothing here uploads or publishes; it only copies verified build outputs and
writes the manifest after checking every digest.

Inputs are build outputs, never renamed by hand:

* ``--app``     an A7 build directory containing ``artifact.json`` and the ELF
* ``--bw16``    an SDK BW16 build directory (``report.json`` + stock-pack +
                ``games-extension.bin`` + ``sketch-inputs.json``)
* ``--full``    a whole-chip ``crabit_st.elf``
* ``--flashloader`` the Realtek RAM loader pinned for write compatibility; the
  vendor binary is never copied into the bundle or distributed with it

``--source-commit``, ``--source-tag`` and ``--sdk-image-id`` are an explicit
declaration by the caller.  They are recorded verbatim and are not evidence
that the bytes were built from that commit or image.  ``--published-at`` fixes
the manifest timestamp so identical inputs produce identical manifest bytes.

A ``build-receipt.json`` written by the local container wrapper is validated
when present: both halves must carry matching declarations, and each receipt's
member hashes must match the exported files.  ``--require-build-receipts``
rejects exports without one.  The receipt is a wrapper declaration, not
independent proof, and it is never copied into the release folder.

The output directory must not exist.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import firmware_release as release_spec  # noqa: E402
from tools import crabit_sdk as sdk_cli  # noqa: E402
from tools import flash_bw16  # noqa: E402


class BundleError(RuntimeError):
    """A bundle that must not be produced."""


APP_ASSET = "stm32-app.elf"
FULL_ASSET = "stm32-full.elf"
MAIN_ASSET = "bw16-main.bin"
EXTENSION_ASSET = "bw16-extension.bin"
REPORT_ASSET = "bw16-report.json"
INPUTS_ASSET = "bw16-inputs.json"
SOURCE_COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
SOURCE_TAG = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]{0,127}")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
RECEIPT_NAME = "build-receipt.json"
A7_RECEIPT_ACTION = "build-a7"
BW16_RECEIPT_ACTION = "build-bw16"
A7_RECEIPT_MEMBERS = ("artifact.json", "crabit_st_a7_update.elf")
BW16_RECEIPT_MEMBERS = (
    "artifact.json",
    "stock-pack/km0_km4_image2.bin",
    "games-extension.bin",
    "report.json",
    "sketch-inputs.json",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise BundleError(message)


def _copy(source: Path, destination: Path) -> dict[str, Any]:
    _require(source.is_file(), f"缺少文件：{source}")
    shutil.copyfile(source, destination)
    return {
        "file": destination.name,
        "sha256": _sha256(destination),
        "bytes": destination.stat().st_size,
    }


def _declared_source(
    commit: str | None, tag: str | None, sdk_image_id: str | None
) -> dict[str, str] | None:
    if commit is None and tag is None and sdk_image_id is None:
        return None
    _require(
        commit is not None and sdk_image_id is not None,
        "来源声明不完整：commit 与 sdk image 必须同时提供，或同时省略",
    )
    _require(
        isinstance(commit, str) and SOURCE_COMMIT.fullmatch(commit),
        "来源 commit 必须是 40 位小写十六进制",
    )
    _require(
        isinstance(sdk_image_id, str) and IMAGE_ID.fullmatch(sdk_image_id),
        "来源镜像必须是本地 sha256 镜像 ID",
    )
    record = {"commit": commit, "sdk_image": sdk_image_id}
    if tag is not None:
        _require(
            isinstance(tag, str) and SOURCE_TAG.fullmatch(tag),
            "来源 tag 不符合安全 tag 规则",
        )
        record["tag"] = tag
    return record


def _published_at(value: str | None) -> str:
    if value is None:
        return (
            datetime.now(timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
    try:
        parsed = release_spec.parse_timestamp(value)
    except release_spec.ManifestError as error:
        raise BundleError(str(error)) from error
    return (
        parsed.astimezone(timezone.utc)
        .replace(microsecond=0)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def _member_sha256(root: Path, relative: str) -> str:
    path = root.joinpath(*relative.split("/"))
    _require(not path.is_symlink() and path.is_file(),
             f"构建回执成员缺失或不是普通文件：{relative}")
    resolved = path.resolve(strict=True)
    _require(resolved.is_relative_to(root.resolve()),
             f"构建回执成员逃出导出目录：{relative}")
    digest = hashlib.sha256()
    with resolved.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _build_receipt(
    folder: Path, *, action: str, target: str, members: tuple[str, ...]
) -> dict[str, Any] | None:
    path = folder / RECEIPT_NAME
    if not path.exists() and not path.is_symlink():
        return None
    _require(not path.is_symlink() and path.is_file(),
             "构建回执必须是普通本地文件")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise BundleError("构建回执不是可读 JSON") from error
    _require(isinstance(data, dict), "构建回执必须是对象")
    _require(type(data.get("schema_version")) is int
             and data["schema_version"] == 1,
             "构建回执 schema_version 必须是 1")
    _require(data.get("action") == action, f"构建回执 action 必须是 {action}")
    _require(data.get("target") == target, f"构建回执 target 必须是 {target}")
    _require(isinstance(data.get("app_sha256"), str)
             and SHA256_HEX.fullmatch(data["app_sha256"]),
             "构建回执 app_sha256 不合法")
    _require(isinstance(data.get("sdk_image_id"), str)
             and IMAGE_ID.fullmatch(data["sdk_image_id"]),
             "构建回执 sdk_image_id 不合法")
    if "sources_sha256" in data:
        sources = data["sources_sha256"]
        _require(isinstance(sources, str) and SHA256_HEX.fullmatch(sources),
                 "构建回执 sources_sha256 不合法")
    recorded = data.get("members")
    _require(isinstance(recorded, dict) and set(recorded) == set(members),
             "构建回执必须只列出固定导出成员")
    for relative in members:
        expected = recorded[relative]
        _require(isinstance(expected, str) and SHA256_HEX.fullmatch(expected),
                 "构建回执成员哈希不合法")
        _require(_member_sha256(folder, relative) == expected,
                 "构建回执成员与导出内容不一致")
    return data


def _check_build_receipts(
    a7: dict[str, Any] | None,
    bw16: dict[str, Any] | None,
    *,
    bw16_requested: bool,
    require: bool,
    declared_image: str | None,
) -> None:
    if bw16_requested:
        _require((a7 is None) == (bw16 is None),
                 "两半构建回执必须同时存在或同时缺失")
        if a7 is not None:
            _require(a7["sdk_image_id"] == bw16["sdk_image_id"],
                     "两半构建回执的 sdk_image_id 不一致")
            _require(a7["app_sha256"] == bw16["app_sha256"],
                     "两半构建回执的 app_sha256 不一致")
            _require(("sources_sha256" in a7) == ("sources_sha256" in bw16)
                     and a7.get("sources_sha256") == bw16.get("sources_sha256"),
                     "两半构建回执的 sources_sha256 不一致")
    if require:
        _require(a7 is not None, "缺少 A7 构建回执")
        if bw16_requested:
            _require(bw16 is not None, "缺少 BW16 构建回执")
    if declared_image is not None and a7 is not None:
        _require(declared_image == a7["sdk_image_id"],
                 "--sdk-image-id 与构建回执不一致")


def _app_artifact(app: Path) -> dict[str, Any]:
    receipt = app / "artifact.json"
    _require(receipt.is_file(), f"找不到 A7 构建记录：{receipt}")
    spec = json.loads(receipt.read_text(encoding="utf-8"))
    _require(spec.get("schema_version") == 1, "A7 构建记录 schema_version 不是 1")
    _require(spec.get("target") == sdk_cli.A7_TARGET, "不是 stm32-watch-a7 构建")
    elf = app / spec.get("elf", "")
    _require(elf.is_file(), f"构建记录指向的 ELF 不存在：{elf}")
    _require(_sha256(elf) == spec.get("sha256"), "A7 ELF 与构建记录的 SHA-256 不一致")
    return {"spec": spec, "elf": elf}


def build(
    *,
    app: Path,
    out: Path,
    version: str,
    channel: str,
    layout: str,
    layout_id: int,
    bw16: Path | None = None,
    full: Path | None = None,
    flashloader: Path | None = None,
    source_commit: str | None = None,
    source_tag: str | None = None,
    sdk_image_id: str | None = None,
    published_at: str | None = None,
    require_build_receipts: bool = False,
) -> dict[str, Any]:
    _require(not out.exists(), f"输出目录已存在，拒绝覆盖：{out}")
    source = _declared_source(source_commit, source_tag, sdk_image_id)
    timestamp = _published_at(published_at)
    a7_receipt = _build_receipt(
        app,
        action=A7_RECEIPT_ACTION,
        target=sdk_cli.A7_TARGET,
        members=A7_RECEIPT_MEMBERS,
    )
    bw16_receipt = (
        _build_receipt(
            bw16,
            action=BW16_RECEIPT_ACTION,
            target=sdk_cli.BW16_TARGET,
            members=BW16_RECEIPT_MEMBERS,
        )
        if bw16 is not None
        else None
    )
    _check_build_receipts(
        a7_receipt,
        bw16_receipt,
        bw16_requested=bw16 is not None,
        require=require_build_receipts,
        declared_image=None if source is None else source["sdk_image"],
    )
    artifacts: list[dict[str, Any]] = []
    out.mkdir(parents=True)
    try:
        a7 = _app_artifact(app)
        copied = _copy(a7["elf"], out / APP_ASSET)
        artifacts.append(
            {
                "role": "app",
                "target": sdk_cli.A7_TARGET,
                "file": copied["file"],
                "sha256": copied["sha256"],
                "bytes": copied["bytes"],
                "app": {"id": a7["spec"]["app_id"], "title": a7["spec"]["app_id"]},
                "build_id": a7["spec"]["build_id"],
                "write": {
                    "scheme": "a7",
                    "writes": ["app", "commit"],
                    "preserves": sorted(release_spec.REQUIRED_PRESERVES),
                },
                "compat": {"layout_id": layout_id},
            }
        )
        manifest: dict[str, Any] = {
            "schema": 1,
            "version": version,
            "channel": channel,
            "published_at": timestamp,
            "flash_scheme": "a7",
            "layout": layout,
            "layout_id": layout_id,
            "artifacts": artifacts,
        }
        if source is not None:
            manifest["source"] = source
        if full is not None:
            copied = _copy(full, out / FULL_ASSET)
            artifacts.append(
                {
                    "role": "full",
                    "target": sdk_cli.TARGET,
                    "file": copied["file"],
                    "sha256": copied["sha256"],
                    "bytes": copied["bytes"],
                    "write": {"scheme": "swd", "address": "0x08000000"},
                    "compat": {"layout_id": layout_id},
                }
            )
        if bw16 is not None:
            report_path = bw16 / "report.json"
            _require(report_path.is_file(), f"找不到 BW16 report.json：{report_path}")
            report = json.loads(report_path.read_text(encoding="utf-8-sig"))
            app_id = sdk_cli.bw16_report_app_id(report)
            checked = sdk_cli.bw16_build_receipt(bw16, app_id)
            loader = flashloader or flash_bw16.default_flashloader()
            _require(loader.is_file(), f"找不到 Realtek RAM loader：{loader}")
            manifest["bw16"] = {"flashloader_sha256": _sha256(loader)}
            for role, source, asset, address, length in (
                ("bw16-main", bw16 / checked["main"]["path"], MAIN_ASSET,
                 flash_bw16.MAIN_ADDR, flash_bw16.MAIN_MAX),
                ("bw16-extension", bw16 / checked["extension"]["path"], EXTENSION_ASSET,
                 flash_bw16.EXT_ADDR, flash_bw16.EXT_END - flash_bw16.EXT_ADDR),
            ):
                copied = _copy(source, out / asset)
                artifacts.append(
                    {
                        "role": role,
                        "target": sdk_cli.BW16_TARGET,
                        "file": copied["file"],
                        "sha256": copied["sha256"],
                        "bytes": copied["bytes"],
                        "pair": "bw16-1",
                        "write": {
                            "scheme": "bw16-pair",
                            "address": f"0x{address:08X}",
                            "length": length,
                        },
                    }
                )
            for role, source, asset in (
                ("bw16-report", report_path, REPORT_ASSET),
                ("bw16-inputs", bw16 / checked["sketch_manifest"]["path"], INPUTS_ASSET),
            ):
                copied = _copy(source, out / asset)
                artifacts.append(
                    {
                        "role": role,
                        "target": sdk_cli.BW16_TARGET,
                        "file": copied["file"],
                        "sha256": copied["sha256"],
                        "bytes": copied["bytes"],
                        "pair": "bw16-1",
                    }
                )
        release_spec.validate_manifest(manifest)
        (out / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    return {
        "ok": True,
        "bundle": str(out),
        "manifest": str(out / "manifest.json"),
        "version": version,
        "tag": f"local-{version}",
        "artifacts": [
            {"role": item["role"], "file": item["file"], "bytes": item["bytes"]}
            for item in artifacts
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a local workshop release bundle")
    parser.add_argument("--app", type=Path, required=True,
                        help="A7 build directory with artifact.json")
    parser.add_argument("--bw16", type=Path, help="BW16 build directory")
    parser.add_argument("--full", type=Path, help="whole-chip crabit_st.elf")
    parser.add_argument("--flashloader", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--channel", default="dev")
    parser.add_argument("--layout", default="stm32-a7-three-page-v3")
    parser.add_argument("--layout-id", type=int, default=3)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tag")
    parser.add_argument("--sdk-image-id")
    parser.add_argument("--published-at")
    parser.add_argument(
        "--require-build-receipts",
        action="store_true",
        help="require a validated wrapper build receipt for every bundled half",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = build(
            app=args.app,
            out=args.out,
            version=args.version,
            channel=args.channel,
            layout=args.layout,
            layout_id=args.layout_id,
            bw16=args.bw16,
            full=args.full,
            flashloader=args.flashloader,
            source_commit=args.source_commit,
            source_tag=args.source_tag,
            sdk_image_id=args.sdk_image_id,
            published_at=args.published_at,
            require_build_receipts=args.require_build_receipts,
        )
    except (BundleError, release_spec.ManifestError, ValueError, OSError) as error:
        print(f"firmware bundle failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
