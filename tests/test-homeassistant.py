#!/usr/bin/env python3
"""The optional Home Assistant installation: what it may and may not do.

Home Assistant is the one thing in this image that is installed by a command
rather than by the build, which means most of what can go wrong happens on a
board nobody is watching: a unit that starts before its interpreter exists, an
upgrade that writes into the release it is replacing, a rollback with nothing
to roll back to, a configuration directory that an install overwrites along
with everything the administrator had configured in it.

The rules that keep those from happening are spread across a unit file, a
preset, a shell library and a CLI, and the point of this file is that they are
checked as one thing.  The static half asserts the contract between the pieces
- the paths the unit creates are the paths the CLI writes, the service the CLI
enables is the service the preset disables - and the behaviour half runs the
real library in a sandbox and checks that an upgrade really is a symlink move
and that a removal really does refuse to delete the last release.

Nothing here needs root, a board or a network.
"""
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OVERLAY = REPO / "rootfs/overlay"
CLI = OVERLAY / "usr/bin/jh7110-ha"
LIB = OVERLAY / "usr/lib/jh7110/homeassistant.sh"
UNIT = OVERLAY / "etc/systemd/system/jh7110-ha.service"
PRESET = OVERLAY / "etc/systemd/system-preset/50-jh7110.preset"
BUILD_ROOTFS = REPO / "scripts/build-rootfs.sh"
DOC = REPO / "docs/homeassistant.md"

SERVICE = "jh7110-ha.service"
PREFIX = "/opt/homeassistant"
CONFIG = "/var/lib/homeassistant"


def read(path):
    return (REPO / path).read_text(encoding="utf-8")


class ShippedFiles(unittest.TestCase):
    """What the image has to contain for the command to exist at all."""

    def test_the_cli_is_on_the_path_and_executable(self):
        self.assertTrue(CLI.is_file(), "usr/bin/jh7110-ha is missing")
        mode = CLI.stat().st_mode
        self.assertTrue(mode & 0o111, "jh7110-ha is shipped without an execute bit")

    def test_the_library_ships_beside_the_other_jh7110_helpers(self):
        self.assertTrue(LIB.is_file(), "usr/lib/jh7110/homeassistant.sh is missing")

    def test_the_unit_and_the_preset_ship(self):
        self.assertTrue(UNIT.is_file(), "the service unit is missing")
        self.assertTrue(PRESET.is_file(), "the preset file is missing")

    def test_no_bytecode_is_shipped(self):
        # The image is built from a checkout and pyc files carry absolute paths
        # of the machine that made them; tests/test-shipped-python.py covers the
        # whole overlay, and this is the reminder for anyone editing by hand.
        self.assertFalse((OVERLAY / "usr/bin/__pycache__").exists())


class BuildIntegration(unittest.TestCase):
    """The three places a new shipped file has to be registered."""

    def test_the_build_makes_the_cli_executable(self):
        script = read("scripts/build-rootfs.sh")
        self.assertIn(
            '"$rootfs_dir/usr/bin/jh7110-ha"',
            script,
            "build-rootfs.sh does not set the mode on jh7110-ha; a checkout with "
            "a stricter umask would ship it non-executable",
        )

    def test_the_build_asserts_the_unit_stays_disabled(self):
        script = read("scripts/build-rootfs.sh")
        # The board repeats the preset pass on its first boot, so the build has
        # to read back the state the next boot acts on rather than the one it
        # just set.  This is the check that catches a preset rule going missing.
        block = script[script.index("for service in") :]
        block = block[: block.index("do")]
        self.assertIn(SERVICE, block)


class UnitContract(unittest.TestCase):
    """The unit is what has to stay true for the service to start safely."""

    def setUp(self):
        self.unit = UNIT.read_text(encoding="utf-8")

    def test_it_runs_through_the_current_symlink(self):
        self.assertIn(f"ExecStart={PREFIX}/current/bin/hass", self.unit)

    def test_it_is_guarded_against_a_board_that_never_installed_it(self):
        self.assertIn(f"ConditionPathExists={PREFIX}/current", self.unit)

    def test_it_runs_as_a_dedicated_account(self):
        self.assertIn("User=homeassistant", self.unit)
        self.assertIn("Group=homeassistant", self.unit)

    def test_its_state_directory_is_the_config_directory_the_cli_uses(self):
        # systemd creates /var/lib/<name>; the CLI has to write the same one or
        # the service starts with a directory it cannot open.
        match = re.search(r"^StateDirectory=(\S+)$", self.unit, re.M)
        self.assertIsNotNone(match, "the unit does not declare StateDirectory")
        self.assertEqual(f"/var/lib/{match.group(1)}", CONFIG)

    def test_it_never_becomes_a_boot_dependency(self):
        # A board that never installs Home Assistant must not wait for it, and
        # network-online.target on this image is a trap: NetworkManager
        # satisfies it in seconds while systemd-networkd-wait-online is still
        # waiting out its 120 second timeout.
        self.assertNotIn("network-online.target", self.unit)
        self.assertNotIn("graphical.target", self.unit)
        self.assertNotIn("WantedBy=multi-user.target", self.unit.split("[Install]")[0])

    def test_it_is_hardened_without_losing_the_devices_it_needs(self):
        for directive in (
            "NoNewPrivileges=yes",
            "PrivateTmp=yes",
            "ProtectSystem=strict",
            "ProtectHome=yes",
            "ReadWritePaths=" + CONFIG,
        ):
            self.assertIn(directive, self.unit)
        # A Zigbee stick or an IR blaster plugged into this board has to be
        # visible inside the service; a private /dev is the one setting that
        # would hide it, so it must not be there.
        self.assertNotIn("PrivateDevices=yes", self.unit)
        self.assertNotIn("MemoryDenyWriteExecute=yes", self.unit)

    def test_the_service_may_write_where_it_installs_integration_requirements(self):
        # Home Assistant installs an integration's requirements the first time
        # that integration is set up, into the environment it is running from.
        # `otp` is part of `default_config`, so this happens on the first start
        # of a board with the configuration the installer writes, and with
        # ProtectSystem=strict in force the path has to be named here or that
        # install fails with `Read-only file system` and core initialization
        # aborts into recovery mode - which is what a real board did.
        match = re.search(r"^ReadWritePaths=(.+)$", self.unit, re.M)
        self.assertIsNotNone(match, "the unit does not declare ReadWritePaths")
        self.assertIn(f"{PREFIX}/releases", match.group(1).split())

    def test_the_requirements_it_installs_reach_an_index_this_board_can_reach(
        self,
    ):
        # The same installs as the test above, one step earlier.  They run
        # `uv pip install`, and uv takes its indexes from the environment
        # rather than from pip's configuration file, so the installer's
        # carefully chosen mirror does not apply to them.  Without this line
        # they go to pypi.org, which a real board could not finish: the
        # frontend wheel alone is 302 MiB and had not arrived after three
        # minutes, where the same wheel through the mirror takes thirty
        # seconds.  The HTTP component binds 8123 before that install and only
        # starts listening after it, so the symptom is not a slow start but a
        # service that looks installed and answers nothing.
        default = re.search(r"^Environment=UV_DEFAULT_INDEX=(\S+)$", self.unit, re.M)
        self.assertIsNotNone(default, "the unit does not point uv at an index")
        self.assertNotIn("pypi.org", default.group(1))

    def test_the_riscv64_index_is_kept_out_of_these_installs(self):
        # The installer needs that index, and these installs must not have it -
        # the opposite of what would look tidy.  Every file it advertises is
        # hosted on github.com, which this board cannot open a connection to,
        # so uv finds a riscv64 wheel there, prefers it over the source
        # distribution the mirror offers, and then cannot fetch it: three
        # retries over eighty seconds and a failure.  A real board lost
        # `cached-ipaddress`, `cffi` and `numpy` exactly that way while every
        # package the mirror alone carried installed without complaint.
        #
        # Built locally instead, which is slow for `numpy` and is the price of
        # an install that finishes.  UV_FIND_LINKS is how an administrator
        # supplies wheels instead, and the test below is what points it at the
        # directory the installer already keeps.
        self.assertNotIn("riseproject", self.unit)

    def test_the_wheels_the_installer_built_are_reused_by_these_installs(self):
        # The installer keeps every wheel it builds so that a retry does not
        # build them twice.  These installs compile from the same sources -
        # `cffi` is the one both reach - so they read the same directory, and
        # nothing on this board is built twice.  It is also where an
        # administrator drops a wheel fetched from somewhere uv cannot reach,
        # which is the only way `numpy` and `av` arrive here at all: neither
        # has a riscv64 wheel on either index, so both are built from source
        # or not at all.
        match = re.search(r"^Environment=UV_FIND_LINKS=(\S+)$", self.unit, re.M)
        self.assertIsNotNone(match, "the unit does not declare UV_FIND_LINKS")
        self.assertEqual(match.group(1), f"{PREFIX}/wheelhouse")

    def test_the_stop_timeout_leaves_room_to_flush_the_database(self):
        match = re.search(r"^TimeoutStopSec=(\d+)$", self.unit, re.M)
        self.assertIsNotNone(match)
        self.assertGreaterEqual(int(match.group(1)), 60)


class PresetPolicy(unittest.TestCase):
    def test_home_assistant_is_disabled_by_the_image(self):
        # A unit with an [Install] section that no preset rule matches is
        # enabled by default, on every board, whether or not it was installed.
        self.assertRegex(
            PRESET.read_text(encoding="utf-8"),
            rf"(?m)^disable {re.escape(SERVICE)}$",
        )


