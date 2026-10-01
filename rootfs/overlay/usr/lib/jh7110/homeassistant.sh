#!/usr/bin/env bash
# Shared helpers for the optional Home Assistant Core installation.
#
# Home Assistant is not part of the image.  It is an opt-in component that the
# board administrator installs with `jh7110-ha install`, and this file is what
# makes that installer testable: every path is derived from a JH7110_HA_*
# variable with a default, so a host-side test can point the whole thing at a
# sandbox and run the real functions instead of a copy of the logic.
#
# Nothing in here is sourced by the boot path.  The desktop, the first-run
# setup and the network must all work on a board where this was never run.

: "${JH7110_LIB:=/usr/lib/jh7110}"
# shellcheck source=common.sh
source "$JH7110_LIB/common.sh"

# Administrator overrides, read before the defaults below so that a value set
# here wins.  It is how the pip index, the interpreter version or the extra
# index is changed on one board without editing a file the next image upgrade
# replaces; the file is optional and absent unless someone writes one.
#
# This file is sourced as root, which makes it a way into the machine if the
# wrong person can write it: a board where a local user can edit it is a board
# where they can run code as root by waiting for an install.  So it is only
# read when it is owned by the user running this - root, via sudo - and not
# writable by anyone else.  Anything else is skipped and said out loud rather
# than silently obeyed.
#
# The path itself is a variable so the tests can point it at a sandbox; on a
# board it is the file named in docs/homeassistant.md.
: "${JH7110_HA_CONFIG_FILE:=$JH7110_ETC/jh7110/homeassistant.conf}"
if [[ -e "$JH7110_HA_CONFIG_FILE" ]]; then
    # GNU stat first, then the BSD spelling, so the same check runs on the
    # board and in the host-side tests.  An unreadable mode is not a pass: the
    # condition below requires a mode it could read.
    ha_config_mode=$(stat -c '%a' "$JH7110_HA_CONFIG_FILE" 2>/dev/null \
        || stat -f '%Lp' "$JH7110_HA_CONFIG_FILE" 2>/dev/null || printf '')
    # The last digit of a mode is "other", the one before it is "group"; 2, 3,
    # 6 and 7 all carry the write bit.  A symlink is refused outright rather
    # than resolved: the mode of a link is not the mode of what it points at,
    # and the two `stat` implementations on this board and on a test machine
    # disagree about which one they report.
    if [[ -f "$JH7110_HA_CONFIG_FILE" && ! -L "$JH7110_HA_CONFIG_FILE" \
        && -O "$JH7110_HA_CONFIG_FILE" \
        && -n "$ha_config_mode" \
        && "${ha_config_mode: -1}" != [2367] \
        && "${ha_config_mode: -2:1}" != [2367] ]]; then
        # shellcheck source=/dev/null
        source "$JH7110_HA_CONFIG_FILE"
    else
        printf 'jh7110-ha: ignoring %s: it has to be a regular file owned by the user running this and not writable by group or others (mode %s)\n' \
            "$JH7110_HA_CONFIG_FILE" "${ha_config_mode:-unknown}" >&2
    fi
    unset ha_config_mode
fi

: "${JH7110_HA_PREFIX:=/opt/homeassistant}"
: "${JH7110_HA_CONFIG:=/var/lib/homeassistant}"
: "${JH7110_HA_USER:=homeassistant}"
: "${JH7110_HA_STATE_FILE:=$JH7110_STATE_DIR/homeassistant.state}"
: "${JH7110_HA_SERVICE:=jh7110-ha.service}"
# Staging area for derived file names that must never be visible under their
# final name before they are complete.
: "${JH7110_HA_UNIT_DIR:=/etc/systemd/system}"
# Where apt keeps the package lists, a variable for the same reason as the
# rest: a test that read the host's own lists would take a different branch on
# a machine that has them than on one that does not.
: "${JH7110_HA_APT_LISTS:=/var/lib/apt/lists}"

# The interpreter Home Assistant runs on.
#
# Home Assistant pins its own floor (2026.9.2 requires >=3.14.2) and picks it
# up faster than Debian moves: trixie ships 3.13.5, so the system interpreter
# is not new enough and never will be for any given release.  Upgrading Debian's
# python3 in place is the one thing that would break apt, dpkg and half the
# desktop, so the interpreter is built from source into a prefix of its own and
# the system one is left alone.
#
# The checksum is the published tarball, verified against two independent
# mirrors when it was pinned.  A download that does not match is a download
# that does not get built.
: "${JH7110_HA_PYTHON_VERSION:=3.14.7}"
: "${JH7110_HA_PYTHON_SHA256:=3b48dac8fb59f62eaa67ac83c1eb12bda1b7a08406dd286e252c11a66be27f81}"
: "${JH7110_HA_PYTHON_URL:=https://www.python.org/ftp/python/${JH7110_HA_PYTHON_VERSION}/Python-${JH7110_HA_PYTHON_VERSION}.tar.xz}"

