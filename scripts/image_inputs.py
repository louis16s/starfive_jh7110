#!/usr/bin/env python3
"""Pin board Wi-Fi files and CI-only tools. No vendor archive enters the image or cache."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys
import tarfile
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "rootfs/overlay"
WIFI = runpy.run_path(str(OVERLAY / "usr/bin/jh7110-wifi-firmware"))
MANIFEST = OVERLAY / WIFI["MANIFEST"].relative_to("/")
CACHE = ROOT / "cache/image-inputs"
BUILTIN = {"notices", "intel", "sdio-u02"}
VENDOR = {"eswin", "aic8800", "aic8800dc", "sdio-h"}
SUPPORT_FILES = (
    "usr/bin/jh7110-wifi-firmware", "usr/share/jh7110/wireless.json",
    "usr/bin/jh7110-diagnostics", "usr/bin/jh7110-oobe", "usr/lib/jh7110/oobe.py",
    "etc/NetworkManager/dispatcher.d/80-jh7110-wifi",
    "etc/udev/rules.d/80-jh7110-wifi.rules",
    "etc/systemd/system/jh7110-wifi-firmware.service",
)
MODULES = {
    "aic_load_fw": ["usb:vA69Cp8800d", "usb:vA69Cp8801d"],
    "aic8800_fdrv": ["usb:vA69Cp8801d", "usb:vA69Cp88DCd"],
    "aic_btusb": ["usb:vA69Cp88DCd"],
    "wlan_ecr6600u_usb": ["usb:v3452p6600d"],
    "aic8800D80_fdrv": ["sdio:c*vC8A1d0082"],
    "aic8800D80_bsp": ["sdio:c07v*d*"],
    "aic8800D80_btlpm": [],
}

DEFCONFIG = "arch/riscv/configs/starfive_visionfive2_defconfig"
BSP_OPTIONS = (
    'AIC_FW_PATH="/lib/firmware/aic8800_sdio"', "AIC8800_WLAN_SUPPORT=m",
    "AIC8800D80WLAN_SUPPORT=m", "USB_WIFI_ECR6600U=y", "DRM_IMG_ROGUE=y",
    "STARFIVE_INNO_HDMI=y", "DRM_VERISILICON=y",
)


def kernel_patches():
    # The kernel recipe owns the list of patches and their order.
    recipe = (ROOT / "scripts/build-kernel.sh").read_text().replace("\\\n", " ")
    return re.findall(r"^stage_kernel_patch +([A-Za-z0-9_./-]+) +([a-z0-9-]+[.]patch)$",
                      recipe, re.MULTILINE)


def validate(pins, lock):
    wireless = lock["wireless"]
    if hashlib.sha256(MANIFEST.read_bytes()).hexdigest() != wireless["manifest_sha256"]:
        raise ValueError("wireless manifest differs from sources.lock")
    rev = pins["linux_firmware"]
    if (not re.fullmatch("[0-9a-f]{40}", rev) or rev != wireless["linux_firmware_commit"]
            or pins["starfive_buildroot"] != lock["sources"]["starfive_buildroot"]["commit"]):
        raise ValueError("wireless source commit mismatch")
    if set(pins["groups"]) != BUILTIN | VENDOR:
        raise ValueError("unexpected wireless groups")
    targets = set()
    for key, group in pins["groups"].items():
        expected = "linux-firmware" if key in BUILTIN else "starfive"
        if group["source"] != expected or not group["files"] or not group["targets"]:
            raise ValueError(f"invalid group: {key}")
        for src, (size, sha), dst in WIFI["records"]({key: group}):
            if (not 0 < size < 8 * 1024**2 or not re.fullmatch("[a-f0-9]{64}", sha)
                    or not re.fullmatch(r"[A-Za-z0-9._/-]+", src) or ".." in Path(src).parts
                    or Path(src).is_absolute() or ".." in dst.parts or dst in targets
                    or not (dst.parent == Path("usr/share/doc/jh7110-wireless")
                            or Path("usr/lib/firmware") in dst.parents)):
                raise ValueError(f"bad wireless entry or duplicate: {dst}")
            targets.add(dst)
    sources = lock["kernel_preflight"]
    patches = kernel_patches()
    if (not patches or {DEFCONFIG, *(src for src, _ in patches)} != set(sources)
            or not re.fullmatch("[0-9a-f]{40}", lock["sources"]["starfive_linux_6_12"]["commit"])
            or any(not re.fullmatch("[a-f0-9]{64}", sha) for sha in sources.values())
            or any(not (ROOT / "scripts/lib" / patch).is_file() for _, patch in patches)):
        raise ValueError("missing kernel preflight file or patch")
    if set(lock["image_tests"]) != {"uboot", "display"}:
        raise ValueError("missing QEMU input lock")
    for pin in lock["image_tests"].values():
        if (not re.fullmatch(r"pool/main/[\w.+/-]+\.deb", pin["path"])
                or ".." in pin["path"] or not re.fullmatch("[a-f0-9]{64}", pin["sha256"])):
            raise ValueError("invalid QEMU input lock")


def inputs():
    lock = yaml.safe_load((ROOT / "sources.lock").read_text())
    pins = json.loads(MANIFEST.read_text())
    validate(pins, lock)
    return pins, lock


def cached(name, sha, mirrors, *, fetch, size=None):
    path = CACHE / sha
    limit = size or 8 * 1024**2
    if path.is_file() and not path.is_symlink() and path.stat().st_size <= limit:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == sha and (size is None or len(data) == size):
            return data
    if not fetch:
        raise ValueError(f"missing or damaged {name}. Run make prepare-inputs first")
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        dest = Path(tmp) / "input"
        for url in mirrors:
            try:
                encoded = url.endswith("?format=TEXT")
                WIFI["download"](url, dest, 2 * limit if encoded else limit)
                data = dest.read_bytes()
                if encoded:
                    data = base64.b64decode(data.strip(), validate=True)
                if hashlib.sha256(data).hexdigest() != sha or (size and len(data) != size):
                    raise ValueError(f"wrong SHA-256 or size for {name}")
                dest.write_bytes(data)
                dest.chmod(0o644)
                os.replace(dest, path)
                return data
            except (ValueError, subprocess.CalledProcessError) as exc:
                print(f"{name}: mirror failed ({exc})", file=sys.stderr)
    raise ValueError(f"no verified download for {name}")


def groups_for(pins, keys):
    return {k: g for k, g in pins["groups"].items() if k in keys}


def check_sdio(group, data):
    # The pinned BSP reads four patch-info pairs, an optional extension
    # count, then one ID/address pair per extension. A table and a patch
    # from different releases can both be valid but unusable together.
    directory = group["directory"] + "/"
    table = data[directory + "fw_patch_table_8800d80_u02.bin"]
    if (len(table) < 72 or not table.startswith(b"AICBT_PT_TAG\0")
            or not table[16:].startswith(b"AICBT_PINF_T\0")):
        raise ValueError("invalid SDIO firmware patch header")
    kind, pairs = struct.unpack_from("<II", table, 32)
    if kind != 0 or pairs < 4 or 40 + 8 * pairs > len(table):
        raise ValueError("invalid SDIO firmware patch info")
    count = struct.unpack_from("<I", table, 76)[0] if pairs > 4 else 0
    if count != max(0, pairs - 5):
        raise ValueError("wrong SDIO firmware extension count")
    for n in range(count):
        index = struct.unpack_from("<I", table, 80 + n * 8)[0]
        name = f"fw_patch_8800d80_u02_ext{index}.bin"
        if directory + name not in data:
            raise ValueError("missing SDIO firmware extension: " + name)


def firmware(pins, fetch):
    rev = pins["linux_firmware"]

    def get(entry):
        src, (size, sha), _ = entry
        urls = [f"https://kernel.googlesource.com/pub/scm/linux/kernel/git/firmware/linux-firmware/+/{rev}/{src}?format=TEXT",
                f"https://gitlab.com/kernel-firmware/linux-firmware/-/raw/{rev}/{src}",
                f"https://git.kernel.org/pub/scm/linux/kernel/git/firmware/linux-firmware.git/plain/{src}?id={rev}"]
        return src, cached(src, sha, urls, fetch=fetch, size=size)

    with ThreadPoolExecutor(max_workers=4) as workers:
        data = dict(workers.map(get, WIFI["records"](groups_for(pins, BUILTIN))))
    check_sdio(pins["groups"]["sdio-u02"], data)
    return data


def kernel_preflight(lock):
    rev = lock["sources"]["starfive_linux_6_12"]["commit"]
    base = "https://raw.githubusercontent.com/starfive-tech/linux/"
    with tempfile.TemporaryDirectory() as tmp:
        for path, sha in lock["kernel_preflight"].items():
            data = cached(path, sha, [f"{base}{rev}/{path}"], fetch=True)
            if path == DEFCONFIG:
                options = set(data.decode().splitlines())
                for option in BSP_OPTIONS:
                    if "CONFIG_" + option not in options:
                        raise ValueError(f"BSP defconfig missing {option}")
            else:
                (Path(tmp) / Path(path).name).write_bytes(data)
        for path, patch in kernel_patches():
            with (ROOT / "scripts/lib" / patch).open("rb") as stream:
                subprocess.run(["patch", "-t", "-N", "-F", "0", "-o", patch + ".out", Path(path).name],
                               stdin=stream, cwd=tmp, check=True)
    print("Verified Wi-Fi, HDMI and graphics defaults and BSP patch application.")


def mesa_metadata(archive, rev, mesa):
    prefix = f"buildroot-{rev}/package/mesa3d/"
    with tarfile.open(archive, "r:gz") as tar:
        entries = [m for m in tar if m.isfile() and m.name.startswith(prefix)]
        patches = [m for m in entries if m.name.endswith(".patch")]
        if len(patches) != mesa["patch_count"] or any(m.size == 0 for m in patches):
            raise ValueError("wrong Mesa patch set in Buildroot")
        member, = [m for m in entries if m.name == prefix + "mesa3d.hash"]
        with tar.extractfile(member) as f:
            name = "mesa-" + mesa["version"] + ".tar.xz"
            rows = [line.split() for line in f.read(65536).decode().splitlines()]
            if ["sha256", mesa["sha256"], name] not in rows:
                raise ValueError("Mesa source hash does not match Buildroot")


def vendor(pins, archive=None, mesa=None):
    needed = {src: spec for src, spec, _ in WIFI["records"](groups_for(pins, VENDOR))}
    rev = pins["starfive_buildroot"]
    with tempfile.TemporaryDirectory() as tmp:
        if archive is None:
            archive = Path(tmp) / "buildroot.tar.gz"
            WIFI["download"](WIFI["archive_url"](rev), archive, WIFI["MAX_ARCHIVE"])
        data = WIFI["read_vendor"](archive, rev, needed)
        check_sdio(pins["groups"]["sdio-h"], data)
        # Exercise all actual destinations, including the two USB DC paths,
        # in isolation. The downloaded files never enter the staging root.
        WIFI["install"](Path(tmp) / "probe", groups_for(pins, VENDOR), data)
        if mesa:
            mesa_metadata(archive, rev, mesa)
    print(f"Verified {len(needed)} device-only StarFive files. None staged.")


def test_tools(lock, fetch):
    for pin in lock["image_tests"].values():
        name = pin["path"]
        cached(name, pin["sha256"], ["https://deb.debian.org/debian/" + name,
               lock["debian"]["archive_snapshot"]["uri"] + name], fetch=fetch)


def check_installed(root, pins):
    WIFI["verify"](root, groups_for(pins, BUILTIN))
    for _, _, dest in WIFI["records"](groups_for(pins, VENDOR)):
        if (root / dest).exists() or (root / dest).is_symlink():
            raise ValueError(f"device-only file in public image: {dest}")
    for name in SUPPORT_FILES:
        target = root / name
        if (target.is_symlink() or target.read_bytes() != (OVERLAY / name).read_bytes()
                or target.stat().st_mode & 0o022
                or (os.access(OVERLAY / name, os.X_OK) and not os.access(target, os.X_OK))):
            raise ValueError(f"invalid installed Wi-Fi support file: {name}")


def check_modules(folder):
    aliases = (folder / "modules.alias").read_text().splitlines()
    files = {p.stem for p in (folder / "kernel/drivers").rglob("*.ko") if p.stat().st_size}
    for name, patterns in MODULES.items():
        if name not in files:
            raise ValueError(f"missing Wi-Fi driver {name}.ko")
        for prefix in patterns:
            if not any(line.startswith("alias " + prefix) and line.endswith(" " + name)
                       for line in aliases):
                raise ValueError(f"missing {name} alias for {prefix}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["validate", "prepare", "ensure", "install", "verify"])
    cli.add_argument("--ci", action="store_true", help="also verify the image test dependencies")
    cli.add_argument("--root", type=Path)
    cli.add_argument("--kernel")
    args = cli.parse_args()
    pins, lock = inputs()
    if args.action == "prepare":
        firmware(pins, fetch=True)
        vendor(pins, mesa=lock["pvr_mesa"])
        kernel_preflight(lock)
        if args.ci:
            test_tools(lock, fetch=True)
    elif args.action == "ensure":
        firmware(pins, fetch=True)
    elif args.action in ("install", "verify"):
        if not args.root or not args.root.is_dir() or args.root.resolve() == Path("/"):
            cli.error("a staging root is required")
        root = args.root.resolve()
        if args.action == "install":
            WIFI["install"](root, groups_for(pins, BUILTIN), firmware(pins, fetch=False))
        check_installed(root, pins)
        if args.kernel:
            check_modules(root / "usr/lib/modules" / args.kernel)
    print("Image inputs OK:", args.action)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        sys.exit(f"image inputs: {exc}")
