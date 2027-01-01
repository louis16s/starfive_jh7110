#!/usr/bin/env python3
"""Host-side regression checks, not a replacement for hardware boot tests."""
from pathlib import Path
import configparser
import os
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text()


def chroot_payload():
    """The lines of the one customisation payload in scripts/build-rootfs.sh."""
    lines = read("scripts/build-rootfs.sh").splitlines()
    openings = [i for i, line in enumerate(lines) if "/bin/bash -Eeuc '" in line]
    if len(openings) != 1:
        raise AssertionError("expected exactly one chroot payload")
    start = openings[0]
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].strip() == "'"), None
    )
    if end is None:
        raise AssertionError("the chroot payload is never closed")
    return lines[start + 1 : end], start


class Initramfs(unittest.TestCase):
    tools = ("fsck", "fsck.ext4", "e2fsck", "logsave")
    pvr = ("rgx.fw.36.50.54.182", "rgx.sh.36.50.54.182")
    regdb = ("regulatory.db", "regulatory.db.p7s", "regulatory.db-upstream",
             "regulatory.db.p7s-upstream")

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.firmware = self.root / "usr/lib/firmware"
        self.firmware.mkdir(parents=True)
        self.entries = ["init", "usr/lib/modules/6.12.5+/modules.dep",
                        *("usr/sbin/" + name for name in self.tools),
                        *("usr/lib/firmware/" + name for name in self.pvr)]

    def run_check(self, entries=None, status=0, release="6.12.5+"):
        command = 'check_boot_inputs "$2"'
        if entries is not None:
            (self.root / "archive").write_text("\n".join(entries) + "\n")
            command = 'verify_initramfs "$2/archive" "$2" "$4"'
        return subprocess.run(["bash", "-euc", """
            die() { echo "$*" >&2; exit 1; }
            source "$1"
            status=$3
            lsinitramfs() { cat "$1"; return "$status"; }
        """ + command, "bash", ROOT / "scripts/lib/initramfs.sh", self.root, str(status), release],
            text=True, capture_output=True)

    def test_both_layouts_and_historical_fixture(self):
        for prefix in ("usr/", ""):
            result = self.run_check([s.replace("usr/", prefix) for s in self.entries])
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_reject_incomplete_and_unreadable_archives(self):
        for missing in self.entries:
            with self.subTest(missing=missing):
                files = [s for s in self.entries if s != missing]
                result = self.run_check(files + [missing + ".bak", "old/" + missing])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(Path(missing).name, result.stderr)
        self.assertIn("cannot read initrd", self.run_check(self.entries, status=1).stderr)

    def test_kernel_release_has_to_match_exactly(self):
        for version in ("6.12.5", "6.12.6+", "6.12.5+-old"):
            files = [s.replace("6.12.5+", version) for s in self.entries]
            result = self.run_check(files)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("kernel 6.12.5+", result.stderr)

    def test_signed_regulatory_database(self):
        (self.firmware / "regulatory.db-upstream").touch()
        files = self.entries + ["usr/lib/firmware/" + name for name in self.regdb]
        self.assertEqual(self.run_check(files).returncode, 0)
        for name in self.regdb:
            with self.subTest(missing=name):
                result = self.run_check([s for s in files if Path(s).name != name])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)

    def test_network_firmware_and_rootfs_preflight(self):
        packages = read("rootfs/packages/board-tools.list").splitlines()
        for package in ("firmware-realtek", "firmware-iwlwifi"):
            self.assertIn(package, packages)
        names = subprocess.check_output(["bash", "-ec",
            'source "$1"; printf "%s\\n" "${root_network_firmware[@]}"', "bash",
            ROOT / "scripts/lib/initramfs.sh"], text=True).splitlines()
        for name in names:
            path = self.firmware / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"payload")
        for name in [*("usr/sbin/" + t for t in self.tools), "usr/share/initramfs-tools/hooks/fsck"]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o755)
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr)
        files = self.entries + ["usr/lib/firmware/rtl_nic/rtl8125b-2.fw"]
        self.assertEqual(self.run_check(files).returncode, 0)
        self.assertIn("rtl8125b-2.fw", self.run_check(self.entries).stderr)
        for name in ("rtl_nic/rtl8125b-2.fw", "iwlwifi-ty-a0-gf-a0.pnvm", "iwlwifi-6000-4.ucode"):
            with self.subTest(missing=name):
                (self.firmware / name).write_bytes(b"")
                self.assertIn(name, self.run_check().stderr)
                (self.firmware / name).write_bytes(b"payload")
        (self.root / "usr/sbin/e2fsck").chmod(0o644)
        self.assertIn("e2fsck", self.run_check().stderr)

    def test_delayed_wifi_requires_runtime_modules_on_both_boards(self):
        for board in ("mars", "visionfive2", "universal"):
            release = "6.12.5-jh7110-" + board
            entries = [entry.replace("6.12.5+", release) for entry in self.entries]
            base = f"usr/lib/modules/{release}/kernel/drivers/net/wireless/intel/iwlwifi/"
            aliases = self.root / f"usr/lib/modules/{release}/modules.alias"
            aliases.parent.mkdir(parents=True)
            aliases.write_text("alias pci:v00008086d* other\n")
            self.assertIn("module aliases", self.run_check(entries, release=release).stderr)
            aliases.write_text("alias pci:v00008086d* iwlwifi\n")
            for name in ("iwlwifi.ko", "dvm/iwldvm.ko", "mvm/iwlmvm.ko"):
                self.assertIn(name, self.run_check(entries, release=release).stderr)
                path = self.root / base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"module")
            result = self.run_check(entries, release=release)
            self.assertEqual(result.returncode, 0, result.stderr)
            for driver in ("iwlwifi.ko", "dvm/iwldvm.ko.xz", "mvm/iwlmvm.ko.zst",
                           "aic8800D80_bsp.ko", "aic8800_fdrv.ko", "aic_load_fw.ko",
                           "aic_btusb.ko", "wlan_ecr6600u_usb.ko.gz"):
                with self.subTest(board=board, driver=driver):
                    bad = self.run_check(entries + [base + driver], release=release)
                    self.assertIn("after mounting root", bad.stderr)