# A prebuilt interpreter for this exact version, so that the board does not
# have to spend an hour building one.
#
# Compiling CPython is the single most expensive thing about installing Home
# Assistant here and it produces a byte-for-byte predictable result, so it is
# worth not doing on a 1.5 GHz SoC.  python-build-standalone (the builds `uv`
# installs from) publishes riscv64 Linux builds of CPython, and this pins the
# one for exactly the version above.  The installer downloads it, checks it
# against the checksum below, and only then unpacks it; if anything about that
# fails it builds from source the way it always did.
#
# What it costs: this is a third-party binary, and unlike the wheels from the
# RISE index it *is* the interpreter - everything Home Assistant runs goes
# through it.  The build is reproducible and published, but it was made by
# someone other than the Python developers.  Setting
# JH7110_HA_PYTHON_PREBUILT_URL to an empty string in
# /etc/jh7110/homeassistant.conf builds from source instead: slower, and the
# result is yours.
#
# It links against almost nothing - its OpenSSL, SQLite, libffi and zlib are
# inside libpython3.14.so - so what it needs from the board is the base runtime
# and libatomic, which the installer makes sure of.
#
# The `+set` test, like the index above, so that an empty value means "off"
# rather than "put the default back".
if [[ -z "${JH7110_HA_PYTHON_PREBUILT_SHA256+set}" ]]; then
    JH7110_HA_PYTHON_PREBUILT_SHA256=d078e7b8a92fa505e19778c3e2808a70d507679b5f18a4b22e2ff1b65746f33c
fi
if [[ -z "${JH7110_HA_PYTHON_PREBUILT_URL+set}" ]]; then
    JH7110_HA_PYTHON_PREBUILT_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20260901/cpython-${JH7110_HA_PYTHON_VERSION}+20260901-riscv64-unknown-linux-gnu-install_only_stripped.tar.gz"
fi

# Where the wheels are kept.  Building a C or Rust extension is the slow part
# of an install, and the ones that have to be built land here - the wheelhouse
# is deliberately outside the release directories, so an upgrade builds a new
# release, finds the wheels it already has, and only compiles what actually
# changed.
: "${JH7110_HA_WHEELHOUSE:=$JH7110_HA_PREFIX/wheelhouse}"
: "${JH7110_HA_CACHE:=$JH7110_HA_PREFIX/cache}"

# PyPI is reached through a mainland mirror by default for the same reason the
# apt sources are: this board is usually behind a slow international link, and
# a multi-hundred-megabyte download over one is how an install appears to hang.
# The official index stays reachable as an explicit override.
: "${JH7110_HA_PIP_INDEX:=https://pypi.tuna.tsinghua.edu.cn/simple}"

# The second index is what makes this install take minutes instead of hours.
#
# The packages Home Assistant depends on that are written in C or Rust -
# cryptography, orjson, pillow, numpy, pyyaml, bcrypt, zstandard and the rest -
# have no riscv64 wheel on PyPI, so pip would compile every one of them on this
# board.  The RISE project (RISC-V Software Ecosystem, backed by the Linux
# Foundation) publishes a riscv64 index that carries them, including builds
# that match the exact versions Home Assistant pins.
#
# It is a separate index and not a replacement: PyPI stays the primary source
# for everything, this is only consulted for what PyPI cannot serve.  It is
# also the one part of an install that fetches binaries from someone other than
# PyPI, so it is the one an administrator may want to do without - a single
# `JH7110_HA_PIP_EXTRA_INDEX=` line in /etc/jh7110/homeassistant.conf asks for
# everything to be compiled locally instead.  On this release that request
# cannot be granted, because one of the packages it would have to compile needs
# a newer Rust than trixie ships; the install fails rather than falling back.
# The list below says which package and why.
#
# This one cannot be written like the others.  `: "${VAR:=value}"` assigns
# whenever the value is empty, which would turn an empty string - the documented
# way to switch the index off - straight back into the default; and
# `: "${VAR-value}"` never assigns at all, because the plain `-` form is an
# expansion and has no side effect.  So the test is on whether the variable was
# set, not on whether it has anything in it.
if [[ -z "${JH7110_HA_PIP_EXTRA_INDEX+set}" ]]; then
    JH7110_HA_PIP_EXTRA_INDEX=https://pypi.riseproject.dev/simple/
fi

# pip's patience with the second index, which its defaults are too small for.
#
# Every file that index advertises is hosted on github.com, which is a different
# host from the index itself.  The link from this board to github is slow and
# intermittently refuses connections: a riscv64 wheel measured here arrives at
# 30-50 kB/s, and both real installs failed there with the same signature - a
# read timeout followed by four connect timeouts, each one pip's default fifteen
# seconds, then `error: connection-timeout`.  The first died on PyYAML and the
# second on orjson, which is what makes it a property of the link rather than of
# a package.  pip treats the retries running out as fatal and abandons the whole
# wheel step, so an install dies on a host that was reachable throughout, just
# never within fifteen seconds of an attempt.
#
# So the deadline is raised to something a 5 MB wheel fits inside on this link,
# and the retries to enough that a run of refused connections is survivable.
# Neither changes what is fetched or where from; both are what makes a slow
# index usable rather than fatal.
: "${JH7110_HA_PIP_TIMEOUT:=60}"
: "${JH7110_HA_PIP_RETRIES:=10}"

# tuya-local is pinned to a tag, never to a branch.  A branch is a moving
# target: installing from `main` means two boards installed a month apart run
# different code under the same version number, and a rollback has nothing to
# roll back to.
: "${JH7110_HA_TUYA_REPO:=https://github.com/make-all/tuya-local}"
: "${JH7110_HA_TUYA_REF:=}"

jh7110_ha_log() {
    printf 'jh7110-ha: %s\n' "$*" >&2
}

# The interpreter this installation is built and run with.
jh7110_ha_python_prefix() {
    printf '%s/python/%s' "$JH7110_HA_PREFIX" "$JH7110_HA_PYTHON_VERSION"
}

jh7110_ha_python_bin() {
    printf '%s/bin/python%s' "$(jh7110_ha_python_prefix)" "${JH7110_HA_PYTHON_VERSION%.*}"
}

