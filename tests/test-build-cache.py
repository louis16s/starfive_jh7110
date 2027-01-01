#!/usr/bin/env python3
"""Exercise cache selection and write/restore on isolated board files."""
import copy
import io
import hashlib
import lzma
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tarfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = spec_from_file_location("cache", ROOT / "scripts/build-cache.py")
cache = module_from_spec(spec)
spec.loader.exec_module(cache)


mac_spec = spec_from_file_location("mac_build", ROOT / "scripts/mac-build.py")
mac = module_from_spec(mac_spec)
mac_spec.loader.exec_module(mac)


class MacBuild(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "export"
        self.file = self.root / "transfer.tar"
        self.base = "build/fast-123/mars"
        self.image = self.base + "/image/demo.img"
        image_data = b"sample disk"
        checksum = hashlib.sha256(image_data).hexdigest()
        self.entries = {
            self.image: image_data,
            self.image + ".sha256": (checksum + "  demo.img\n").encode(),
            self.base + "/u-boot/u-boot.img": b"u-boot",
            self.base + "/u-boot/u-boot-dtb.img": b"u-boot with DTB",
        }

    def pack(self, members):
        with tarfile.open(self.file, "w") as archive:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                if data is None:
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/tmp"
                    archive.addfile(info)
                else:
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))

    def manifest(self):
        lines = ["board=mars", "image_format=raw", "artifacts:"]
        for name, data in self.entries.items():
            lines.append(hashlib.sha256(data).hexdigest() + "  " + name)
        self.entries[self.base + "/build-manifest.txt"] = "\n".join(lines).encode()

    def test_receive_verified_image_and_checksum(self):
        self.manifest()
        self.pack(self.entries)
        path = mac.receive(self.file, self.out, "mars", "fast")
        self.assertEqual(path, Path(self.base))
        self.assertEqual((self.out / self.image).read_bytes(), b"sample disk")

    def test_corrupted_return_is_not_published(self):
        self.manifest()
        self.entries[self.image] = b"corrupt"
        self.pack(self.entries)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            mac.receive(self.file, self.out, "mars", "fast")

    def test_reject_mismatched_checksum_sidecar(self):
        self.entries[self.image + ".sha256"] = b"invalid  demo.img\n"
        self.manifest()
        self.pack(self.entries)
        with self.assertRaisesRegex(ValueError, "checksum"):
            mac.receive(self.file, self.out, "mars", "fast")

    def test_reject_raw_image_for_xz_request(self):
        self.manifest()
        self.pack(self.entries)
        with self.assertRaisesRegex(ValueError, "image format"):
            mac.receive(self.file, self.out, "mars", "fast", "xz")

    def test_reject_second_flashable_image(self):
        self.entries[self.base + "/image/other.img"] = b"extra disk"
        self.manifest()
        self.pack(self.entries)
        with self.assertRaisesRegex(ValueError, "one flashable"):
            mac.receive(self.file, self.out, "mars", "fast")

    def test_compressed_image_with_uncompressed_uboot_files(self):
        compressed = self.image + ".xz"
        self.entries[compressed] = self.entries.pop(self.image)
        self.entries[compressed + ".sha256"] = self.entries.pop(self.image + ".sha256").replace(
            b"demo.img", b"demo.img.xz")
        self.manifest()
        name = self.base + "/build-manifest.txt"
        self.entries[name] = self.entries[name].replace(b"image_format=raw", b"image_format=xz")
        self.pack(self.entries)
        result = mac.receive(self.file, self.out, "mars", "fast", "xz")
        self.assertEqual(result, Path(self.base))

    def test_reject_other_board_in_manifest(self):
        self.manifest()
        name = self.base + "/build-manifest.txt"
        self.entries[name] = self.entries[name].replace(b"board=mars", b"board=visionfive2")
        self.pack(self.entries)
        with self.assertRaisesRegex(ValueError, "board"):
            mac.receive(self.file, self.out, "mars", "fast")

    def test_reject_links_and_wrong_board(self):
        for name, data in [(self.image, None), ("build/fast-123/visionfive2/test", b"test"),
                           (self.base + "/../../file", b"test"), ("/tmp/test", b"test")]:
            self.pack({name: data})
            with self.assertRaises(ValueError):
                mac.receive(self.file, self.out, "mars", "fast")
        self.assertFalse(self.out.exists())

    def test_preview_only_returns_selected_board(self):
        previews = {f"build/previews/mars/{name}-{size}.png": b"\x89PNG\r\n\x1a\n"
                    for name in mac.PREVIEW_PAGES for size in mac.SIZES}
        self.pack(previews)
        with self.assertRaises(ValueError):
            mac.receive(self.file, self.out, "visionfive2", "preview")
        path = mac.receive(self.file, self.out, "mars", "preview")
        self.assertEqual(path, Path("build/previews/mars"))

    def test_truncated_previews_are_not_published(self):
        self.pack({"build/previews/mars/user-800x480.png": b"\x89PNG\r\n\x1a\n"})
        with self.assertRaisesRegex(ValueError, "incomplete"):
            mac.receive(self.file, self.out, "mars", "preview")

    def test_startup_timeout_keeps_console(self):
        tmp = self.root / "vm"
        tmp.mkdir()
        (self.root / "edk2-arm-vars.fd").touch()
        (tmp / "console.log").write_text("waiting for cloud-init\n")
        with patch.object(mac, "CACHE", self.root), patch.object(mac, "STARTUP_SECONDS", 0), \
                patch.object(mac.subprocess, "Popen") as launch:
            vm = launch.return_value.__enter__.return_value
            vm.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "startup timed out"):
                mac.boot(tmp, self.root, "preview")
            vm.terminate.assert_called_once()
        self.assertIn("cloud-init", (self.root / "last-failure.log").read_text())

    def test_request_is_limited_to_build_options(self):
        with patch.object(mac, "CACHE", self.root), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mac.request("mars", "fast"), ["mars", "fast", "xz", "4", "1", "release", "0"])
            with patch.dict(os.environ, {"XZ_PRESET": "9e"}):
                self.assertEqual(mac.request("mars", "fast")[3:5], ["1", "9e"])
            (self.root / "proxy-port").write_text("10808\n")
            self.assertEqual(mac.request("mars", "fast")[-1], "10808")
            os.environ["JH7110_PROXY_PORT"] = "0"
            self.assertEqual(mac.request("mars", "fast")[-1], "0")
            for key, value in (("XZ_THREADS", "0"), ("XZ_PRESET", "10"), ("BUILD_TYPE", "prod"),
                               ("IMAGE_FORMAT", "gz"), ("JH7110_PROXY_PORT", "99999")):
                with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                    mac.request("mars", "fast")


