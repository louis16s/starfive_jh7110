#!/usr/bin/env python3
"""Build in Debian on Apple Silicon without host sudo, shared mounts or SSH."""
import argparse
import fcntl
import hashlib
from pathlib import Path, PurePosixPath
import os
import platform
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "cache/macos-arm64-v1"
BUILD = ROOT / "build"
# Pin the boot disk too. No mutable "latest" URL or changing a working guest.
BASE = "debian-13-genericcloud-arm64-20261217-2695.qcow2"
URL = "https://cloud.debian.org/images/cloud/trixie/20261217-2695/" + BASE
SHA256 = "8027754de5a5838fbc511e142a4f9727e9477e77e61c531e52e29d6276c34ea9"
BOARD = ("universal", "mars", "visionfive2")
PREVIEW_PAGES = ("welcome", "network", "hostname", "user", "mismatch", "confirmed",
                 "region", "ssh", "updates", "hardware", "confirm", "retry", "finish",
                 "board-zh_CN", "board-en_US")
SIZES = ("800x480", "1024x600", "1366x768")
STARTUP_SECONDS = 300
CLOUD = """#cloud-config
users: []
ssh_pwauth: false
ssh:
  emit_keys_to_console: false
apt:
  preserve_sources_list: true
runcmd:
  - [bash, -c, "mount -o ro /dev/disk/by-label/cidata /mnt && bash /mnt/guest.sh"]
power_state:
  mode: poweroff
  delay: now
  timeout: 10
"""
DIFF = ["git", "diff", "--no-ext-diff", "--no-textconv", "--full-index", "--binary",
        "--no-renames", "HEAD", "--"]


def run(*args, **options):
    subprocess.run(args, check=True, **options)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(2**20), b""):
            h.update(block)
    return h.hexdigest()


def request(board, target):
    port_file = CACHE / "proxy-port"
    port = os.getenv("JH7110_PROXY_PORT")
    if port is None:
        port = port_file.read_text().strip() if port_file.exists() else "0"
    preset = os.getenv("XZ_PRESET", "1")
    threads = os.getenv("XZ_THREADS", "1" if preset == "9e" else "4")
    if board == "universal" and target == "preview":
        raise ValueError("make preview renders a separate preview for each board")
    fields = [board, target, os.getenv("IMAGE_FORMAT", "xz"), threads,
              preset, os.getenv("BUILD_TYPE", "release"), port]
    rules = ["|".join(BOARD), "preview|fast", "xz|raw", "[1-9][0-9]?", "[0-9]|9e",
             "debug|release", "[0-9]{1,5}"]
    if not all(re.fullmatch(rule, value) for rule, value in zip(rules, fields)) or int(port) > 65535:
        raise ValueError("invalid board, target, image format, XZ settings, build type or proxy port")
    fields[-1] = str(int(port))
    return fields


def prepare_disk(disk, port, tmp):
    if disk.is_file():
        return
    local = tmp / BASE
    proxy = ["--proxy", f"http://127.0.0.1:{port}"] if int(port) else []
    print("Preparing Debian 13 for the first build", flush=True)
    run("curl", "-fL", "--retry", "3", "--max-time", "1200", *proxy, "-o", local, URL)
    if digest(local) != SHA256:
        raise ValueError("Debian cloud image SHA-256 mismatch")
    run("qemu-img", "resize", "-q", "-f", "qcow2", local, "50G")
    (CACHE / "ready").unlink(missing_ok=True)
    local.rename(disk)


def make_seed(tmp, fields):
    # Include staged and unstaged changes in one patch. No .git/config, shell
    # environment, credentials, ignored working directories or untracked files.
    run("git", "bundle", "create", tmp / "repo.bundle", "HEAD", cwd=ROOT)
    with (tmp / "work.patch").open("wb") as patch:
        run(*DIFF, cwd=ROOT, stdout=patch)
    (tmp / "request").write_text(" ".join(fields) + "\n")
    (tmp / "user-data").write_text(CLOUD)
    (tmp / "meta-data").write_text(f"instance-id: {uuid.uuid4()}\nlocal-hostname: jh7110-builder\n")
    shutil.copyfile(ROOT / "scripts/lib/mac-guest.sh", tmp / "guest.sh")
    shutil.copyfile(ROOT / "scripts/lib/bootstrap.sh", tmp / "bootstrap.sh")
    # The seed is private on the host (umask 077), but the unprivileged
    # Linux build user must be able to read the bundle and patch on it.
    run("mkisofs", "-quiet", "-V", "cidata", "-r", "-J", "-o", "seed.iso",
        "meta-data", "user-data", "guest.sh", "bootstrap.sh", "request", "repo.bundle",
        "work.patch", cwd=tmp)


