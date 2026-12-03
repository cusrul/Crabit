import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import pytest

from tools import crabit_stm32_a7_deploy
from tools import stage_workshop_programmer as programmer


TOOLS = Path(__file__).resolve().parents[1]
BUILD = TOOLS / "build-workshop-installer.ps1"
INVENTORY = TOOLS / "workshop_programmer_inventory.json"
PIN = "cc267da2541d0d9402cebca4513cdd4886a647e3c10130fc82c5f95ac7f768a8"
VERSION = "2.22.0"
POWERSHELL = shutil.which("powershell")
INSTALL_ROOTS = tuple(
    Path(os.environ[name])
    for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")
    if os.environ.get(name)
)
INSTALL = Path(
    "STMicroelectronics/STM32Cube/STM32CubeProgrammer"
)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fixture():
    return {
        "bin/STM32_Programmer_CLI.exe": b"pinned cli",
        "bin/Qt6Core.dll": b"qt core",
        "Data_Base/STM32_Prog_DB_0x482.xml": b"device database",
    }


def write_files(root, files):
    for name, data in files.items():
        path = root.joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def write_inventory(path, source_files, **overrides):
    payload = {
        "schema": 1,
        "version": VERSION,
        "root": "workshop-programmer",
        "files": {name: sha256(data) for name, data in source_files.items()},
    }
    payload.update(overrides)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def pinned_install():
    for root in INSTALL_ROOTS:
        source = root / INSTALL
        cli = source / "bin" / "STM32_Programmer_CLI.exe"
        if cli.is_file() and sha256(cli.read_bytes()) == PIN:
            return source
    return None


def test_stage_copies_only_the_inventory(tmp_path):
    files = fixture()
    source = tmp_path / "install"
    write_files(
        source,
        {
            **files,
            "STM32CubeProgrammer.exe": b"graphical shell",
            "jre/bin/java.exe": b"java runtime",
            "ExternalLoader/board.stldr": b"external loader",
            "bin/FlashLoader/0x482.stldr": b"st-link loader",
            "bin/Qt6Gui.dll": b"qt gui",
        },
    )
    inventory = write_inventory(tmp_path / "inventory.json", files)
    destination = tmp_path / "bundle" / "workshop-programmer"
    destination.parent.mkdir()
    programmer.stage(source, destination, inventory)
    staged = {
        path.relative_to(destination).as_posix()
        for path in destination.rglob("*")
        if path.is_file()
    }
    assert staged == set(files)
    assert not (destination / "bin" / "Qt6Gui.dll").exists()
    assert not (destination / "jre").exists()
    programmer.verify_tree(destination, programmer.read_inventory(inventory))


def test_stage_rejects_a_source_that_does_not_match_the_inventory(tmp_path):
    files = fixture()
    source = tmp_path / "install"
    write_files(source, files)
    inventory = write_inventory(tmp_path / "inventory.json", files)
    (source / "bin" / "Qt6Core.dll").write_bytes(b"different build")
    destination = tmp_path / "workshop-programmer"
    with pytest.raises(ValueError, match="does not match the pin"):
        programmer.stage(source, destination, inventory)
    assert not destination.exists()


def test_stage_rejects_missing_dependencies(tmp_path):
    files = fixture()
    source = tmp_path / "install"
    write_files(source, files)
    inventory = write_inventory(tmp_path / "inventory.json", files)
    (source / "Data_Base" / "STM32_Prog_DB_0x482.xml").unlink()
    with pytest.raises(ValueError, match="Missing programmer dependency"):
        programmer.stage(source, tmp_path / "workshop-programmer", inventory)


def test_stage_requires_a_new_destination(tmp_path):
    files = fixture()
    source = tmp_path / "install"
    write_files(source, files)
    inventory = write_inventory(tmp_path / "inventory.json", files)
    destination = tmp_path / "workshop-programmer"
    programmer.stage(source, destination, inventory)
    with pytest.raises(ValueError, match="must be a new directory"):
        programmer.stage(source, destination, inventory)