# Is the interpreter present and actually the version that was asked for?  A
# partial build leaves a binary that exists but does not run, so the version
# check is what turns "the directory is there" into "this is usable".
jh7110_ha_python_ready() {
    local python
    python=$(jh7110_ha_python_bin)
    [[ -x "$python" ]] || return 1
    "$python" -c "import sys; raise SystemExit(0 if sys.version.split()[0] == '$JH7110_HA_PYTHON_VERSION' else 1)" \
        >/dev/null 2>&1
}

# Every release path is derived from a validated numeric version.  Keep the
# check here so removal, rollback and callers of this library share it.
jh7110_ha_valid_version() {
    [[ "${1:-}" =~ ^[0-9]+(\.[0-9]+)+$ ]]
}

jh7110_ha_release_dir() {
    jh7110_ha_valid_version "$1" || return 1
    printf '%s/releases/%s' "$JH7110_HA_PREFIX" "$1"
}

jh7110_ha_release_exists() {
    local release
    release=$(jh7110_ha_release_dir "$1") || return 1
    [[ -x "$release/bin/hass" ]]
}

# Every release that is complete enough to run, oldest first by directory
# modification time.  The ordering is by time and not by version string on
# purpose: "the previous release" means the one that was there before, and
# Home Assistant's calendar versioning does not make 2026.10 sort after
# 2026.9 by string comparison without knowing the field widths.
jh7110_ha_list_releases() {
    local releases_dir="$JH7110_HA_PREFIX/releases" dir
    [[ -d "$releases_dir" ]] || return 0
    for dir in "$releases_dir"/*; do
        [[ -d "$dir" ]] || continue
        [[ -x "$dir/bin/hass" ]] || continue
        printf '%s\n' "${dir##*/}"
    done
}

# The version the `current` symlink points at, or nothing when there is none.
jh7110_ha_current_version() {
    local current="$JH7110_HA_PREFIX/current" target
    [[ -L "$current" ]] || return 1
    target=$(readlink -f -- "$current" 2>/dev/null) || return 1
    [[ -n "$target" ]] || return 1
    printf '%s\n' "${target##*/}"
}

# Point `current` at a release.
#
# The symlink is replaced by rename and not by `ln -sf`, which unlinks first
# and leaves a window where `current` does not exist.  A service that is
# restarted inside that window starts into a missing ExecStart, and the window
# is exactly when an upgrade is running.
jh7110_ha_switch_current() {
    local version=$1 release link temporary
    release=$(jh7110_ha_release_dir "$version") || return 1
    [[ -x "$release/bin/hass" ]] || {
        jh7110_ha_log "release $version is not complete: $release/bin/hass is missing"
        return 1
    }
    link="$JH7110_HA_PREFIX/current"
    temporary="$JH7110_HA_PREFIX/.current.$$"
    ln -sfn "$release" "$temporary" || return 1

    # `mv -T` turns the replacement into a rename, which is atomic: a reader
    # opening `current` sees either the old release or the new one.  It is a
    # GNU extension, so the fallback is `ln -sfn`.  The fallback is not chosen
    # for convenience - BSD `mv` without -T would treat `current` as a symlink
    # to a directory and move the staging link *inside* the release it was
    # meant to replace, which is why `mv` is not simply used unconditionally.
    if mv -T -- "$temporary" "$link" 2>/dev/null; then
        return 0
    fi
    jh7110_ha_log "mv -T is unavailable; replacing $link non-atomically"
    rm -f -- "$temporary"
    ln -sfn "$release" "$link" || return 1
    return 0
}

# State is a flat KEY=value file next to the other jh7110 state.  It is read
# with a restricted parser rather than sourced: the file is written by root but
# lives in a directory a compromised service could reach, and sourcing it would
# turn that into command execution.
jh7110_ha_state_get() {
    local key=$1 line
    [[ -r "$JH7110_HA_STATE_FILE" ]] || return 1
    while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in
            "$key"=*) printf '%s\n' "${line#*=}"; return 0 ;;
        esac
    done < "$JH7110_HA_STATE_FILE"
    return 1
}

jh7110_ha_state_set() {
    local key=$1 value=$2 file="$JH7110_HA_STATE_FILE" tmp
    install -d -m 0755 "$(dirname -- "$file")" || return 1
    tmp=$(mktemp "$(dirname -- "$file")/.jh7110-ha-state.XXXXXX") || return 1
    if [[ -r "$file" ]]; then
        grep -v "^${key}=" "$file" > "$tmp" || true
    fi
    printf '%s=%s\n' "$key" "$value" >> "$tmp" || {
        rm -f -- "$tmp"
        return 1
    }
    chmod 0644 "$tmp" || { rm -f -- "$tmp"; return 1; }
    mv -f -- "$tmp" "$file" || { rm -f -- "$tmp"; return 1; }
    return 0
}

# The account the service runs as.  It is created without a password, without
# a login shell and without a home directory under /home: the config directory
# under /var/lib is its home, because that is the only place it ever needs to
# write and a home directory it never uses is one more thing to get wrong.
jh7110_ha_ensure_user() {
    if getent passwd "$JH7110_HA_USER" >/dev/null 2>&1; then
        return 0
    fi
    useradd \
        --system \
        --home-dir "$JH7110_HA_CONFIG" \
        --no-create-home \
        --shell /usr/sbin/nologin \
        --comment 'Home Assistant Core' \
        "$JH7110_HA_USER" || {
        jh7110_ha_log "could not create the $JH7110_HA_USER account"
        return 1
    }
    return 0
}

