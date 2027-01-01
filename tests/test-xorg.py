#!/usr/bin/env python3
"""Exercise LightDM's X server protocol without requiring a DRM device."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

OVERLAY = Path(__file__).resolve().parents[1] / "rootfs/overlay"
ARGS = [":3", "-seat", "seat0", "-auth", "/run/lightdm/root/:3", "-nolisten", "tcp", "vt7"]


class XServer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_dir = self.root / "run/jh7110-xorg"
        self.run_dir.parent.mkdir()
        self.write("proc/cmdline", "root=PARTUUID=test rw")
        for name in ("etc/X11/xorg.conf.d/20-jh7110-safe-desktop.conf",
                     "usr/share/jh7110/xorg-glamor/20-jh7110.conf"):
            self.write(name, (OVERLAY / name).read_text())
        self.write("sys/class/drm/card1-HDMI-A-1/status", "connected")
        self.write("dev/dri/card0")
        self.write("dev/dri/card1")
        text = (OVERLAY / "usr/libexec/jh7110-xorg").read_text()
        text = text.replace('Path("/', f'Path("{self.root}/')
        text = text.replace('"/usr/lib/xorg/Xorg"', f'"{self.root}/Xorg"')
        text = text.replace("PROBE_TIMEOUT = 6", "PROBE_TIMEOUT = 0.5 if os.getenv('SCENARIO') == 'probe-timeout' else 5")
        text = text.replace("START_TIMEOUT = 15", "START_TIMEOUT = 0.8 if os.getenv('SCENARIO') == 'hang' else 5")
        self.write("launcher", text)
        self.write("opt/jh7110/pvr/bin/egl-check", """#!/bin/sh
echo "$@" >> probes
case "$SCENARIO" in
    probe-timeout) exec sleep 10 ;;
    probe-failed) exit 1 ;;
    software) exit 3 ;;
esac
exit 0
""")
        self.write("Xorg", f"#!{sys.executable}\n" + r'''
import json, os, signal, sys, time
from pathlib import Path

args = sys.argv[1:]
mode = os.environ["SCENARIO"]
with open("launches", "a") as output:
    keys = ("LD_LIBRARY_PATH", "KMSDEVICE", "MESA_LOADER_DRIVER_OVERRIDE", "LIBGL_DRIVERS_PATH")
    print(json.dumps([args, [os.environ.get(key) for key in keys]]), file=output)
if "-displayfd" not in args:
    sys.exit(0)
if mode == "exit":
    sys.exit(1)
if mode == "hang":
    time.sleep(10)
log = Path(args[args.index("-logfile") + 1])
renderer = "llvmpipe" if mode == "llvmpipe" else "PowerVR BXE-4-32"
if mode != "stale":
    text = f"(II) modeset(0): glamor X acceleration enabled on {renderer}\n"
    if mode != "disabled":
        text += "(II) modeset(0): glamor initialized\n"
    log.write_text(text)
signal.signal(signal.SIGHUP, lambda *a: Path("reset").touch())
signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
fd = int(args[args.index("-displayfd") + 1])
os.write(fd, b"0" if mode == "wrong-display" else b"3")
time.sleep(.02)
os.write(fd, b"\n")
os.close(fd)
os.kill(os.getppid(), signal.SIGUSR1)
if mode == "crash":
    while not Path("crash-now").exists():
        time.sleep(.01)
    sys.exit(1)
time.sleep(8)
''')
        self.signals = []
        saved = signal.signal(signal.SIGUSR1, lambda *args: self.signals.append(True))
        self.addCleanup(signal.signal, signal.SIGUSR1, saved)

    def write(self, name, contents=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        path.chmod(0o755)

    def start(self, mode, args=ARGS):
        # Like LightDM, ignore SIGUSR1 in the process exec'ing the X server.
        proc = subprocess.Popen(
            [sys.executable, "-I", "launcher", *args], cwd=self.root,
            env={"PATH": "/usr/bin:/bin", "SCENARIO": mode}, stderr=subprocess.PIPE,
            preexec_fn=lambda: signal.signal(signal.SIGUSR1, signal.SIG_IGN))
        self.addCleanup(self.stop, proc)
        return proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
        proc.communicate(timeout=4)

    def launches(self):
        return [json.loads(line) for line in (self.root / "launches").read_text().splitlines()]

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(predicate())

    def fallback(self, mode, args=ARGS):
        proc = self.start(mode, args)
        _, err = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(self.launches()[-1], [args, [None] * 4])
        self.assertIn("software", (self.run_dir / "status").read_text())
        self.assertEqual((self.run_dir / "hostname-3").read_text().strip(), os.uname().nodename)
        self.assertFalse(self.signals)

    def test_success_needs_scanout_and_xorg_confirmation_and_relays_signals(self):
        proc = self.start("hardware")
        self.wait_for(lambda: self.signals)
        self.assertEqual(len(self.signals), 1)
        self.assertEqual((self.root / "probes").read_text().strip(), f"--gbm {self.root}/dev/dri/card1")
        args, env = self.launches()[0]
        self.assertEqual(args[:len(ARGS)], ARGS)
        lib = f"{self.root}/opt/jh7110/pvr/lib"
        self.assertEqual(env, [lib, f"{self.root}/dev/dri/card1", "pvr", lib + "/dri"])
        self.assertIn("PowerVR glamor", (self.run_dir / "status").read_text())
        self.assertEqual((self.run_dir / "hostname-3").read_text().strip(), os.uname().nodename)
        proc.send_signal(signal.SIGHUP)
        self.wait_for((self.root / "reset").exists)
        self.stop(proc)
        self.assertFalse((self.run_dir / "failed").exists())

    def test_no_hardware_or_manual_override_skips_probe(self):
        self.fallback("hardware", [*ARGS, "-config", "local.conf"])
        self.write("etc/jh7110/disable-gpu")
        self.fallback("hardware")
        (self.root / "etc/jh7110/disable-gpu").unlink()
        self.write("proc/cmdline", "rw jh7110.gpu=off quiet")
        self.fallback("hardware")
        self.write("proc/cmdline", "rw")
        self.write("etc/X11/xorg.conf.d/90-local.conf")
        self.fallback("hardware")
        (self.root / "etc/X11/xorg.conf.d/90-local.conf").unlink()
        (self.root / "dev/dri/card1").unlink()
        self.fallback("hardware")
        self.assertFalse((self.root / "probes").exists())

    def test_start_failures_do_not_loop_or_leak_environment(self):
        for mode in ("probe-failed", "software", "probe-timeout", "exit", "hang", "wrong-display",
                     "llvmpipe", "disabled", "stale"):
            with self.subTest(mode=mode):
                self.write("run/jh7110-xorg/Xorg.log",
                           "modeset(0): glamor X acceleration enabled on PowerVR\n"
                           "modeset(0): glamor initialized\n")
                self.fallback(mode)
                self.assertTrue((self.run_dir / "failed").exists())
                probes = (self.root / "probes").read_text()
                self.fallback("hardware")
                self.assertEqual((self.root / "probes").read_text(), probes)
                (self.run_dir / "failed").unlink()

    def test_post_ready_crash_disables_further_probes(self):
        proc = self.start("crash")
        self.wait_for(lambda: self.signals)
        self.write("crash-now")
        proc.communicate(timeout=4)
        self.assertEqual(len(self.signals), 1)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue((self.run_dir / "failed").exists())
        self.signals.clear()
        self.fallback("hardware")


class LocalDisplay(unittest.TestCase):
    def test_greeter_and_user_session_only_refresh_the_renamed_local_display(self):
        helper = "etc/X11/Xsession.d/15jh7110-local-display"
        self.assertIn("sh /" + helper, (OVERLAY / "usr/libexec/jh7110-greeter").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = (OVERLAY / helper).read_text().replace("/run/jh7110-xorg/", tmp + "/")
            (folder / "hostname-3").write_text("jh7110-mars\n")
            (folder / "hostname").write_text('#!/bin/sh\necho "$AFTER"\n')
            (folder / "xauth").write_text("""#!/bin/sh
