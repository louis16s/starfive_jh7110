#!/usr/bin/env python3
"""Offline failure cases for image acceptance and workflow ordering."""
import io
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import zlib

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import image_checks as image
import image_gpt as gpt
import image_qemu as qemu

verifier = runpy.run_path(str(ROOT / "scripts/verify-image.py"))


def gpt_fixture():
    disk = bytearray(1024 * 1024)
    disk[510:512] = b"\x55\xaa"
    disk[450] = 0xee
    end = len(disk) // 512 - 1
    parts = bytearray(128 * 128)
    for index, kind, start, last in ((0, gpt.ESP, 64, 99), (1, gpt.LINUX, 100, 2000)):
        struct.pack_into("<16s16sQQ", parts, index * 128, uuid.UUID(kind).bytes_le,
                         bytes([index + 1]) * 16, start, last)
    for lba, other, toc in ((1, end, 2), (end, 1, end - 32)):
        header = bytearray(struct.pack("<8sIIIIQQQQ16sQIII", b"EFI PART", 65536, 92, 0, 0,
                                      lba, other, 34, end - 33, b"A" * 16, toc, 128, 128,
                                      zlib.crc32(parts)))
        struct.pack_into("<I", header, 16, zlib.crc32(header))
        disk[lba * 512:lba * 512 + 92] = header
        disk[toc * 512:toc * 512 + len(parts)] = parts
    return disk