class CliContract(unittest.TestCase):
    """The CLI's own contract with its documentation and its callers."""

    def setUp(self):
        self.cli = CLI.read_text(encoding="utf-8")

    def test_the_documented_commands_are_all_implemented(self):
        # Parsed rather than searched for: `stop` is the middle alternative of
        # `start|stop|restart`, so a pattern anchored at the start of a case
        # label would miss it and the test would pass while the dispatch was
        # wrong in the other direction.
        case_block = self.cli.split('case "$command" in', 1)[1].split("esac", 1)[0]
        patterns = set()
        for line in case_block.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or ")" not in line:
                continue
            patterns.update(part.strip() for part in line.split(")", 1)[0].split("|"))
        for command in (
            "install",
            "upgrade",
            "install-tuya-local",
            "status",
            "logs",
            "start",
            "stop",
            "restart",
            "rollback",
            "releases",
            "remove",
            "config",
            "doctor",
            "help",
        ):
            self.assertIn(command, patterns, f"{command} is not dispatched by the CLI")

    def test_it_sources_the_shared_library_rather_than_a_copy(self):
        self.assertIn('source "$JH7110_LIB/homeassistant.sh"', self.cli)

    def test_it_refuses_to_run_destructive_commands_as_a_user(self):
        self.assertIn("require_root", self.cli)
        for command in ("install", "rollback", "remove"):
            self.assertRegex(self.cli, rf"require_root {command}")

    def test_it_does_not_pass_secrets_on_a_command_line(self):
        # tests/test-console-and-ssh.py enforces this repository-wide; naming it
        # here as well keeps the rule next to the code most likely to break it.
        for path in (CLI, LIB):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(^|\s)--?password[= ]")
            self.assertNotIn("DEFAULT_PASSWORD", text)


class SafetyRules(unittest.TestCase):
    """The specific ways this could damage a board that is already working."""

    def setUp(self):
        self.cli = CLI.read_text(encoding="utf-8")
        self.lib = LIB.read_text(encoding="utf-8")

    def test_it_never_replaces_the_system_interpreter(self):
        # The interpreter is built with `make altinstall` into a prefix of its
        # own.  Anything that installs an unversioned `python3` would take over
        # the one apt and the desktop depend on.
        self.assertIn("make altinstall", self.lib)
        self.assertNotIn("make install\n", self.lib)
        for forbidden in ("update-alternatives", "python3 -m venv /usr", "rm -f /usr/bin/python3"):
            self.assertNotIn(forbidden, self.lib)

    def test_the_database_never_lands_in_root_s_home(self):
        self.assertNotIn("/root/", self.cli)
        self.assertNotIn("/root/", self.lib)

    def test_it_does_not_ship_or_write_a_tuya_key(self):
        for text in (self.cli, self.lib):
            lowered = text.lower()
            for needle in ("tuya_key", "tuya_secret", "access_secret", "local_key="):
                self.assertNotIn(needle, lowered)

    def test_tuya_local_is_pinned_to_a_tag_and_never_to_a_branch(self):
        self.assertIn("refs/tags/", self.cli)
        self.assertNotIn("--branch main", self.cli)
        self.assertNotIn("refs/heads/", self.cli)

    def test_nothing_is_written_into_a_running_release(self):
        # An upgrade builds a new directory and moves a symlink; a pip install
        # pointed at the live release would replace the interpreter under a
        # running service.
        self.assertNotRegex(
            self.lib,
            r'pip"?\s+install[^\n]*"\$JH7110_HA_PREFIX/current',
        )

    def test_removing_a_release_is_guarded(self):
        self.assertIn("refusing to remove the last installed release", self.cli)
        self.assertRegex(self.cli, r"release \$target is running")


