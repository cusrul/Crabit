"""Read the workshop firmware catalogue from GitHub Releases.

No third-party HTTP dependency: ``urllib`` is enough for a public repository,
and a token can be passed for a private one.  The module never trusts the
release body or a file name; it downloads ``manifest.json``, validates it with
:mod:`firmware_release`, and cross-checks each asset's SHA-256 against the
digest GitHub reports for that upload.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any, Callable
import urllib.error
import urllib.request

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from firmware_release import (
    MANIFEST_NAME,
    ManifestError,
    artifact_url,
    validate_manifest,
    verify_file,
)


API = "https://api.github.com"
MAX_API_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
MAX_ASSET_BYTES = 64 * 1024 * 1024
SHA256_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


class CatalogError(RuntimeError):
    """The catalogue could not be read safely."""


@dataclass(frozen=True)
class FirmwareRelease:
    tag: str
    name: str
    prerelease: bool
    published_at: str
    html_url: str
    manifest: dict[str, Any]
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def version(self) -> str:
        return self.manifest["version"]

    @property
    def flash_scheme(self) -> str:
        return self.manifest["flash_scheme"]

    @property
    def layout_id(self) -> int:
        return self.manifest["layout_id"]

    def artifact(self, role: str) -> dict[str, Any]:
        for artifact in self.manifest["artifacts"]:
            if artifact["role"] == role:
                return artifact
        raise CatalogError(f"release {self.tag} has no {role} artifact")


@dataclass
class Catalog:
    releases: list[FirmwareRelease] = field(default_factory=list)
    # Releases that exist but predate the manifest contract.  They are shown as
    # download-only; the workshop must not guess how to flash them.
    legacy: list[dict[str, str]] = field(default_factory=list)

    def by_tag(self, tag: str) -> FirmwareRelease:
        for release in self.releases:
            if release.tag == tag:
                return release
        raise CatalogError(f"unknown firmware release: {tag}")


def _request(url: str, token: str | None) -> urllib.request.Request:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "crabit-workshop",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def _read(url: str, *, token: str | None, opener: Callable[..., Any],
          max_bytes: int) -> bytes:
    try:
        with opener(_request(url, token), timeout=30) as response:
            data = response.read(max_bytes + 1)
    except urllib.error.HTTPError as error:
        raise CatalogError(f"GitHub returned HTTP {error.code} for {url}") from error
    except urllib.error.URLError as error:
        raise CatalogError(f"GitHub request failed: {error.reason}") from error
    if len(data) > max_bytes:
        raise CatalogError(f"GitHub response is larger than {max_bytes} bytes")
    return data


def _json(url: str, *, token: str | None, opener: Callable[..., Any],
          max_bytes: int) -> Any:
    try:
        return json.loads(_read(url, token=token, opener=opener, max_bytes=max_bytes))
    except json.JSONDecodeError as error:
        raise CatalogError(f"GitHub returned invalid JSON for {url}") from error


def _digest(asset: dict[str, Any]) -> str | None:
    value = asset.get("digest")
    match = SHA256_DIGEST.fullmatch(value) if isinstance(value, str) else None
    return match[1] if match else None


def _check_digests(release: dict[str, Any], manifest: dict[str, Any]) -> None:
    """Refuse a manifest whose hash disagrees with the uploaded asset digest."""
    assets = {asset.get("name"): asset for asset in release.get("assets", [])}
    for artifact in manifest["artifacts"]:
        asset = assets.get(artifact["file"])
        if asset is None:
            raise ManifestError(
                f"manifest lists {artifact['file']} but the release has no such asset"
            )
        digest = _digest(asset)
        if digest is not None and digest != artifact["sha256"]:
            raise ManifestError(
                f"{artifact['file']}: manifest SHA-256 disagrees with the GitHub digest"
            )


def fetch_catalog(repo: str, *, token: str | None = None, limit: int = 30,
                  opener: Callable[..., Any] = urllib.request.urlopen) -> Catalog:
    """Read and validate the newest ``limit`` releases.

    A release with no manifest, or with a manifest that fails validation, is
    recorded as legacy and skipped; one bad upload must not hide the rest of
    the catalogue.  The caller decides how to present the warnings.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise CatalogError("repo must be owner/name")
    if not 1 <= limit <= 100:
        raise CatalogError("limit must be between 1 and 100")
    url = f"{API}/repos/{repo}/releases?per_page={limit}"
    payload = _json(url, token=token, opener=opener, max_bytes=MAX_API_BYTES)
    if not isinstance(payload, list):
        raise CatalogError("GitHub releases response is not a list")

    catalog = Catalog()
    for release in payload:
        if not isinstance(release, dict):
            continue
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not tag:
            continue
        assets = [
            asset for asset in release.get("assets", [])
            if isinstance(asset, dict) and isinstance(asset.get("name"), str)
        ]
        by_name = {asset["name"]: asset for asset in assets}
        manifest_asset = by_name.get(MANIFEST_NAME)
        if manifest_asset is None:
            catalog.legacy.append({"tag": tag, "name": str(release.get("name") or tag)})
            continue
        try:
            manifest_url = manifest_asset.get("browser_download_url") or artifact_url(
                repo, tag, MANIFEST_NAME
            )
            raw = _read(manifest_url, token=token, opener=opener,
                        max_bytes=MAX_MANIFEST_BYTES)
            manifest = validate_manifest(json.loads(raw))
            _check_digests(release, manifest)
        except (ManifestError, json.JSONDecodeError, OSError):
            catalog.legacy.append({"tag": tag, "name": str(release.get("name") or tag)})
            continue
        catalog.releases.append(
            FirmwareRelease(
                tag=tag,
                name=str(release.get("name") or tag),
                prerelease=bool(release.get("prerelease")),
                published_at=str(release.get("published_at") or ""),
                html_url=str(release.get("html_url") or ""),
                manifest=manifest,
                assets=by_name,
            )
        )
    return catalog


