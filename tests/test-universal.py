#!/usr/bin/env python3
"""Boot files, runtime identity and command dispatch for the single 8 GiB disk."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "rootfs/overlay"
BOARDS = {
    "visionfive2": ("starfive,visionfive-2-v1.3b", "jh7110-vf2"),
    "mars": ("milkv,mars", "jh7110-mars"),
}
TREES = {board: "jh7110-" + model.replace(",", "-") + ".dtb" for board, (model, _) in BOARDS.items()}


class Universal(unittest.TestCase):
    def setUp(self):
        case = tempfile.TemporaryDirectory()
        self.addCleanup(case.cleanup)
        self.root = Path(case.name)
        self.env = dict(os.environ, JH7110_ROOT=str(self.root), JH7110_LIB=str(OVERLAY / "usr/lib/jh7110"))
        self.conf = self.root / "etc/jh7110/board.conf"
        self.tree = self.root / "sys/firmware/devicetree/base/compatible"
        self.tree.parent.mkdir(parents=True)

    def bash(self, body, *args, check=True):
        return subprocess.run(["bash", "-euc", body, "test", *args], cwd=ROOT,
                              env=self.env, text=True, capture_output=True, check=check)

    def install(self, board="universal"):
        self.bash('source "board/$1/profile.conf"; source scripts/lib/board-config.sh; '
                  'install_board_config "$JH7110_ROOT"', board)

    def detect(self, raw, expected, name):
        if raw is not None:
            self.tree.write_bytes(raw)
        self.bash('bash rootfs/overlay/usr/libexec/jh7110-board')
        result = self.bash('source "$JH7110_ROOT/etc/jh7110/board.conf"; '
                           'printf "%s %s %s" "$BOARD_ID" "$DEFAULT_HOSTNAME" "$DEFAULT_LOCALE"')
        self.assertEqual(result.stdout, f"{expected} {name} zh_CN.UTF-8")
        content = self.conf.read_text()
        self.assertEqual(content.count("BOARD_ID="), 1)
        self.assertNotIn("DT_COMPATIBLE", content)
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o644)

    def test_repeated_boot_and_card_migration_preserve_account_settings(self):
        self.install()
        self.assertIn("BOARD_ID=universal\n", self.conf.read_text())
        unit = self.root / "etc/systemd/system/multi-user.target.wants/jh7110-board.service"
        self.assertEqual(os.readlink(unit), "../jh7110-board.service")
        service = (OVERLAY / "etc/systemd/system/jh7110-board.service").read_text()
        before = re.search(r"^Before=(.+)$", service, re.M).group(1).split()
        for name in ("jh7110-prepare", "display-manager", "jh7110-oobe-backend"):
            self.assertIn(name + ".service", before)
        self.assertNotIn("prepare.done", service)
        with self.conf.open("a") as h:
            h.write("CUSTOM=keep\n")
        host = self.root / "etc/hostname"
        host.write_text("my-workstation\n")
        state = self.root / "var/lib/jh7110"
        state.mkdir(parents=True)
        for marker in ("oobe.done", "prepare.done"):
            (state / marker).touch()
        for board, (model, name) in BOARDS.items():
            raw = model.encode() + b"\0starfive,jh7110\0"
            self.detect(raw, board, name)
            inode = self.conf.stat().st_ino
            self.detect(raw, board, name)
            self.assertEqual(self.conf.stat().st_ino, inode, "unchanged identity rewritten")
            self.assertIn("CUSTOM=keep\n", self.conf.read_text())
            self.assertEqual(host.read_text(), "my-workstation\n")
            self.assertTrue((state / "oobe.done").is_file())

    def test_unknown_or_incomplete_tree_never_assumes_a_board(self):
        self.install()
        for raw in (None, b"", b"milkv,mars", b"\0milkv,mars\0", b"starfive,jh7110\0",
                    b"milkv,marscm-emmc\0milkv,mars\0", b"starfive,visionfive-2-v1.2a\0",
                    b"../mars\0", b"milkv,mars\nBOARD_ID=mars\0"):
            with self.subTest(model=raw):
                self.detect(raw, "universal", "jh7110-universal")
        self.detect(b"milkv,mars\0", "mars", "jh7110-mars")
        self.detect(b"other\0", "universal", "jh7110-universal")

    def test_physical_board_only_is_still_available_for_diagnostics(self):
        self.install("mars")
        self.assertIn("BOARD_ID=mars\n", self.conf.read_text())
        self.assertFalse((self.root / "usr/share/jh7110/boards").exists())
        self.assertFalse((self.root / "etc/systemd/system/multi-user.target.wants/jh7110-board.service").is_symlink())

    def test_dispatch_all_and_universal_make_one_build(self):
        stub = self.root / "make"
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
        stub.chmod(0o755)
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        for target in ("fast", "image", "manifest", "kernel"):
            for board in ("all", "universal"):
                run = self.bash('bash build.sh "$1" "$2"', board, target)
                self.assertEqual(run.stdout.splitlines(), ["BOARD=universal BUILD_TYPE=" +
                                                         os.getenv("BUILD_TYPE", "release") + " " + target])
        self.assertNotEqual(self.bash('bash build.sh unknown fast', check=False).returncode, 0)

    def test_both_dtbs_share_exactly_one_kernel_and_root(self):
        boot = self.root / "boot"
        kernel = self.root / "kernel/arch/riscv/boot"
        trees = kernel / "dts/starfive"
        trees.mkdir(parents=True)
        (kernel / "Image").write_bytes(b"kernel")
        (self.root / "etc").mkdir()
        (self.root / "rootfs/boot").mkdir(parents=True)
        (self.root / "rootfs/boot/config-test").write_bytes(b"config")
        (self.root / "initrd").write_bytes(b"ramdisk")
        body = r'''
            source board/universal/profile.conf
            source scripts/lib/boot-config.sh
            die() { echo "$*" >&2; exit 1; }
            blkid() { echo "${!#}"; }
            boot_device=aaaa esp_guid=aaaa root_device=bbbb root_guid=bbbb
            boot_mount=$JH7110_ROOT/boot root_mount=$JH7110_ROOT
            kernel_dir=$JH7110_ROOT/kernel kernel_release=test
            rootfs_dir=$JH7110_ROOT/rootfs
            initrds=("$JH7110_ROOT/initrd")
            template=$PROFILE_DIR/extlinux.conf.in
            write_boot_config
        '''
        for target, dtb in TREES.items():
            (trees / dtb).write_bytes(target.encode())
        self.bash(body)
        conf = (boot / "extlinux/extlinux.conf").read_text()
        self.assertNotIn("@", conf)
        self.assertIn("DEFAULT auto\n", conf)
        self.assertIn("PROMPT 1\n", conf)
        self.assertIn("TIMEOUT 30\n", conf)
        self.assertEqual(re.findall("^LABEL (.+)$", conf, re.M), ["auto", "visionfive2", "mars"])
        self.assertEqual(conf.count("FDTDIR /dtbs/test\n"), 1)
        self.assertEqual(conf.count("LINUX /vmlinuz-test\n"), 3)
        self.assertEqual(conf.count("INITRD /initrd.img-test\n"), 3)
        self.assertEqual(conf.count("APPEND root=PARTUUID=bbbb "), 3)
        self.assertEqual(conf.count("console=ttyS0,115200"), 3)
        self.assertEqual(len(set(re.findall("APPEND (.+)", conf))), 1)
        self.assertIn("PARTUUID=bbbb / ext4 ", (self.root / "etc/fstab").read_text())
        for target, dtb in TREES.items():
            label = conf.split("\nLABEL " + target + "\n")[1].split("\nLABEL ")[0]
            self.assertIn(f"FDT /dtbs/test/starfive/{dtb}\n", label)
            for prefix in ("", "starfive/"):
                self.assertEqual((boot / "dtbs/test" / prefix / dtb).read_bytes(), target.encode())
            # An old copy in the destination may not mask a missing source.
            (trees / dtb).unlink()
            self.assertNotEqual(self.bash(body, check=False).returncode, 0)
            (trees / dtb).write_bytes(target.encode())

    def test_kbuild_and_release_staging_each_have_both_trees(self):
        result = subprocess.check_output(
            ["make", "-s", "--no-print-directory", "-f", "scripts/lib/rogue-kbuild.mk",
             "-f", "-", "obj=arch/riscv/boot/dts", "JH7110_KERNEL_DTB=" + " ".join(TREES.values()), "check"],
            cwd=ROOT, input='dtbs := all\ncheck:\n\t@echo "$(dtbs)"\n', text=True)
        self.assertEqual(result.split(), ["starfive/" + name for name in TREES.values()])
        for name in ("configs", "board"):
            shutil.copytree(ROOT / name, self.root / name)
        shutil.copy2(ROOT / "Makefile", self.root)
        build = self.root / "build/universal"
        source = build / "kernel/arch/riscv/boot/dts/starfive"
        source.mkdir(parents=True)
        for name in TREES.values():
            (source / name).write_text(name)
        env = dict(os.environ, BOARD="universal", JH7110_BUILD_ID="")
        for option in ("BOARD=all", "BOARD=universal"):
            subprocess.run(["make", option, "stage-dtb"], cwd=self.root, check=True, env=env)
        self.assertEqual(sorted(p.name for p in (build / "release").iterdir()), sorted(TREES.values()))


if __name__ == "__main__":
    unittest.main()