class KernelPackage(unittest.TestCase):
    def test_dtb_installation_is_scoped_to_the_selected_board(self):
        for board in ("mars", "visionfive2"):
            dtb = subprocess.check_output(
                ["bash", "-ec", 'source "board/$1/profile.conf"; printf %s "$KERNEL_DTB"',
                 "profile", board], cwd=ROOT, text=True)
            for directory in ("arch/riscv/boot/dts", "drivers/other"):
                result = subprocess.check_output(
                    ["make", "-s", "--no-print-directory", "-f", "scripts/lib/rogue-kbuild.mk",
                     "-f", "-", "obj=" + directory, "JH7110_KERNEL_DTB=" + dtb, "check"],
                    cwd=ROOT, input='dtbs := all\ncheck:\n\t@echo "$(dtbs)"\n', text=True)
                self.assertEqual(result.strip(), "starfive/" + dtb if directory.startswith("arch/") else "all")

    def test_cross_board_packages_rejected_before_unpacking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("board", "configs"):
                shutil.copytree(ROOT / name, root / name)
            for name in ("install-kernel-into-rootfs.sh", "lib/build-timestamps.sh", "lib/initramfs.sh"):
                dest = root / "scripts" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / "scripts" / name, dest)
            tools = root / "bin"
            tools.mkdir()
            for tool in ("depmod", "chroot", "lsinitramfs", "sha256sum", "dpkg-deb"):
                stub = tools / tool
                stub.write_text("#!/bin/sh\n" + ("echo linux-image-6.12.5-jh7110-visionfive2\n"
                                                  if tool == "dpkg-deb" else "exit 9\n"))
                stub.chmod(0o755)
            folder = root / "build/mars"
            (folder / "rootfs/rootfs").mkdir(parents=True)
            (folder / "packages").mkdir()
            (folder / "packages/linux-image-mislabelled.deb").touch()
            release = folder / "kernel/include/config/kernel.release"
            release.parent.mkdir(parents=True)
            for board, message in [("visionfive2", "does not match board"), ("mars", "unexpected kernel package")]:
                release.write_text("6.12.5-jh7110-" + board + "\n")
                result = subprocess.run(
                    ["bash", "scripts/install-kernel-into-rootfs.sh", "mars"], cwd=root,
                    env={"PATH": f"{tools}:{os.environ['PATH']}", "SOURCE_DATE_EPOCH": "1"},
                    capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)


