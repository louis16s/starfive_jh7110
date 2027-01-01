"""Read back the final universal image and bootloader artifacts without mounting them."""
import re
import shutil
import struct
import subprocess
import zlib

import image_inputs as inputs
from image_gpt import partitions, require
from image_qemu import BOARDS, run


def verify_compression(disk):
    # Compare the actual XZ byte stream to the disk consumed by QEMU.
    with subprocess.Popen(["xz", "-dc", "--", str(disk) + ".xz"], stdout=subprocess.PIPE) as xz:
        try:
            run("cmp", "-", disk, stdin=xz.stdout)
        finally:
            xz.stdout.close()
        require(xz.wait() == 0, "xz decompression failed")


def fdt(path, node, prop, kind="s"):
    return subprocess.check_output(["fdtget", "-t", kind, path, node, prop], text=True).strip()


def verify_spl(spl):
    require(len(spl) > 1024, "truncated SPL")
    length, offset, crc = struct.unpack_from("<III", spl, 0x288)
    require(offset == 1024 and length + offset == len(spl)
            and crc == zlib.crc32(spl[offset:]), "invalid SPL header or CRC")


def verify_bootloader(folder, work):
    verify_spl((folder / "u-boot/spl/u-boot-spl.bin.normal.out").read_bytes())
    fit = folder / "u-boot/u-boot.itb"
    sbi = (folder / "opensbi/platform/generic/firmware/fw_dynamic.bin").read_bytes()

    def payload(name):
        return bytes(map(int, fdt(fit, "/images/" + name, "data", "bu").split()))

    require(sbi and payload("opensbi") == sbi, "FIT uses a different OpenSBI")
    for name, kind in (("uboot", "standalone"), ("opensbi", "firmware")):
        node = "/images/" + name
        require(fdt(fit, node, "arch") == "riscv" and fdt(fit, node, "type") == kind
                and fdt(fit, node, "compression") == "none", f"unexpected FIT {name} payload")
    require(len(payload("uboot")) > 65536, "truncated U-Boot payload")
    configs = subprocess.check_output(["fdtget", "-l", fit, "/configurations"], text=True).split()
    for dtb, compatible in BOARDS.values():
        name = "starfive/" + dtb[:-4]
        matches = ["/configurations/" + c for c in configs
                   if fdt(fit, "/configurations/" + c, "description") == name]
        require(len(matches) == 1, f"missing or duplicate FIT configuration for {dtb}")
        config = matches[0]
        node = fdt(fit, config, "fdt")
        require(fdt(fit, config, "firmware") == "opensbi" and fdt(fit, config, "loadables") == "uboot"
                and fdt(fit, "/images/" + node, "description") == name
                and fdt(fit, "/images/" + node, "type") == "flat_dt", f"bad FIT links for {dtb}")
        embedded = work / "embedded.dtb"
        embedded.write_bytes(payload(node))
        require(fdt(embedded, "/", "compatible").split()[0] == compatible, "wrong embedded FDT")


def check_dtb(folder, fat, release):
    dtbs = fat / "dtbs" / release
    for board, (dtb, compatible) in BOARDS.items():
        published = folder / "release" / dtb
        require((dtbs / dtb).read_bytes() == (dtbs / "starfive" / dtb).read_bytes()
                == published.read_bytes(), f"{dtb} differs between FAT paths or release")
        require(fdt(published, "/", "compatible").split()[:2] == [compatible, "starfive,jh7110"],
                f"wrong compatible in {dtb}")
        require(fdt(published, "/memory@40000000", "reg", "x") == "0 40000000 2 0"
                and fdt(published, "/reserved-memory/linux,cma", "size", "x") == "0 20000000",
                f"incorrect 8 GiB RAM or 512 MiB CMA in {dtb}")
        for node in ("/display-subsystem", "/soc/gpu@18000000", "/soc/dc8200@29400000",
                     "/soc/hdmi@29590000", "/soc/i2s@120b0000", "/soc/ethernet@16030000"):
            require(fdt(published, node, "status") == "okay", f"{node} disabled in {dtb}")
        expected = "okay" if board == "visionfive2" else "disabled"
        require(fdt(published, "/soc/ethernet@16040000", "status") == expected,
                f"second Ethernet port does not match {dtb}")


def verify_menu(menu, release, root_id):
    head, *entries = re.split(r"(?m)^LABEL ", menu)
    require("DEFAULT auto" in head.splitlines() and "PROMPT 1" in head.splitlines()
            and "TIMEOUT 30" in head.splitlines(), "incorrect extlinux defaults")
    labels = ["auto", *BOARDS]
    require([item.splitlines()[0] for item in entries] == labels, "missing or reordered boot choices")
    args = (f"root=PARTUUID={root_id} rw rootwait console=tty0 console=ttyS0,115200 "
            "earlycon=sbi fbcon=nodefer")
    for label, entry in zip(labels, entries):
        fdt_line = (f"FDTDIR /dtbs/{release}" if label == "auto" else
                    f"FDT /dtbs/{release}/starfive/" + BOARDS[label][0])
        actual = [line.strip() for line in entry.splitlines()[1:]
                  if line.strip() and not line.strip().startswith("MENU LABEL ")]
        require(actual == [f"LINUX /vmlinuz-{release}", f"INITRD /initrd.img-{release}",
                           fdt_line, "APPEND " + args], f"incorrect boot paths or root for {label}")
    return args