class ImageChecks(unittest.TestCase):
    def test_both_gpt_headers_and_tables_must_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "disk"
            disk = gpt_fixture()
            file.write_bytes(disk)
            self.assertEqual(image.partitions(file)[0][:2], (64 * 512, 36 * 512))
            self.assertEqual(gpt.partitions(file, len(disk)), image.partitions(file))
            with self.assertRaisesRegex(ValueError, "GPT"):
                gpt.partitions(file, len(disk) * 2)
            for offset in (450, 510, 512, 592, 1024, -512, -501, -16640):
                broken = disk.copy()
                broken[offset] ^= 1
                file.write_bytes(broken)
                with self.assertRaisesRegex(ValueError, "GPT|MBR"):
                    image.partitions(file)

    def test_spl_checks_header_and_payload(self):
        spl = bytearray(1024) + b"body"
        struct.pack_into("<III", spl, 0x288, 4, 1024, zlib.crc32(b"body"))
        image.verify_spl(spl)
        for offset in (0x288, 0x28c, 0x290, -1):
            bad = spl.copy()
            bad[offset] ^= 1
            with self.assertRaisesRegex(ValueError, "SPL"):
                image.verify_spl(bad)

    def test_real_menu_must_match_every_boot_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            menu = subprocess.check_output(["bash", "-ec", """
                source board/universal/profile.conf
                source scripts/lib/boot-config.sh
                boot_mount=$1 kernel_dir=$1 kernel_release=test root_guid=1234
                template=board/universal/extlinux.conf.in
                mkdir -p "$1/arch/riscv/boot/dts/starfive"
                for name in "${KERNEL_DTBS[@]}"; do
                    echo dtb > "$1/arch/riscv/boot/dts/starfive/$name"
                done
                write_universal_menu
            """, "test", tmp], cwd=ROOT, text=True)
        command = image.verify_menu(menu, "test", "1234")
        self.assertIn("console=ttyS0,115200", command)
        self.assertEqual(len(set(qemu.menu_cases())), 8)
        for key in ("LABEL mars", "TIMEOUT 30", "DEFAULT auto", "FDTDIR", "console=tty0", "PARTUUID=1234",
                    "jh7110-milkv-mars.dtb", "vmlinuz-test", "initrd.img-test"):
            with self.assertRaises(ValueError, msg=key):
                image.verify_menu(menu.replace(key, "broken", 1), "test", "1234")

    def test_each_guest_requires_all_milestones_and_fsck_before_mount(self):
        verify = verifier["verify_guest_log"]
        for board in ("mars", "visionfive2"):
            fsck = "fsck.ext4 -f -a" if board == "mars" else "fsck.ext4 -a"
            markers = ["rootfs", "packages"]
            if board == "mars":
                markers.append("recovery")
            markers.extend(["wizard", "desktop", "switch"])
            if board == "visionfive2":
                markers.extend(["debs", "update"])
            mount = "EXT4-fs (loop0p2): mounted"
            log = "\n".join([fsck, mount] + ["JH7110-OK " + marker for marker in markers]
                            + ["JH7110-PASS " + board])
            verify(board, log)
            with self.assertRaises(ValueError):
                verify(board, log + "\nJH7110-OK rootfs")
            with self.assertRaises(ValueError):
                verify(board, log.replace("OK wizard\nJH7110-OK desktop", "OK desktop\nJH7110-OK wizard"))
            for piece in log.splitlines():
                with self.assertRaises(ValueError, msg=piece):
                    verify(board, log.replace(piece, ""))
            with self.assertRaises(ValueError):
                verify(board, log.replace(fsck, "") + fsck)
            if board == "mars":
                with self.assertRaises(ValueError):
                    verify(board, log.replace("-f -a", "-a"))

    def test_cpio_alignment_and_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "payload"
            file.write_bytes(b"hello")
            output = io.BytesIO()
            qemu.write_cpio(output, [("ci", 0o40755, None), ("ci/firmware", 0o100644, file)])
            data = output.getvalue()
            for filename, payload in (("ci", b""), ("ci/firmware", b"hello"), ("TRAILER!!!", b"")):
                self.assertEqual(data[:6], b"070701")
                size = int(data[54:62], 16)
                name_len = int(data[94:102], 16)
                self.assertEqual(data[110:110 + name_len], filename.encode() + b"\0")
                start = (110 + name_len + 3) & ~3
                self.assertEqual(data[start:start + size], payload)
                data = data[(start + size + 3) & ~3:]
            self.assertEqual(data, b"")

    def test_every_guest_script_parses(self):
        for file in (ROOT / "tests/image").glob("*.py"):
            compile(file.read_bytes(), str(file), "exec")
        for name, shell in (("guest.sh", "bash"), ("init-premount.sh", "sh")):
            subprocess.run([shell, "-n", ROOT / "tests/image" / name], check=True)

    def test_image_verification_blocks_upload_and_release(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text())
        jobs = workflow["jobs"]
        self.assertFalse(workflow[True]["workflow_dispatch"]["inputs"]["preflight_only"]["default"])
        self.assertIn("github.event_name != 'pull_request'", jobs["build"]["if"])
        for job in ("build", "publish"):
            self.assertIn("!inputs.preflight_only", jobs[job]["if"])
        self.assertEqual(jobs["publish"]["needs"], "build")
        self.assertIn("needs.build.result == 'success'", jobs["publish"]["if"])
        steps = jobs["build"]["steps"]
        commands = [s.get("run", "") for s in steps]
        early = next(i for i, cmd in enumerate(commands) if "verify-image.py --preflight" in cmd)
        gpu = next(i for i, cmd in enumerate(commands) if "make gpu-package" in cmd)
        manifest = next(i for i, cmd in enumerate(commands) if "verify-universal.py" in cmd)
        accept = next(i for i, cmd in enumerate(commands) if "verify-image.py build/universal" in cmd)
        upload, = [i for i, step in enumerate(steps) if "upload-artifact" in step.get("uses", "")]
        self.assertTrue(early < gpu < manifest < accept < upload)
        for index in (early, accept, upload):
            self.assertNotIn("if", steps[index])
            self.assertNotIn("continue-on-error", steps[index])
        pre = jobs["preflight"]["steps"]
        self.assertTrue(any("verify-image.py --preflight" in s.get("run", "")
                            and "inputs.preflight_only" in s["if"] for s in pre))
        for preview, publish in (("true", "false"), ("false", "true")):
            result = subprocess.run(["bash", "-ec", pre[0]["run"]], capture_output=True,
                                    env=dict(PATH=os.environ["PATH"], BOARD="universal", BUILD_TYPE="release",
                                             PREVIEW_ONLY=preview, PUBLISH=publish, PREFLIGHT_ONLY="true"))
            self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