def install_stubs(root):
    """Stand-ins for the board-only commands the tests cannot really run.

    `id` is the important one.  Every destructive subcommand refuses to run
    unless it is root, and the tests are not - so without this the refusal
    paths could never be reached and the tests would be checking the one
    behaviour that is not interesting.  Faking the answer to `id -u` is what
    lets everything after the check be exercised.

    The rest keep the tests off the network and off the host's filesystem:
    `apt-get` because nothing in a test may install a package, `install` and
    `chown` because the real ones would try to hand a directory to an account
    that does not exist here.  `install` drops the ownership arguments rather
    than the modes, so a test can still check what a file was chmodded to but
    nothing here asserts who owns it; `chown` is the exception, because who
    owns a release *is* the thing being checked - it writes its arguments to
    CHOWN_LOG so a test can read back which directory was handed to which
    account.
    """
    stubs = root / "bin"
    stubs.mkdir(parents=True, exist_ok=True)
    stub = stubs / "id"
    stub.write_text(
        "#!/bin/sh\n"
        'if [ "${1:-}" = "-u" ]; then printf "0\\n"; exit 0; fi\n'
        'exec /usr/bin/id "$@"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    # apt-get records what it was asked for and does nothing: no test may
    # install a package, and what the library promises here is which
    # subcommands it reaches for and in what order - the lists before the
    # install, and only when there are none.
    apt = stubs / "apt-get"
    apt.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "${APT_LOG:-/dev/null}"\n'
        'if [ "${1:-}" = "update" ] && [ -n "${APT_UPDATE_FAILS:-}" ]; then\n'
        "  exit 100\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    apt.chmod(0o755)

    # `install -d -o user -g group -m mode DIR...` is the only form the library
    # uses.  -o and -g are accepted and dropped: the account they name belongs
    # to the board, not to the sandbox.
    install = stubs / "install"
    install.write_text(
        "#!/bin/sh\n"
        "dirs=''\n"
        "mode=755\n"
        "while [ $# -gt 0 ]; do\n"
        "  case \"$1\" in\n"
        "    -o|-g) shift ;;\n"
        "    -m) mode=$2; shift ;;\n"
        "    -d) ;;\n"
        "    *) dirs=\"$dirs $1\" ;;\n"
        "  esac\n"
        "  shift\n"
        "done\n"
        "rc=0\n"
        "for d in $dirs; do mkdir -p \"$d\" && chmod \"$mode\" \"$d\" || rc=1; done\n"
        "exit $rc\n",
        encoding="utf-8",
    )
    install.chmod(0o755)

    chown = stubs / "chown"
    chown.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "${CHOWN_LOG:-/dev/null}"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    chown.chmod(0o755)

    # The board has GNU coreutils and reaches the internet; the machine running
    # these tests may have neither.  sha256sum is mapped onto the shasum that
    # macOS does ship - same format, same exit codes - and curl copies a file
    # the test prepared instead of fetching one.  What is being tested is the
    # logic around them: refuse a mismatch, refuse the wrong archive, reuse
    # what was already downloaded.
    sha = stubs / "sha256sum"
    sha.write_text(
        "#!/bin/sh\n"
        "check=''\n"
        "status=''\n"
        "file=''\n"
        "while [ $# -gt 0 ]; do\n"
        "  case \"$1\" in\n"
        "    -c|--check) check='-c' ;;\n"
        "    -s|--status) status='-s' ;;\n"
        "    --quiet|-w|--warn) ;;\n"
        "    *) file=$1 ;;\n"
        "  esac\n"
        "  shift\n"
        "done\n"
        "# No file means the checksum list arrives on stdin, which is how the\n"
        "# library passes it.  shasum reads stdin in check mode as well.\n"
        "if [ -n \"$file\" ]; then\n"
        "  exec shasum -a 256 $check $status \"$file\"\n"
        "fi\n"
        "exec shasum -a 256 $check $status\n",
        encoding="utf-8",
    )
    sha.chmod(0o755)

    curl = stubs / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        "# `curl ... --output DEST URL` with the body coming from $CURL_SOURCE.\n"
        "dest=''\n"
        "while [ $# -gt 0 ]; do\n"
        "  case \"$1\" in\n"
        "    --output|-o) dest=$2; shift ;;\n"
        "  esac\n"
        "  shift\n"
        "done\n"
        "[ -n \"$dest\" ] || exit 2\n"
        "[ -n \"${CURL_SOURCE:-}\" ] || exit 6\n"
        "cp \"$CURL_SOURCE\" \"$dest\"\n",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    return stubs


def sandbox_env(root):
    """An environment where every path the library touches is inside `root`."""
    env = dict(os.environ)
    env.update(
        {
            "JH7110_LIB": str(OVERLAY / "usr/lib/jh7110"),
            "JH7110_HA_PREFIX": str(root / "opt/homeassistant"),
            "JH7110_HA_CONFIG": str(root / "var/lib/homeassistant"),
            "JH7110_HA_STATE_FILE": str(root / "var/lib/jh7110/homeassistant.state"),
            # Named explicitly rather than left to default: the default is a
            # path under /etc, and a machine that has one would otherwise feed
            # it into every test on this file.
            "JH7110_HA_CONFIG_FILE": str(root / "etc/jh7110/homeassistant.conf"),
            # Pointed at the sandbox for the same reason as the rest: read
            # from the default, a test would take one branch on a machine with
            # apt lists of its own and another on one without.
            "JH7110_HA_APT_LISTS": str(root / "var/lib/apt/lists"),
            "JH7110_HA_USER": "homeassistant",
            "LC_ALL": "C",
            "PATH": f"{root / 'bin'}:{env.get('PATH', '')}",
        }
    )
    return env


def bash(script, root, check=True, env=None):
    environment = sandbox_env(root)
    if env:
        environment.update(env)
    result = subprocess.run(
        ["bash", "-c", script],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"script failed ({result.returncode}):\n{script}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def make_release(root, version):
    """A release directory complete enough for `jh7110_ha_release_exists`."""
    release = root / "opt/homeassistant/releases" / version
    (release / "bin").mkdir(parents=True, exist_ok=True)
    hass = release / "bin/hass"
    hass.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    hass.chmod(0o755)
    return release


# Enough of an interpreter for `jh7110_ha_create_release`, which only ever runs
# `python -m venv`.  The environment it fabricates has a `pip` that records the
# arguments it was given instead of resolving anything, which is what lets a
# test read back exactly what the installer asks pip for - no network, no
# compiler and no pip needed to check it.
FAKE_INTERPRETER = """#!/bin/sh
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  dir=$3
  mkdir -p "$dir/bin"
  : > "$dir/bin/hass"
  chmod 755 "$dir/bin/hass"
  cat > "$dir/bin/pip" <<'PIP'
#!/bin/sh
printf '%s\\n' "$*" >> "$JH7110_HA_PREFIX/pip.log"
case " $* " in
  *" wheel "*)
    if [ -n "${PIP_FAILS:-}" ]; then
      printf '%s\\n' "ERROR: nothing can be fetched at all" >&2
      exit 1
    fi
    if [ -n "${PIP_REFUSES_THE_EXTRA_INDEX:-}" ]; then
      case " $* " in
        *" --extra-index-url "*)
          printf '%s\\n' "ERROR: could not fetch what the second index advertised" >&2
          exit 1
          ;;
      esac
    fi
    ;;
esac
exit 0
PIP
  chmod 755 "$dir/bin/pip"
  exit 0
fi
exit 1
"""


def fake_interpreter(root):
    """Put FAKE_INTERPRETER where the library looks for the real one."""
    path = Path(
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_python_bin', root).stdout.strip()
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FAKE_INTERPRETER, encoding="utf-8")
    path.chmod(0o755)
    return path


def pip_calls(root):
    """Every pip invocation the library made, as a list of argument lists."""
    log = root / "opt/homeassistant/pip.log"
    if not log.exists():
        return []
    return [line.split() for line in log.read_text(encoding="utf-8").splitlines()]


class LibraryBehaviour(unittest.TestCase):
    """The real library, run against a sandbox."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)

    def test_release_paths_refuse_directory_traversal(self):
        outside = make_release(self.root, "2026.9.2").parent.parent / "outside"
        (outside / "bin").mkdir(parents=True)
        executable = outside / "bin/hass"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
        for value in ("../outside", "2026..9", "2026.9/../../outside", ""):
            with self.subTest(value=value):
                result = bash(
                    'source "$JH7110_LIB/homeassistant.sh"; '
                    'jh7110_ha_release_exists "$BAD_VERSION"',
                    self.root, check=False, env={"BAD_VERSION": value},
                )
                self.assertNotEqual(result.returncode, 0)
        self.assertTrue(executable.exists())

    def test_the_state_file_round_trips(self):
        bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            'jh7110_ha_state_set HA_VERSION 2026.9.2\n'
            'jh7110_ha_state_set HA_PREVIOUS 2026.9.1\n'
            'jh7110_ha_state_set HA_VERSION 2026.9.3\n',
            self.root,
        )
        got = bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            'jh7110_ha_state_get HA_VERSION\n'
            'jh7110_ha_state_get HA_PREVIOUS\n',
            self.root,
        )
        # Setting a key twice leaves one line, not two: the getter must return
        # the newest value or a rollback goes back to the wrong release.
        self.assertEqual(got.stdout.split(), ["2026.9.3", "2026.9.1"])

    def test_the_state_file_is_not_executed_when_read(self):
        state = self.root / "var/lib/jh7110/homeassistant.state"
        state.parent.mkdir(parents=True, exist_ok=True)
        marker = self.root / "pwned"
        state.write_text(f"HA_VERSION=$(touch {marker})\n", encoding="utf-8")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_state_get HA_VERSION || true', self.root)
        self.assertFalse(marker.exists(), "the state file was sourced, not parsed")

    def test_an_incomplete_release_is_not_listed(self):
        make_release(self.root, "2026.9.1")
        # A directory that exists but has no `hass` is a build that failed half
        # way; offering it as a rollback target would produce a service that
        # cannot start.
        (self.root / "opt/homeassistant/releases/2026.9.2/bin").mkdir(parents=True)
        got = bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_list_releases', self.root)
        self.assertEqual(got.stdout.split(), ["2026.9.1"])

    def test_switching_current_replaces_the_symlink_in_one_move(self):
        make_release(self.root, "2026.9.1")
        make_release(self.root, "2026.9.2")
        bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            'jh7110_ha_switch_current 2026.9.1\n'
            'jh7110_ha_switch_current 2026.9.2\n'
            'jh7110_ha_current_version\n',
            self.root,
        )
        current = self.root / "opt/homeassistant/current"
        self.assertTrue(current.is_symlink())
        self.assertEqual(os.readlink(current), str(self.root / "opt/homeassistant/releases/2026.9.2"))
        # No staging file may survive the move.
        leftovers = list((self.root / "opt/homeassistant").glob(".current.*"))
        self.assertEqual(leftovers, [])

    def test_switching_to_an_incomplete_release_fails_without_moving_anything(self):
        make_release(self.root, "2026.9.1")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_switch_current 2026.9.1', self.root)
        (self.root / "opt/homeassistant/releases/2026.9.9").mkdir(parents=True)
        result = bash(
            'source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_switch_current 2026.9.9',
            self.root,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            os.readlink(self.root / "opt/homeassistant/current"),
            str(self.root / "opt/homeassistant/releases/2026.9.1"),
        )

    def test_a_dangling_current_reports_no_version(self):
        link = self.root / "opt/homeassistant/current"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(self.root / "opt/homeassistant/releases/gone")
        result = bash(
            'source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_current_version || echo NONE',
            self.root,
        )
        self.assertEqual(result.stdout.strip(), "NONE")

    def test_the_interpreter_check_rejects_a_directory_that_is_not_a_python(self):
        prefix = self.root / "opt/homeassistant/python/3.14.7/bin"
        prefix.mkdir(parents=True)
        (prefix / "python3.14").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (prefix / "python3.14").chmod(0o755)
        result = bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            'if jh7110_ha_python_ready; then echo READY; else echo NOT-READY; fi',
            self.root,
        )
        self.assertEqual(result.stdout.strip(), "NOT-READY")

    def test_a_version_argument_that_is_not_a_version_is_refused(self):
        for bad in ("../../etc", "latest", "2026.9.2; rm -rf /", "v2026.9.2"):
            result = bash(
                f'source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_resolve_requested {bad!r} || echo REFUSED',
                self.root,
                check=False,
            )
            self.assertIn("REFUSED", result.stdout, f"{bad!r} was accepted")

    def test_the_configuration_template_eases_the_writes_to_an_sd_card(self):
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_ensure_config_dir', self.root)
        written = (self.root / "var/lib/homeassistant/configuration.yaml").read_text(
            encoding="utf-8"
        )
        # Home Assistant flushes state to the database every five seconds by
        # default.  On a board that boots from an SD card that is a write every
        # few seconds for as long as the board is powered, which is how a card
        # wears out; thirty is the interval Home Assistant's own documentation
        # suggests for flash storage.
        self.assertRegex(written, r"(?m)^recorder:$")
        self.assertRegex(written, r"(?m)^  commit_interval: 30$")
        self.assertRegex(written, r"(?m)^  purge_keep_days: 10$")

    def test_the_configuration_template_never_overwrites_an_existing_file(self):
        config = self.root / "var/lib/homeassistant"
        config.mkdir(parents=True)
        mine = "default_config:\n# mine, not the installer's\n"
        (config / "configuration.yaml").write_text(mine, encoding="utf-8")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_ensure_config_dir', self.root)
        self.assertEqual((config / "configuration.yaml").read_text(encoding="utf-8"), mine)


class PackageLists(unittest.TestCase):
    """Fetching apt's lists before asking apt to install anything.

    The image ships with an empty /var/lib/apt/lists on purpose and no timer
    that would ever fill it.  The cost of that lands on the first install: with
    no lists, `apt-get install` can only answer "Unable to locate package", for
    every package, however ordinary.  A source build on the board hit that for
    all thirteen of its dependencies at once and reported it as the board being
    unable to provide CPython at all.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-apt-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)
        self.lists = self.root / "var/lib/apt/lists"
        self.lists.mkdir(parents=True)
        self.log = self.root / "apt.log"

    def calls(self):
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def install(self, env=None):
        return bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            "jh7110_ha_install_deps test pkg || echo FAILED\n",
            self.root,
            check=False,
            env=dict({"APT_LOG": str(self.log)}, **(env or {})),
        )

    def test_a_board_with_no_lists_fetches_them_before_installing(self):
        self.assertEqual(list(self.lists.iterdir()), [])
        result = self.install()
        self.assertNotIn("FAILED", result.stdout)
        self.assertEqual(
            self.calls(),
            ["update", "install -y --no-install-recommends pkg"],
        )

    def test_a_board_that_already_has_lists_does_not_fetch_them_again(self):
        # Not an optimisation.  The lists are tens of megabytes over a link
        # this board may only reach slowly, and an install that fetched them
        # every time would spend that minute on every upgrade for nothing.
        (self.lists / "deb.debian.org_debian_dists_trixie_main_binary-riscv64_Packages").write_text(
            "", encoding="utf-8"
        )
        result = self.install()
        self.assertNotIn("FAILED", result.stdout)
        self.assertEqual(self.calls(), ["install -y --no-install-recommends pkg"])

    def test_lists_that_cannot_be_fetched_stop_the_install(self):
        result = self.install(env={"APT_UPDATE_FAILS": "1"})
        self.assertIn("FAILED", result.stdout)
        self.assertIn("could not fetch the package lists", result.stderr)
        # Installing anyway would produce thirteen "Unable to locate package"
        # lines and a failure that names the wrong cause.
        self.assertEqual(self.calls(), ["update"])


