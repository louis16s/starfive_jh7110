#!/usr/bin/env python3
"""Exercise the actual on-device firmware installer without networking or root."""
from copy import deepcopy
import hashlib
import io
import os
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import image_inputs as inputs

wifi = inputs.WIFI
pins, lock = inputs.inputs()


class Inputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / "source.tar.gz"
        self.devices = self.root / "sys"
        self.groups = {
            "test": {"directory": "test", "targets": ["usr/lib/firmware/one", "usr/lib/firmware/two"],
                     "files": {name: [len(value), hashlib.sha256(value).hexdigest()]
                               for name, value in (("a.bin", b"A"), ("b.bin", b"BB"))}}
        }

    def pack(self, members):
        with tarfile.open(self.archive, "w:gz") as archive:
            for name, data in members:
                entry = tarfile.TarInfo("buildroot-test/package/starfive/starfive-firmware/test/" + name)
                if data is None:
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = "../../unauthorized"
                    archive.addfile(entry)
                else:
                    entry.size = len(data)
                    archive.addfile(entry, io.BytesIO(data))

    def provision(self):
        wifi["provision"](self.root, self.groups, "test", self.archive)

    def test_sources_and_license_boundary(self):
        for field in ("linux_firmware", "starfive_buildroot"):
            bad = deepcopy(pins)
            bad[field] = "0" * 40
            with self.assertRaises(ValueError):
                inputs.validate(bad, lock)
        bad = deepcopy(pins)
        bad["groups"]["sdio-u02"]["source"] = "starfive"
        with self.assertRaises(ValueError):
            inputs.validate(bad, lock)
        for path in ("/tmp/fw.bin", "../fw.bin"):
            bad = deepcopy(pins)
            bad["groups"]["intel"]["targets"] = [path]
            with self.assertRaises(ValueError):
                inputs.validate(bad, lock)
        bundled = inputs.groups_for(pins, inputs.BUILTIN)
        self.assertEqual(set(bundled["notices"]["files"]), {"LICENSE.aic", "LICENCE.iwlwifi-firmware"})
        self.assertEqual(set(bundled["intel"]["files"]),
                         {"iwlwifi-bz-b0-hr-b0-93.ucode", "iwlwifi-bz-b0-hr-b0.pnvm"})
        self.assertEqual(bundled["sdio-u02"]["targets"], ["usr/lib/firmware/aic8800_sdio"])
        self.assertEqual(len(bundled["sdio-u02"]["files"]), 5)
        vendor = inputs.groups_for(pins, inputs.VENDOR)
        self.assertEqual(len({src for src, _, _ in wifi["records"](vendor)}), 25)
        self.assertEqual(vendor["aic8800dc"]["targets"], ["usr/lib/firmware/aic8800", "usr/lib/firmware/aic8800DC"])
        self.assertEqual(vendor["sdio-h"]["targets"], ["usr/lib/firmware/aic8800_sdio-starfive"])
        self.assertIn(b"aic_fw_path=/lib/firmware/aic8800_sdio-starfive", wifi["H_OPTIONS"])
        for _, _, path in wifi["records"](dict(bundled, **vendor)):
            self.assertFalse((inputs.OVERLAY / path).exists())

    def test_sdio_patch_table_selects_the_matching_extensions(self):
        group = {"directory": "sdio"}
        table = bytearray(88)
        struct.pack_into("<16s16sII", table, 0, b"AICBT_PT_TAG", b"AICBT_PINF_T", 0, 4)
        data = {"sdio/fw_patch_table_8800d80_u02.bin": table}
        inputs.check_sdio(group, data)
        struct.pack_into("<I", table, 36, 6)
        with self.assertRaisesRegex(ValueError, "extension count"):
            inputs.check_sdio(group, data)
        struct.pack_into("<II", table, 76, 1, 0)
        with self.assertRaisesRegex(ValueError, "ext0"):
            inputs.check_sdio(group, data)
        data["sdio/fw_patch_8800d80_u02_ext0.bin"] = b"patch"
        inputs.check_sdio(group, data)
        table.pop()
        with self.assertRaisesRegex(ValueError, "patch info"):
            inputs.check_sdio(group, data)
        table[0] = 0
        with self.assertRaisesRegex(ValueError, "patch header"):
            inputs.check_sdio(group, data)

    def test_hardware_detection_and_hotplug_rules_match(self):
        rules = (inputs.OVERLAY / "etc/udev/rules.d/80-jh7110-wifi.rules").read_text().splitlines()
        expected = {"3452:6600": "eswin", "a69c:8800": "aic8800", "a69c:8801": "aic8800",
                    "a69c:88dc": "aic8800dc"}
        self.assertEqual(len(rules), len(expected))
        dev = self.devices / "usb1"
        dev.mkdir(parents=True)
        self.assertFalse(wifi["detect_usb"](self.devices))
        for usb_id, key in expected.items():
            vid, pid = usb_id.split(":")
            self.assertTrue(any(f'ATTR{{idVendor}}=="{vid}"' in rule and f'ATTR{{idProduct}}=="{pid}"' in rule
                                and "jh7110-wifi-firmware.service" in rule for rule in rules))
            (dev / "idVendor").write_text(vid.upper() + "\n")
            (dev / "idProduct").write_text(pid + "\n")
            detected = wifi["detect_usb"](self.devices)
            self.assertEqual(set(wifi["select"](pins["groups"], detected)), {key})
        self.assertFalse(wifi["select"](pins["groups"], {"a69c:8d80", "a69c:8d81", "a69c:88dd"}))
        self.assertEqual(set(wifi["select"](pins["groups"], set(), True)), {"aic8800", "aic8800dc", "eswin"})
        self.assertEqual(set(wifi["select"](pins["groups"], set(), sdio_h=True)), {"sdio-h"})

    def test_offline_repair_is_idempotent_and_ignores_foreign_files(self):
        self.pack([("a.bin", b"A"), ("b.bin", b"BB"), ("../unknown", b"ignored")])
        with patch("subprocess.run", side_effect=AssertionError("unexpected network access")):
            self.provision()
            for _, _, dest in wifi["records"](self.groups):
                path = self.root / dest
                self.assertEqual(path.stat().st_mode & 0o777, 0o644)
                self.assertEqual(path.read_bytes(), b"A" if dest.name == "a.bin" else b"BB")
            path.unlink()
            self.provision()
            self.archive.unlink()
            self.provision()
            wifi["verify"](self.root, self.groups)
        self.assertFalse(list(self.root.rglob("unknown")))

    def test_corrupt_missing_duplicate_or_symlink_input_writes_nothing(self):
        first = [("a.bin", b"A")]
        for second in ([], [("b.bin", b"CC")], [("b.bin", None)], [("b.bin", b"BBB")],
                       [("b.bin", b"BB"), ("a.bin", b"A")]):
            self.pack(first + second)
            with self.assertRaises(ValueError):
                self.provision()
            self.assertFalse((self.root / "usr").exists())

    def test_refuse_unexpected_destinations(self):
        self.pack([("a.bin", b"A"), ("b.bin", b"BB")])
        last = self.root / "usr/lib/firmware/two/b.bin"
        last.parent.mkdir(parents=True)
        last.write_bytes(b"XX")
        with self.assertRaises(ValueError):
            self.provision()
        self.assertFalse((self.root / "usr/lib/firmware/one").exists())
        self.assertEqual(last.read_bytes(), b"XX")
        last.unlink()
        last.symlink_to(self.root / "outside")
        with self.assertRaises(ValueError):
            self.provision()
        self.assertFalse((self.root / "outside").exists())

    def test_greeter_can_identify_missing_installed_and_local_usb_files(self):
        self.groups["test"]["usb_ids"] = ["3452:6600"]
        def state(usb_id="3452:6600"):
            return wifi["usb_status"](self.root, self.groups, {usb_id})
        with patch("subprocess.run", side_effect=AssertionError("status may not download")):
            self.assertEqual(state("ffff:0000"), "absent")
            self.assertEqual(state("a69c:8d80"), "unsupported")
            self.assertEqual(state(), "pending")
            disabled = self.root / wifi["DISABLED"]
            disabled.parent.mkdir(parents=True)
            disabled.touch()
            self.assertEqual(state(), "manual")
            self.pack([("a.bin", b"A"), ("b.bin", b"BB")])
            self.provision()
            self.assertEqual(state(), "installed")
            (self.root / "usr/lib/firmware/two/b.bin").write_bytes(b"xx")
            self.assertEqual(state(), "conflict")

    def test_no_download_without_supported_hardware(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected download")):
            wifi["provision"](self.root, {}, "test")

    def test_bad_cache_is_not_installed(self):
        digest = hashlib.sha256(b"good").hexdigest()
        with patch.object(inputs, "CACHE", self.root):
            (self.root / digest).write_bytes(b"bad!")
            with self.assertRaises(ValueError):
                inputs.cached("payload", digest, [], size=4, fetch=False)
            (self.root / digest).write_bytes(b"good")
            self.assertEqual(inputs.cached("payload", digest, [], size=4, fetch=False), b"good")

    def test_depmod_requires_both_alias_and_driver(self):
        drivers = self.root / "kernel/drivers"
        drivers.mkdir(parents=True)
        aliases = self.root / "modules.alias"
        lines = []
        for name, patterns in inputs.MODULES.items():
            (drivers / (name + ".ko")).write_bytes(b"ko")
            lines.extend(f"alias {prefix}* {name}" for prefix in patterns)
        aliases.write_text("\n".join(lines))
        inputs.check_modules(self.root)
        aliases.write_text("\n".join(lines[1:]))
        with self.assertRaisesRegex(ValueError, "alias"):
            inputs.check_modules(self.root)
        aliases.write_text("\n".join(lines))
        (drivers / "aic8800D80_bsp.ko").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "driver"):
            inputs.check_modules(self.root)

    def test_runtime_and_dispatcher_are_executable(self):
        for path in ("usr/bin/jh7110-wifi-firmware", "etc/NetworkManager/dispatcher.d/80-jh7110-wifi"):
            self.assertTrue(os.access(inputs.OVERLAY / path, os.X_OK))
        packages = set()
        for path in (ROOT / "rootfs/packages").glob("*.list"):
            packages.update(path.read_text().splitlines())
        self.assertTrue({"network-manager", "wpasupplicant", "curl", "ca-certificates", "python3"} <= packages)


if __name__ == "__main__":
    unittest.main()