def boot(tmp, firmware, target):
    shutil.copyfile(firmware / "edk2-arm-vars.fd", tmp / "vars.fd")
    # The EFI files and QEMU drive names are relative so paths with spaces and
    # commas work. The only way back to the host is a file on a virtio port.
    (tmp / "code.fd").symlink_to(firmware / "edk2-aarch64-code.fd")
    # Even preview needs the network once to bootstrap a fresh guest.
    network = "user,id=net0" + (",restrict=on" if target == "preview" and
                                (CACHE / "ready").is_file() else "")
    args = ["qemu-system-aarch64", "-machine", "virt,accel=hvf", "-cpu", "host",
            "-smp", str(min(6, os.cpu_count() or 2)), "-m", "6144", "-display", "none",
            "-serial", "file:console.log", "-monitor", "none", "-no-reboot",
            "-drive", "if=pflash,format=raw,readonly=on,file=code.fd",
            "-drive", "if=pflash,format=raw,file=vars.fd",
            "-drive", "if=virtio,file=../builder.qcow2,format=qcow2,discard=unmap",
            "-drive", "if=virtio,format=raw,file=seed.iso,readonly=on",
            "-netdev", network, "-device", "virtio-net-pci,netdev=net0",
            "-device", "virtio-rng-pci", "-device", "virtio-serial-pci",
            "-chardev", "file,id=out,path=export.tar",
            "-device", "virtserialport,chardev=out,name=jh7110.output"]
    logfile = tmp / "console.log"
    logfile.touch()
    done = started = False
    startup_limit = time.monotonic() + STARTUP_SECONDS
    pending = b""
    with logfile.open("rb") as log, subprocess.Popen(args, cwd=tmp) as vm:
        try:
            while True:
                stopped = vm.poll() is not None
                # A serial write can be split across successive polls.
                *lines, pending = (pending + log.read()).split(b"\n")
                for raw in lines:
                    text = raw.decode(errors="replace").strip()
                    if "JH7110 " in text:
                        line = text.split("JH7110 ", 1)[1]
                        started = started or line == "Debian ready"
                        done = done or line == "OK"
                        print(line, flush=True)
                if stopped:
                    break
                # Limit only the wait for cloud-init to start our script.
                # Slow package downloads and kernel builds can take hours.
                if not started and time.monotonic() >= startup_limit:
                    shutil.copyfile(logfile, CACHE / "last-failure.log")
                    raise RuntimeError(f"Debian startup timed out. See {CACHE / 'last-failure.log'}")
                time.sleep(0.4)
        except BaseException:
            vm.terminate()
            raise
    if vm.returncode or not done:
        shutil.copyfile(logfile, CACHE / "last-failure.log")
        raise RuntimeError(f"Debian build failed. See {CACHE / 'last-failure.log'}")


