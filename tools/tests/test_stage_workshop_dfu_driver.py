import hashlib
from pathlib import Path

import pytest

from tools import stage_workshop_dfu_driver as driver


def test_verify_rejects_extra_and_changed_files(tmp_path, monkeypatch):
    contents = {"STM32Bootloader.inf": b"inf", "stm32bootloader.cat": b"cat"}
    monkeypatch.setattr(driver, "FILES", {
        name: hashlib.sha256(data).hexdigest() for name, data in contents.items()
    })
    for name, data in contents.items():
        (tmp_path / name).write_bytes(data)
    driver.verify(tmp_path)
    (tmp_path / "extra.exe").write_bytes(b"extra")
    with pytest.raises(ValueError):
        driver.verify(tmp_path)
    (tmp_path / "extra.exe").unlink()
    (tmp_path / "STM32Bootloader.inf").write_bytes(b"changed")
    with pytest.raises(ValueError):
        driver.verify(tmp_path)


def test_real_driver_staging_when_installed(tmp_path):
    source = Path("C:/Program Files/STMicroelectronics/STM32Cube/STM32CubeProgrammer")
    if not (source / driver.SOURCE).is_dir():
        pytest.skip("Pinned STM32CubeProgrammer driver not installed")
    destination = tmp_path / "workshop-dfu-driver"
    driver.stage(source, destination)
    driver.verify(destination)