def check_ramdisk(initrd, release):
    tar = "bsdtar" if shutil.which("bsdtar") else "tar"
    with subprocess.Popen(["zstd", "-qdc", initrd], stdout=subprocess.PIPE) as zstd:
        entries = subprocess.check_output([tar, "-tf", "-"], stdin=zstd.stdout, text=True).splitlines()
        zstd.stdout.close()
        require(zstd.wait() == 0, "corrupt initrd")
    required = {"init", "usr/sbin/fsck", "usr/sbin/fsck.ext4", "usr/sbin/e2fsck", "usr/sbin/logsave",
                "usr/lib/modules/" + release + "/modules.dep", "usr/lib/firmware/rtl_nic/rtl8125b-2.fw",
                "usr/lib/firmware/regulatory.db", "usr/lib/firmware/regulatory.db.p7s",
                "usr/lib/firmware/rgx.fw.36.50.54.182", "usr/lib/firmware/rgx.sh.36.50.54.182"}
    absent = required.difference(entries)
    require(not absent, f"initrd missing {sorted(absent)}")
    require("scripts/init-premount/ORDER" not in entries and "usr/bin/truncate" not in entries
            and "checkdisk.img" not in entries and not any(name.startswith("ci/") for name in entries),
            "the test harness would shadow an existing initrd file")
    require(not any(re.search(r"/(iwl(wifi|dvm|mvm)|aic8800[^/]*|aic_load_fw|aic_btusb|wlan_ecr6600u_usb)\.ko(\..*)?$", name)
                    for name in entries), "wireless driver loaded before mounting root")


def ext_read(fs, name):
    result = run("debugfs", "-R", "cat /" + str(name), fs, capture_output=True)
    require(result.stdout, "missing or empty /" + str(name))
    return result.stdout


def ext_files(fs, directory):
    raw = subprocess.check_output(["debugfs", "-R", "ls -p /" + directory, fs], stderr=subprocess.PIPE)
    return {line.split(b"/")[5].decode() for line in raw.splitlines() if line.startswith(b"/")}


def check_root(fs, boot_id, root_id, work):
    run("e2fsck", "-fn", fs)
    expected = (f"PARTUUID={root_id} / ext4 defaults,noatime 0 1\n"
                f"PARTUUID={boot_id} /boot vfat umask=0077 0 2\n")
    require(ext_read(fs, "etc/fstab").decode() == expected, "wrong /etc/fstab or PARTUUID")
    etc = ext_files(fs, "etc")
    require("fstab" in etc and "machine-id" not in etc, "invalid /etc or preassigned machine ID")
    ssh = ext_files(fs, "etc/ssh")
    require("sshd_config" in ssh and not any(f.startswith("ssh_host_") for f in ssh),
            "missing SSH config or pre-generated host keys")
    require("BOARD_ID=universal" in ext_read(fs, "etc/jh7110/board.conf").decode().splitlines(),
            "rootfs is bound to a single board")
    require(not any(1000 <= int(line.split(b":")[2]) < 60000
                    for line in ext_read(fs, "etc/passwd").splitlines()), "preconfigured login in image")
    pins, _ = inputs.inputs()
    for name in inputs.SUPPORT_FILES:
        require(ext_read(fs, name) == (inputs.OVERLAY / name).read_bytes(), f"wrong /{name}")
    for _, spec, dest in inputs.WIFI["records"](inputs.groups_for(pins, inputs.BUILTIN)):
        inputs.WIFI["check_bytes"](ext_read(fs, dest), spec, dest)
    firmware = ext_files(fs, "usr/lib/firmware")
    for _, _, dest in inputs.WIFI["records"](inputs.groups_for(pins, inputs.VENDOR)):
        name = dest.relative_to(inputs.WIFI["FW_PATH"]).parts[0]
        require(name not in firmware, f"unexpected StarFive payload: {name}")
    (work / "truncate").write_bytes(ext_read(fs, "usr/bin/truncate"))


def read_disk(disk, work):
    (offset, length, boot_id), (root, _, root_id) = partitions(disk)
    fat = work / "fat"
    fat.mkdir()
    partition = work / "boot.fat"
    with disk.open("rb") as src, partition.open("wb") as out:
        src.seek(offset)
        for pos in range(0, length, 1024**2):
            data = src.read(min(length - pos, 1024**2))
            require(data, "truncated FAT partition")
            out.write(data)
    run("fsck.fat", "-n", partition)
    run("mcopy", "-s", "-i", partition, "::*", fat)
    check_root(f"{disk}?offset={root}", boot_id, root_id, work)
    return fat, root_id


def check_boot(folder, fat, release, root_id):
    kernel = fat / ("vmlinuz-" + release)
    initrd = fat / ("initrd.img-" + release)
    require(kernel.read_bytes() == (fat / "Image").read_bytes(), "Image and vmlinuz differ")
    config = (fat / ("config-" + release)).read_text().splitlines()
    for option in (*inputs.BSP_OPTIONS, "ARCH_STARFIVE=y", "CMA_SIZE_MBYTES=512", "BLK_DEV_LOOP=y",
                   "RD_ZSTD=y", "EXT4_FS=y", "IWLWIFI=m", "IWLDVM=m", "IWLMVM=m"):
        require("CONFIG_" + option in config, f"kernel configuration missing {option}")
    check_dtb(folder, fat, release)
    args = verify_menu((fat / "extlinux/extlinux.conf").read_text(), release, root_id)
    check_ramdisk(initrd, release)
    return kernel, initrd, args
