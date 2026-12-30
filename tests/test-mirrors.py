#!/usr/bin/env python3
"""Render APT configuration under a temporary etc without network access."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

OVERLAY = Path(__file__).resolve().parents[1] / "rootfs/overlay"
SCRIPT = OVERLAY / "usr/local/sbin/jh7110-mirror"


class Mirrors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.etc = Path(tmp.name) / "board root/etc"
        (self.etc / "jh7110").mkdir(parents=True)
        shutil.copy2(OVERLAY / "etc/jh7110/mirrors.conf", self.etc / "jh7110")
        self.source = self.etc / "apt/sources.list.d/debian.sources"
        self.env = dict(os.environ, JH7110_ETC=str(self.etc), PATH=str(self.etc) + ":/usr/bin:/bin")
        fake = self.etc / "curl"
        fake.write_text('#!/bin/sh\nexit "$RESULT"\n')
        fake.chmod(0o755)

    def render(self, *args, check=True):
        return subprocess.run(["bash", str(SCRIPT), *args], env=self.env, text=True,
                              check=check, capture_output=True)

    def test_status_is_on_the_desktop_users_path(self):
        self.render("auto")
        env = dict(self.env, RESULT="0", PATH=f"{OVERLAY}/usr/local/bin:{self.env['PATH']}")
        result = subprocess.run(["jh7110-mirror", "status"], env=env, text=True,
                                check=True, capture_output=True)
        self.assertIn("mainland_status=reachable", result.stdout)

    def test_priorities_and_readability(self):
        self.render()
        text = self.source.read_text()
        self.assertIn("Suites: trixie trixie-updates", text)
        self.assertIn("Suites: trixie-security", text)
        self.assertEqual(text.count("Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg"), 2)
        self.assertEqual(text.count("Architectures: riscv64"), 2)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o644)
        for name, hosts in (("debian", ["mirrors.tuna.tsinghua.edu.cn", "deb.debian.org"]),
                            ("security", ["security.debian.org", "mirrors.tuna.tsinghua.edu.cn"])):
            path = f"apt/mirrors/jh7110-{name}.list"
            self.assertIn(f"URIs: mirror+file:/etc/{path}", text)
            filename = self.etc / path
            rows = filename.read_text().splitlines()
            self.assertEqual(stat.S_IMODE(filename.stat().st_mode), 0o644)
            self.assertEqual(len(rows), 2)
            for index, host in enumerate(hosts, 1):
                self.assertTrue(rows[index-1].startswith("https://" + host + "/"))
                self.assertTrue(rows[index-1].endswith(f"\tpriority:{index}"))

    def test_explicit_switch_and_read_only_status(self):
        self.render("mainland")
        self.assertEqual(self.source.read_text().count("URIs: https://mirrors.tuna."), 2)
        self.render("official")
        self.assertIn("URIs: https://deb.debian.org/debian", self.source.read_text())
        self.assertIn("URIs: https://security.debian.org/debian-security", self.source.read_text())
        self.render("auto")
        expected = self.source.read_bytes()
        self.assertNotEqual(self.render("invalid", check=False).returncode, 0)
        for code, state in (("0", "reachable"), ("1", "unreachable-or-partial")):
            self.env["RESULT"] = code
            self.assertIn("mainland_status=" + state, self.render("status").stdout)
        self.assertEqual(self.source.read_bytes(), expected)


if __name__ == "__main__":
    unittest.main()
