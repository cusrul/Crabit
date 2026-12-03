from pathlib import Path
import sys


def dfu_help(root):
    if sys.platform != "win32":
        return ""
    folder = Path(root).parent / "workshop-dfu-driver"
    if not (folder / "STM32Bootloader.inf").is_file():
        return " Windows：若设备管理器显示 STM32 Bootloader 驱动有问题，请使用 ST 官方 DFU 驱动；不要替换正常串口驱动。"
    return (
        " Windows：若设备管理器中出现硬件 ID 为 USB\\VID_0483&PID_DF11 的设备且驱动有问题，"
        "可右键该设备→更新驱动程序→浏览我的电脑，选择文件夹 "
        f"{folder}，按 Windows 提示手动批准管理员请求。"
        "若没有该设备，先检查数据线、连接和 DFU 模式；缺少接口不一定是驱动问题。"
    )


def cdc_help(root):
    if sys.platform != "win32":
        return ""
    return " 请检查数据线和连接；正常 USB CDC 使用 Windows 自带 usbser，无需替换驱动。" + dfu_help(root)