# The config directory is the only thing that survives an upgrade and the only
# thing the installer must never overwrite.  Creating it is therefore
# conditional on it not existing yet: content that is already there is the
# administrator's configuration, and a re-install that rewrote it would be
# indistinguishable from the data loss it is.
jh7110_ha_ensure_config_dir() {
    local marker="$JH7110_HA_CONFIG/configuration.yaml"
    if [[ -e "$marker" ]]; then
        return 0
    fi
    install -d -o "$JH7110_HA_USER" -g "$JH7110_HA_USER" -m 0750 "$JH7110_HA_CONFIG" || return 1
    if [[ ! -e "$marker" ]]; then
        cat > "$marker" <<'YAML' || return 1
# Home Assistant configuration for this board.
#
# This file is yours to edit and no jh7110-ha command overwrites it.  The
# integrations that matter for a Tuya IR/RF remote are set up from the web
# interface at http://<board>:8123 after the service is running - see
# https://github.com/louis16s/starfive_jh7110/blob/main/docs/homeassistant.md
default_config:

# The recorder keeps a local SQLite database in this directory.  It is what the
# history graphs and the logbook read; deleting it costs history, not setup.
#
# Home Assistant writes every state change into that database and flushes to
# disk every five seconds by default. On a board that boots from an SD card
# that is a write every few seconds forever, which is how a card wears out;
# thirty seconds is the interval Home Assistant's own documentation suggests
# for SD cards and flash storage. It costs at most half a minute of history if
# the board loses power.
recorder:
  purge_keep_days: 10
  commit_interval: 30
YAML
        chown "$JH7110_HA_USER:$JH7110_HA_USER" "$marker" || return 1
        chmod 0640 "$marker" || return 1
    fi
    install -d -o "$JH7110_HA_USER" -g "$JH7110_HA_USER" -m 0750 \
        "$JH7110_HA_CONFIG/custom_components" || return 1
    return 0
}

# The dependencies are grouped so the failure of one group names what Home
# Assistant actually lost.  They are installed at run time and not baked into
# the image because the image has to stay usable for people who never install
# Home Assistant at all.
jh7110_ha_install_deps() {
    local group=$1
    shift
    jh7110_ha_ensure_apt_lists || return 1
    jh7110_ha_log "installing $group dependencies"
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$@"
}

# Fetch the package lists if this board has none.
#
# The image ships with an empty /var/lib/apt/lists and no timer that would ever
# fill it, which is deliberate - apt-daily assumes a machine that is always on,
# always online and has the right time, and this board is none of those.  The
# cost of that decision lands here: against an empty list `apt-get install` can
# only ever answer "Unable to locate package", for every package, however
# ordinary.  A source build on a fresh board hit exactly that, thirteen times
# over, for dependencies that are all in trixie.
#
# Fetching them here is not the timer coming back.  It happens once, inside a
# command the administrator typed, which is the way the preset says this image
# is meant to be updated.
jh7110_ha_ensure_apt_lists() {
    # A glob rather than a test on the directory: apt is what creates the
    # files, and a board that has never updated has the directory and nothing
    # in it.
    if compgen -G "$JH7110_HA_APT_LISTS/*Packages*" > /dev/null; then
        return 0
    fi
    jh7110_ha_log "this board has no package lists yet; fetching them first"
    if ! DEBIAN_FRONTEND=noninteractive apt-get update; then
        jh7110_ha_log "could not fetch the package lists; nothing can be installed until that works"
        return 1
    fi
    return 0
}

# The interpreter's own dependencies: everything CPython's configure step looks
# for.  A missing one does not fail the build, it silently produces a Python
# without ssl or without sqlite3, and Home Assistant then fails much later with
# an ImportError that says nothing about the cause.  They are all present in
# Debian trixie for riscv64.
JH7110_HA_PYTHON_DEPS=(
    build-essential pkg-config
    libssl-dev libffi-dev zlib1g-dev libbz2-dev liblzma-dev
    libreadline-dev libncurses-dev libgdbm-dev uuid-dev
    libnss3-dev libsqlite3-dev libexpat1-dev libmpdec-dev libcrypt-dev
)

# Header packages for the fallback path: what gets compiled here when the
# second index cannot serve a wheel.  rustc and cargo belong to that path too
# and are added at the call site rather than here, because they are not headers.
#
# The fallback is real, and this is what it needs.  Measured on a Mars, it built
# the extensions it was given in three seconds to seven minutes each - cffi,
# PyYAML, psutil, pillow, PyNaCl, bcrypt, ulid-transform, habluetooth,
# cryptography - and three of them are what put these particular headers on the
# list: cffi stopped at `ffi.h: No such file or directory` until libffi-dev was
# installed, and the C extensions of PyYAML and PyNaCl come from libyaml-dev and
# libsodium-dev.  None of the three was here before, because the interpreter is
# installed prebuilt and JH7110_HA_PYTHON_DEPS is only ever reached when CPython
# itself is compiled.
#
# What the fallback is not is sufficient, and no addition to this list can make
# it so.  orjson - which homeassistant==2026.9.3 depends on directly - needs
# rustc 1.95 to build, and Debian trixie ships 1.85.1.  That is a toolchain wall
# rather than a missing header, so with the second index unreachable the install
# ends on orjson however well equipped the compiler is.  The second index is
# therefore required for this release rather than optional, and
# `JH7110_HA_PIP_EXTRA_INDEX=` - the documented way to keep a third party out of
# the trust path - now costs a failed install rather than a slower one.
#
# annotatedyaml is the exception in the other direction: no wheel on either
# index, and it builds here anyway.  It is a small pure-Python package with an
# *optional* Cython extension that keeps the pure-Python modules when Cython or
# the compiler is missing, so it needs a C compiler and never Rust.
#
# ffmpeg is not a build dependency at all: Home Assistant's stream and camera
# integrations shell out to it at run time, and HomeKit Bridge declares a
# dependency on the ffmpeg component.
#
# libpcap0.8t64 is the same kind of entry, and what it decides is whether Home
# Assistant can notice a device joining the network at all.  DHCP discovery is
# a `default_config` component: it watches for the DHCP request a device sends
# when it appears, and every integration that registers a MAC prefix there is
# found that way - the official `tuya` integration registers eleven of them.
# (tuya-local is not one of them.  The integration this image's documentation
# recommends is set up by entering a device's ID, local key and address, and
# its manifest carries no `dhcp` key at all, so this package buys it nothing.)
# The watcher compiles a BPF filter before it listens, through scapy, which
# loads libpcap with ctypes when `scapy.libs.winpcapy` is imported and raises
# `Cannot find libpcap.so library` when it cannot.  The image ships neither
# libpcap nor tcpdump, so the filter did not compile, the watcher logged
# `Cannot watch for dhcp packets without a functional packet filter` and gave
# up, and DHCP discovery was off for everything that uses it.  Measured on a
# Mars: the identical call raising before this package is installed and
# compiling the filter after it.
#
# The name carries the t64 suffix because Debian's time_t transition renamed it;
# `libpcap0.8` exists in no trixie index.  What scapy loads is the shared
# library, which this package provides, so the -dev headers are not needed.
JH7110_HA_WHEEL_DEPS=(
    libffi-dev libsodium-dev libyaml-dev
    libjpeg-dev libopenjp2-7-dev libxml2-dev libxslt1-dev
    libpq-dev default-libmysqlclient-dev
    libavformat-dev libavcodec-dev libavdevice-dev libavutil-dev
    libswscale-dev libswresample-dev
    ffmpeg libpcap0.8t64
)