case "$*" in
    "-i list jh7110-mars/unix:3")
        printf '%s %s %032d\\n' old MIT-MAGIC-COOKIE-1 0
        printf '%s %s %032d\\n' old OTHER 0
        ;;
    "-q source -")
        awk '$1 == "add" && $2 == ":3" && $3 == "MIT-MAGIC-COOKIE-1" { n++ }
             END { if (NR == 1 && n == 1) print "updated" }' > result
        ;;
    *) echo unexpected > result ;;
esac
""")
            for name in ("xauth", "hostname"):
                (folder / name).chmod(0o755)
            for display, name, refresh in ((":3", "jh7110-mars", False), (":2", "new", False),
                                           ("localhost:3", "new", False), (":3/1", "new", False),
                                           (":3.", "new", False), (":3.0.1", "new", False),
                                           (":3.x", "new", False), (":3.0", "new", True),
                                           (":3", "new", True)):
                with self.subTest(display=display, name=name):
                    output = folder / "result"
                    output.unlink(missing_ok=True)
                    run = subprocess.run(["sh", "-ec", script], cwd=folder, check=True,
                                         env=dict(PATH=tmp + ":" + os.environ["PATH"],
                                                  DISPLAY=display, AFTER=name),
                                         text=True, capture_output=True)
                    self.assertEqual(run.stdout + run.stderr, "")
                    self.assertEqual(output.exists(), refresh)
                    if refresh:
                        self.assertEqual(output.read_text(), "updated\n")

    def test_completed_setup_refreshes_before_a_second_greeter(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "oobe.done").touch()
            helper = folder / "display"
            helper.write_text("echo refresh >> calls\n")
            greeter = folder / "greeter"
            greeter.write_text("#!/bin/sh\necho greeter >> calls\n")
            greeter.chmod(0o755)
            wrapper = (OVERLAY / "usr/libexec/jh7110-greeter").read_text().replace(
                "/etc/X11/Xsession.d/15jh7110-local-display", '"$HOME/display"')
            subprocess.run(["bash", "-c", wrapper], cwd=folder, check=True,
                           env=dict(PATH=os.environ["PATH"], HOME=tmp, DISPLAY=":0",
                                    JH7110_STATE_DIR=tmp, JH7110_REAL_GREETER=str(greeter)))
            self.assertEqual((folder / "calls").read_text().splitlines(), ["refresh", "greeter"])


if __name__ == "__main__":
    unittest.main()