def test_stage_rejects_a_redirected_dependency(tmp_path):
    files = fixture()
    source = tmp_path / "install"
    write_files(source, files)
    inventory = write_inventory(tmp_path / "inventory.json", files)
    target = source / "bin" / "Qt6Core.dll"
    linked = source / "bin" / "linked.dll"
    try:
        linked.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation is not permitted")
    files["bin/linked.dll"] = b"qt core"
    write_inventory(inventory, files)
    with pytest.raises(ValueError, match="Missing programmer dependency"):
        programmer.stage(source, tmp_path / "workshop-programmer", inventory)


@pytest.mark.parametrize("damage", ["extra", "missing", "changed"])
def test_verify_rejects_any_payload_drift(tmp_path, damage):
    files = fixture()
    source = tmp_path / "install"
    write_files(source, files)
    inventory = write_inventory(tmp_path / "inventory.json", files)
    destination = tmp_path / "workshop-programmer"
    programmer.stage(source, destination, inventory)
    if damage == "extra":
        (destination / "bin" / "Qt6Gui.dll").write_bytes(b"qt gui")
        expected = "Unexpected programmer payload file"
    elif damage == "missing":
        (destination / "Data_Base" / "STM32_Prog_DB_0x482.xml").unlink()
        expected = "Missing programmer payload file"
    else:
        (destination / "bin" / "STM32_Programmer_CLI.exe").write_bytes(b"swapped")
        expected = "Programmer payload hash mismatch"
    with pytest.raises(ValueError, match=expected):
        programmer.verify_tree(destination, programmer.read_inventory(inventory))


def test_verify_rejects_unexpected_directories(tmp_path):
    files = fixture()
    source = tmp_path / "install"
    write_files(source, files)
    inventory = write_inventory(tmp_path / "inventory.json", files)
    destination = tmp_path / "workshop-programmer"
    programmer.stage(source, destination, inventory)
    (destination / "plugins").mkdir()
    with pytest.raises(ValueError, match="Unexpected programmer payload directory"):
        programmer.verify_tree(destination, programmer.read_inventory(inventory))


@pytest.mark.parametrize(
    "name",
    [
        "jre/lib/x.dll",
        "bin/../escape.dll",
        "bin\\escape.dll",
        "/bin/x.dll",
        "bin//x.dll",
        "bin/con.txt",
        "bin/x.dll.",
        "bin/x.dll ",
    ],
)
def test_inventory_rejects_paths_outside_the_allowlist(tmp_path, name):
    files = fixture()
    files[name] = b"unrelated"
    with pytest.raises(ValueError, match="programmer inventory path|outside the allowlist"):
        programmer.read_inventory(write_inventory(tmp_path / "inventory.json", files))


@pytest.mark.parametrize(
    "overrides",
    [
        {"extra": 1},
        {"schema": 2},
        {"root": "workshop-runtime"},
        {"version": "2.22"},
        {"files": {}},
        {"files": {"bin/STM32_Programmer_CLI.exe": sha256(b"x")}},
        {"files": {"Data_Base/db.xml": sha256(b"x")}},
        {"files": {"bin/STM32_Programmer_CLI.exe": sha256(b"x").upper()}},
        {
            "files": {
                "bin/STM32_Programmer_CLI.exe": sha256(b"x"),
                "bin/qt6core.dll": sha256(b"x"),
                "bin/Qt6Core.dll": sha256(b"x"),
                "Data_Base/db.xml": sha256(b"x"),
            }
        },
    ],
)
def test_inventory_rejects_malformed_metadata(tmp_path, overrides):
    path = tmp_path / "inventory.json"
    write_inventory(path, fixture(), **overrides)
    with pytest.raises(ValueError):
        programmer.read_inventory(path)