class WorkflowCache(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        job = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text())["jobs"]["build"]
        cls.steps = {s["name"]: s for s in job["steps"]}

    def test_newest_generation_precedes_legacy_keys_and_repairs_get_a_fresh_key(self):
        for restore_name, save_name, output, result in (
                ("Restore private PowerVR Mesa", "Save private PowerVR Mesa", "mesa", "gpu"),
                ("Restore Debian base", "Save clean Debian base", "base", "rootfs"),
                ("Restore board binaries", "Save board binaries", "bsp", "verify")):
            restore = self.steps[restore_name]
            save = self.steps[save_name]
            prefix = "ubuntu-24.04-${{ steps.keys.outputs." + output + " }}"
            self.assertEqual(restore["with"]["restore-keys"].splitlines(),
                             [prefix + "-run-", prefix])
            self.assertEqual(restore["with"]["key"],
                             prefix + "-run-${{ github.run_id }}-${{ github.run_attempt }}")
            self.assertEqual(save["with"]["key"],
                             "${{ steps." + restore["id"] + ".outputs.cache-primary-key }}")
            self.assertEqual(save["with"]["path"], restore["with"]["path"])
            self.assertIn("steps." + result + ".outputs.reuse != 'true'", save["if"])
            self.assertIn("env.FAST == '1'", save["if"])
            self.assertNotIn("cache-hit", save["if"])

    def test_debian_cache_replacement_is_detected_even_after_a_remote_hit(self):
        step = self.steps["Build Debian Trixie rootfs"]
        self.assertEqual(step["id"], "rootfs")
        # The bootstrap moves a bad entry aside before installing a fresh directory.
        simulate = r'''
            sudo() {
                case $SCENARIO in
                    cold) mkdir -p "$BASE_DIR" ;;
                    damaged) mv "$BASE_DIR" "$BASE_DIR.invalid"; mkdir "$BASE_DIR" ;;
                    failure) return 17 ;;
                esac
            }
        '''
        for scenario in ("cold", "valid", "damaged", "failure", "full"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp) / "base"
                if scenario in ("valid", "damaged", "failure"):
                    base.mkdir()
                output = Path(tmp) / "outputs"
                output.touch()
                status = subprocess.run(["bash", "-euc", simulate + step["run"]], cwd=tmp,
                                        env=dict(os.environ, BASE_DIR=str(base), BOARD="mars",
                                                 FAST="0" if scenario == "full" else "1",
                                                 GITHUB_OUTPUT=str(output), SCENARIO=scenario),
                                        capture_output=True, text=True)
                self.assertEqual(status.returncode, 17 if scenario == "failure" else 0, status.stderr)
                if scenario in ("failure", "full"):
                    self.assertEqual(output.read_text(), "")
                else:
                    self.assertEqual(output.read_text().strip(),
                                     "reuse=true" if scenario == "valid" else "reuse=false")

    def test_bsp_reuse_depends_on_local_validation(self):
        step = self.steps["Check cached kernel, DTB, OpenSBI and U-Boot"]
        self.assertEqual(step["id"], "verify")
        for fast, code, reuse in (("1", 0, "true"), ("1", 1, "false"), ("0", 0, "false")):
            with self.subTest(fast=fast, code=code), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "outputs"
                subprocess.run(["bash", "-euc", 'python3() { return "$RESULT"; }\n' + step["run"]],
                               env=dict(os.environ, FAST=fast, RESULT=str(code), BOARD="mars",
                                        GITHUB_OUTPUT=str(out)), check=True, cwd=tmp)
                self.assertEqual(out.read_text().strip(), "reuse=" + reuse)