class RuntimeLibraryDeps(unittest.TestCase):
    """Apt packages Home Assistant needs at run time rather than to build one.

    Neither of these is a Python requirement, so no import error names them
    and nothing fails at the moment one goes missing.  `ffmpeg` is the older
    example: `stream`, `camera` and HomeKit Bridge shell out to it.  What a
    missing libpcap costs was then measured on a board.  DHCP discovery is a
    `default_config` component that watches for the request a device sends
    when it joins the network, and everything that registers a MAC prefix there
    is found that way - the official `tuya` integration registers eleven.
    Before it listens it compiles a BPF filter, through scapy, which loads
    libpcap with ctypes; with no libpcap on the board it logged
    `Cannot watch for dhcp packets without a functional packet filter` once
    and stopped watching, so DHCP discovery was off for every integration that
    uses it.  Installing the package made the identical call compile the
    filter.

    Both are installed by the wheel step, which is also the step a reader is
    most tempted to trim.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-rtdeps-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def deps(self):
        result = bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            'printf "%s\\n" "${JH7110_HA_WHEEL_DEPS[@]}"\n',
            self.root,
        )
        return result.stdout.split()

    def test_a_packet_filter_is_installed_for_dhcp_discovery(self):
        self.assertIn(
            "libpcap0.8t64",
            self.deps(),
            "libpcap is no longer installed, so `dhcp` cannot compile the "
            "filter it watches with and every integration that is discovered "
            "by a MAC prefix stops being discovered",
        )

    def test_the_packet_filter_is_the_shared_library_and_not_the_headers(self):
        # What scapy loads is libpcap.so through ctypes.  The -dev package
        # adds headers for compiling against it and nothing here compiles
        # against it.  The name carries the t64 suffix because Debian's time_t
        # transition renamed the package and `libpcap0.8` is in no trixie
        # index, so the familiar name is an install that fails.
        deps = self.deps()
        self.assertNotIn("libpcap-dev", deps)
        self.assertNotIn("libpcap0.8", deps)

    def test_the_integrations_that_shell_out_still_have_ffmpeg(self):
        self.assertIn("ffmpeg", self.deps())


class IntegrationDeps(unittest.TestCase):
    """The requirements of the two integrations this image recommends.

    Home Assistant installs an integration's requirements the first time that
    integration is set up, from the environment it is running in and over
    whatever network the board happens to have.  For HomeKit Bridge and
    tuya-local that puts a download behind a button in the web interface, and a
    board whose network cannot reach the index answers that click with a failed
    setup rather than with anything an install log on the board would show.
    Carrying them in the release takes the download out of that path.

    Naming them in one pip call and not the other installs nothing, which is
    what the first test here is for: the wheel step is what puts a wheel in the
    wheelhouse, and the install step reads the wheelhouse and no index at all.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-intdeps-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)
        fake_interpreter(self.root)

    def deps(self):
        # `|| exit 1` rather than a bare source, and it is what makes a syntax
        # error in that array visible instead of silent.  The array cannot hold
        # a range pin at all - `HAP-python>=5.0.0` is a redirection, so bash
        # stops at the `>` and the library never finishes loading - and because
        # the printf below still exits 0, a bare source would hand these tests
        # an empty list to report on rather than a failure to answer for.
        result = bash(
            'source "$JH7110_LIB/homeassistant.sh" || exit 1\n'
            'printf "%s\\n" "${JH7110_HA_INTEGRATION_DEPS[@]}"\n',
            self.root,
        )
        return result.stdout.split()

    def test_they_are_fetched_and_then_installed(self):
        deps = self.deps()
        self.assertTrue(deps, "the integration dependency list is empty")
        bash(
            "source \"$JH7110_LIB/homeassistant.sh\"\n"
            "jh7110_ha_create_release 2026.9.2\n",
            self.root,
        )
        calls = pip_calls(self.root)
        self.assertEqual(
            len(calls), 2, f"expected a wheel step and an install step: {calls}"
        )
        wheel, install = calls
        for dep in deps:
            self.assertIn(dep, wheel, f"{dep} is never fetched into the wheelhouse")
            self.assertIn(dep, install, f"{dep} is fetched but never installed")

    def test_every_one_is_pinned_to_an_exact_version(self):
        # A floating pin is worse than no entry at all.  The wheelhouse keeps
        # whatever version it fetched, Home Assistant asks for the one its
        # manifest names, and the two only have to disagree once for the setup
        # to go back to fetching over the network - the behaviour this list
        # exists to avoid rather than a break.
        #
        # A range pin is not merely worse, it does not load: the test above
        # fails on the syntax error bash leaves behind when one is written.
        for dep in self.deps():
            self.assertIn("==", dep, f"{dep} is not pinned to an exact version")

    # The integrations docs/homeassistant.md tells an administrator to set up,
    # and the package Home Assistant's own manifest names for each.  Written
    # out here as well as in the library because the two tests above check what
    # is in the list and never what should be: a list that quietly loses an
    # entry passes both of them, and the integration that entry belonged to
    # goes back to fetching its requirement over the network at setup time.
    # Pairs rather than a mapping, and deliberately: two packages belong to
    # each integration, and a dict literal would keep only the second of each
    # pair - leaving the test that reads it passing over a list missing both.
    RECOMMENDED = (
        ("homekit", "HAP-python"),
        ("homekit", "homekit-audio-proxy"),
        ("tuya_local", "tinytuya"),
        ("tuya_local", "tuya-device-sharing-sdk"),
    )

    def test_the_two_recommended_integrations_have_their_requirements(self):
        deps = [dep.split("==")[0] for dep in self.deps()]
        for integration, package in self.RECOMMENDED:
            self.assertIn(
                package,
                deps,
                f"{package} is missing, so {integration} installs it over the "
                f"network the first time it is set up",
            )