# The two integrations this image's documentation recommends - HomeKit Bridge
# and tuya-local - need Python packages of their own before their setup can
# finish, and Home Assistant installs those the first time each integration is
# set up rather than when the release is built.  That puts the fetch behind the
# web interface: the board is serving 8123, the administrator clicks Add
# Integration, and only then does anything have to be downloaded.  A network
# that cannot reach the index - the mirror unreachable, or a proxy that serves
# the page but not the download - turns that click into a failure with no
# install log on the board to read.
#
# Carrying the list here costs almost nothing, which is what makes it worth
# doing: all six are pure-Python wheels, so the wheel step downloads them and
# never reaches for a compiler or for Rust, and the install step then reads
# them out of the wheelhouse like everything else.  Measured on a Mars: without
# them the environment is 159 packages, and installing all six changes no other
# package's version.
#
# The pins are the ones Home Assistant's own manifests name - `homekit` asks
# for HAP-python and homekit-audio-proxy, `tuya_local` for tinytuya and
# tuya-device-sharing-sdk - and that is why this list is worth reading again at
# every Home Assistant upgrade.  A pin left behind is not fatal: Home Assistant
# sees the version it wants is not the one installed and fetches it, which is
# the behaviour this list exists to avoid rather than a break.
#
# Every entry is pinned with `==`, and that is a requirement rather than a
# style: a range pin cannot be written here at all.  `HAP-python>=5.0.0` is a
# redirection in an array assignment - bash reads the `>` and the word after it
# as a file to write to, exactly as it would on a command line - so the line is
# a syntax error, this file stops loading partway through, and every jh7110-ha
# command goes with it.  tests/test-homeassistant.py sources this file and
# fails on that rather than reading the empty list it leaves behind.
JH7110_HA_INTEGRATION_DEPS=(
    HAP-python==5.0.0
    homekit-audio-proxy==1.2.1
    tinytuya==1.20.0
    tuya-device-sharing-sdk==0.2.15
    paho-mqtt==2.1.0
    colorama==0.4.6
)

# Compile CPython into its own prefix.
#
# Two configure choices carry the weight here.  `make altinstall` is what keeps
# /usr/bin/python3 out of it: it installs python3.14 and leaves every unversioned
# name alone, so apt, dpkg and the desktop keep the interpreter Debian shipped.
# `--enable-optimizations` is deliberately absent - it turns the build into a
# profile-guided one that compiles the whole interpreter three times, which on
# four 1.5 GHz cores is most of an hour spent to make Home Assistant marginally
# faster.  The default optimisation level is what this ships.
jh7110_ha_build_python() {
    local prefix tarball build_dir jobs
    prefix=$(jh7110_ha_python_prefix)
    tarball="$JH7110_HA_CACHE/Python-$JH7110_HA_PYTHON_VERSION.tar.xz"
    build_dir="$JH7110_HA_CACHE/Python-$JH7110_HA_PYTHON_VERSION"
    jobs=$(nproc 2>/dev/null) || jobs=2
    [[ "$jobs" -ge 1 ]] || jobs=1

    install -d -m 0755 "$JH7110_HA_CACHE" "$JH7110_HA_PREFIX/python" || return 1

    if [[ ! -s "$tarball" ]]; then
        jh7110_ha_log "downloading CPython $JH7110_HA_PYTHON_VERSION"
        curl --fail --location --show-error --retry 3 --max-time 1800 \
            --output "$tarball.part" "$JH7110_HA_PYTHON_URL" || return 1
        mv -f -- "$tarball.part" "$tarball" || return 1
    fi

    jh7110_ha_log "verifying CPython $JH7110_HA_PYTHON_VERSION checksum"
    if ! printf '%s  %s\n' "$JH7110_HA_PYTHON_SHA256" "$tarball" | sha256sum --check --status; then
        jh7110_ha_log "checksum mismatch for $tarball - removing it"
        rm -f -- "$tarball"
        return 1
    fi

    rm -rf -- "$build_dir"
    tar -C "$JH7110_HA_CACHE" -xf "$tarball" || return 1

    jh7110_ha_log "configuring CPython $JH7110_HA_PYTHON_VERSION"
    (
        cd "$build_dir" || exit 1
        ./configure \
            --prefix="$prefix" \
            --with-ensurepip=install \
            --with-system-expat \
            --with-system-ffi \
            >/dev/null
    ) || {
        jh7110_ha_log "CPython configure failed; see the log above"
        return 1
    }

    jh7110_ha_log "compiling CPython $JH7110_HA_PYTHON_VERSION with $jobs jobs (this takes a while)"
    (
        cd "$build_dir" || exit 1
        make -j"$jobs"
    ) || {
        jh7110_ha_log "CPython build failed; see the log above"
        return 1
    }

    jh7110_ha_log "installing CPython $JH7110_HA_PYTHON_VERSION to $prefix"
    (
        cd "$build_dir" || exit 1
        make altinstall
    ) || {
        jh7110_ha_log "CPython install failed"
        return 1
    }

    # The build tree is several hundred megabytes and the source tarball is
    # kept only because a rebuild after a failed release should not download
    # twenty-four megabytes again.
    rm -rf -- "$build_dir"
    return 0
}

