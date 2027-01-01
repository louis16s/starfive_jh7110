#!/usr/bin/env python3
"""Identify the Debian base, private Mesa and BSP independently. Store verified BSP outputs."""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASE_FILES = [
    "scripts/lib/bootstrap.sh",
    *("rootfs/packages/" + name + ".list" for name in ("base", "desktop", "development", "board-tools")),
]
BSP_FILES = [
    "scripts/fetch-sources.sh", "scripts/lib/build-timestamps.sh", "scripts/lib/pinned-date.sh",
    "scripts/build-kernel.sh", "scripts/build-opensbi.sh", "scripts/build-uboot.sh",
    "scripts/lib/rogue-kbuild.mk", "scripts/lib/eswin-cfg80211.patch", "scripts/lib/pvr-platform.patch",
]
MESA_FILES = [
    "scripts/build-pvr-mesa.sh", "scripts/fetch-sources.sh",
    "scripts/lib/build-timestamps.sh", "packages/gpu/egl-check.c", "configs/common.conf",
]
REQUIRED = [
    "kernel/arch/riscv/boot/Image", "kernel/include/config/kernel.release",
    "u-boot/u-boot.itb", "u-boot/spl/u-boot-spl.bin.normal.out",
    "opensbi/platform/generic/firmware/fw_dynamic.bin",
]
OPTIONAL = [
    "packages/linux-*.deb", "u-boot/u-boot.bin", "u-boot/u-boot.img",
    "u-boot/u-boot-*.bin", "u-boot/u-boot-*.img",
    "u-boot/spl/u-boot-spl.bin", "u-boot/spl/u-boot-spl.dtb",
]


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def packages(patterns):
    # Record installed versions, including the cross compiler behind the metapackage.
    out = subprocess.run(["dpkg-query", "-W", "-f=${binary:Package}=${Version} ${db:Status-Status}\\n",
                          *patterns], text=True, capture_output=True)
    # dpkg-query returns 1 for unmatched optional globs (e.g. qemu-user-static).
    versions = sorted(line.split()[0] for line in out.stdout.splitlines() if line.endswith(" installed"))
    if out.returncode not in (0, 1) or not versions:
        raise RuntimeError(f"cannot identify installed build tools: {out.stderr.strip()}")
    return versions


def key(prefix, files, properties):
    # Content and relative paths both matter. Ignore checkout mtimes and generated files.
    inputs = {name: digest(ROOT / name) for name in files}
    data = json.dumps([platform.machine(), inputs, properties], sort_keys=True).encode()
    return prefix + "-" + hashlib.sha256(data).hexdigest()


def profile(board):
    result = subprocess.check_output([
        "bash", "-ec", 'source "board/$1/profile.conf"; '
        'printf "%s\\n" "${KERNEL_DTBS[*]}" "$KERNEL_SOURCE" "$UBOOT_SOURCE" "$OPENSBI_SOURCE" '
        '"$OUTPUT_ROOT" "$KERNEL_PACKAGE_VERSION" "$KERNEL_DEFCONFIG" "$UBOOT_DEFCONFIG" '
        '"${KERNEL_COMPATIBLES[*]}" "$TARGET_ARCH" "$DEBIAN_SUITE" "$DEBIAN_SNAPSHOT" "$SUPPORTED_LOCALES"',
        "profile", board], cwd=ROOT, text=True)
    return result.splitlines()


def base_inputs(values, lock):
    arch, suite, snapshot, locales = values[-4:]
    debian = lock["debian"]
    if [arch, suite, snapshot] != [debian["architecture"], debian["suite"], debian["archive_snapshot"]["uri"]]:
        raise ValueError("Debian base settings differ from sources.lock")
    stamp = datetime.datetime.strptime(snapshot.rstrip("/").split("/")[-1], "%Y%m%dT%H%M%SZ")
    epoch = int(stamp.replace(tzinfo=datetime.timezone.utc).timestamp())
    versions = packages(["mmdebstrap", "debian-archive-keyring", "apt", "dpkg", "qemu-user*"])
    return {"base": key("debian-" + arch, BASE_FILES, [arch, suite, snapshot, locales, versions]), "base_epoch": epoch}