class ReleaseBuild(unittest.TestCase):
    """What an install asks pip for, read back from the pip it called.

    The wheel step is the one place this integration fetches binaries from
    somewhere other than PyPI, and the install step right after it is the one
    place that must never reach the network at all.  Both are asserted here
    rather than in the source text, because the point is the arguments pip
    really receives.
    """

    RISE = "https://pypi.riseproject.dev/simple/"

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-build-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)
        fake_interpreter(self.root)
        self.config = self.root / "etc/jh7110/homeassistant.conf"

    def build(self, version="2026.9.2"):
        bash(
            "source \"$JH7110_LIB/homeassistant.sh\"\n"
            f"jh7110_ha_create_release {version}\n",
            self.root,
        )
        calls = pip_calls(self.root)
        self.assertEqual(len(calls), 2, f"expected a wheel step and an install step: {calls}")
        return calls[0], calls[1]

    def configure(self, text):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text, encoding="utf-8")
        self.config.chmod(0o644)

    def test_the_release_is_handed_to_the_account_that_runs_it(self):
        # Home Assistant installs an integration's requirements into the
        # environment it is running from, the first time that integration is
        # set up.  A release left owned by root makes every one of those
        # installs fail with `Read-only file system`, and Home Assistant
        # answers by aborting core initialization - so this chown is what
        # stands between a board that serves its web interface and one that is
        # running, enabled, and listening on nothing.
        log = self.root / "chown.log"
        bash(
            "source \"$JH7110_LIB/homeassistant.sh\"\n"
            "jh7110_ha_create_release 2026.9.2\n",
            self.root,
            env={"CHOWN_LOG": str(log)},
        )
        # Matched by suffix: the sandbox puts the whole prefix under a
        # temporary root, so only the part below it is the same as on a board.
        recorded = log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            any(
                line.startswith("-R homeassistant:homeassistant ")
                and line.endswith(f"{PREFIX}/releases/2026.9.2")
                for line in recorded
            ),
            recorded,
        )

    def test_wheels_come_from_pypi_and_from_the_riscv64_index(self):
        wheel, _ = self.build()
        self.assertIn("wheel", wheel)
        self.assertIn("--index-url", wheel)
        self.assertIn("--extra-index-url", wheel)
        self.assertIn(self.RISE, wheel)

    def test_the_extra_index_is_only_reachable_from_the_wheel_step(self):
        _, install = self.build()
        self.assertIn("install", install)
        self.assertIn("--no-index", install)
        for flag in ("--index-url", "--extra-index-url"):
            self.assertNotIn(flag, install)

    def test_the_index_can_be_turned_off_from_the_configuration_file(self):
        # The documented way to take a third party out of the trust path, and
        # the reason the config file is read at all: without it the only way to
        # change this is editing a file the next image upgrade replaces.
        self.configure("JH7110_HA_PIP_EXTRA_INDEX=\n")
        wheel, _ = self.build()
        self.assertNotIn("--extra-index-url", wheel)
        self.assertIn("--index-url", wheel)

    def test_an_extra_index_that_is_set_is_the_one_that_is_used(self):
        self.configure("JH7110_HA_PIP_EXTRA_INDEX=http://mirror.invalid/simple/\n")
        wheel, _ = self.build()
        self.assertIn("http://mirror.invalid/simple/", wheel)

    def test_the_wheel_step_waits_longer_than_pip_would_by_default(self):
        # The second real failure this board produced, and a different one from
        # the retry below: github does answer here, it is just slow and drops
        # connections, and pip's default fifteen seconds is shorter than a stall
        # on this link.  pip treats the retries running out as fatal, so an
        # install can die on a host that was reachable throughout - which is
        # what the first run's log shows, a read timeout followed by four
        # connect timeouts and then `error: connection-timeout`.
        wheel, install = self.build()
        self.assertIn("--timeout", wheel)
        self.assertEqual(wheel[wheel.index("--timeout") + 1], "60")
        self.assertIn("--retries", wheel)
        self.assertEqual(wheel[wheel.index("--retries") + 1], "10")
        # The install step reads the wheelhouse, so patience is not one of the
        # things it needs.
        self.assertNotIn("--timeout", install)

    def test_both_of_those_can_be_changed_from_the_configuration_file(self):
        self.configure("JH7110_HA_PIP_TIMEOUT=180\nJH7110_HA_PIP_RETRIES=3\n")
        wheel, _ = self.build()
        self.assertEqual(wheel[wheel.index("--timeout") + 1], "180")
        self.assertEqual(wheel[wheel.index("--retries") + 1], "3")

    def test_a_wheel_one_version_back_is_preferred_over_a_newer_source_release(self):
        # The third failure the board produced, and the most expensive of them.
        # pip takes the highest version it can see and only prefers a wheel
        # among the candidates for that one version, so an index carrying a
        # riscv64 wheel for a range-pinned package buys nothing when PyPI has a
        # newer source release of it: `grpcio<2,>=1.75.1` met the second index's
        # 1.83.1 wheel and PyPI's 1.84.0 sdist, and pip set about compiling
        # 1.84.0 - hours of C++ on this board, for a version nothing asked for.
        # --prefer-binary is the whole fix and changes nothing else: same
        # indexes, same pins, and a version still inside the range.
        wheel, install = self.build()
        self.assertIn("--prefer-binary", wheel)
        # The install step has no use for it: it reads the wheelhouse and
        # nothing else, so every candidate it sees is already a wheel.
        self.assertNotIn("--prefer-binary", install)

    def test_a_second_index_that_cannot_serve_its_files_falls_back_to_source(self):
        # The failure the first real board produced, and the reason this is a
        # retry rather than a reachability probe: RISE's index answers and every
        # file it advertises is hosted on github.com, which is a different host
        # from the index and need not be reachable from the same network.  pip
        # therefore chooses a wheel it can never download - PyYAML 6.0.3, which
        # has no riscv64 wheel on PyPI - and the whole install stops there.
        # Dropping the index is the entire fix: against the primary index alone
        # the same package has no wheel, so pip compiles it, which is what
        # should have happened in the first place.
        result = bash(
            "source \"$JH7110_LIB/homeassistant.sh\"\n"
            "jh7110_ha_create_release 2026.9.2\n",
            self.root,
            env={"PIP_REFUSES_THE_EXTRA_INDEX": "1"},
        )
        calls = pip_calls(self.root)
        self.assertEqual(len(calls), 3, f"expected the wheel step to be retried: {calls}")
        first, second, install = calls
        self.assertIn("--extra-index-url", first)
        self.assertNotIn("--extra-index-url", second)
        self.assertIn("--index-url", second)
        self.assertIn("wheel", second)
        self.assertIn("--no-index", install)
        # Named on the terminal, because a silent fallback to compiling is the
        # difference between a slow install and a mysterious one.
        self.assertIn(self.RISE, result.stderr)

    def failing_build(self, version="2026.9.2", **env):
        result = bash(
            "source \"$JH7110_LIB/homeassistant.sh\"\n"
            f"jh7110_ha_create_release {version}\n",
            self.root,
            check=False,
            env=env,
        )
        self.assertNotEqual(result.returncode, 0, "the build was supposed to fail")
        return result

    def release(self, version="2026.9.2"):
        return self.root / "opt/homeassistant/releases" / version

    def test_a_release_that_failed_to_build_is_not_left_on_the_disk(self):
        # The first real board produced exactly this and left the directory
        # behind, and the install that followed built a *different* version -
        # so nothing would ever have looked at that one again.  Several hundred
        # megabytes that nothing will reuse is worth removing at the moment it
        # is known to be useless, particularly on a board booting from an SD
        # card.
        self.configure("JH7110_HA_PIP_EXTRA_INDEX=\n")
        self.failing_build(PIP_FAILS="1")
        self.assertFalse(self.release().exists(), "the failed release was left behind")

    def test_the_same_holds_when_both_indexes_have_been_tried(self):
        self.failing_build(PIP_FAILS="1")
        self.assertFalse(self.release().exists(), "the failed release was left behind")

    def test_the_wheels_survive_a_failed_build(self):
        # The other half of the rule: what a failed attempt earned is the
        # wheels it managed to fetch or build, and those are what make the next
        # attempt cheaper than this one was.
        self.configure("JH7110_HA_PIP_EXTRA_INDEX=\n")
        self.failing_build(PIP_FAILS="1")
        self.assertTrue(
            (self.root / "opt/homeassistant/wheelhouse").is_dir(),
            "the wheelhouse was removed along with the release",
        )


def interpreter_archive(member="python/bin/python3.14", body=b"#!/bin/sh\nexit 0\n", padding=0):
    """A tarball shaped like python-build-standalone's install_only build.

    One top-level `python/` directory holding the interpreter; that shape is
    what `jh7110_ha_fetch_python` looks for before it moves anything into the
    prefix, so a test that hands it something else is testing the refusal.

    `body` is the stand-in interpreter.  Exiting 0 satisfies the version check
    the way a working interpreter would; exiting 1 stands in for a real binary
    whose loader cannot start it, which is the failure the fallback exists for.

    `padding` adds that many entries after the interpreter, which is what makes
    the archive big enough for the listing to be a pipe two processes are still
    sharing once the interpreter has been found.  The real archive is 25 MB and
    has that shape; a three-entry fixture does not.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo(member)
        info.size = len(body)
        info.mode = 0o755
        archive.addfile(info, io.BytesIO(body))
        empty = io.BytesIO(b"")
        for index in range(padding):
            entry = tarfile.TarInfo(f"python/lib/python3.14/site-packages/_pad/{index:05d}.dat")
            entry.size = 0
            archive.addfile(entry, empty)
    return buffer.getvalue()


# A stand-in for GNU tar, which is what Debian and the board have.  macOS
# ships bsdtar, and the two disagree about the one thing that matters here: on
# a closed stdout bsdtar stops writing and exits 0, while GNU tar is killed by
# SIGPIPE and exits 141.  A pipeline under `set -o pipefail` therefore reports
# a healthy run on the machine the tests are written on and a failed one on the
# machine the product ships to, which is exactly how the first real install
# rejected an archive that had just passed its checksum.
#
# The listing is produced by a shell loop, which dies on SIGPIPE the way GNU
# tar does; extraction is handed to the real tar, because only its status is
# being modelled.
GNU_TAR = """#!/bin/sh
for arg in "$@"; do
  case "$arg" in
    -*t*) listing=1 ;;
  esac
done
if [ -n "${listing:-}" ]; then
  /usr/bin/tar "$@" | while IFS= read -r line; do printf '%s\\n' "$line"; done
  exit $?
fi
exec /usr/bin/tar "$@"
"""


def tuya_local_tarball(tag="2026.9.1"):
    """A codeload-shaped tarball: one wrapper directory, then the repository.

    That wrapper is what `--strip-components=1` removes, and the tests that
    read the installed integration back are what say it was removed.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, body in (
            ("custom_components/tuya_local/manifest.json", b'{"domain": "tuya_local"}\n'),
            ("README.md", b"tuya-local\n"),
        ):
            info = tarfile.TarInfo(f"tuya-local-{tag}/{name}")
            info.size = len(body)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(body))
    return buffer.getvalue()


# Enough of git for the tuya-local path.  `ls-remote` prints the tags the test
# chose, and fetch/checkout leave behind a directory where a real checkout
# would have put one.  GIT_FETCH_FAILS stands in for the board's network, where
# the fetch is what never comes back.
GIT_STUB = """#!/bin/sh
if [ "${1:-}" = "ls-remote" ]; then
  cat "${GIT_TAGS:-/dev/null}"
  exit 0
fi
if [ "${1:-}" = "init" ]; then
  exit 0
fi
if [ "${1:-}" = "-C" ]; then
  dir=$2
  sub=${3:-}
  case "$sub" in
    remote) exit 0 ;;
    fetch) [ -n "${GIT_FETCH_FAILS:-}" ] && exit 128; exit 0 ;;
    checkout)
      mkdir -p "$dir/custom_components/tuya_local"
      printf '{"domain": "tuya_local"}\\n' > "$dir/custom_components/tuya_local/manifest.json"
      exit 0
      ;;
    rev-parse) printf '%s\\n' "${GIT_COMMIT:-0000000000000000000000000000000000000000}"; exit 0 ;;
  esac
fi
exit 1
"""