# Where the prebuilt interpreter is kept between attempts, so that a retry
# after a failure does not download twenty-six megabytes again.
jh7110_ha_python_prebuilt_tarball() {
    printf '%s/CPython-%s-riscv64-prebuilt.tar.gz' \
        "$JH7110_HA_CACHE" "$JH7110_HA_PYTHON_VERSION"
}

# Say what stopped the interpreter from starting, rather than only that it did
# not start.
#
# The prebuilt build carries its own OpenSSL, SQLite, libffi and zlib, so the
# only thing that can really be missing on a board is a base runtime library -
# and when that happens the loader says which one, in one line, if it is asked.
# Without this the failure reads as "did not install correctly" and the next
# step is guesswork.
jh7110_ha_python_diagnose() {
    local python missing
    python=$(jh7110_ha_python_bin)
    [[ -x "$python" ]] || return 0
    command -v ldd >/dev/null 2>&1 || return 0
    missing=$(ldd "$python" 2>/dev/null | awk '/not found/ {print $1}' | sort -u | tr '\n' ' ') || true
    if [[ -n "$missing" ]]; then
        jh7110_ha_log "the loader cannot find: ${missing% }"
    fi
    return 0
}

# Unpack a prebuilt interpreter into the prefix.
#
# Nothing is unpacked before the checksum matches, and nothing is moved into
# place before the whole archive is out: a half-extracted interpreter that
# leaves a working-looking `bin/python3.14` behind is worse than none, because
# every later attempt would find it and stop.
jh7110_ha_fetch_python() {
    local prefix tarball staging member
    prefix=$(jh7110_ha_python_prefix)
    tarball=$(jh7110_ha_python_prebuilt_tarball)
    member="python/bin/python${JH7110_HA_PYTHON_VERSION%.*}"

    install -d -m 0755 "$JH7110_HA_CACHE" "$JH7110_HA_PREFIX/python" || return 1

    if [[ ! -s "$tarball" ]]; then
        jh7110_ha_log "downloading the prebuilt CPython $JH7110_HA_PYTHON_VERSION"
        # The same budget as the source tarball below, and deliberately not a
        # tighter one: this file is smaller, but on a slow international link
        # the download is the whole install, and a timeout here would fall back
        # to an hour of compiling that the board did not need to do.
        curl --fail --location --show-error --retry 3 --max-time 1800 \
            --output "$tarball.part" "$JH7110_HA_PYTHON_PREBUILT_URL" || {
            rm -f -- "$tarball.part"
            return 1
        }
        mv -f -- "$tarball.part" "$tarball" || return 1
    fi

    jh7110_ha_log "verifying the CPython $JH7110_HA_PYTHON_VERSION checksum"
    if ! printf '%s  %s\n' "$JH7110_HA_PYTHON_PREBUILT_SHA256" "$tarball" \
        | sha256sum --check --status; then
        jh7110_ha_log "checksum mismatch for $tarball - removing it"
        rm -f -- "$tarball"
        return 1
    fi

    staging="$JH7110_HA_PREFIX/python/.staging.$$"
    rm -rf -- "$staging"
    install -d -m 0755 "$staging" || return 1

    # The archive holds one `python/` directory and the prefix is its contents.
    # Confirming that before moving anything means an archive that is not the
    # one we think it is gets rejected instead of installed.
    #
    # The listing is read to completion before it is searched, and the two
    # failures are reported separately.  Piping into `grep -q` reads well and
    # is wrong: grep exits at the first match, tar is still writing, and
    # `set -o pipefail` turns the resulting SIGPIPE (141) into a failed
    # pipeline - a correct archive rejected as if it were the wrong one.  A
    # small archive hides this, because tar finishes before there is anything
    # to interrupt; the real one is 25 MB and it failed every time.
    local listing
    if ! listing=$(tar -tzf "$tarball" 2>/dev/null); then
        jh7110_ha_log "could not read the contents of $tarball - removing it"
        rm -rf -- "$staging"
        rm -f -- "$tarball"
        return 1
    fi
    if ! grep -qx -- "$member" <<<"$listing"; then
        jh7110_ha_log "$tarball does not contain $member - removing it"
        rm -rf -- "$staging"
        rm -f -- "$tarball"
        return 1
    fi

    if ! tar -C "$staging" -xzf "$tarball"; then
        jh7110_ha_log "could not unpack $tarball"
        rm -rf -- "$staging"
        return 1
    fi

    rm -rf -- "$prefix"
    if ! mv -- "$staging/python" "$prefix"; then
        jh7110_ha_log "could not move the interpreter into $prefix"
        rm -rf -- "$staging"
        return 1
    fi
    rm -rf -- "$staging"
    return 0
}

