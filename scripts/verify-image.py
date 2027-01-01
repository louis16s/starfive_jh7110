#!/usr/bin/env python3
"""Preflight the menu, or test the exact compressed universal image before upload."""
from contextlib import contextmanager
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import image_checks as checks
import image_inputs as inputs
import image_qemu as qemu


def summary(message):
    print(message, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as output:
            print(message, file=output)


@contextmanager
def step(title):
    print("Checking", title, flush=True)
    try:
        yield
    except Exception:
        summary("- ❌ " + title)
        raise
    summary("- ✅ " + title)


def preflight(work):
    with step("Debian riscv64 依赖与无线、启动、登录软件包内容"):
        qemu.run("bash", inputs.ROOT / "scripts/check-debian-inputs.sh")
    with step("无线固件、许可文件、内核补丁、Mesa 清单和 QEMU 依赖"):
        qemu.run(sys.executable, inputs.ROOT / "scripts/image_inputs.py", "prepare", "--ci")
        qemu.unpack_tools(work)
    with step("双板启动菜单的 8 种选板场景"):
        qemu.menu_preflight(work)


def verify_guest_log(board, log):
    expected = ["rootfs", "packages"]
    if board == "mars":
        expected.append("recovery")
    expected.extend(["wizard", "desktop", "switch"])
    if board == "visionfive2":
        expected.extend(["debs", "update"])
    markers = re.findall(r"JH7110-OK ([a-z]+)\b", log)
    checks.require(markers == expected, f"{board} acceptance milestones {markers}, expected {expected}")
    check = log.find("fsck.ext4 -")
    mount = log.find("EXT4-fs (loop0p2): mounted")
    checks.require(0 <= check < mount and "JH7110-PASS " + board in log, "missing pre-mount fsck or PASS")
    if board == "mars":
        checks.require("fsck.ext4 -f " in log[:mount], "forced root check skipped")


def accept(folder, work):
    disk = folder / "image/jh7110-desktop-universal-8g.img"
    with step("XZ 解压内容和原始磁盘逐字节比对"):
        header = (folder / "build-manifest.txt").read_text().split("\nartifacts:\n", 1)[0]
        meta = dict(line.split("=", 1) for line in header.splitlines() if line)
        release = meta["kernel_release"]
        checks.require(re.fullmatch(r"[0-9][0-9.+-]*-jh7110-universal", release), "unexpected kernel")
        checks.require(disk.is_file() and not disk.is_symlink(), "missing raw disk")
        checks.verify_compression(disk)
    xz = Path(str(disk) + ".xz")
    digest = Path(str(xz) + ".sha256").read_text().split()[0]
    summary(f"\n内核 `{release}`，压缩镜像 {xz.stat().st_size / 1024**2:.1f} MiB，"
            f"SHA-256 `{digest}`\n")
    with step("GPT 主备表、FAT32、ext4、PARTUUID、首次开机状态和无线固件"):
        fat, root = checks.read_disk(disk, work)
    with step("SPL、FIT、OpenSBI、两块板的 DTB、网口、GPU、HDMI 音视频和 initramfs 配置"):
        checks.verify_bootloader(folder, work)
        kernel, initrd, args = checks.check_boot(folder, fat, release, root)
    with step("成品镜像的 8 种 U-Boot 选板场景和未经修改的内核、initramfs 启动"):
        qemu.unpack_tools(work)
        qemu.check_menu(work, disk, release, 1)
        qemu.boot_initrd(kernel, initrd, args)
    with step("准备隔离的虚拟磁盘、显示器和键盘"):
        harness = qemu.extend_ramdisk(work, initrd, disk, folder / "packages", release)
    for board, desc in (("visionfive2", "VisionFive 2 v1.3B，含 PowerVR 包比对、内核头文件安装和重建 initramfs"),
                        ("mars", "Milk-V Mars，含首次密码设置失败后恢复")):
        with step("RISC-V 虚拟启动、扩容与主备 GPT、SSH、PowerVR 库、图形向导、XFCE 登录和换板 · " + desc):
            verify_guest_log(board, qemu.guest(work, board, kernel, harness, args))
    summary("\n仅验证软件启动路径。实际 Wi-Fi、蓝牙、GPU 加速、HDMI、EEPROM 和 SPI 启动仍需实机验证。")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--preflight", action="store_true", help="verify inputs without building an image")
    cli.add_argument("folder", type=Path, nargs="?")
    args = cli.parse_args()
    if args.preflight == bool(args.folder):
        cli.error("choose --preflight or a universal build folder")
    os.environ["PATH"] += ":/usr/sbin:/sbin"
    summary("### " + ("编译前检查" if args.preflight else "通用镜像验收"))
    with tempfile.TemporaryDirectory(prefix="jh7110-image-") as tmp:
        work = Path(tmp)
        if args.preflight:
            for tool in ("patch", "curl", "qemu-system-riscv64", "mcopy", "mkfs.fat", "fsck.fat", "e2fsck", "debugfs",
                         "fdtget", "fdtput", "zstd", "cmp", "xz", "bsdtar"):
                if not shutil.which(tool):
                    sys.exit("missing image test tool: " + tool)
            preflight(work)
        else:
            with step("产物清单、源码锁和 SHA-256"):
                qemu.run(sys.executable, inputs.ROOT / "scripts/verify-universal.py", args.folder)
            accept(args.folder.resolve(), work)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"verify-image: {exc}")