# The three URLs the fallback asks for, answered from files the test prepared.
# What is being tested is which URL is asked for and what is done with the
# answer - the order the API is paged in, the wrapper directory the tarball is
# unpacked out of - not curl.
CURL_STUB = """#!/bin/sh
url=''
dest=''
while [ $# -gt 0 ]; do
  case "$1" in
    --output|-o) dest=$2; shift ;;
    -*) ;;
    *) url=$1 ;;
  esac
  shift
done
# Dispatched on the host, not on a fragment of the path.  A `case` pattern is
# a glob, so `*/tags?*` - which reads like the API's query string - also
# matches codeload's `.../refs/tags/2026.9.1`, and the tarball request would be
# answered as if it were a tags request.
case "$url" in
  *codeload.github.com*)
    [ -n "$dest" ] || exit 2
    cp "${CODELOAD_TARBALL:?}" "$dest"
    ;;
  *api.github.com*)
    case "$url" in
      */commits/*) printf '{\\n  "sha": "%s"\\n}\\n' "${API_COMMIT_SHA:-}" ;;
      *)
        page=$(printf '%s' "$url" | sed -n 's/.*[?&]page=\\([0-9]*\\).*/\\1/p')
        [ -n "$page" ] || page=1
        file="${API_TAGS_DIR:-/nonexistent}/page$page"
        [ -f "$file" ] || exit 22
        cat "$file"
        ;;
    esac
    ;;
  *) exit 22 ;;
esac
"""


def api_tags_page(tags, full=True):
    """One page of GitHub's tags response.

    `full` pads it out to the hundred entries a full page holds, which is what
    tells the library there is another page to ask for.
    """
    names = list(tags)
    if full:
        names += [f"2019.1.0-pad{index:03d}" for index in range(100 - len(names))]
    body = ",\n".join(
        '  {\n    "name": "%s",\n    "commit": {"sha": "%s"}\n  }' % (name, "0" * 40)
        for name in names
    )
    return f"[\n{body}\n]\n"


class TuyaLocalFetch(unittest.TestCase):
    """Getting tuya-local from github on a network that will not speak git.

    Measured on this board: github.com completes a TLS handshake, verifies its
    certificate, opens an HTTP/2 stream, and then never answers the request -
    so a git fetch hangs until it times out, every time.  The same network
    serves codeload.github.com in about a second and api.github.com in a
    fraction of one, which is why the integration is installable at all here.

    The fallback has to stay a fallback: on an ordinary network the git path is
    the one that carries a real commit rather than a resolved tag, and these
    tests check that it is still tried first.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-tuya-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)
        self.stubs = self.root / "bin"
        for command in ("systemctl", "useradd"):
            stub = self.stubs / command
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
        (self.stubs / "git").write_text(GIT_STUB, encoding="utf-8")
        (self.stubs / "git").chmod(0o755)
        (self.stubs / "curl").write_text(CURL_STUB, encoding="utf-8")
        (self.stubs / "curl").chmod(0o755)

    def install(self, *args, env=None, check=True):
        environment = sandbox_env(self.root)
        if env:
            environment.update(env)
        result = subprocess.run(
            ["bash", str(CLI), "install-tuya-local", *args],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise AssertionError(
                f"install-tuya-local failed ({result.returncode}):\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result

    def installed(self):
        return self.root / "var/lib/homeassistant/custom_components/tuya_local"

    def tags_dir(self, pages):
        directory = self.root / "api-tags"
        directory.mkdir(exist_ok=True)
        for number, body in pages.items():
            (directory / f"page{number}").write_text(body, encoding="utf-8")
        return directory

    def test_a_service_that_will_not_restart_does_not_undo_the_install(self):
        # By the time the service is restarted the integration is already in
        # place, and a board where Home Assistant is not running - not
        # installed yet, or stopped by the administrator - is not a failed
        # tuya-local install.  A plain `systemctl` is what tolerates that:
        # systemctl_do reports a failure by exiting, which `|| true` cannot
        # overrule, so the command used to end in an error after succeeding.
        stub = self.stubs / "systemctl"
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
        tags = self.root / "tags"
        tags.write_text("refs/tags/2026.9.1\n", encoding="utf-8")
        result = self.install(env={"GIT_TAGS": str(tags), "GIT_COMMIT": "b" * 40})
        self.assertTrue((self.installed() / "manifest.json").is_file())
        self.assertIn("2026.9.1", result.stdout)

    def test_the_newest_tag_is_the_newest_version_and_not_the_last_line(self):
        # These tags are dates, and the month is not zero padded, so a plain
        # sort puts 2026.10.0 before 2026.9.1 - and the board would silently
        # install September as the newest thing upstream had published.
        tags = self.root / "tags"
        tags.write_text(
            "refs/tags/2026.9.1\nrefs/tags/2026.10.0\nrefs/tags/2026.9.0\n",
            encoding="utf-8",
        )
        self.install(env={"GIT_TAGS": str(tags), "GIT_COMMIT": "a" * 40})
        manifest = self.installed() / "manifest.json"
        self.assertTrue(manifest.is_file())
        state = (self.root / "var/lib/jh7110/homeassistant.state").read_text(encoding="utf-8")
        self.assertIn("HA_TUYA_LOCAL_REF=2026.10.0", state)

    def test_a_network_that_will_not_speak_git_still_installs(self):
        # The board's exact failure: the fetch never returns.
        tarball = self.root / "codeload.tar.gz"
        tarball.write_bytes(tuya_local_tarball())
        tags = self.tags_dir({1: api_tags_page(["2026.9.1", "2026.9.0"], full=False)})
        self.install(env={
            "GIT_FETCH_FAILS": "1",
            "API_TAGS_DIR": str(tags),
            "CODELOAD_TARBALL": str(tarball),
            "API_COMMIT_SHA": "b" * 40,
        })
        # Unpacked out of its wrapper directory.  If `tuya-local-2026.9.1/`
        # were still on the front of every path, the integration would not be
        # where this looks for it and the install would have refused the tag
        # as one that does not contain custom_components/tuya_local.
        manifest = self.installed() / "manifest.json"
        self.assertTrue(manifest.is_file())
        self.assertIn("tuya_local", manifest.read_text(encoding="utf-8"))
        # And the commit the tag points at is recorded, so the state file
        # names a revision rather than only a tag that could be moved.
        state = (self.root / "var/lib/jh7110/homeassistant.state").read_text(encoding="utf-8")
        self.assertIn("HA_TUYA_LOCAL_COMMIT=" + "b" * 40, state)
    def test_the_api_is_read_to_the_end_before_the_newest_is_chosen(self):
        # The endpoint does not document an order.  Page one here is entirely
        # older tags, so a library that trusted the first page would install
        # 2026.8.1 and call it the newest.
        tarball = self.root / "codeload.tar.gz"
        tarball.write_bytes(tuya_local_tarball("2026.9.1"))
        tags = self.tags_dir({
            1: api_tags_page(["2026.8.1", "2026.8.0"]),
            2: api_tags_page(["2026.9.1", "2026.9.0"], full=False),
        })
        self.install(env={
            "GIT_FETCH_FAILS": "1",
            "API_TAGS_DIR": str(tags),
            "CODELOAD_TARBALL": str(tarball),
        })
        state = (self.root / "var/lib/jh7110/homeassistant.state").read_text(encoding="utf-8")
        self.assertIn("HA_TUYA_LOCAL_REF=2026.9.1", state)

    def test_missing_commit_metadata_clears_the_previous_commit(self):
        state = self.root / "var/lib/jh7110/homeassistant.state"
        state.parent.mkdir(parents=True)
        state.write_text("HA_TUYA_LOCAL_COMMIT=" + "a" * 40 + "\n", encoding="utf-8")
        tarball = self.root / "codeload.tar.gz"
        tarball.write_bytes(tuya_local_tarball())
        tags = self.tags_dir({1: api_tags_page(["2026.9.1"], full=False)})
        self.install(env={
            "GIT_FETCH_FAILS": "1",
            "API_TAGS_DIR": str(tags),
            "CODELOAD_TARBALL": str(tarball),
            "API_COMMIT_SHA": "",
        })
        contents = state.read_text(encoding="utf-8")
        self.assertIn("HA_TUYA_LOCAL_REF=2026.9.1", contents)
        self.assertIn("HA_TUYA_LOCAL_COMMIT=\n", contents)
        self.assertNotIn("HA_TUYA_LOCAL_COMMIT=" + "a" * 40, contents)

    def test_status_shows_the_installed_commit(self):
        tags = self.root / "tags"
        tags.write_text("refs/tags/2026.9.1\n", encoding="utf-8")
        commit = "d" * 40
        self.install(env={"GIT_TAGS": str(tags), "GIT_COMMIT": commit})
        result = subprocess.run(
            ["bash", str(CLI), "status"],
            env=sandbox_env(self.root),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("tuya-local commit: " + commit[:12], result.stdout)

    def test_git_is_preferred_when_it_works(self):
        # The fallback resolves a tag to a commit with an API call; the git
        # path has the commit in the checkout.  A network that has not been
        # interfered with must keep getting the second one.
        tags = self.root / "tags"
        tags.write_text("refs/tags/2026.9.1\n", encoding="utf-8")
        tarball = self.root / "codeload.tar.gz"
        tarball.write_bytes(tuya_local_tarball())
        result = self.install(env={
            "GIT_TAGS": str(tags),
            "GIT_COMMIT": "c" * 40,
            "CODELOAD_TARBALL": str(tarball),
            # Deliberately unusable: reaching for it at all is the failure.
            "API_TAGS_DIR": str(self.root / "does-not-exist"),
        })
        state = (self.root / "var/lib/jh7110/homeassistant.state").read_text(encoding="utf-8")
        self.assertIn("HA_TUYA_LOCAL_COMMIT=" + "c" * 40, state)
        self.assertNotIn("codeload", result.stderr)


class PrebuiltInterpreter(unittest.TestCase):
    """Downloading an interpreter instead of spending an hour compiling one.

    The archive is checked before it is unpacked and the unpacked tree is
    checked before it is moved into place, because the failure that matters
    here is the quiet one: a half-installed interpreter that later attempts
    find and accept.
    """

    TARBALL = "CPython-3.14.7-riscv64-prebuilt.tar.gz"

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-python-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)
        self.cache = self.root / "opt/homeassistant/cache"
        self.cache.mkdir(parents=True)
        self.tarball = self.cache / self.TARBALL
        self.prefix = self.root / "opt/homeassistant/python/3.14.7"

    def stage(self, content=None):
        """Put an archive where the library keeps one it already downloaded."""
        self.tarball.write_bytes(interpreter_archive() if content is None else content)
        return hashlib.sha256(self.tarball.read_bytes()).hexdigest()

    def fetch(self, sha, env=None, pipefail=True):
        # The CLI runs the library under `set -Eeuo pipefail`, so the tests do
        # too.  Under a plain `bash -c` a pipeline whose first stage is killed
        # reports the surviving stage's status instead, and the difference is
        # not academic: it is the whole of the bug that rejected the first real
        # archive on the board.
        options = "set -Eeuo pipefail\n" if pipefail else ""
        return bash(
            options + 'source "$JH7110_LIB/homeassistant.sh"\n'
            "jh7110_ha_fetch_python && echo FETCHED || echo REFUSED\n",
            self.root,
            check=False,
            env=dict({"JH7110_HA_PYTHON_PREBUILT_SHA256": sha}, **(env or {})),
        )

    def use_gnu_tar(self):
        """Put the GNU-tar stand-in where the sandbox's PATH will find it."""
        stub = self.root / "bin/tar"
        stub.write_text(GNU_TAR, encoding="utf-8")
        stub.chmod(0o755)

    def test_a_verified_archive_is_unpacked_into_the_prefix(self):
        digest = self.stage()
        # No CURL_SOURCE: if this reaches the network the stub refuses, so
        # reaching the prefix at all proves the staged archive was reused.
        result = self.fetch(digest)
        self.assertIn("FETCHED", result.stdout)
        interpreter = self.prefix / "bin/python3.14"
        self.assertTrue(interpreter.is_file())
        self.assertTrue(os.access(interpreter, os.X_OK))

    def test_a_checksum_mismatch_is_refused_and_the_archive_removed(self):
        self.stage()
        result = self.fetch("0" * 64)
        self.assertIn("REFUSED", result.stdout)
        self.assertIn("checksum mismatch", result.stderr)
        # Removed rather than kept: a file that failed its check must not be
        # what the next attempt silently reuses.
        self.assertFalse(self.tarball.exists())
        self.assertFalse(self.prefix.exists())

    def test_an_archive_that_is_not_the_interpreter_is_refused(self):
        digest = self.stage(interpreter_archive(member="python/bin/python3.13"))
        result = self.fetch(digest)
        self.assertIn("REFUSED", result.stdout)
        self.assertFalse(self.prefix.exists())
        # Nothing half-unpacked may be left behind for the next run to find.
        self.assertEqual(list((self.root / "opt/homeassistant/python").glob(".staging.*")), [])

    def test_the_archive_is_read_to_the_end_however_early_the_match_is(self):
        # Found on the board, on the first real install.  The listing was
        # searched with `tar -tzf ... | grep -qx`: grep stopped at the first
        # match, tar was killed by SIGPIPE with the rest of the 25 MB still to
        # write, and `pipefail` reported that as a failed pipeline.  The
        # archive had already passed its checksum and was deleted anyway.
        #
        # Three entries cannot show this - the writer finishes before the
        # reader leaves.  This archive's listing is far larger than a pipe
        # buffer, so the writer is still going when the match is found and the
        # stand-in dies exactly the way GNU tar died on the board.
        self.use_gnu_tar()
        digest = self.stage(interpreter_archive(padding=4000))
        result = self.fetch(digest)
        self.assertIn("FETCHED", result.stdout)
        self.assertNotIn("does not contain", result.stderr)
        self.assertTrue((self.prefix / "bin/python3.14").is_file())

    def test_a_download_is_checked_before_it_is_unpacked(self):
        source = self.root / "downloaded.bin"
        source.write_bytes(b"not the interpreter at all")
        result = self.fetch("0" * 64, env={"CURL_SOURCE": str(source)})
        self.assertIn("REFUSED", result.stdout)
        self.assertFalse(self.prefix.exists())

    def test_a_failed_download_leaves_no_partial_file(self):
        result = self.fetch("0" * 64)
        self.assertIn("REFUSED", result.stdout)
        self.assertFalse((self.cache / f"{self.TARBALL}.part").exists())
        self.assertFalse(self.tarball.exists())

    def test_the_prebuilt_gets_used_and_the_source_build_is_the_fallback(self):
        # The two halves of the same decision: with the download switched off
        # there is no attempt to fetch one, and the source build runs instead.
        result = bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            "jh7110_ha_ensure_python || echo FAILED\n",
            self.root,
            check=False,
            env={"JH7110_HA_PYTHON_PREBUILT_URL": ""},
        )
        self.assertNotIn("prebuilt", result.stderr.lower())
        self.assertIn("downloading CPython", result.stderr)

    def test_the_failure_of_a_prebuilt_falls_back_to_building(self):
        # A prebuilt that downloads, verifies and still will not run has to end
        # in the source build rather than in a board with no interpreter.
        source = self.root / "downloaded.bin"
        source.write_bytes(interpreter_archive(body=b"#!/bin/sh\nexit 1\n"))
        result = bash(
            'source "$JH7110_LIB/homeassistant.sh"\n'
            "jh7110_ha_ensure_python || echo FAILED\n",
            self.root,
            check=False,
            env={
                "CURL_SOURCE": str(source),
                "JH7110_HA_PYTHON_PREBUILT_SHA256": hashlib.sha256(source.read_bytes()).hexdigest(),
            },
        )
        self.assertIn("building from source instead", result.stderr)
        self.assertIn("downloading CPython", result.stderr)
        # The unusable interpreter must not be left where the next run would
        # find it and decide there is nothing to do.
        self.assertFalse((self.prefix / "bin/python3.14").exists())

    def test_the_prebuilt_url_is_pinned_to_a_version_and_not_to_a_latest(self):
        lib = LIB.read_text(encoding="utf-8")
        match = re.search(r'JH7110_HA_PYTHON_PREBUILT_URL="([^"]*)"', lib)
        self.assertIsNotNone(match, "the prebuilt interpreter URL is not set")
        url = match.group(1)
        self.assertIn("${JH7110_HA_PYTHON_VERSION}", url)
        self.assertNotIn("latest", url)
        self.assertIn("riscv64", url)

    def test_the_pinned_checksum_is_a_sha256(self):
        lib = LIB.read_text(encoding="utf-8")
        match = re.search(r"JH7110_HA_PYTHON_PREBUILT_SHA256=([0-9a-f]{64})\b", lib)
        self.assertIsNotNone(match, "the prebuilt interpreter has no pinned checksum")

    def test_the_download_is_given_at_least_as_long_as_the_source_build_would_be(self):
        # A short timeout on the download is not a harmless default: it turns a
        # slow link into the hour of compiling that the download exists to
        # avoid, on the one board where that is worst.  The prebuilt is the
        # smaller file, so its budget must not be the tighter one.
        lib = LIB.read_text(encoding="utf-8")
        budgets = re.findall(r"--max-time (\d+)", lib)
        self.assertEqual(len(budgets), 2, f"expected two download budgets, found {budgets}")
        prebuilt, source = (int(b) for b in budgets)
        self.assertGreaterEqual(prebuilt, source)