# Get an interpreter, by download if that is possible and by compiling if it is
# not.  This is the whole reason an install is slow the first time and fast
# afterwards, and the reason the first one is no longer very slow at all.
jh7110_ha_ensure_python() {
    if jh7110_ha_python_ready; then
        jh7110_ha_log "CPython $JH7110_HA_PYTHON_VERSION is already installed"
        return 0
    fi

    # The one runtime library the prebuilt interpreter needs that a compiled
    # one would not: libatomic is what the RISC-V build links against, and a
    # local `make` picks it up from the compiler packages instead.
    #
    # Measured on the board: it is already there.  libglib2.0, libllvm19 and
    # libgcc-14-dev all pull it in, and this image has all three, so this step
    # is a no-op today.  It stays because the dependency is real and it should
    # be written down rather than inherited from whichever library happens to
    # want it - an image built without the desktop or the GPU stack would not
    # have it, and that is exactly the board an interpreter download is most
    # useful on.
    jh7110_ha_install_deps "interpreter runtime" libatomic1 || return 1

    if [[ -n "$JH7110_HA_PYTHON_PREBUILT_URL" ]]; then
        jh7110_ha_log "installing the prebuilt CPython $JH7110_HA_PYTHON_VERSION"
        if jh7110_ha_fetch_python && jh7110_ha_python_ready; then
            return 0
        fi
        # Downloaded, checked, unpacked and still not runnable.  Say why before
        # falling back, because the fallback takes an hour and the reason may
        # be something the administrator can fix in a minute.
        jh7110_ha_log "the prebuilt interpreter does not run here; building from source instead"
        jh7110_ha_python_diagnose
        rm -rf -- "$(jh7110_ha_python_prefix)"
    fi

    jh7110_ha_install_deps "CPython" "${JH7110_HA_PYTHON_DEPS[@]}" || return 1
    jh7110_ha_build_python || return 1
    if ! jh7110_ha_python_ready; then
        jh7110_ha_log "CPython $JH7110_HA_PYTHON_VERSION did not install correctly"
        return 1
    fi
    return 0
}

# The newest version pip would install for the interpreter that is actually
# going to run it.  Asking pip rather than reading a version off a web page is
# what keeps the answer honest: pip applies the package's own requires_python,
# so a release Home Assistant has already abandoned for being too new for its
# own interpreter is not offered here either.
jh7110_ha_resolve_version() {
    local python version
    python=$(jh7110_ha_python_bin)
    [[ -x "$python" ]] || return 1
    version=$(
        "$python" -m pip index versions homeassistant \
            --index-url "$JH7110_HA_PIP_INDEX" \
            --disable-pip-version-check 2>/dev/null \
            | sed -n 's/^homeassistant (\([^)]*\))$/\1/p'
    ) || true
    [[ -n "$version" ]] || return 1
    printf '%s' "$version"
}

# Turn what the user typed into a version that exists.  An empty argument means
# "the newest one", which is the only thing here that reaches the network on
# the user's behalf.
jh7110_ha_resolve_requested() {
    local requested=${1:-}
    if [[ -n "$requested" ]]; then
        if ! jh7110_ha_valid_version "$requested"; then
            jh7110_ha_log "not a Home Assistant version: $requested"
            return 1
        fi
        printf '%s' "$requested"
        return 0
    fi
    jh7110_ha_resolve_version
}

# One pass of `pip wheel` for a release, against whichever indexes the caller
# names.  It exists so that the pass can be made twice - once with the second
# index and once without - without either call site repeating the arguments
# that have nothing to do with the difference between them.
#
# `--prefer-binary` is what keeps a range pin from becoming a source build.
# pip's rule without it is to take the highest version it can see and only
# prefer a wheel among candidates for that one version, so an index that
# carries a wheel for the version Home Assistant pins still helps not at all
# when PyPI has a newer source release of the same package.  `grpcio` is
# exactly that case: hass-nabucasa asks for `grpcio<2,>=1.75.1`, the second
# index's newest riscv64 wheel is 1.83.1, PyPI's newest release is 1.84.0, and
# the install would spend hours compiling 1.84.0's C++ rather than take the
# wheel one minor version back.  With this flag the older wheel wins, the
# version is still inside what Home Assistant asked for, and the indexes are
# searched exactly as before - the flag changes which candidate is preferred,
# never where the candidates come from.
#
# The integration dependencies are named in this pass rather than in one of
# their own, so their wheels land in the wheelhouse with everything else and
# the install step - which reads the wheelhouse and no index at all - finds
# them there.
jh7110_ha_fetch_wheels() {
    local release=$1 version=$2
    shift 2
    "$release/bin/pip" --disable-pip-version-check \
        wheel "$@" \
        --prefer-binary \
        --timeout "$JH7110_HA_PIP_TIMEOUT" \
        --retries "$JH7110_HA_PIP_RETRIES" \
        --wheel-dir "$JH7110_HA_WHEELHOUSE" \
        --find-links "$JH7110_HA_WHEELHOUSE" \
        "homeassistant==$version" "${JH7110_HA_INTEGRATION_DEPS[@]}"
}