def keys(board, values, lock):
    # The partition layout is applied at image assembly, never embedded in the BSP.
    files = BSP_FILES + ["configs/jh7110.conf"]
    boards = [board, "visionfive2", "mars"] if board == "universal" else [board]
    for target in boards:
        files += [f"configs/{target}.conf", f"board/{target}/profile.conf"]
        files += sorted(str(p.relative_to(ROOT)) for p in (ROOT / "dts" / target).rglob("*")
                        if p.is_file() and p.name != ".DS_Store")
    # Full history in Actions is cheap for this repository. Only changes to
    # compilation inputs should move timestamps embedded in the BSP.
    epoch = os.environ.get("BSP_SOURCE_DATE_EPOCH") or subprocess.check_output(
        ["git", "log", "-1", "--format=%ct", "--", *files],
        cwd=ROOT, text=True).strip()
    if not epoch.isdigit():
        raise ValueError("cannot determine the BSP epoch")
    sources = [lock["sources"][name] for name in values[1:4]]
    toolchain = packages(["*riscv64-linux-gnu*", "gcc", "gcc-[0-9]*", "binutils",
                          "device-tree-compiler", "make", "libssl-dev", "debhelper", "dpkg*",
                          "dwarves", "u-boot-tools", "bison", "flex", "swig", "python3", "libelf-dev"])
    compiler = os.environ.get("CROSS_COMPILE", "riscv64-linux-gnu-") + "gcc"
    version = subprocess.check_output([compiler, "--version"], text=True).splitlines()[0]
    settings = [os.environ.get(name) for name in ("KBUILD_BUILD_USER", "KBUILD_BUILD_HOST",
                "KCFLAGS", "KCPPFLAGS", "KBUILD_BUILD_VERSION", "LOCALVERSION", "CROSS_COMPILE")]
    mesa_tools = packages(["*riscv64-linux-gnu*", "dpkg", "mmdebstrap", "meson", "ninja-build",
                           "libwayland-bin", "python3-mako", "python3-ply", "pkg-config"])
    mesa_inputs = [lock["pvr_mesa"], lock["sources"]["starfive_buildroot"],
                   lock["sources"]["starfive_pvr_ddk_1_19"], mesa_tools, version]
    return {
        **base_inputs(values, lock),
        "mesa": key("pvr-mesa", MESA_FILES, mesa_inputs),
        "epoch": epoch,
        "bsp": key("bsp-" + board, files, [epoch, values[:4], values[5:-4], sources, toolchain, version, settings]),
        "pvr": "pvr-" + lock["sources"]["starfive_pvr_ddk_1_19"]["sha256"],
    }


def inventory(directory, dtb):
    names = dtb.split()
    if (not names or len(names) != len(set(names)) or
            any(not name.endswith(".dtb") or Path(name).name != name for name in names)):
        raise ValueError("invalid DTB name")
    paths = set(REQUIRED)
    paths.update("kernel/arch/riscv/boot/dts/starfive/" + name for name in names)
    for pattern in OPTIONAL:
        paths.update(str(path.relative_to(directory)) for path in directory.glob(pattern))
    if sum(name.startswith("packages/linux-image-") for name in paths) != 1:
        raise ValueError("expected one kernel image package")
    if len(names) > 1 and sum(name.startswith("packages/linux-headers-") for name in paths) != 1:
        raise ValueError("expected one universal kernel headers package")
    for name in paths:
        item = directory / name
        if (not item.is_file() or item.stat().st_size == 0 or
                item.resolve() != directory.resolve() / name):
            raise ValueError("missing or invalid BSP output: " + name)
    return {name: digest(directory / name) for name in sorted(paths)}


def copy_outputs(files, source, target):
    for name in files:
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, dest)


def cached_files(folder, dtb):
    manifest = folder / "manifest.json"
    if folder.is_symlink() or manifest.is_symlink():
        raise ValueError("unexpected symlink in BSP cache")
    saved = json.loads(manifest.read_text())
    files = inventory(folder, dtb)
    if saved != {"key": folder.name, "files": files}:
        raise ValueError("BSP cache integrity check failed")
    return files


def save_bsp(folder, build, dtb):
    files = inventory(build, dtb)
    folder.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        staging = Path(tmp) / folder.name
        copy_outputs(files, build, staging)
        (staging / "manifest.json").write_text(json.dumps({"key": folder.name, "files": files}))
        # Two local builds may finish at once. Keep a valid prior entry,
        # and move a bad one aside so the next run can use the repaired copy.
        with (folder.parent / (folder.name + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if folder.exists() or folder.is_symlink():
                try:
                    cached_files(folder, dtb)
                except (OSError, ValueError):
                    backup = Path(tempfile.mkdtemp(prefix=folder.name + ".invalid-", dir=folder.parent))
                    folder.rename(backup / "original")
                    print(f"Saved invalid BSP cache in {backup}", file=sys.stderr)
                else:
                    return
            staging.rename(folder)


def restore_bsp(folder, build, dtb):
    # Validate before copying. Only use whitelisted paths enumerated from
    # disk, never paths supplied by a saved manifest.
    try:
        files = cached_files(folder, dtb)
    except (OSError, ValueError) as exc:
        print(f"BSP cache miss: {exc}", file=sys.stderr)
        return False
    for name in files:
        output = build / name
        if (output.exists() or output.is_symlink() or
                output.parent.resolve() != build.resolve() / Path(name).parent):
            raise ValueError(f"refusing to overwrite previous BSP outputs: {output}")
    if list((build / "packages").glob("linux-*.deb")):
        raise ValueError("refusing to overwrite previous kernel packages")
    copy_outputs(files, folder, build)
    print("BSP restored:", folder.name)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("keys", "base", "save", "restore"))
    parser.add_argument("board", choices=("universal", "mars", "visionfive2"))
    args = parser.parse_args()
    values = profile(args.board)
    lock = yaml.safe_load((ROOT / "sources.lock").read_text())
    if args.action == "base":
        result = base_inputs(values, lock)
        print(result["base"], result["base_epoch"])
        return
    result = keys(args.board, values, lock)
    if args.action == "keys":
        for name, value in result.items():
            print(f"{name}={value}")
        return
    folder = ROOT / "cache" / result["bsp"]
    build = ROOT / values[4] / args.board
    if args.action == "save":
        save_bsp(folder, build, values[0])
    elif not restore_bsp(folder, build, values[0]):
        sys.exit(1)


if __name__ == "__main__":
    main()