class Cache(unittest.TestCase):
    def setUp(self):
        # A simulated hit or failure must not look like the real build's log.
        for stream in ("sys.stdout", "sys.stderr"):
            capture = patch(stream, new_callable=io.StringIO)
            capture.start()
            self.addCleanup(capture.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.build = self.root / "build"
        self.folder = self.root / "cache/bsp-mars-key"
        self.target = self.root / "another"
        self.dtb = cache.profile("mars")[0]

    def populate(self):
        items = cache.REQUIRED + [
            "kernel/arch/riscv/boot/dts/starfive/" + self.dtb,
            "packages/linux-image-6.12_1_riscv64.deb",
            "packages/linux-headers-6.12_1_riscv64.deb",
            "u-boot/spl/u-boot-spl.bin",
        ]
        for name in items + ["packages/jh7110-pvr-rogue.deb", "rootfs/etc/hostname", "kernel/vmlinux"]:
            dest = self.build / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(name)
        return sorted(items)

    def test_universal_cache_cannot_reuse_just_one_board(self):
        self.populate()
        names = cache.profile("universal")[0]
        expected = {cache.profile(b)[0] for b in ("visionfive2", "mars")}
        self.assertEqual(set(names.split()), expected)
        with self.assertRaisesRegex(ValueError, "missing or invalid"):
            cache.save_bsp(self.folder, self.build, names)
        other = "kernel/arch/riscv/boot/dts/starfive/" + (expected - {self.dtb}).pop()
        (self.build / other).write_bytes(b"first")
        cache.save_bsp(self.folder, self.build, names)
        self.assertFalse(cache.restore_bsp(self.folder, self.target, self.dtb))
        self.assertTrue(cache.restore_bsp(self.folder, self.target, names))
        self.assertEqual((self.target / other).read_bytes(), b"first")
        (self.folder / other).write_bytes(b"changed")
        self.assertFalse(cache.restore_bsp(self.folder, self.root / "failure", names))

    def test_reuses_deliverables_only(self):
        items = self.populate()
        cache.save_bsp(self.folder, self.build, self.dtb)
        stamp = self.folder.stat().st_ino
        cache.save_bsp(self.folder, self.build, self.dtb)
        self.assertEqual(stamp, self.folder.stat().st_ino)
        self.assertTrue(cache.restore_bsp(self.folder, self.target, self.dtb))
        files = sorted(str(p.relative_to(self.target)) for p in self.target.rglob("*") if p.is_file())
        self.assertEqual(files, items)
        for name in items:
            self.assertEqual((self.target / name).read_text(), name)
        with self.assertRaises(ValueError):
            cache.restore_bsp(self.folder, self.target, self.dtb)

    def test_invalid_cache_is_rebuilt_and_previous_contents_kept(self):
        self.populate()
        cache.save_bsp(self.folder, self.build, self.dtb)
        (self.folder / cache.REQUIRED[0]).write_text("damaged")
        self.assertFalse(cache.restore_bsp(self.folder, self.target, self.dtb))
        self.assertFalse(self.target.exists())
        cache.save_bsp(self.folder, self.build, self.dtb)
        self.assertTrue(cache.restore_bsp(self.folder, self.target, self.dtb))
        backup, = self.folder.parent.glob("*.invalid-*/original")
        self.assertEqual((backup / cache.REQUIRED[0]).read_text(), "damaged")

    def test_mismatched_board_or_modified_manifest_is_a_miss(self):
        self.populate()
        cache.save_bsp(self.folder, self.build, self.dtb)
        self.assertFalse(cache.restore_bsp(self.folder, self.target, cache.profile("visionfive2")[0]))
        manifest = self.folder / "manifest.json"
        saved = json.loads(manifest.read_text())
        saved["files"]["../unrelated"] = "wrong"
        manifest.write_text(json.dumps(saved))
        self.assertFalse(cache.restore_bsp(self.folder, self.target, self.dtb))
        self.assertFalse(self.target.exists())

    def test_duplicate_or_missing_image_is_refused(self):
        self.populate()
        package = self.build / "packages/linux-image-6.12_1_riscv64.deb"
        extra = self.build / "packages/linux-image-6.11_1_riscv64.deb"
        shutil.copy2(package, extra)
        with self.assertRaises(ValueError):
            cache.save_bsp(self.folder, self.build, self.dtb)
        package.unlink()
        extra.unlink()
        with self.assertRaises(ValueError):
            cache.save_bsp(self.folder, self.build, self.dtb)
        self.assertFalse(self.folder.exists())

    def test_cache_and_output_links_are_refused(self):
        self.populate()
        cache.save_bsp(self.folder, self.build, self.dtb)
        self.target.mkdir()
        (self.target / "kernel").symlink_to(self.build / "kernel", target_is_directory=True)
        with self.assertRaises(ValueError):
            cache.restore_bsp(self.folder, self.target, self.dtb)
        file = self.folder / cache.REQUIRED[0]
        file.unlink()
        file.symlink_to(self.build / cache.REQUIRED[0])
        self.assertFalse(cache.restore_bsp(self.folder, self.target, self.dtb))

    def test_mount_guard_handles_spaces_nested_mounts_and_command_errors(self):
        root = self.root / "directory with spaces"
        root.mkdir()
        stub = self.root / "findmnt"
        stub.write_text('#!/bin/sh\nprintf "%s" "$MOUNTS"\nexit "$RESULT"\n')
        stub.chmod(0o755)
        for item, status, safe in ((str(root), 0, False), (str(root / "dev"), 0, False),
                                   (str(root) + "-other", 0, True), ("/", 0, True), ("/", 1, False)):
            env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                       MOUNTS=json.dumps({"filesystems": [{"target": item}]}), RESULT=str(status))
            result = subprocess.run(["bash", "-o", "pipefail", "-c",
                                     'source scripts/lib/bootstrap.sh; check_no_mounts "$1"',
                                     "check", str(root)], cwd=ROOT, env=env, capture_output=True)
            self.assertEqual(result.returncode == 0, safe, item)

    def test_raw_and_compressed_output_have_distinct_checksums(self):
        if not (shutil.which("sha256sum") and shutil.which("xz")):
            self.skipTest("requires xz and sha256sum")
        for name in ("board", "configs"):
            shutil.copytree(ROOT / name, self.root / name)
        script = self.root / "scripts/compress-image.sh"
        script.parent.mkdir()
        shutil.copy2(ROOT / "scripts/compress-image.sh", script)
        images = self.root / "build/fast-qa/mars/image"
        images.mkdir(parents=True)
        raw = images / "jh7110-desktop-mars-8g.img"
        data = b"board image" * 256
        raw.write_bytes(data)

        def package(fmt, **options):
            env = dict(os.environ, JH7110_BUILD_ID="fast-qa", IMAGE_FORMAT=fmt,
                       XZ_THREADS="1", XZ_PRESET="1")
            return subprocess.run(["bash", str(script), "mars"], env={**env, **options},
                                  capture_output=True, text=True)

        self.assertNotEqual(package("invalid").returncode, 0)
        self.assertNotEqual(package("xz", XZ_PRESET="10").returncode, 0)
        self.assertNotEqual(package("xz", XZ_THREADS="0").returncode, 0)
        xz = Path(str(raw) + ".xz")
        for fmt, image in (("raw", raw), ("xz", xz)):
            run = package(fmt)
            self.assertEqual(run.returncode, 0, run.stderr)
            check = Path(str(image) + ".sha256")
            self.assertEqual(check.read_text(),
                             f"{hashlib.sha256(image.read_bytes()).hexdigest()}  {image.name}\n")
            self.assertEqual(check.stat().st_mode & 0o777, 0o644)
            self.assertNotEqual(package(fmt).returncode, 0)
            if fmt == "raw":
                self.assertFalse(xz.exists())
        self.assertEqual(lzma.decompress(xz.read_bytes()), data)
        self.assertEqual(raw.read_bytes(), data)
        self.assertFalse(list(images.glob(".checksum-*")))

    def test_input_scope(self):
        lock = yaml.safe_load((ROOT / "sources.lock").read_text())
        mars, vf2 = cache.profile("mars"), cache.profile("visionfive2")
        universal = cache.profile("universal")
        for name in ("configs", "board", "dts"):
            shutil.copytree(ROOT / name, self.root / name)
        for name in cache.BSP_FILES + cache.BASE_FILES + cache.MESA_FILES:
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, dest)
        def keys(values=mars, inputs=lock):
            return cache.keys("mars", values, inputs)
        with patch.object(cache, "ROOT", self.root), \
                patch.dict(os.environ, BSP_SOURCE_DATE_EPOCH="1"), \
                patch.object(cache, "packages", return_value=["tool=1"]), \
                patch.object(subprocess, "check_output", return_value="compiler 1"):
            first = keys()
            second = cache.keys("visionfive2", vf2, lock)
            self.assertEqual(first["base"], second["base"])
            self.assertEqual(first["mesa"], second["mesa"])
            self.assertNotEqual(first["bsp"], second["bsp"])
            shared = cache.keys("universal", universal, lock)
            for target in (first, second):
                self.assertEqual(shared["base"], target["base"])
                self.assertEqual(shared["mesa"], target["mesa"])
                self.assertNotEqual(shared["bsp"], target["bsp"])
            for name in ("dts/mars/desktop.dts", "configs/visionfive2.conf",
                         "configs/mars.conf", "configs/jh7110.conf"):
                path = self.root / name
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                self.assertNotEqual(cache.keys("universal", universal, lock)["bsp"], shared["bsp"])
                path.write_bytes(original)
            # Neither an overlay edit nor the per-run folder moves these keys.
            overlay = self.root / "rootfs/overlay"
            overlay.mkdir()
            (overlay / "desktop").write_text("updated")
            run = list(mars)
            run[4] = "build/fast-2"
            self.assertEqual(keys(run), first)
            (self.root / "packages/gpu/egl-check.c").write_text("new probe")
            self.assertNotEqual(keys()["mesa"], first["mesa"])
            self.assertEqual(keys()["bsp"], first["bsp"])
            self.assertEqual(keys()["base"], first["base"])
            run[5] = "2.0.0"
            self.assertNotEqual(keys(run)["bsp"], first["bsp"])
            updated = copy.deepcopy(lock)
            updated["sources"][mars[1]]["commit"] = "tag"
            self.assertNotEqual(keys(inputs=updated)["bsp"], first["bsp"])
            self.assertEqual(keys(inputs=updated)["base"], first["base"])
            (self.root / "rootfs/packages/desktop.list").write_text("xfce4\n")
            self.assertNotEqual(keys()["base"], first["base"])
            self.assertEqual(keys()["bsp"], first["bsp"])
            (self.root / "scripts/lib/pvr-platform.patch").write_text("new patch")
            self.assertNotEqual(keys()["bsp"], first["bsp"])
            run[-2] = "wrong-suite"
            with self.assertRaises(ValueError):
                keys(run)


if __name__ == "__main__":
    unittest.main()
