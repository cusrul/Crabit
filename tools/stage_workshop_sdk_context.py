import argparse
import os
import stat
from pathlib import Path, PurePosixPath
import shutil
import tempfile

try:
    from .workshop_stage_policy import excluded
except ImportError:
    from workshop_stage_policy import excluded


DOCKERFILE = "sdk/container/Dockerfile"
RAW_FIRMWARE_FONT_DIRS = frozenset(
    {
        "firmware/stm32/Core/NanoUI/assets/fonts",
        "firmware/rtl8720dn/NanoUI/assets/fonts",
    }
)


def sdk_context_paths(dockerfile):
    paths = {DOCKERFILE}
    for line in dockerfile.splitlines():
        fields = line.split()
        if not fields or fields[0] != "COPY":
            continue
        if fields[1].startswith("--from="):
            continue
        if len(fields) < 3 or not fields[-1].startswith("/opt/crabit/"):
            raise ValueError(f"Unsupported SDK Dockerfile COPY: {line}")
        for field in fields[1:-1]:
            relative = PurePosixPath(field)
            if (
                not relative.parts
                or relative.is_absolute()
                or any(excluded(part) for part in relative.parts)
                or any(ch in field for ch in "\\:$*?[]")
            ):
                raise ValueError(f"Unsafe SDK context input: {field}")
            paths.add(relative.as_posix())
    return sorted(paths)


def stage_sdk_context(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    parent = destination.parent.resolve(strict=True)
    destination = parent / destination.name
    if destination.exists() or destination.is_symlink() or destination.is_relative_to(source):
        raise ValueError("SDK context must be a new directory outside the source")
    paths = sdk_context_paths((source / DOCKERFILE).read_text(encoding="utf-8"))

    def ignore(directory, names):
        relative = Path(directory).relative_to(source)
        return [name for name in names if excluded(name) or (relative / name).as_posix() in RAW_FIRMWARE_FONT_DIRS]

    with tempfile.TemporaryDirectory(prefix=".sdk-context-", dir=parent) as scratch:
        output = Path(scratch) / "context"
        output.mkdir()
        for relative in paths:
            if any(
                PurePosixPath(relative).is_relative_to(fonts) for fonts in RAW_FIRMWARE_FONT_DIRS
            ):
                raise ValueError(f"SDK Dockerfile directly requires omitted raw fonts: {relative}")
            entry = source / relative
            if not entry.exists() or entry.resolve(strict=True) != entry:
                raise ValueError(f"Missing or redirected SDK context input: {relative}")
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if entry.is_file():
                shutil.copy2(entry, target)
            elif entry.is_dir():
                for child in entry.rglob("*"):
                    if child.is_symlink() or bool(getattr(os.lstat(child), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)):
                        raise ValueError(
                            f"Redirected SDK context input: {child.relative_to(source)}"
                        )
                shutil.copytree(entry, target, ignore=ignore)
            else:
                raise ValueError(f"Invalid SDK context input: {relative}")
        output.rename(destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    stage_sdk_context(args.source, args.destination)


if __name__ == "__main__":
    main()
