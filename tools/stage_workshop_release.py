import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

try:
    from .stage_workshop_host import stage_host
    from .stage_workshop_sdk_context import stage_sdk_context
except ImportError:
    from stage_workshop_host import stage_host
    from stage_workshop_sdk_context import stage_sdk_context


def extract_archive(archive, destination):
    seen = {}
    spellings = {}
    with tarfile.open(archive, "r:") as tar:
        members = tar.getmembers()
        for member in members:
            name = member.name.rstrip("/")
            parts = name.split("/")
            if (
                not name or "\\" in name or any(
                    not part or part in {".", ".."} or part.endswith((" ", "."))
                    or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
                    or re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", part, re.I)
                    for part in parts
                )
                or not (member.isdir() or member.isfile())
            ):
                raise ValueError(f"Unsafe archive entry: {member.name}")
            key = name.casefold()
            if key in seen:
                raise ValueError(f"Colliding archive entry: {member.name}")
            seen[key] = member.isdir()
            for i in range(1, len(parts) + 1):
                prefix = "/".join(parts[:i])
                folded = prefix.casefold()
                if folded in spellings and spellings[folded] != prefix:
                    raise ValueError(f"Colliding archive entry: {member.name}")
                spellings[folded] = prefix
        for name in seen:
            parts = name.split("/")
            if any(seen.get("/".join(parts[:i])) is False for i in range(1, len(parts))):
                raise ValueError(f"Archive file used as directory: {name}")
        for member in members:
            target = destination.joinpath(*member.name.rstrip("/").split("/"))
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)


def file_hashes(output, excluded=()):
    return {
        p.relative_to(output).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(output.rglob("*"))
        if p.relative_to(output).parts[0] not in excluded and p.is_file()
    }


def verify_release(destination, revision):
    destination = Path(destination)
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("commit") != revision or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Release manifest commit mismatch")
    for path in destination.rglob("*"):
        if path.is_symlink() or bool(
            getattr(path.lstat(), "st_file_attributes", 0) & 1024
        ):
            raise ValueError(f"Redirected release input: {path}")
    actual = file_hashes(destination)
    actual.pop("manifest.json", None)
    if actual != manifest.get("sha256"):
        raise ValueError("Release manifest file set or hashes mismatch")
    return actual


def verify_bundle(stage, revision, bundle):
    expected = verify_release(stage, revision)
    runtime = Path(bundle) / "workshop-runtime"
    sdk = runtime / "sdk-build-context"
    starter = runtime / "workshop-starter"
    host = file_hashes(runtime, {"python", sdk.name, starter.name})
    assembled = {f"workshop-runtime/{path}": digest for path, digest in host.items()}
    assembled.update(
        {f"sdk-build-context/{path}": digest for path, digest in file_hashes(sdk).items()}
    )
    assembled.update(
        {f"workshop-starter/{path}": digest for path, digest in file_hashes(starter).items()}
    )
    if assembled != expected:
        raise ValueError("Bundled host, SDK context or starter differs from the release manifest")
    staged_starter = json.loads((starter / "stage.json").read_text(encoding="utf-8"))
    if staged_starter.get("commit") != revision:
        raise ValueError("Bundled starter commit does not match the release manifest")


def stage_starter(repo, revision, destination):
    script = Path(__file__).resolve().parents[1] / "sdk/workshop/project_draft.py"
    subprocess.run(
        [sys.executable, "-B", str(script), "stage", str(repo), str(destination),
         "--starter", "--revision", revision],
        check=True, stdout=subprocess.DEVNULL,
    )


def stage_release(repo, revision, destination):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Release revision must be a full lowercase 40-character Git commit")
    repo = Path(repo).resolve(strict=True)
    destination = Path(destination).absolute()
    destination = destination.parent.resolve(strict=True) / destination.name
    if destination.exists() or destination.is_symlink() or destination.is_relative_to(repo):
        raise ValueError("Release destination must be a new directory outside the repository")
    resolved = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--verify", revision + "^{commit}"],
        text=True,
    ).strip()
    if resolved != revision:
        raise ValueError("Revision does not identify the requested commit")
    with tempfile.TemporaryDirectory(prefix=".workshop-release-", dir=destination.parent) as scratch:
        scratch = Path(scratch)
        archive = scratch / "source.tar"
        with archive.open("wb") as stream:
            subprocess.run(
                ["git", "-C", str(repo), "archive", "--format=tar", revision],
                stdout=stream, check=True,
            )
        source = scratch / "source"
        source.mkdir()
        extract_archive(archive, source)
        output = scratch / "release"
        output.mkdir()
        stage_host(source, output / "workshop-runtime")
        stage_sdk_context(source, output / "sdk-build-context")
        stage_starter(repo, revision, output / "workshop-starter")
        files = file_hashes(output)
        (output / "manifest.json").write_text(
            json.dumps({"commit": revision, "sha256": files}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        output.rename(destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("repo", type=Path, help="Git repository, or release directory with --verify")
    parser.add_argument("revision")
    parser.add_argument("destination", type=Path, nargs="?")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--verify-bundle", type=Path)
    args = parser.parse_args()
    if args.verify or args.verify_bundle is not None:
        if args.destination is not None:
            parser.error("verification does not take a staging destination")
        if args.verify_bundle is not None:
            verify_bundle(args.repo, args.revision, args.verify_bundle)
        else:
            verify_release(args.repo, args.revision)
    elif args.destination is None:
        parser.error("destination is required when staging")
    else:
        stage_release(args.repo, args.revision, args.destination)


if __name__ == "__main__":
    main()
