"""Run the universal boot menu and boot the shipped RISC-V system on QEMU virt."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import select
import shutil
import struct
import subprocess
import time

import image_inputs as inputs

ROOT = inputs.ROOT
TEST = ROOT / "tests/image"
BOARDS = {
    "visionfive2": ("jh7110-starfive-visionfive-2-v1.3b.dtb", "starfive,visionfive-2-v1.3b"),
    "mars": ("jh7110-milkv-mars.dtb", "milkv,mars"),
}
QEMU = ["qemu-system-riscv64", "-cpu", "rv64", "-smp", "2", "-nodefaults",
        "-no-reboot", "-display", "none", "-monitor", "none", "-serial", "stdio",
        "-nic", "none", "-bios", "default"]
DEB_MEMBERS = {
    "uboot": "./usr/lib/u-boot/qemu-riscv64_smode/u-boot.bin",
    "display": "./usr/lib/xorg/modules/drivers/dummy_drv.so",
}


def run(*cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)


def unpack_tools(work):
    _, lock = inputs.inputs()
    inputs.test_tools(lock, fetch=False)
    tar = "bsdtar" if shutil.which("bsdtar") else "tar"
    for key, member in DEB_MEMBERS.items():
        deb = inputs.CACHE / lock["image_tests"][key]["sha256"]
        payload = subprocess.check_output([tar, "-xOf", deb, "data.tar.xz"])
        with (work / Path(member).name).open("wb") as out:
            run(tar, "-xOf", "-", member, input=payload, stdout=out)
        if (work / Path(member).name).stat().st_size < 4096:
            raise ValueError("incomplete CI input: " + member)


class Console:
    """Use explicit serial milestones and deadlines. Never use guessed startup delays."""
    def __init__(self, process):
        self.process = process
        self.log = bytearray()
        self.cursor = 0

    def send(self, text):
        self.process.stdin.write(text.encode())
        self.process.stdin.flush()

    def wait(self, text, timeout=30):
        end = time.monotonic() + timeout
        marker = text.encode()
        while True:
            pos = self.log.find(marker, self.cursor)
            if pos != -1:
                self.cursor = pos + len(marker)
                return
            stream = self.process.stdout
            if not select.select([stream], [], [], max(0, end - time.monotonic()))[0]:
                raise ValueError("guest timeout waiting for " + text)
            block = os.read(stream.fileno(), 65536)
            if not block:
                raise ValueError("guest exited before " + text)
            self.log.extend(block)
            if len(self.log) > 8 * 1024**2:
                raise ValueError("guest console overflow")
            if any(error in self.log[-len(block)-256:] for error in
                   (b"Bad Linux RISCV Image magic", b"Kernel panic", b"JH7110-FAIL", b"Unable to mount root", b"Initramfs unpacking failed")):
                raise ValueError("guest boot or acceptance test failed")

    def output(self):
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", self.log.decode(errors="replace")).replace("\r", "")


@contextmanager
def console(args):
    with subprocess.Popen(QEMU + list(map(str, args)), stdout=subprocess.PIPE, stdin=subprocess.PIPE,
                          stderr=subprocess.STDOUT, bufsize=0) as proc:
        serial = Console(proc)
        try:
            yield serial
        except Exception:
            # Prefix each line so guest output cannot be interpreted as workflow commands.
            for line in serial.output()[-3200:].splitlines():
                print("guest |", line)
            raise
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def menu_cases():
    for index, (board, (dtb, _)) in enumerate(BOARDS.items(), 2):
        for prefix in ("starfive/", ""):
            yield board, prefix + dtb, 1, prefix + dtb
        other = next(data[0] for key, data in BOARDS.items() if key != board)
        for wrong in ("", "starfive/" + other):
            yield board, wrong, index, "starfive/" + dtb


def check_menu(work, disk, release, part):
    for board, fdtfile, choice, expected in menu_cases():
        with console(["-machine", "virt", "-m", "2G", "-kernel", work / "u-boot.bin",
                      "-drive", f"file={disk},format=raw,readonly=on,if=none,id=disk",
                      "-device", "virtio-blk-device,drive=disk"]) as serial:
            serial.wait("Hit any key")
            serial.send(" ")
            serial.wait("=> ")
            serial.send(f"setenv fdtfile {fdtfile}; sysboot virtio 0:{part} fat 0x98000000 "
                        "/extlinux/extlinux.conf\n")
            serial.wait("Enter choice:")
            serial.send(f"{choice}\n")
            serial.wait("Retrieving file: /dtbs/" + release + "/" + expected)
            serial.wait("Starting kernel")
            for filename in ("vmlinuz-", "initrd.img-"):
                if ("Retrieving file: /" + filename + release) not in serial.output():
                    raise ValueError(f"U-Boot skipped {filename}{release}")
            fetched = re.findall(r"Retrieving file: (/dtbs/[^\s]+)", serial.output())
            if fetched != [f"/dtbs/{release}/{expected}"] or "Failed to load" in serial.output():
                raise ValueError(f"U-Boot failed or fell through to a different entry: {fetched}")
        print(f"U-Boot {board}: fdtfile={fdtfile or '(empty)'}, choice={choice} OK", flush=True)


def menu_preflight(work):
    # Exercise the real template and production generator with a tiny RISC-V
    # Linux Image header and QEMU DTB. No compiler, BSP or root access required.
    boot = work / "boot"
    dtbs = work / "arch/riscv/boot/dts/starfive"
    (boot / "extlinux").mkdir(parents=True)
    dtbs.mkdir(parents=True)
    run(*QEMU, "-machine", f"virt,dumpdtb={work}/virt.dtb", "-m", "2G",
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for name, _ in BOARDS.values():
        shutil.copyfile(work / "virt.dtb", dtbs / name)
    release = "preflight"
    header = struct.pack("<IIQQQIIQ8s4sI", 0xA001, 0, 0x200000, 4096, 0, 2, 0, 0,
                         b"RISCV\0\0\0", b"RSC\x05", 0)
    (boot / ("vmlinuz-" + release)).write_bytes(header.ljust(4096, b"\0"))
    (boot / ("initrd.img-" + release)).write_bytes(b"test" * 1024)
    run("bash", "-ec", '''
        source board/universal/profile.conf
        source scripts/lib/boot-config.sh
        boot_mount=$1 kernel_dir=$2 kernel_release=$3
        template=$PWD/board/universal/extlinux.conf.in
        root_guid=00000000-0000-0000-0000-000000000001
        write_universal_menu > "$boot_mount/extlinux/extlinux.conf"
    ''', "menu", boot, work, release, cwd=ROOT)
    disk = work / "menu.fat"
    with disk.open("wb") as out:
        out.truncate(64 * 1024**2)
    run("mkfs.fat", "-F", "32", disk)
    run("mcopy", "-s", "-i", disk, *boot.iterdir(), "::/")
    check_menu(work, disk, release, 0)


def write_cpio(out, entries):
    """Stream newc without needing a second disk-sized staging file."""
    for ino, (name, mode, source) in enumerate([*entries, ("TRAILER!!!", 0, None)], 1):
        encoded = name.encode() + b"\0"
        size = source.stat().st_size if source else 0
        if size >= 2**32:
            raise ValueError("disk does not fit a newc member")
        fields = (ino, mode, 0, 0, 1, 0, size, 0, 0, 0, 0, len(encoded), 0)
        header = b"070701" + b"".join(b"%08x" % n for n in fields) + encoded
        out.write(header + bytes(-len(header) % 4))
        if source:
            with source.open("rb") as handle:
                shutil.copyfileobj(handle, out, 1024**2)
            out.write(bytes(-size % 4))


def extend_ramdisk(work, initrd, disk, packages, release):
    # The original is also booted unmodified before this separate test.
    harness = work / "test-initrd"
    if disk.stat().st_size >= 2**32:
        raise ValueError("QEMU loopback test requires a raw disk smaller than 4 GiB")
    entries = [("scripts/init-premount", 0o40755, None),
               ("scripts/init-premount/ORDER", 0o100755, TEST / "init-premount.sh"),
               ("usr/bin/truncate", 0o100755, work / "truncate"),
               ("ci", 0o40755, None),
               ("ci/image_gpt.py", 0o100644, ROOT / "scripts/image_gpt.py"),
               ("ci/dummy_drv.so", 0o100644, work / "dummy_drv.so")]
    for package in ("linux-headers-" + release, "jh7110-pvr-mesa", "jh7110-pvr-rogue"):
        deb, = packages.glob(package + "_*_riscv64.deb")
        entries.append((f"ci/{package}.deb", 0o100644, deb))
    for name in ("ci.service", "guest.sh", "wizard.py", "keyboard.py", "packages.py", "xorg.conf"):
        entries.append(("ci/" + name, 0o100644, TEST / name))
    entries.append(("checkdisk.img", 0o100600, disk))
    with harness.open("wb") as out:
        with initrd.open("rb") as src:
            shutil.copyfileobj(src, out)
        out.write(bytes(-out.tell() % 4))
        out.flush()
        with subprocess.Popen(["zstd", "-q", "-1", "-T2", "-c"], stdin=subprocess.PIPE,
                              stdout=out) as zstd:
            write_cpio(zstd.stdin, entries)
            zstd.stdin.close()
            if zstd.wait():
                raise ValueError("failed to compress test ramdisk")
    return harness


def boot_initrd(kernel, initrd, cmdline):
    with console(["-machine", "virt", "-m", "2G", "-kernel", kernel, "-initrd", initrd,
                  "-append", cmdline + " break=top"]) as serial:
        serial.wait("Run /init as init process", 90)
        serial.wait("Spawning shell within the initramfs")
        serial.wait("(initramfs)")


def guest(work, board, kernel, harness, cmdline):
    dtb = work / "virt.dtb"
    memory = "7168M"
    run(*QEMU, "-machine", f"virt,dumpdtb={dtb}", "-m", memory,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    run("fdtput", "-t", "s", dtb, "/", "compatible", BOARDS[board][1], "riscv-virtio")
    # QEMU 8.2 puts both the FDT and automatic initrd within the first
    # GiB. Load the large test-only ramdisk above that window explicitly.
    address = 0x100000000
    end = address + harness.stat().st_size
    if end > 0x80000000 + 7168 * 1024**2:
        raise ValueError("QEMU test ramdisk exceeds available RAM")
    for prop, value in (("start", address), ("end", end)):
        run("fdtput", "-t", "x", dtb, "/chosen", "linux,initrd-" + prop,
            f"{value >> 32:x}", f"{value & 0xffffffff:x}")
    extra = (" cma=0 loop.max_part=15 systemd.unit=multi-user.target systemd.show_status=1"
             " systemd.firstboot=no panic=-1 test.board=" + board)
    if board == "mars":
        extra += " fsck.mode=force"
    with console(["-machine", "virt", "-m", memory, "-dtb", dtb, "-kernel", kernel,
                  "-device", f"loader,file={harness},addr={address:#x},force-raw=on",
                  "-append", cmdline + extra]) as serial:
        serial.wait("JH7110 disk attached", 300)
        serial.wait("JH7110-PASS " + board, 700)
        log = serial.output()
        if re.search(r"\[\s*FAILED\s*\]|Failed to start |Oops:|BUG:|EXT4-fs error", log):
            raise ValueError(f"guest {board}: boot diagnostics contain errors")
        return log