# Build one release: a virtual environment of its own plus the dependency
# closure inside it.
#
# Both `pip wheel` and `pip install` are given the wheelhouse as a source and
# as a destination.  The wheel step is what compiles the packages that have no
# riscv64 wheel; because the directory is both input and output, a package that
# was compiled for an earlier release is reused instead of rebuilt, and an
# interrupted run leaves the wheels that did finish for the next attempt.
#
# The second index is only consulted by the wheel step and never by the
# install: installs are offline (`--no-index`) and read the wheelhouse alone,
# so a release directory is always built from wheels that were fetched or
# compiled once and are on this board afterwards.
#
# That second index is a convenience that can also be what breaks the install.
# Its index pages link to files hosted on github.com, a different host from the
# index, and one that can be unreachable while the index answers perfectly well.
# A package that has a wheel on the second index and nowhere else is then worse
# off than one with no wheel at all: pip picks the wheel it cannot download and
# stops, where without the second index it would have built the same package
# from source and carried on.
#
# So the second index is tried first because it is much faster when it works,
# and dropped on failure because dropping it is the whole fix - pip then
# resolves against the primary index alone, finds no wheel for that package,
# and compiles it.  The retry is not the first attempt repeated: everything
# that did download is in the wheelhouse and in pip's cache.
#
# The raised timeout above is the first answer to that host and this is the
# second, because the two failures it produces need different ones.  A link
# that is merely slow is fixed by waiting longer, and an install that gives up
# on it throws away everything it already fetched.  A host that is genuinely
# unreachable is not fixed by waiting at all, and compiling from source is the
# way through - it needs no network beyond the primary index.
#
# Every failure after the virtual environment exists removes it again.  A
# release directory that did not finish is not a release: `current` is never
# pointed at it, and nothing will ever reuse it, because the next install
# targets the version that was asked for and a failed one is not that.  All it
# can do is occupy the several hundred megabytes this documentation tells the
# administrator to keep free for an upgrade - and it does so invisibly, since
# the next install reports on a different version entirely.  The wheelhouse is
# deliberately left alone: that is where the work of a failed attempt is worth
# keeping, and it is what makes the next attempt cheaper.
jh7110_ha_create_release() {
    local version=$1 release python
    release=$(jh7110_ha_release_dir "$version") || return 1
    python=$(jh7110_ha_python_bin)

    local extra=$JH7110_HA_PIP_EXTRA_INDEX
    local -a index_args=(--index-url "$JH7110_HA_PIP_INDEX")
    if [[ -n "$extra" ]]; then
        index_args+=(--extra-index-url "$extra")
    fi

    if jh7110_ha_release_exists "$version"; then
        jh7110_ha_log "release $version already exists at $release"
        return 0
    fi

    install -d -m 0755 "$JH7110_HA_PREFIX/releases" "$JH7110_HA_WHEELHOUSE" || return 1

    jh7110_ha_log "creating the virtual environment for Home Assistant $version"
    "$python" -m venv "$release" || {
        jh7110_ha_log "could not create the virtual environment for $version"
        rm -rf -- "$release"
        return 1
    }

    jh7110_ha_install_deps "wheel" "${JH7110_HA_WHEEL_DEPS[@]}" rustc cargo || {
        rm -rf -- "$release"
        return 1
    }

    # Names what is happening rather than how long it takes: with the second
    # index this is mostly downloading, and without it this is the compile that
    # the whole installation is measured in.
    jh7110_ha_log "fetching the wheels for Home Assistant $version"
    if ! jh7110_ha_fetch_wheels "$release" "$version" "${index_args[@]}"; then
        if [[ -z "$extra" ]]; then
            jh7110_ha_log "building wheels for $version failed"
            rm -rf -- "$release"
            return 1
        fi
        jh7110_ha_log "$extra could not be fetched from; building those packages from source instead"
        jh7110_ha_fetch_wheels "$release" "$version" \
            --index-url "$JH7110_HA_PIP_INDEX" || {
            jh7110_ha_log "building wheels for $version failed, with and without the second index"
            rm -rf -- "$release"
            return 1
        }
    fi

    jh7110_ha_log "installing Home Assistant $version into $release"
    "$release/bin/pip" --disable-pip-version-check \
        install \
        --no-index \
        --find-links "$JH7110_HA_WHEELHOUSE" \
        "homeassistant==$version" "${JH7110_HA_INTEGRATION_DEPS[@]}" || {
        jh7110_ha_log "installing $version failed"
        rm -rf -- "$release"
        return 1
    }

    if [[ ! -x "$release/bin/hass" ]]; then
        jh7110_ha_log "the installation finished but $release/bin/hass is missing"
        rm -rf -- "$release"
        return 1
    fi

    # Hand the release to the account that runs it, because Home Assistant
    # installs the requirements of an integration the first time that
    # integration is set up, and those installs go into the running
    # environment, which is this directory.  It is not a rare path: `otp` is
    # part of `default_config` and needs pyotp before the web interface ever
    # answers, and `homekit` needs four more packages.  A release left owned by
    # root fails every one of them with `Read-only file system`, and Home
    # Assistant reacts by aborting core initialization and starting in
    # recovery mode, so the board looks installed and serves nothing.
    #
    # What this costs is smaller than it looks.  The account already writes
    # `custom_components` under the config directory, which is on the import
    # path, so anyone who can run code as this account can already persist it
    # across restarts whatever this directory's owner is.  ProtectSystem=strict
    # still makes the path read-only at the mount level, so the matching
    # ReadWritePaths entry in the unit is what this depends on; neither half
    # works without the other.
    chown -R "$JH7110_HA_USER:$JH7110_HA_USER" "$release" || {
        jh7110_ha_log "could not give $release to $JH7110_HA_USER"
        rm -rf -- "$release"
        return 1
    }
    return 0
}
