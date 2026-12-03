import argparse
import hashlib
from pathlib import Path
import subprocess
import tarfile
import tempfile
import zipfile


PYTHON_SHA256 = "e0780912ee37496035bfc81120cc18a0d93921842012d5e83a71b42110452965"
PYSERIAL_WHEEL_SHA256 = "c4451db6ba391ca6ca299fb3ec7bae67a5c55dde170964c7a14ceefec02f2cf0"
PYSERIAL_SOURCE_SHA256 = "3c77e014170dfffbd816e6ffc205e9842efb10be9f58ec16d3e8675b4925cddb"
PYTHON_PATH_FILE = "python313._pth"
WORKSHOP_IMPORT_PATHS = ("../tools", "../sdk/workshop", "..")


def verify(path, expected):
    with path.open("rb") as archive:
        if hashlib.file_digest(archive, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected archive SHA-256: {path.name}")


def stage(python, wheel, source, destination):
    verify(python, PYTHON_SHA256)
    verify(wheel, PYSERIAL_WHEEL_SHA256)
    verify(source, PYSERIAL_SOURCE_SHA256)
    if destination.exists() or destination.is_symlink():
        raise ValueError("Python destination must be new")
    with tempfile.TemporaryDirectory(prefix=".workshop-python-", dir=destination.parent) as scratch:
        output = Path(scratch) / "python"
        with zipfile.ZipFile(python) as archive:
            archive.extractall(output)
        with (output / PYTHON_PATH_FILE).open("a", encoding="utf-8", newline="\n") as paths:
            paths.write("\n" + "\n".join(WORKSHOP_IMPORT_PATHS) + "\n")
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(
                output,
                (
                    name
                    for name in archive.namelist()
                    if name.startswith(("serial/", "pyserial-3.5.dist-info/"))
                ),
            )
        with tarfile.open(source) as archive:
            with archive.extractfile("pyserial-3.5/LICENSE.txt") as license_file:
                (output / "pyserial-3.5.dist-info/LICENSE.txt").write_bytes(license_file.read())
        subprocess.run(
            [
                str(output / "python.exe"),
                "-I",
                "-B",
                "-c",
                "import serial; from serial.tools import list_ports; "
                "assert serial.VERSION == '3.5'",
            ],
            check=True,
        )
        output.rename(destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("python", type=Path)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    stage(args.python, args.wheel, args.source, args.destination.absolute())


if __name__ == "__main__":
    main()
