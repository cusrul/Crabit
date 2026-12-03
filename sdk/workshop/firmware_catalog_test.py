"""Catalogue tests; no network, no GitHub account and no device."""

import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import firmware_catalog as catalog  # noqa: E402


APP = b"\x7fELF-a7-payload"
APP_SHA = hashlib.sha256(APP).hexdigest()
REPO = "cusrul/Crabit"
TAG = "v0.3.0"


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if size < 0:
            size = len(self.body)
        chunk, self.body = self.body[:size], self.body[size:]
        return chunk


class Opener:
    def __init__(self, pages):
        self.pages = dict(pages)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request.full_url)
        if request.full_url not in self.pages:
            raise AssertionError(f"unexpected URL {request.full_url}")
        return Response(self.pages[request.full_url])


def _manifest(sha=APP_SHA, **overrides):
    data = {
        "schema": 1,
        "version": "0.3.0",
        "channel": "preview",
        "published_at": "2026-11-24T00:00:00Z",
        "flash_scheme": "a7",
        "layout": "stm32-a7-three-page-v3",
        "layout_id": 3,
        "artifacts": [
            {
                "role": "app",
                "target": "stm32-watch-a7",
                "file": "stm32-app.elf",
                "sha256": sha,
                "bytes": len(APP),
                "app": {"id": "timer", "title": "Timer"},
                "build_id": "0" * 32,
                "write": {
                    "scheme": "a7",
                    "writes": ["app", "commit"],
                    "preserves": ["boot", "identity", "kv", "store", "settings"],
                },
            }
        ],
    }
    data.update(overrides)
    return data


def _release(manifest_sha=APP_SHA, digest_sha=None, manifest=True, tag=TAG):
    assets = [
        {
            "name": "stm32-app.elf",
            "size": len(APP),
            "browser_download_url": f"https://example.invalid/{tag}/stm32-app.elf",
            "digest": f"sha256:{digest_sha or manifest_sha}",
        }
    ]
    if manifest:
        assets.append(
            {
                "name": "manifest.json",
                "size": 512,
                "browser_download_url": f"https://example.invalid/{tag}/manifest.json",
            }
        )
    return {
        "tag_name": tag,
        "name": f"Crabit {tag}",
        "prerelease": True,
        "published_at": "2026-11-24T00:00:00Z",
        "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
        "assets": assets,
    }


def _pages(release, manifest):
    prefix = f"https://example.invalid/{release['tag_name']}"
    return {
        f"{catalog.API}/repos/{REPO}/releases?per_page=5": json.dumps([release]).encode(),
        f"{prefix}/manifest.json": json.dumps(manifest).encode(),
        f"{prefix}/stm32-app.elf": APP,
    }


def test_reads_a_manifest_and_cross_checks_the_upload_digest():
    release = _release()
    opener = Opener(_pages(release, _manifest()))
    result = catalog.fetch_catalog(REPO, limit=5, opener=opener)
    assert [r.tag for r in result.releases] == [TAG]
    assert result.releases[0].version == "0.3.0"
    assert result.releases[0].flash_scheme == "a7"
    assert result.legacy == []
    # API, manifest, and no artifact download yet.
    assert len(opener.requests) == 2


def test_manifest_hash_must_match_the_github_digest():
    release = _release(digest_sha="b" * 64)
    result = catalog.fetch_catalog(REPO, limit=5, opener=Opener(_pages(release, _manifest())))
    assert result.releases == []
    assert result.legacy == [{"tag": TAG, "name": f"Crabit {TAG}"}]


def test_old_releases_without_a_manifest_are_legacy_not_guessed():
    release = _release(manifest=False)
    pages = {f"{catalog.API}/repos/{REPO}/releases?per_page=5": json.dumps([release]).encode()}
    result = catalog.fetch_catalog(REPO, limit=5, opener=Opener(pages))
    assert result.releases == []
    assert result.legacy[0]["tag"] == TAG


def test_download_verifies_hash_before_returning(tmp_path):
    release = _release()
    opener = Opener(_pages(release, _manifest()))
    entry = catalog.fetch_catalog(REPO, limit=5, opener=opener).releases[0]
    path = catalog.download_artifact(
        entry, entry.artifact("app"), tmp_path, repo=REPO, opener=opener
    )
    assert path.read_bytes() == APP
    assert path.name == "stm32-app.elf"


def test_download_rejects_wrong_bytes(tmp_path):
    release = _release()
    pages = _pages(release, _manifest())
    pages[f"https://example.invalid/{TAG}/stm32-app.elf"] = APP[:-1] + b"X"
    opener = Opener(pages)
    entry = catalog.fetch_catalog(REPO, limit=5, opener=opener).releases[0]
    with pytest.raises(catalog.ManifestError, match="SHA-256"):
        catalog.download_artifact(
            entry, entry.artifact("app"), tmp_path, repo=REPO, opener=opener
        )
    assert list(tmp_path.iterdir()) == []


def test_summary_lists_roles_and_legacy_entries():
    release = _release()
    result = catalog.fetch_catalog(REPO, limit=5, opener=Opener(_pages(release, _manifest())))
    printed = catalog.summary(result)
    assert printed["releases"][0]["artifacts"] == [
        {
            "role": "app",
            "target": "stm32-watch-a7",
            "file": "stm32-app.elf",
            "build_id": "0" * 32,
        }
    ]


def test_cli_lists_a_local_bundle_and_rejects_a_missing_one(tmp_path, capsys):
    (tmp_path / catalog.MANIFEST_NAME).write_text(
        json.dumps(_manifest()), encoding="utf-8"
    )

    assert catalog.main(["list", "--local", str(tmp_path)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert [release["tag"] for release in printed["releases"]] == [
        "local-0.3.0"
    ]

    assert catalog.main(["list", "--local", str(tmp_path / "missing")]) == 1
    assert "firmware catalogue failed" in capsys.readouterr().err
