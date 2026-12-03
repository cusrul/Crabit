from pathlib import Path
import tarfile
from unittest.mock import patch
import zipfile

import pytest

from tools import stage_workshop_python as workshop_python


def test_verification_failure_leaves_destination_absent(tmp_path):
    source = tmp_path / "unexpected.zip"
    source.write_bytes(b"not the pinned archive")
    destination = tmp_path / "python"
    with pytest.raises(ValueError, match="Unexpected archive SHA-256"):
        workshop_python.stage(source, source, source, destination)
    assert not destination.exists()


def test_stages_serial_module_and_license_but_not_wheel_scripts(tmp_path):
    python = tmp_path / "python.zip"
    with zipfile.ZipFile(python, "w") as archive:
        archive.writestr("python.exe", b"python")
        archive.writestr("python313._pth", b"python313.zip\r\n.\r\n#import site\r\n")
    wheel = tmp_path / "serial.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("serial/__init__.py", "VERSION = '3.5'")
        archive.writestr("pyserial-3.5.dist-info/METADATA", "Version: 3.5")
        archive.writestr("pyserial-3.5.data/scripts/unsafe-name", "not needed")
    source = tmp_path / "serial.tar.gz"
    license_file = tmp_path / "LICENSE.txt"
    license_file.write_bytes(b"license")
    with tarfile.open(source, "w:gz") as archive:
        archive.add(license_file, arcname="pyserial-3.5/LICENSE.txt")
    destination = tmp_path / "python"
    with (
        patch.object(workshop_python, "verify") as verify,
        patch.object(workshop_python.subprocess, "run") as run,
    ):
        workshop_python.stage(python, wheel, source, destination)
    assert verify.call_count == 3
    run.assert_called_once()
    assert Path(run.call_args.args[0][0]).name == "python.exe"
    assert (destination / "serial/__init__.py").is_file()
    assert (destination / "pyserial-3.5.dist-info/LICENSE.txt").read_bytes() == b"license"
    assert not (destination / "pyserial-3.5.data").exists()
    assert (destination / "python313._pth").read_text().splitlines() == [
        "python313.zip",
        ".",
        "#import site",
        "",
        "../tools",
        "../sdk/workshop",
        "..",
    ]