class ConfigurationOverrides(unittest.TestCase):
    """The optional file under /etc, which an install reads as root."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-conf-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)
        self.config = self.root / "etc/jh7110/homeassistant.conf"
        self.config.parent.mkdir(parents=True, exist_ok=True)

    def write(self, text, mode):
        self.config.write_text(text, encoding="utf-8")
        self.config.chmod(mode)

    def read_back(self):
        return bash(
            'source "$JH7110_LIB/homeassistant.sh"\nprintf %s "$JH7110_HA_TUYA_REF"',
            self.root,
            check=False,
        )

    def test_a_file_no_one_else_can_write_is_read(self):
        self.write("JH7110_HA_TUYA_REF=v2026.1.1\n", 0o644)
        self.assertEqual(self.read_back().stdout, "v2026.1.1")

    def test_a_file_someone_else_can_write_is_refused_and_said_so(self):
        # This file is sourced by a command that runs as root.  A copy a local
        # user can edit is a way to run code as root by waiting for the next
        # install, so the permission check is the whole reason it is safe to
        # source one at all.
        for mode in (0o666, 0o664, 0o646, 0o662, 0o606, 0o777):
            with self.subTest(mode=oct(mode)):
                self.write("JH7110_HA_TUYA_REF=v2026.1.1\n", mode)
                result = self.read_back()
                self.assertNotEqual(result.stdout, "v2026.1.1", "a writable file was sourced")
                self.assertIn("ignoring", result.stderr)
                self.assertIn(self.config.name, result.stderr)

    def test_an_absent_file_is_not_an_error_and_is_not_mentioned(self):
        result = self.read_back()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")

    def test_a_symlink_is_not_followed(self):
        # Anything a symlink points at is outside the file the administrator
        # thinks they wrote, and its mode cannot be checked here.
        real = self.root / "elsewhere.conf"
        real.write_text("JH7110_HA_TUYA_REF=v2026.1.1\n", encoding="utf-8")
        real.chmod(0o644)
        self.config.symlink_to(real)
        self.assertNotEqual(self.read_back().stdout, "v2026.1.1")

    def test_a_directory_in_its_place_is_refused(self):
        self.config.mkdir()
        result = self.read_back()
        self.assertEqual(result.returncode, 0)
        self.assertIn("ignoring", result.stderr)


class CliBehaviour(unittest.TestCase):
    """The CLI end to end, with the sandbox standing in for a board."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="jh7110-ha-cli-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        install_stubs(self.root)

    def run_cli(self, *args, check=True, env=None):
        environment = sandbox_env(self.root)
        if env:
            environment.update(env)
        result = subprocess.run(
            ["bash", str(CLI), *args],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise AssertionError(
                f"jh7110-ha {' '.join(args)} failed ({result.returncode}):\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            )
        return result

    def test_remove_and_rollback_cannot_escape_releases(self):
        make_release(self.root, "2026.9.1")
        make_release(self.root, "2026.9.2")
        outside = make_release(self.root, "../outside")
        for command in ("remove", "rollback"):
            result = self.run_cli(command, "../outside", check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((outside / "bin/hass").exists())

    def test_logs_rejects_missing_or_invalid_line_counts(self):
        for arguments in (("-n",), ("-n", "-f"), ("-n", "abc"), ("-n", "-1")):
            with self.subTest(arguments=arguments):
                result = self.run_cli("logs", *arguments, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("logs -n requires", result.stderr)

    def test_help_lists_every_command(self):
        out = self.run_cli("help").stdout
        for command in ("install", "install-tuya-local", "status", "logs", "rollback", "doctor"):
            self.assertIn(command, out)

    def test_an_unknown_command_is_an_error(self):
        result = self.run_cli("frobnicate", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown command", result.stderr)

    def test_install_without_a_version_installs_the_interpreter_before_asking_pip(self):
        # The newest version is a question only pip can answer, and pip lives
        # in the interpreter - which on a board that has never installed Home
        # Assistant does not exist yet.  Asking first deadlocks, and it does so
        # on the very first install anyone ever runs, which is why this is
        # checked rather than assumed: the failure has to be about the
        # interpreter, because that is the thing the command can actually fix.
        for command in ("systemctl", "useradd"):
            stub = self.root / "bin" / command
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
        result = self.run_cli("install", check=False)
        self.assertNotIn("could not work out which version", result.stderr)
        self.assertIn("CPython", result.stderr)

    def test_install_rejects_a_version_that_is_not_a_version(self):
        # The cheap check stays ahead of the expensive work: a typo must not
        # cost a download and an install before it is reported.
        stubs = self.root / "bin"
        for command in ("systemctl", "useradd"):
            stub = stubs / command
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
        result = self.run_cli("install", "not-a-version", check=False)
        self.assertIn("not a Home Assistant version", result.stderr)
        self.assertFalse((self.root / "opt/homeassistant/python").exists())

    def test_doctor_names_the_indexes_packages_come_from(self):
        # The first thing worth seeing when an install cannot fetch something:
        # a board that has the second index switched off is compiling, and one
        # that has it on is downloading from a third party.
        result = self.run_cli("doctor", check=False)
        self.assertIn("pypi.riseproject.dev", result.stdout)

    def test_doctor_names_where_the_interpreter_comes_from(self):
        # Same question one level down, and the more consequential one: the
        # interpreter is a binary rather than a Debian package, so whether it
        # was downloaded or compiled here is what says what stands behind it.
        result = self.run_cli("doctor", check=False)
        self.assertIn("pinned sha256", result.stdout)

    def test_doctor_says_when_the_prebuilt_interpreter_is_switched_off(self):
        result = self.run_cli(
            "doctor",
            check=False,
            env={"JH7110_HA_PYTHON_PREBUILT_URL": ""},
        )
        self.assertIn("compiled here", result.stdout)
        self.assertNotIn("pinned sha256", result.stdout)

    def test_status_says_so_when_nothing_is_installed(self):
        out = self.run_cli("status").stdout
        self.assertIn("not installed", out)
        self.assertIn("(none)", out)

    def test_status_names_the_running_release(self):
        make_release(self.root, "2026.9.1")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_switch_current 2026.9.1', self.root)
        out = self.run_cli("status").stdout
        self.assertIn("2026.9.1", out)
        self.assertIn("* 2026.9.1", out)

    def test_releases_lists_only_complete_releases(self):
        make_release(self.root, "2026.9.1")
        (self.root / "opt/homeassistant/releases/2026.9.2/bin").mkdir(parents=True)
        out = self.run_cli("releases").stdout
        self.assertIn("2026.9.1", out)
        self.assertNotIn("2026.9.2", out)

    def test_rollback_without_a_target_and_without_history_is_refused(self):
        make_release(self.root, "2026.9.1")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_switch_current 2026.9.1', self.root)
        result = self.run_cli("rollback", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no other release", result.stderr)

    def test_rollback_to_a_release_that_is_not_installed_is_refused(self):
        make_release(self.root, "2026.9.1")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_switch_current 2026.9.1', self.root)
        result = self.run_cli("rollback", "2026.5.0", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not installed", result.stderr)

    def test_removing_the_running_release_is_refused(self):
        make_release(self.root, "2026.9.1")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_switch_current 2026.9.1', self.root)
        result = self.run_cli("remove", "2026.9.1", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is running", result.stderr)
        self.assertTrue((self.root / "opt/homeassistant/releases/2026.9.1").is_dir())

    def test_removing_the_last_release_is_refused(self):
        # The running-release check above covers the ordinary case.  This is
        # the one it cannot: a board whose `current` symlink was left dangling,
        # which has one complete release and nothing pointing at it.  Removing
        # that one would leave the board with nothing to start and nothing to
        # go back to, so the count is checked as well.
        make_release(self.root, "2026.9.1")
        link = self.root / "opt/homeassistant/current"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(self.root / "opt/homeassistant/releases/gone")
        result = self.run_cli("remove", "2026.9.1", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("last installed release", result.stderr)
        self.assertTrue((self.root / "opt/homeassistant/releases/2026.9.1").is_dir())

    def test_removing_one_of_two_releases_is_allowed(self):
        # The counterpart to the refusal: with a complete release still running
        # there is something left to start, so the removal is not blocked.
        make_release(self.root, "2026.9.1")
        make_release(self.root, "2026.9.2")
        bash('source "$JH7110_LIB/homeassistant.sh"; jh7110_ha_switch_current 2026.9.2', self.root)
        self.run_cli("remove", "2026.9.1")
        self.assertFalse((self.root / "opt/homeassistant/releases/2026.9.1").exists())
        self.assertTrue((self.root / "opt/homeassistant/releases/2026.9.2").is_dir())


class Documentation(unittest.TestCase):
    def test_the_documentation_exists(self):
        self.assertTrue(DOC.is_file(), "docs/homeassistant.md is missing")

    def test_the_documentation_does_not_promise_an_unshipped_command(self):
        # tests/test-documented-commands.py is the authority; this is the local
        # reminder that every jh7110-* command written in the docs has to be a
        # file in the overlay.
        text = DOC.read_text(encoding="utf-8")
        for match in re.findall(r"^(?:sudo\s+)?(jh7110-[a-z0-9-]+)", text, re.M):
            self.assertTrue(
                (OVERLAY / "usr/bin" / match).exists()
                or (OVERLAY / "usr/sbin" / match).exists()
                or (OVERLAY / "usr/local/sbin" / match).exists(),
                f"{match} is documented but not shipped",
            )

    def test_the_documentation_states_the_risk_that_matters_most(self):
        # The one thing a reader has to know before running this: it writes a
        # lot to the card, the first install builds an interpreter, and what it
        # fetches comes from two different places.
        text = DOC.read_text(encoding="utf-8").lower()
        self.assertIn("compile", text)
        self.assertIn("rollback", text)

    def test_the_documentation_names_the_second_index_it_installs_from(self):
        # A board fetching compiled binaries from somewhere other than PyPI is
        # the sort of thing that has to be in the document, not only in the
        # source - and so is the way to turn it off.
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("https://pypi.riseproject.dev/simple/", text)
        self.assertIn("JH7110_HA_PIP_EXTRA_INDEX=", text)
        self.assertIn("/etc/jh7110/homeassistant.conf", text)

    def test_the_documentation_does_not_undersell_how_long_it_takes(self):
        # It said "1-2 hours" when every dependency was compiled here.  The
        # index changed that, and a document that still quotes the old figure
        # would talk people out of an install that takes minutes.
        text = DOC.read_text(encoding="utf-8").lower()
        self.assertNotIn("1-2 hours", text)
        self.assertNotIn("1.5 gib", text)

    def test_the_documentation_does_not_send_the_reader_after_a_fortran_compiler(
        self,
    ):
        # It did, and it was wrong.  The document said `numpy` needs a Fortran
        # compiler and that installing `gfortran` and `libopenblas-dev` is how
        # `stream` is made to work.  A board disproved it: numpy's build system
        # declares no Fortran language anywhere, the library it falls back to
        # when there is no BLAS is f2c-generated C, and the compile that did
        # happen there was linked against OpenBLAS with no gfortran process
        # ever started.  What does not build is `av`, for a Cython reason that
        # has nothing to do with any of that, and the answer for it is a wheel
        # in the wheelhouse.  A reader sent after a Fortran compiler spends an
        # apt install and an hour of compiling to fix the package that was
        # already working.
        text = DOC.read_text(encoding="utf-8").lower()
        self.assertNotIn("gfortran", text)
        self.assertNotIn("needs a fortran compiler", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
