import argparse
import hashlib
from pathlib import Path
import shutil
import tempfile


FILES = {
    "STM32Bootloader.inf": "e57fac78c1caee0d3a671410d083047fbbaa1f92b41a794a734f33c78ef377ce",
    "stm32bootloader.cat": "2f597c783b5e169acb426f13da0107a020ab1e2084fd63e94c953e30c3aade38",
    "amd64/WdfCoInstaller01009.dll": "56af50768ee1095db0fec866a8e545d13e2e43ef108f0a4dbd12aff1de962f11",
    "amd64/winusbcoinstaller2.dll": "6a3cdfd1c28a5e7c242b6824ed6f4281519079c632453734c4ac03d387048f3f",
    "x86/WdfCoInstaller01009.dll": "bb7d3c9d5390edb179154296516b5ef0be6684ff8018795518ad39d18022aab3",
    "x86/winusbcoinstaller2.dll": "c3b92d5028e20de8ca386256ab93b3f6d811f837af7e9ed617745dca5513ff3a",
}
SOURCE = "Drivers/DFU_Driver/Driver/SignedDrivers/b7412da1-181b-4168-96d7-c8f5773a9024"


def verify(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink() or getattr(root.lstat(), "st_file_attributes", 0) & 1024:
        raise ValueError("DFU driver directory missing or redirected")
    actual = set()
    for entry in root.rglob("*"):
        if entry.is_symlink() or getattr(entry.lstat(), "st_file_attributes", 0) & 1024:
            raise ValueError("Redirected DFU driver entry")
        if entry.is_file():
            name = entry.relative_to(root).as_posix()
            actual.add(name)
            if name not in FILES or hashlib.sha256(entry.read_bytes()).hexdigest() != FILES[name]:
                raise ValueError(f"Unexpected or changed DFU driver file: {name}")
        elif not entry.is_dir() or entry.relative_to(root).as_posix() not in {"amd64", "x86"}:
            raise ValueError("Unexpected DFU driver entry")
    if actual != set(FILES):
        raise ValueError("Incomplete DFU driver")


def stage(programmer, destination):
    source = Path(programmer) / SOURCE
    destination = Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError("DFU driver destination already exists")
    verify(source)
    with tempfile.TemporaryDirectory(prefix=".dfu-driver-", dir=destination.parent) as tmp:
        output = Path(tmp) / "workshop-dfu-driver"
        shutil.copytree(source, output)
        verify(output)
        output.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("programmer", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    stage(args.programmer, args.destination)