class BootConfig(unittest.TestCase):
    def test_console_and_board_separation(self):
        for board, compatible in (("mars", "milkv,mars"), ("visionfive2", "starfive,visionfive-2")):
            template = read(f"board/{board}/extlinux.conf.in")
            self.assertIn("console=tty0", template)
            self.assertIn("console=ttyS0,115200", template)
            self.assertIn("fbcon=nodefer", template)
            self.assertIn("@KERNEL_DTB@", template)
            self.assertIn(compatible, read(f"configs/{board}.conf"))

    def test_machine_preparation_runs_without_asking_anything(self):
        unit = configparser.ConfigParser(interpolation=None)
        unit.read(ROOT / "rootfs/overlay/etc/systemd/system/jh7110-prepare.service")
        # Everything that can be done without a person is done without one:
        # this unit must never take the console, and it must not be able to
        # wait for input that nothing can give it.
        self.assertNotIn("TTYPath", unit["Service"])
        self.assertIn("StandardInput", unit["Service"])
        self.assertEqual(unit["Service"]["StandardInput"], "null")
        self.assertNotEqual(unit["Service"]["TimeoutStartSec"], "infinity")
        self.assertNotIn("Conflicts", unit["Unit"])
        self.assertEqual(
            unit["Unit"]["ConditionPathExists"], "!/var/lib/jh7110/prepare.done"
        )
        script = read("rootfs/overlay/usr/libexec/jh7110-prepare")
        for interactive in ("whiptail", "chvt", "--passwordbox", "TERM=linux"):
            self.assertNotIn(interactive, script)
        self.assertIn("jh7110_set_system_hostname", script)
        self.assertIn("systemd-machine-id-setup", script)
        self.assertIn("ssh-keygen -A", script)
        # The resize is a machine step: growpart exits 1 to say the partition
        # already fills the card, and that must not fail the boot.
        self.assertNotIn("PARTNUM", script)
        self.assertIn("--output PARTN", script)
        self.assertIn('resize2fs "$root_source"', script)
        self.assertIn("growpart_status", script)
        self.assertNotIn("lsblk --help | grep -qw PARTN", read("scripts/build-rootfs.sh"))

    def test_console_setup_requires_a_usable_sudo_member(self):
        source = read("rootfs/overlay/usr/libexec/jh7110-console-setup")
        logic = source[source.index("check_login()"):source.index("# The name is written by")]
        script = """
            set -Eeuo pipefail
            SETUP_TTY=9
            ACCOUNT_TOOL=account
            SETUP_BACKEND=backend
            backend() { [[ $1 == --console-pending ]]; }
            die() { echo "$*" >&2; exit 1; }
            tty() { echo /dev/ttyS0; }
            chvt() { echo unexpected-chvt; }
            getent() { echo "sudo:x:27:$MEMBERS"; }
            account() { [[ $1 == check && $2 != broken ]]; }
            passwd() { [[ $1 == -S ]] && echo "$2 $STATUS 2025-01-01 0 99999 7 -1"; }
        """ + logic
        for members, status, valid in (("user", "P", True), ("user", "L", False),
                                       ("user", "NP", False), ("broken", "P", False),
                                       ("broken,user", "P", True)):
            with self.subTest(members=members, status=status):
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                        env=dict(PATH=os.environ["PATH"], MEMBERS=members,
                                                 STATUS=status))
                self.assertNotIn("unexpected-chvt", result.stdout)
                self.assertEqual(result.returncode == 0, valid, result.stderr)
                if valid:
                    self.assertIn("Account user already exists", result.stdout)
                else:
                    self.assertIn("no usable administrator", result.stderr)

    def test_recovery_console_setup_is_opt_in(self):
        unit = configparser.ConfigParser(interpolation=None)
        unit.read(ROOT / "rootfs/overlay/etc/systemd/system/jh7110-console-setup.service")
        # The console setup asks for a password on tty9 and is the recovery
        # path: the greeter asks for it when the graphical setup cannot run or
        # is not being finished, and a person can start it by hand.  It must
        # never be part of the boot, because the fallback holding up the
        # machine it exists to rescue is the one failure it would not survive.
        self.assertNotIn("Install", unit)
        self.assertEqual(unit["Service"]["Environment"], "TERM=linux")
        self.assertEqual(unit["Service"]["TTYPath"], "/dev/tty9")
        self.assertNotEqual(unit["Service"]["TimeoutStartSec"], "infinity")
        self.assertNotIn("RuntimeMaxSec", unit["Service"])
        self.assertEqual(unit["Service"]["ExecStart"], "/usr/libexec/jh7110-console-setup")
        self.assertIn("jh7110-prepare.service", unit["Unit"]["After"])
        self.assertEqual(
            unit["Unit"]["ConditionPathExists"], "!/var/lib/jh7110/oobe.done"
        )
        # The unit must own tty9 while it runs: before the getty so the two
        # cannot race for the console, and never after it, which would
        # contradict the ordering and make systemd drop the job.
        self.assertEqual(unit["Unit"]["Conflicts"], "getty@tty9.service")
        self.assertIn("getty@tty9.service", unit["Unit"]["Before"])
        self.assertNotIn("getty@tty9.service", unit["Unit"].get("After", ""))
        # tty1 is the desktop's: the greeter and the wizard run there, so the
        # recovery console is the one that has to move out of the way.
        self.assertNotEqual(unit["Service"]["TTYPath"], "/dev/tty1")
        script = read("rootfs/overlay/usr/libexec/jh7110-console-setup")
        self.assertIn('readonly SETUP_TTY=9', script)
        # Started from the serial console there is no virtual console to switch
        # to, and the dialogs simply appear where the command was run.
        self.assertIn('chvt "$SETUP_TTY"', script)
        # The account is created before anything else that can fail, and the
        # password is measured in characters rather than bytes, because the
        # console locale is C and a CJK password would otherwise count double.
        self.assertLess(
            script.index("setup_desktop_account\n"), script.index(': > "$DONE_FILE"')
        )
        self.assertNotIn("passwd --unlock root", script)
        self.assertIn("LC_ALL=C.UTF-8 wc -m", script)
        # One implementation of the account, shared with the graphical setup
        # and usable by hand on a board that cannot start a desktop.
        self.assertIn("ACCOUNT_TOOL=/usr/libexec/jh7110-account", script)
        self.assertIn('"$SETUP_BACKEND" --console-create "$user_name"', script)
        self.assertIn('"$ACCOUNT_TOOL" validate "$name"', script)
        # This path must be able to run on a board whose prepare unit never
        # finished, so it is what completes the machine half.
        self.assertIn("/usr/libexec/jh7110-prepare", script)
        for package in ("kbd", "whiptail", "e2fsprogs", "cloud-guest-utils"):
            self.assertIn(package, read("rootfs/packages/base.list").splitlines())

    def test_the_units_this_image_keeps_off_are_named_in_the_preset(self):
        # The preset policy is the one place an "off" decision survives the
        # first boot.  The image ships without /etc/machine-id on purpose -
        # jh7110-prepare creates one per board - and systemd reads a boot with
        # no machine id as a first boot: it runs a preset pass over /etc and
        # rewrites the enabled state of every unit from the preset policy.  A
        # unit that no rule matches is enabled, so an image that wants one off
        # has to say so here; leaving it unnamed is the same as asking for it.
        preset = "rootfs/overlay/etc/systemd/system-preset/50-jh7110.preset"
        policy = read(preset)
        # smartd exits noisily on the SD/eMMC-only boards this image is written
        # to, and smartmontools' postinst enables it: a deliberate default for a
        # server, the wrong one for a board whose only disk is the card it
        # booted from.
        self.assertIn("disable smartmontools.service", policy)
        # NetworkManager is the stack this image ships, configures and writes
        # /etc/resolv.conf for.  systemd-networkd is a second stack for the same
        # job that no package asks for, and left on it manages nothing while its
        # wait-online unit spends 120 seconds of every boot waiting for
        # connectivity that never arrives, then fails.
        for unit in (
            "systemd-networkd.service",
            "systemd-networkd.socket",
            "systemd-networkd-wait-online.service",
        ):
            self.assertIn(f"disable {unit}", policy)
        # apt's daily timers assume a machine that is always on, always online
        # and has the right time: this board boots months behind until NTP
        # syncs, so its fetches fail TLS and it burns card IO for nothing, and
        # with no unattended-upgrades installed the upgrade timer is not
        # security patching but a bare `apt-get upgrade` nobody is watching.
        for unit in ("apt-daily.timer", "apt-daily-upgrade.timer"):
            self.assertIn(f"disable {unit}", policy)
        # The first rule that matches a unit is the one that counts, so this has
        # to be read before systemd's own file.
        self.assertLess(Path(preset).name, "90-systemd.preset")

    def test_the_build_checks_the_state_the_first_boot_will_act_on(self):
        # Disabling a unit in the build looks like it worked - the state reads
        # back as disabled - and is undone by the first boot, which repeats the
        # preset pass.  So the build does not disable anything; it checks, and
        # the check has to stand after that pass.
        rootfs = read("scripts/build-rootfs.sh")
        check = rootfs.index("if [[ $service_state == enabled* ]]")
        self.assertLess(rootfs.index("systemctl preset-all"), check)
        # The units the pass has to leave off are the ones the check names.
        for unit in (
            "smartmontools.service",
            "systemd-networkd.service",
            "systemd-networkd.socket",
            "systemd-networkd-wait-online.service",
            "apt-daily.timer",
            "apt-daily-upgrade.timer",
        ):
            self.assertIn(unit, rootfs[:check])
        # Removing the symlinks by hand looks like it worked here and is undone
        # by the first boot, so nothing may be doing it.
        self.assertNotIn("rm -f /etc/systemd/system/*.wants/", rootfs)

    def test_graphical_setup_is_the_first_run_path(self):
        # A board that has never been set up boots to the setup, not to a login
        # screen with no account behind it.  lightdm starts the wrapper, which
        # runs the wizard and then execs the real greeter in the same session -
        # which is why getting from one to the other needs no LightDM restart.
        lightdm = read("rootfs/overlay/etc/lightdm/lightdm.conf.d/50-jh7110.conf")
        self.assertIn("greeter-session=jh7110-greeter", lightdm)
        greeter_entry = configparser.ConfigParser(interpolation=None)
        greeter_entry.read(ROOT / "rootfs/overlay/usr/share/xgreeters/jh7110-greeter.desktop")
        self.assertEqual(
            greeter_entry["Desktop Entry"]["Exec"], "/usr/libexec/jh7110-greeter"
        )
        # lightdm resolves greeter-session against the desktop file names in
        # /usr/share/xgreeters, so the name and the file have to agree.
        declared = [
            line.split("=", 1)[1].strip()
            for line in lightdm.splitlines()
            if line.startswith("greeter-session=")
        ]
        self.assertEqual(declared, ["jh7110-greeter"])
        self.assertTrue(
            (ROOT / f"rootfs/overlay/usr/share/xgreeters/{declared[0]}.desktop").is_file()
        )

        wrapper = read("rootfs/overlay/usr/libexec/jh7110-greeter")
        # The wrapper runs as the greeter account and must not need privilege
        # for anything but the one thing it asks polkit for.  What it prints at
        # a person is not what it runs, so the comments and the hint it prints
        # are taken out before looking for a way to raise privilege.
        for line in wrapper.splitlines():
            command = line.strip()
            if not command or command.startswith("#"):
                continue
            # A line that starts with one of these is the wrapper raising its
            # own privilege, which it must never do.  The hint it prints at a
            # person mentions sudo as something for them to type; that is a
            # message, not a command, and it does not start the line.
            for raise_privilege in ("sudo", "pkexec", "su ", "setpriv", "chroot"):
                self.assertFalse(
                    command.startswith(raise_privilege),
                    f"{raise_privilege} is run as a command: {command}",
                )
        self.assertIn('exec "$GREETER" "$@"', wrapper)
        # It hands the session over rather than restarting lightdm, and it
        # re-checks the done file after the wizard returns - the wizard exits 0
        # whether the user finished or closed the window.
        self.assertEqual(wrapper.count('if [[ -e "$DONE_FILE" ]]; then'), 2)
        self.assertIn('"$WIZARD"', wrapper)
        # A board without GTK must reach the recovery console immediately
        # rather than after burning every retry on a wizard that cannot open.
        self.assertIn('"$WIZARD" --check', wrapper)
        self.assertIn("ATTEMPT_LIMIT=3", wrapper)
        # The one privileged thing it does: ask for the recovery unit.
        self.assertIn('systemctl start --no-block "$RECOVERY_UNIT"', wrapper)

        # The permission it asks for is granted to that account alone, and only
        # for starting that one unit.
        rules = read("rootfs/overlay/etc/polkit-1/rules.d/50-jh7110-oobe.rules")
        self.assertIn('subject.user !== "lightdm"', rules)
        self.assertIn("jh7110-console-setup.service", rules)
        self.assertIn('action.lookup("verb") === "start"', rules)
        # A rules file that can run a program is a rules file that can be made
        # to run anything; this one decides, and decides nothing else.
        self.assertNotIn("polkit.spawn", rules)

    def test_the_setup_backend_is_a_socket_with_a_fixed_method_list(self):
        # The wizard runs as the greeter account and changes the machine only
        # through this socket, so the socket has to exist before the greeter
        # session does and the daemon behind it is started by the connection.
        socket = configparser.ConfigParser(interpolation=None)
        socket.read(ROOT / "rootfs/overlay/etc/systemd/system/jh7110-oobe-backend.socket")
        self.assertEqual(socket["Socket"]["ListenStream"], "/run/jh7110/oobe.sock")
        self.assertEqual(socket["Socket"]["SocketGroup"], "lightdm")
        self.assertEqual(socket["Socket"]["SocketMode"], "0660")
        self.assertEqual(socket["Socket"]["SocketUser"], "root")
        self.assertIn("sockets.target", socket["Install"]["WantedBy"])
        rootfs = read("scripts/build-rootfs.sh")
        self.assertIn("systemctl enable jh7110-oobe-backend.socket", rootfs)
        # The daemon itself is started by a connection to that socket and by
        # nothing else.  An [Install] section would let presets - or anyone
        # running `systemctl enable` - turn it into a root daemon that runs on
        # every boot of every board, including the ones that never show the
        # setup wizard at all.
        service = configparser.ConfigParser(interpolation=None)
        service.read(ROOT / "rootfs/overlay/etc/systemd/system/jh7110-oobe-backend.service")
        self.assertNotIn("Install", service)
        self.assertEqual(
            service["Service"]["ExecStart"], "/usr/libexec/jh7110-oobe-backend"
        )
        self.assertIn("jh7110-oobe-backend.socket", service["Unit"]["Requires"])
        # The socket is not readable by anyone else, and the daemon checks the
        # peer on top of that.
        self.assertIn("SO_PEERCRED", read("rootfs/overlay/usr/libexec/jh7110-oobe-backend"))
        # A GTK3 wizard through PyGObject is the whole of the graphical stack it
        # needs, and it is a hard dependency of the image rather than something
        # the package set happens to bring in.
        desktop_packages = read("rootfs/packages/desktop.list").splitlines()
        for package in ("python3", "python3-gi", "gir1.2-gtk-3.0"):
            self.assertIn(package, desktop_packages)
        for package in ("lightdm", "lightdm-gtk-greeter", "accountsservice", "fonts-noto-cjk"):
            self.assertIn(package, desktop_packages)

    def test_root_stays_locked_and_the_desktop_account_has_sudo(self):
        # The image ships root locked and no human account at all.  The account
        # the first-run setup creates is the only way in, and it is the one
        # that can use sudo - so root has to stay unreachable from the greeter,
        # from sshd and from the tool that creates it.
        self.assertIn("passwd --lock root", read("scripts/build-rootfs.sh"))
        account = read("rootfs/overlay/usr/libexec/jh7110-account")
        self.assertIn(
            "readonly DESKTOP_GROUPS=(sudo video render audio netdev plugdev bluetooth dialout)",
            account,
        )
        self.assertIn("the desktop account must not be root", account)
        # A password is never an argument: arguments show up in `ps`, in the
        # journal and in a shell history, and a password read from standard
        # input shows up in none of them.
        self.assertIn("IFS= read -r password", account)
        self.assertNotIn("--password", account)
        # chpasswd is the only thing that ever sees it, through a pipe.
        self.assertIn("| chpasswd", account)
        # The greeter lists the account the setup created instead of offering a
        # name box, whose only extra name would be root.
        lightdm = read("rootfs/overlay/etc/lightdm/lightdm.conf.d/50-jh7110.conf")
        self.assertIn("greeter-hide-users=false", lightdm)
        self.assertIn("greeter-show-manual-login=false", lightdm)
        self.assertNotIn("autologin-user", lightdm)
        # And sshd refuses root even if a password is ever set for it.  Debian
        # ships an `Include` at the top of sshd_config, so a drop-in is the
        # only way to set this without editing a file a package owns.
        sshd = {}
        for line in read("rootfs/overlay/etc/ssh/sshd_config.d/90-jh7110.conf").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                keyword, _, value = line.partition(" ")
                sshd[keyword] = value.strip()
        self.assertEqual(sshd["PermitRootLogin"], "no")
        # The account the setup creates logs in over ssh with the password it
        # was given, and root is refused above: the group of accounts that can
        # log in is every ordinary one and nothing else.
        self.assertEqual(sshd["PasswordAuthentication"], "yes")
        for directive in ("AllowUsers", "AllowGroups", "DenyUsers", "DenyGroups"):
            self.assertNotIn(directive, sshd)
        # The account model is a property of the image, declared in the profile
        # every board shares and checked before a build starts.
        common = read("configs/common.conf")
        self.assertIn("ACCOUNT_MODEL=admin-user", common)
        self.assertIn("DEFAULT_USER=jh7110", common)
        self.assertIn("ACCOUNT_MODEL", read("scripts/validate-profile.sh"))
        # lightdm reads the account list from accountsservice.
        self.assertIn("accountsservice", read("rootfs/packages/desktop.list"))

    def test_hostname_and_hosts_are_written_together(self):
        # The board's name lives in two files, and sudo resolves it through the
        # second one: a first boot that only sets /etc/hostname is the "sudo:
        # unable to resolve host" warning on every later command.
        for script in ("jh7110-prepare", "jh7110-console-setup"):
            script_text = read(f"rootfs/overlay/usr/libexec/{script}")
            self.assertIn("jh7110_set_system_hostname", script_text)
            self.assertNotIn("hostnamectl set-hostname", script_text)
        library = read("rootfs/overlay/usr/lib/jh7110/common.sh")
        self.assertIn('"$JH7110_ETC/hostname"', library)
        self.assertIn('"$JH7110_ETC/hosts"', library)
        self.assertIn("getent hosts", library)
        # The image ships its own identity: mmdebstrap copies the build host's
        # /etc/hostname and /etc/hosts in, which is both a runner-dependent
        # image and a name the board's hosts file has never heard of.
        rootfs = read("scripts/build-rootfs.sh")
        self.assertIn("jh7110_write_hostname_files", rootfs)
        self.assertIn('install_board_config "$rootfs_dir"', rootfs)
        self.assertIn("DEFAULT_HOSTNAME=$DEFAULT_HOSTNAME", read("scripts/lib/board-config.sh"))
        self.assertIn(': > "$rootfs_dir/etc/hosts"', rootfs)
        for board, token in (("mars", "mars"), ("visionfive2", "vf2")):
            self.assertIn(
                f"DEFAULT_HOSTNAME=jh7110-{token}", read(f"configs/{board}.conf")
            )

    def test_kernel_console_required(self):
        script = read("scripts/build-kernel.sh")
        for symbol in ("VT_CONSOLE", "FRAMEBUFFER_CONSOLE", "DRM_FBDEV_EMULATION", "USB_HID"):
            self.assertIn(symbol, script)
        self.assertIn('required BSP option missing', script)
        self.assertIn('--module ZRAM', script)
        self.assertIn('CONFIG_ZRAM=m', script)

    def test_safe_login(self):
        config = read("rootfs/overlay/etc/X11/xorg.conf.d/20-jh7110-safe-desktop.conf")
        self.assertIn('Driver "modesetting"', config)
        self.assertIn('Option "AccelMethod" "none"', config)
        self.assertNotIn("BusID", config)
        self.assertIn("TimeoutStartSec=30", read("scripts/build-gpu-package.sh"))

    def test_the_desktop_configuration_parses(self):
        # LightDM reads this as an ini file and ignores any line it does not
        # understand, which is the worst way to be wrong: a key with a typo in
        # it takes effect by not taking effect, and the setting it was supposed
        # to change stays at whatever the default is.  The file is parsed here
        # and its keys are checked against the ones that exist, so a mistake is
        # a failure and not a silently different desktop.
        known = {
            "xserver-command",
            "user-session",
            "greeter-session",
            "greeter-hide-users",
            "greeter-show-manual-login",
            "allow-guest",
        }
        lightdm = configparser.RawConfigParser(strict=True)
        lightdm.read_string(
            read("rootfs/overlay/etc/lightdm/lightdm.conf.d/50-jh7110.conf")
        )
        self.assertEqual(lightdm.sections(), ["Seat:*"])
        self.assertEqual(set(lightdm["Seat:*"]), known)
        self.assertEqual(lightdm["Seat:*"]["xserver-command"], "/usr/libexec/jh7110-xorg")
        self.assertEqual(lightdm["Seat:*"]["user-session"], "xfce")
        # The two that decide who can get in, spelled out here because a typo
        # in either would leave the greeter offering a name box whose only
        # extra name is root.
        self.assertEqual(lightdm["Seat:*"]["greeter-hide-users"], "false")
        self.assertEqual(lightdm["Seat:*"]["greeter-show-manual-login"], "false")
        self.assertEqual(lightdm["Seat:*"]["allow-guest"], "false")

    def test_the_window_manager_compositor_stays_off(self):
        # xfwm4's compositor is the one desktop setting this image ships, and
        # it is off: on the software-rendered X11 path every window move
        # becomes another full-screen repaint through llvmpipe.  The default
        # for the property is on, so nothing keeps it off except this file --
        # and a misspelled property name does not fail, it quietly composites
        # again.  Read the tree instead of the text so a typo is a failure, and
        # pin the channel the way xfconf resolves it: from the file name.
        path = "rootfs/overlay/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml"
        self.assertEqual(Path(path).stem, "xfwm4")
        channel = ElementTree.fromstring(read(path))
        self.assertEqual(channel.tag, "channel")
        self.assertEqual(channel.get("name"), "xfwm4")
        general = channel.find("property[@name='general']")
        self.assertIsNotNone(general, "the general property is missing")
        self.assertEqual(general.get("type"), "empty")
        settings = {
            property_.get("name"): (property_.get("type"), property_.get("value"))
            for property_ in general.findall("property")
        }
        self.assertEqual(settings, {"use_compositing": ("bool", "false")})

    def test_the_chroot_payload_is_one_string(self):
        # The customisation script is one single-quoted argument, so a single
        # quote anywhere inside it ends the argument early and turns the rest
        # of the block into extra words on the command line - which bash
        # accepts, and which then runs something that is not the script that
        # was written.  Nothing inside may use one.
        payload, start = chroot_payload()
        self.assertGreater(len(payload), 50, "the chroot payload looks truncated")
        for offset, line in enumerate(payload, start=start + 2):
            self.assertNotIn("'", line, f"line {offset} would close the payload early")

    def test_base_installs_the_configured_language_filters(self):
        bootstrap = read("scripts/lib/bootstrap.sh")
        self.assertIn("for locale in $SUPPORTED_LOCALES", bootstrap)
        self.assertIn("path-exclude=/usr/share/locale/*/LC_MESSAGES/*.mo", bootstrap)
        self.assertIn("path-include=/usr/share/locale/$language*/LC_MESSAGES/*.mo", bootstrap)
        self.assertIn("/etc/dpkg/dpkg.cfg.d/60-jh7110-languages", bootstrap)
        self.assertIn("/usr/share/locale/zh_CN/LC_MESSAGES/xfce4-session.mo",
                      read("scripts/build-rootfs.sh"))

    def test_the_payload_looks_for_its_own_files_where_the_overlay_puts_them(self):
        # The payload runs inside the chroot, at the end of a rootfs install
        # that takes most of an hour, and a path that is not there ends the
        # build with nothing but an exit status.  The overlay is what puts this
        # project's files into that chroot, so the path a check names has to be
        # the path the overlay ships - which is what a check written from
        # memory gets wrong.  A file a package provides instead would be listed
        # here, as would one the payload creates itself.
        elsewhere = {
            "/opt/jh7110/pvr/bin/egl-check",  # installed by jh7110-pvr-mesa
            "/var/log/jh7110-oobe.log",  # created by the install above it
            "/etc/apt/mirrors/jh7110-debian.list",  # generated by jh7110-mirror auto
            "/etc/apt/mirrors/jh7110-security.list",
            "/etc/dpkg/dpkg.cfg.d/60-jh7110-languages",  # generated during bootstrap
        }
        payload, _start = chroot_payload()
        named = {
            word.rstrip('")')  # a check that names the path inside a command
            for line in payload
            for word in line.split()
            if word.startswith("/") and "jh7110" in word
        }
        named -= elsewhere
        self.assertGreater(len(named), 10, f"the payload scan found little: {named}")
        for path in sorted(named):
            self.assertTrue(
                (ROOT / "rootfs/overlay" / path.lstrip("/")).exists(),
                f"{path} is not in the overlay at that path",
            )

    def test_runtime_probe_uses_systemd_executable(self):
        script = read("scripts/install-kernel-into-rootfs.sh")
        self.assertIn("/usr/lib/systemd/systemd --version", script)
        self.assertNotIn("/sbin/init --version", script)


if __name__ == "__main__":
    unittest.main()
