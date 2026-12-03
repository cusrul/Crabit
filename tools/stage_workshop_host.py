import argparse
import os
import stat
from pathlib import Path
import shutil
import tempfile

try:
    from .workshop_stage_policy import excluded
except ImportError:
    from workshop_stage_policy import excluded


PATHS = (
    "README.md",
    "docs/guide/nanoui.md",
    "firmware/stm32/Core/NanoUI/assets/generated/desktop",
    "libraries/NanoUI/README.md",
    "libraries/NanoUI/docs/runtime-contracts.md",
    "libraries/NanoUI/src/NanoUI",
    "libraries/NanoUI/tools/media_builder.py",
    "libraries/NanoUI/tools/nanoui_tools",
    "sdk/README.md",
    "sdk/CONTRACT.md",
    "sdk/DESIGN.md",
    "sdk/app.schema.json",
    "sdk/cmake",
    "sdk/container/local_app.py",
    "sdk/examples",
    "sdk/include",
    "sdk/internal",
    "sdk/preview",
    "sdk/workshop/stm32-face",
    *(
        f"sdk/workshop/{name}"
        for name in (
            "author-entrypoint.sh author.Dockerfile author_instructions.md author_policy.json "
            "backend.py candidate_store.py device_task_service.py firmware_bundle.py "
            "firmware_catalog.py firmware_release.py firmware_update.py lan_author_instructions.md "
            "lan_chat_instructions.md lan_chat_policy.json opencode_local.py opencode_web.py "
            "project_draft.py provision_sdk.py scripts.py shared_tasks.py stage_receipt.py "
            "tool_dispatch.py usb_keyboard_vocabulary.py version_store.py workshop_mcp.py "
            "workshop_mcp.sh workspace.py"
        ).split()
    ),
    *(
        f"tools/{name}.py"
        for name in (
            "_crabit_winusb_native build_diagnostics check_stm32_recovery_app crabit_boot_record "
            "crabit_cdc crabit_sdk crabit_sdk_manifest crabit_sdk_resources crabit_sdk_verify "
            "crabit_stm32_a7_cube crabit_stm32_a7_deploy crabit_stm32_dfu_readonly "
            "crabit_stm32_layout_gate crabit_stm32_winusb crabit_windows_cdc enter_stm32_dfu flash_bw16 "
            "flash_stm32_dfu inspect_stm32_a7_offline workshop_usb_guidance"
        ).split()
    ),
)


def _excluded(name):
    return excluded(name)


def _copy(entry, target):
    if not entry.exists() and not entry.is_symlink():
        raise ValueError(f"Missing or invalid host runtime input: {entry}")
    if entry.is_symlink() or bool(getattr(os.lstat(entry), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)):
        raise ValueError(f"Redirected host runtime input: {entry}")
    if entry.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for child in entry.iterdir():
            if not _excluded(child.name):
                _copy(child, target / child.name)
    elif entry.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(entry, target)
    else:
        raise ValueError(f"Missing or invalid host runtime input: {entry}")


def stage_host(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    parent = destination.parent.resolve(strict=True)
    destination = parent / destination.name
    if destination.exists() or destination.is_symlink() or destination.is_relative_to(source):
        raise ValueError("Workshop host runtime must be a new directory outside the source")
    with tempfile.TemporaryDirectory(prefix=".workshop-host-", dir=parent) as scratch:
        output = Path(scratch) / "runtime"
        for relative in PATHS:
            entry = source / relative
            if entry.resolve() != entry:
                raise ValueError(f"Redirected host runtime input: {relative}")
            _copy(entry, output / relative)
        output.rename(destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    stage_host(args.source, args.destination)


if __name__ == "__main__":
    main()