def test_commands_stage_and_verify_a_vendor_tree(tmp_path):
    source = tmp_path / "install"
    write_files(
        source,
        {
            **{f"bin/{name}": name.encode("ascii") for name in programmer.BIN_FILES},
            "Data_Base/STM32_Prog_DB_0x482.xml": b"device database",
        },
    )
    inventory = tmp_path / "inventory.json"
    programmer.main(["inventory", str(source), str(inventory)])
    generated = json.loads(inventory.read_text(encoding="utf-8"))
    assert generated["files"] == programmer.generate(source)["files"]
    assert generated["version"] == VERSION
    destination = tmp_path / "bundle" / "workshop-programmer"
    destination.parent.mkdir()
    programmer.main(["stage", str(source), str(destination), "--inventory", str(inventory)])
    programmer.main(["verify", str(destination), "--inventory", str(inventory)])
    assert (destination / "bin" / "STM32_Programmer_CLI.exe").is_file()


def test_committed_inventory_pins_the_reviewed_build():
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    files = inventory["files"]
    assert inventory["version"] == VERSION
    assert inventory["root"] == "workshop-programmer"
    assert files["bin/STM32_Programmer_CLI.exe"] == PIN
    assert files["bin/STM32_Programmer_CLI.exe"] == crabit_stm32_a7_deploy.PROTOCOL_1_PROGRAMMER
    assert {name for name in files if name.startswith("bin/")} == {
        f"bin/{name}" for name in programmer.BIN_FILES
    }
    assert all(name.split("/")[0] in programmer.ALLOWED_TOP_LEVEL for name in files)
    assert programmer.read_inventory(INVENTORY) == files


def test_build_script_pins_match_the_inventory():
    script = BUILD.read_text(encoding="utf-8")
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    assert re.search(r"\$ProgrammerVersion = '([^']+)'", script)[1] == inventory["version"]
    assert re.search(r"\$ProgrammerCLISHA256 = '([0-9a-f]{64})'", script)[1] == PIN
    assert "$ProgrammerRoot" in script
    assert "stage_workshop_programmer.py" in script


@pytest.mark.skipif(os.name != "nt", reason="the pinned vendor tree is a Windows installation")
def test_committed_inventory_matches_the_pinned_installation():
    source = pinned_install()
    if source is None:
        pytest.skip("the pinned STM32CubeProgrammer installation is not present")
    assert programmer.generate(source) == json.loads(INVENTORY.read_text(encoding="utf-8"))


@pytest.mark.skipif(os.name != "nt", reason="the pinned CLI runs on Windows")
def test_staged_payload_starts_without_a_device(tmp_path):
    source = pinned_install()
    if source is None:
        pytest.skip("the pinned STM32CubeProgrammer installation is not present")
    destination = tmp_path / "bundle" / "workshop-programmer"
    destination.parent.mkdir()
    (destination.parent / "workshop-runtime").mkdir()
    programmer.stage(source, destination, INVENTORY)
    programmer.verify_tree(destination, programmer.read_inventory(INVENTORY))
    exe = destination / "bin" / "STM32_Programmer_CLI.exe"
    environment = {
        "SystemRoot": os.environ["SystemRoot"],
        "PATH": os.path.join(os.environ["SystemRoot"], "System32") + os.pathsep
        + os.environ["SystemRoot"],
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
    }
    version = subprocess.run(
        [str(exe), "--version"],
        capture_output=True, text=True, env=environment, cwd=os.environ["SystemRoot"],
    )
    assert version.returncode == 0, version.stderr
    assert f"STM32CubeProgrammer version: {VERSION}" in version.stdout
    help_text = subprocess.run(
        [str(exe), "--help"],
        capture_output=True, text=True, env=environment, cwd=os.environ["SystemRoot"],
    )
    assert help_text.returncode == 0, help_text.stderr
    assert "Usage :" in help_text.stdout
    assert "port=<PortName>" in help_text.stdout