def receive(archive, output, board, target, image_format="raw"):
    # Treat the guest as a different machine. Extract regular deliverables into
    # a new directory, never links, absolute paths or parent components.
    found = {}
    with tarfile.open(archive, "r:") as tar:
        for member in tar:
            path = PurePosixPath(member.name)
            if not member.isfile() or ".." in path.parts or path in found:
                raise ValueError("unexpected guest archive item")
            if target == "preview":
                if path.parent != PurePosixPath("build/previews", board) or path.suffix != ".png":
                    raise ValueError("unexpected preview path")
            elif not re.fullmatch(r"build/fast-[a-zA-Z0-9]+/" + board + r"/.+", str(path)):
                raise ValueError("unexpected image path")
            dest = output / path
            dest.parent.mkdir(exist_ok=True, parents=True)
            h = hashlib.sha256()
            with tar.extractfile(member) as stream, dest.open("xb") as out:
                for block in iter(lambda: stream.read(2**20), b""):
                    out.write(block)
                    h.update(block)
            found[path] = h.hexdigest()
    if not found:
        raise ValueError("empty build output")
    if target == "preview":
        expected = {f"{page}-{size}.png" for page in PREVIEW_PAGES for size in SIZES}
        if {p.name for p in found} != expected:
            raise ValueError("incomplete or unexpected preview set")
        for path in found:
            with (output / path).open("rb") as f:
                if f.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise ValueError("invalid preview data")
        return Path("build/previews") / board
    manifest, = [p for p in found if p.name == "build-manifest.txt"]
    if board == "universal":
        # Apply the same artifact contract as CI, reusing the hashes computed
        # while extracting so the host never has to hash a large disk twice.
        verify = runpy.run_path(str(ROOT / "scripts/verify-universal.py"))["verify"]
        verify(Path(manifest.parent), False, image_format, root=output, extracted=found)
        return Path(manifest.parent)
    header, listing = (output / manifest).read_text().split("\nartifacts:\n", 1)
    if (len(manifest.parts) != 4 or f"board={board}" not in header.splitlines()
            or f"image_format={image_format}" not in header.splitlines()):
        raise ValueError("manifest does not match the requested board and image format")
    hashes = {}
    for line in listing.splitlines():
        sha, name = line.split("  ", 1)
        if PurePosixPath(name) in hashes:
            raise ValueError("duplicate path in build manifest")
        hashes[PurePosixPath(name)] = sha
    del found[manifest]
    if found != hashes or any(manifest.parent not in p.parents for p in found):
        raise ValueError("SHA-256 verification of exported files failed")
    # U-Boot also produces .img files. The only flashable disk lives in image/.
    images = [p for p in found if p.parent == manifest.parent / "image"
              and p.name.endswith((".img", ".img.xz"))]
    if len(images) != 1:
        raise ValueError("expected one flashable disk image")
    image = images[0]
    extension = ".img" if image_format == "raw" else ".img.xz"
    if not image.name.endswith(extension):
        raise ValueError("unexpected image filename or format")
    checksum = output / (str(image) + ".sha256")
    if checksum.read_text().split() != [found[image], image.name]:
        raise ValueError("image checksum file does not match exported image")
    return Path(manifest.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=BOARD)
    parser.add_argument("target", choices=("fast", "preview"))
    args = parser.parse_args()
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise ValueError("use Linux or an Apple Silicon Mac")
    for tool in ("qemu-system-aarch64", "qemu-img", "mkisofs"):
        if not shutil.which(tool):
            raise ValueError("install the host tools with brew install qemu cdrtools")
    firmware = Path(shutil.which("qemu-system-aarch64")).resolve().parents[1] / "share/qemu"
    fields = request(args.board, args.target)
    os.umask(0o077)
    CACHE.mkdir(parents=True, exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    with (CACHE / "lock").open("a") as lock, tempfile.TemporaryDirectory(dir=CACHE) as name:
        fcntl.flock(lock, fcntl.LOCK_EX)
        tmp = Path(name)
        make_seed(tmp, fields)
        prepare_disk(CACHE / "builder.qcow2", fields[-1], tmp)
        print(f"Booting Debian for {args.board}", flush=True)
        boot(tmp, firmware, args.target)
        try:
            path = receive(tmp / "export.tar", tmp / "out", args.board, args.target, fields[2])
        except (OSError, ValueError, tarfile.TarError) as exc:
            error_log = CACHE / "last-failure.log"
            shutil.copyfile(tmp / "console.log", error_log)
            with error_log.open("a") as log:
                print(f"Host verification failed: {exc}", file=log)
            raise RuntimeError(f"Host verification failed: {exc}. See {error_log}") from exc
        (CACHE / "ready").touch()
        dest = ROOT / path
        src = tmp / "out" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if args.target == "preview":
            dest.mkdir(exist_ok=True)
            for png in src.glob("*.png"):
                png.replace(dest / png.name)
        else:
            if dest.exists():
                raise ValueError(f"output exists: {dest}")
            src.rename(dest)
        print(f"Verified {path}/")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError, ValueError, tarfile.TarError) as exc:
        sys.exit(str(exc))
