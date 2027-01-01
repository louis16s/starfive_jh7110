#!/usr/bin/env python3
"""Verify the exact set shipped in one universal build before upload or release."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import sys

DTBS = {"jh7110-milkv-mars.dtb", "jh7110-starfive-visionfive-2-v1.3b.dtb"}
BASE = "jh7110-desktop-universal-8g.img"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def verify(folder, release, image_format, *, root=Path("."), extracted=None):
    """Check manifest paths relative to root, optionally using hashes from extraction."""
    # Accept either the CI directory or the isolated local fast-build tree.
    if not re.fullmatch(r"build/(?:fast-[A-Za-z0-9]+/)?universal", str(folder)):
        raise ValueError("expected a universal build directory")
    root = root.resolve()
    local = root / folder
    manifest = folder / "build-manifest.txt"
    if (root / manifest).resolve() != root / manifest:
        raise ValueError("expected a local manifest")
    header, listing = (root / manifest).read_text(encoding="utf-8").split("\nartifacts:\n", 1)
    meta = {}
    for line in header.splitlines():
        if not line:
            continue
        key, value = line.split("=", 1)
        if key in meta:
            raise ValueError(f"duplicate manifest key: {key}")
        meta[key] = value
    expected = {"board": "universal", "supported_boards": "visionfive2 mars",
                "image_format": image_format, "target_arch": "riscv64"}
    if release:
        expected.update(build_type="release", image_format="xz", xz_preset="9e",
                        repository_patch_sha256="none")
    # A Mac receives only the artifacts in root. Always use the independent
    # source lock from the checkout containing this verifier.
    expected["source_lock_sha256"] = sha256(Path(__file__).resolve().parents[1] / "sources.lock")
    if os.environ.get("GITHUB_SHA"):
        expected["repository_commit"] = os.environ["GITHUB_SHA"]
    for key, value in expected.items():
        if meta.get(key) != value:
            raise ValueError(f"expected {key}={value}")
    if sorted(meta.get("kernel_dtbs", "").split()) != sorted(DTBS):
        raise ValueError("incorrect DTB list")
    kernel = meta.get("kernel_release", "")
    if not re.fullmatch(r"[0-9][0-9.+-]*-jh7110-universal", kernel):
        raise ValueError("expected one universal kernel release")
    image = folder / "image" / (BASE + (".xz" if image_format == "xz" else ""))
    checksum = image.with_name(image.name + ".sha256")
    required = {image, checksum, folder / "u-boot/u-boot.itb",
                folder / "u-boot/spl/u-boot-spl.bin.normal.out",
                folder / "opensbi/platform/generic/firmware/fw_dynamic.bin"}
    required.update(folder / "release" / name for name in DTBS)
    for pattern in ("jh7110-pvr-mesa", "jh7110-pvr-rogue", "linux-headers-" + kernel):
        package, = (local / "packages").glob(pattern + "_*_riscv64.deb")
        required.add(package.relative_to(root))

    # Compare the paths selected by the upload step too. A stale third DTB
    # or image must fail even if the stale file isn't in the manifest.
    if set((local / "release").glob("*.dtb")) != {root / p for p in required if p.suffix == ".dtb"}:
        raise ValueError("missing or unexpected board DTB")
    if set((local / "image").glob("*" + (".img.xz" if image_format == "xz" else ".img"))) != {root / image}:
        raise ValueError("expected a single universal disk")
    files = {}
    for line in listing.splitlines():
        digest, name = line.split("  ", 1)
        path = Path(name)
        if (not re.fullmatch(r"[A-Za-z0-9+/_.-]+", name) or name != str(path)
                or path not in required or path in files or ".." in path.parts):
            raise ValueError(f"unexpected or duplicate artifact: {name}")
        files[path] = digest
    if set(files) != required:
        raise ValueError("incomplete universal artifact manifest")
    if extracted is not None and set(extracted) != required | {manifest}:
        raise ValueError("unexpected extracted assets")
    for path, digest in files.items():
        item = root / path
        if (not item.is_file() or item.stat().st_size == 0 or item.resolve() != item or
                (extracted[path] if extracted is not None else sha256(item)) != digest):
            raise ValueError(f"missing or corrupt artifact: {path}")
    if (root / checksum).read_text().split() != [files[image], image.name]:
        raise ValueError("image checksum sidecar mismatch")
    if release and {p.relative_to(root) for p in local.rglob("*") if p.is_file()} != required | {manifest}:
        raise ValueError("unexpected downloaded assets")
    return sorted(required | {manifest})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--files", action="store_true", help="list the verified paths for upload")
    parser.add_argument("--release-files", action="store_true")
    parser.add_argument("--image-format", default="xz", choices=("xz", "raw"))
    args = parser.parse_args()
    files = verify(args.folder, args.release_files, args.image_format)
    if args.files or args.release_files:
        print(*files, sep="\n")
    else:
        print(f"Verified {len(files)} universal build files")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f"verify-universal: {exc}")