@unittest.skipUnless(POWERSHELL and os.name == "nt", "PowerShell gate tests require Windows")
class BuildGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="crabit-programmer-gate-")
        self.root = Path(self.tmp.name)
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        self.compiler = self.root / "ISCC.exe"
        self.compiler.write_bytes(b"")
        self.stage = self.root / "stage"
        self.stage.mkdir()
        self.programmer = self.root / "STM32CubeProgrammer"

    def tearDown(self):
        self.tmp.cleanup()

    def images(self):
        return {
            "workshop-sdk.tar.gz": b"sdk image",
            "workshop-author-base.tar.gz": b"author base image",
            "workshop-author.tar.gz": b"author image",
        }

    def redist(self):
        fixture = os.environ.get("CRABIT_VC_REDIST_X64")
        if not fixture or not Path(fixture).is_file():
            self.skipTest("set CRABIT_VC_REDIST_X64 to the pinned Microsoft redistributable")
        prereqs = self.bundle / "workshop-prereqs"
        prereqs.mkdir(exist_ok=True)
        shutil.copyfile(fixture, prereqs / "VC_redist.x64.exe")

    def pins(self):
        images = self.bundle / "workshop-images"
        images.mkdir(exist_ok=True)
        data = {}
        for key, image in (
            ("SDK", "workshop-sdk.tar.gz"),
            ("AUTHOR_BASE", "workshop-author-base.tar.gz"),
            ("AUTHOR", "workshop-author.tar.gz"),
        ):
            payload = self.images()[image]
            (images / image).write_bytes(payload)
            data[f"CRABIT_WORKSHOP_OFFLINE_{key}_IMAGE"] = (
                "sha256:" + hashlib.sha256(key.encode("ascii")).hexdigest()
            )
            data[f"CRABIT_WORKSHOP_OFFLINE_{key}_SHA256"] = sha256(payload)
        path = self.root / "pins.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def run_build(self, pins=None, programmer=None, disables_discovery=False):
        args = [
            POWERSHELL,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(BUILD),
            "-Compiler",
            str(self.compiler),
            "-Bundle",
            str(self.bundle),
            "-Output",
            str(self.root / "output"),
            "-Version",
            "0.0.0",
            "-SourceStage",
            str(self.stage),
            "-Revision",
            "a" * 40,
            "-VCRuntimeMinimum",
            "14.44.35211.0",
        ]
        if pins:
            args += ["-OfflineImagePins", str(pins)]
        if programmer is not None:
            args += ["-ProgrammerRoot", str(programmer)]
        env = dict(os.environ)
        if disables_discovery:
            for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
                env[name] = ""
        result = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, env=env,
        )
        return result.stdout + result.stderr

    def test_offline_requires_a_pinned_programmer(self):
        pins = self.pins()
        self.redist()
        output = self.run_build(pins, disables_discovery=True)
        self.assertIn("Offline builds require the pinned STM32CubeProgrammer", output)

    def test_offline_rejects_an_unpinned_programmer(self):
        pins = self.pins()
        self.redist()
        (self.programmer / "bin").mkdir(parents=True)
        (self.programmer / "bin" / "STM32_Programmer_CLI.exe").write_bytes(b"2.6")
        output = self.run_build(pins, programmer=self.programmer)
        self.assertIn("does not match the pinned 2.22.0 build", output)

    def test_offline_rejects_a_programmer_without_the_cli(self):
        pins = self.pins()
        self.redist()
        self.programmer.mkdir()
        output = self.run_build(pins, programmer=self.programmer)
        self.assertIn("is missing bin", output)

    def test_online_rejects_a_bundled_programmer(self):
        (self.bundle / "workshop-programmer" / "bin").mkdir(parents=True)
        output = self.run_build()
        self.assertIn("Bundled STM32CubeProgrammer requires -OfflineImagePins.", output)

    def test_online_bundle_does_not_need_a_programmer(self):
        output = self.run_build(disables_discovery=True)
        self.assertIn("Incomplete workshop bundle: crabit_watch_app.exe", output)

    def test_pinned_programmer_passes_the_input_gate(self):
        source = pinned_install()
        if source is None:
            self.skipTest("the pinned STM32CubeProgrammer installation is not present")
        pins = self.pins()
        self.redist()
        output = self.run_build(pins, programmer=source)
        self.assertIn("Incomplete workshop bundle: crabit_watch_app.exe", output)