def download_artifact(release: FirmwareRelease, artifact: dict[str, Any],
                      destination: str | Path, *, repo: str, token: str | None = None,
                      opener: Callable[..., Any] = urllib.request.urlopen) -> Path:
    """Download one asset to a new directory and verify size and SHA-256.

    The file is written under its manifest name only; the destination must be
    a fresh staging directory owned by the workshop.
    """
    target = Path(destination)
    target.mkdir(parents=True, exist_ok=True)
    name = artifact["file"]
    if Path(name).name != name:
        raise CatalogError("artifact name escapes the staging directory")
    url = (release.assets.get(name) or {}).get("browser_download_url") or artifact_url(
        repo, release.tag, name
    )
    temp: Path | None = None
    try:
        with opener(_request(url, token), timeout=60) as response:
            with tempfile.NamedTemporaryFile(
                dir=target, prefix=f".{name}.", suffix=".part", delete=False
            ) as stream:
                temp = Path(stream.name)
                remaining = MAX_ASSET_BYTES + 1
                while remaining > 0:
                    chunk = response.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    stream.write(chunk)
                    remaining -= len(chunk)
        if remaining <= 0:
            raise CatalogError(f"{name} exceeds the {MAX_ASSET_BYTES}-byte limit")
        verify_file(artifact, temp)
        final = target / name
        if final.exists():
            raise CatalogError(f"staging directory already contains {name}")
        temp.replace(final)
        return final
    finally:
        if temp is not None and temp.exists():
            temp.unlink(missing_ok=True)


def load_local_bundle(path: str | Path) -> Catalog:
    """Read one local release folder produced by ``firmware_bundle.py``.

    A local bundle is a development shortcut for a release that has not been
    published.  It carries the same ``manifest.json`` and asset names, so the
    planner and the writers cannot tell it apart from a GitHub release.
    """
    folder = Path(path)
    manifest_path = folder / MANIFEST_NAME
    if not manifest_path.is_file():
        raise CatalogError(f"local bundle has no {MANIFEST_NAME}: {folder}")
    try:
        manifest = validate_manifest(
            json.loads(manifest_path.read_text(encoding="utf-8"))
        )
    except (ManifestError, json.JSONDecodeError) as error:
        raise CatalogError(f"invalid local manifest: {error}") from error
    return Catalog(
        releases=[
            FirmwareRelease(
                tag=f"local-{manifest['version']}",
                name=f"Local {manifest['version']}",
                prerelease=True,
                published_at="",
                html_url=str(folder),
                manifest=manifest,
                assets={},
            )
        ],
        legacy=[],
    )


def download_local(
    release: FirmwareRelease,
    artifact: dict[str, Any],
    bundle: str | Path,
    destination: str | Path,
) -> Path:
    """Copy one asset out of a local bundle after checking size and digest."""
    source = Path(bundle) / artifact["file"]
    if not source.is_file():
        raise CatalogError(f"local bundle is missing {artifact['file']}")
    verify_file(artifact, source)
    target = Path(destination) / artifact["file"]
    if target.exists():
        raise CatalogError(f"staging directory already contains {target.name}")
    shutil.copyfile(source, target)
    verify_file(artifact, target)
    return target


def summary(catalog: Catalog) -> dict[str, Any]:
    return {
        "releases": [
            {
                "tag": release.tag,
                "version": release.version,
                "channel": release.manifest["channel"],
                "flash_scheme": release.flash_scheme,
                "layout": release.manifest["layout"],
                "layout_id": release.layout_id,
                "prerelease": release.prerelease,
                "published_at": release.published_at,
                "artifacts": [
                    {
                        "role": a["role"],
                        "target": a["target"],
                        "file": a["file"],
                        "build_id": a.get("build_id"),
                    }
                    for a in release.manifest["artifacts"]
                ],
            }
            for release in catalog.releases
        ],
        "legacy": catalog.legacy,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read the workshop firmware catalogue")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="print the catalogue summary as JSON")
    listing.add_argument("--repo", default="cusrul/Crabit")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--local", help="read one local release bundle instead")
    args = parser.parse_args(argv)
    token = os.environ.get("CRABIT_GITHUB_TOKEN") or None
    try:
        result = (
            load_local_bundle(args.local)
            if args.local
            else fetch_catalog(args.repo, token=token, limit=args.limit)
        )
    except CatalogError as error:
        print(f"firmware catalogue failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(summary(result), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
