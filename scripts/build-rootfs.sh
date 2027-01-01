#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
readonly REPO_ROOT

die() {
    echo "build-rootfs: $*" >&2
    exit 1
}

[[ $# -eq 1 ]] || die "usage: $0 BOARD"
board=$1

# shellcheck source=/dev/null
source "$REPO_ROOT/board/$board/profile.conf"
# shellcheck source=lib/build-timestamps.sh
source "$REPO_ROOT/scripts/lib/build-timestamps.sh"

# The rootfs is where the image's file times come from: dpkg unpacks each
# package with the times the archive recorded, and the chroot then runs tools
# that stamp the moment they ran.  The image build normalises the inodes it
# creates from this tree, so what matters here is that the times are a function
# of the commit rather than of the runner - and that the chroot sees the same
# epoch, which is why it is passed into the environment below.
pin_build_timestamps

command -v mmdebstrap >/dev/null 2>&1 || die "mmdebstrap is required on the Linux build host"
# shellcheck source=lib/qemu.sh
source "$REPO_ROOT/scripts/lib/qemu.sh"
qemu_path=$(riscv_emulator)
command -v rsync >/dev/null 2>&1 || die "rsync is required"
[[ -f /usr/share/keyrings/debian-archive-keyring.gpg ]] \
    || die "missing Debian archive keyring: install debian-archive-keyring"
# The overlay copy uses --chown=root:root, the board config is written into
# root-owned directories and the customization runs inside a real chroot.
# Running unprivileged cannot satisfy any of those, so reject it up front
# instead of failing halfway through the rootfs assembly.
[[ "$EUID" -eq 0 ]] \
    || die "rootfs construction requires root; run: sudo make BOARD=$board rootfs"

readonly output_dir="$REPO_ROOT/$OUTPUT_ROOT/$board/rootfs"
readonly rootfs_dir="$output_dir/rootfs"
readonly package_dir="$REPO_ROOT/rootfs/packages"
readonly overlay_dir="$REPO_ROOT/rootfs/overlay"
readonly board_package_dir="$REPO_ROOT/$OUTPUT_ROOT/$board/packages"
readonly snapshot="$DEBIAN_SNAPSHOT"
readonly debian_keyring=/usr/share/keyrings/debian-archive-keyring.gpg

[[ ! -e "$rootfs_dir" ]] || die "output exists: $rootfs_dir; remove it explicitly before rebuilding"
mkdir -p "$output_dir"

# The GPU package is an input like the manifest is, and it is checked here
# rather than only where it is installed: mmdebstrap spends a quarter of an
# hour downloading and unpacking the base system before that point, and a
# missing package - the ordinary state of a tree where `make gpu-package` has
# not been run - would otherwise be discovered at the end of it.
shopt -s nullglob
early_gpu_packages=("$board_package_dir"/jh7110-pvr-rogue_*.deb)
early_mesa_packages=("$board_package_dir"/jh7110-pvr-mesa_*.deb)
shopt -u nullglob
[[ ${#early_gpu_packages[@]} -eq 1 ]] \
    || die "expected exactly one GPU package in $board_package_dir; run make BOARD=$board gpu-package"
[[ ${#early_mesa_packages[@]} -eq 1 ]] \
    || die "expected exactly one PowerVR Mesa package in $board_package_dir; run make BOARD=$board gpu-package"

# shellcheck source=lib/bootstrap.sh
source "$REPO_ROOT/scripts/lib/bootstrap.sh"
prepare_debian_base
# Check the base on cache hits too, before CI starts compiling the BSP.
# shellcheck source=lib/initramfs.sh
source "$REPO_ROOT/scripts/lib/initramfs.sh"
check_boot_inputs "$rootfs_dir"

# Files that exist in a checkout but are not part of the image: .DS_Store from
# anyone who has opened the tree in Finder, and bytecode from anyone who has
# imported the wizard module locally.  Neither references anything, and the
# image's file times are pinned to the commit, so bytecode the build host wrote
# has no business being in it.
rsync -a --chown=root:root \
    --exclude=.DS_Store --exclude=__pycache__ --exclude='*.pyc' \
    "$overlay_dir/" "$rootfs_dir/"
# Git records the executable bit, but the overlay is also copied from working
# trees that were edited on a filesystem that does not, so the mode each
# helper must have is stated here rather than assumed.
chmod 0755 "$rootfs_dir/usr/libexec/jh7110-prepare" \
    "$rootfs_dir/usr/libexec/jh7110-xorg" \
    "$rootfs_dir/usr/libexec/jh7110-console-setup" \
    "$rootfs_dir/usr/libexec/jh7110-account" \
    "$rootfs_dir/usr/libexec/jh7110-set-hostname" \
    "$rootfs_dir/usr/libexec/jh7110-oobe-backend" \
    "$rootfs_dir/usr/libexec/jh7110-greeter" \
    "$rootfs_dir/usr/bin/jh7110-oobe" \
    "$rootfs_dir/usr/bin/jh7110-info" \
    "$rootfs_dir/usr/bin/jh7110-gpu" \
    "$rootfs_dir/usr/bin/jh7110-test-graphics" \
    "$rootfs_dir/usr/bin/jh7110-diagnostics" \
    "$rootfs_dir/usr/bin/jh7110-welcome" \
    "$rootfs_dir/usr/bin/jh7110-ha" \
    "$rootfs_dir/usr/local/sbin/jh7110-mirror"
# polkit reads its rules as root and requires that nobody else can write them,
# and the chroot below asserts that; a checkout with a stricter umask would
# otherwise produce an image that fails its own check.
chmod 0644 "$rootfs_dir/etc/polkit-1/rules.d/50-jh7110-oobe.rules"

install -d -m 0755 "$rootfs_dir/etc/jh7110"
cat > "$rootfs_dir/etc/jh7110/board.conf" <<EOF
BOARD_ID=$BOARD_ID
BOARD_NAME='$BOARD_NAME'
DEFAULT_HOSTNAME=$DEFAULT_HOSTNAME
TIMEZONE=$TIMEZONE
DEFAULT_LOCALE=$DEFAULT_LOCALE
DEFAULT_LANGUAGE=$DEFAULT_LANGUAGE
SUPPORTED_LOCALES='$SUPPORTED_LOCALES'
ACCOUNT_MODEL=$ACCOUNT_MODEL
DEFAULT_USER=$DEFAULT_USER
EOF

# mmdebstrap --mode=root copies the build host's /etc/hostname and /etc/hosts
# into the target, and nothing used to overwrite them: two runs of the same
# commit produced images with different content, and the board booted
# answering to the CI runner's name with a hosts file that had never heard of
# it, which is the `sudo: unable to resolve host` warning on every command.
# Both files are written here, with the same functions the board runs, so the
# image ships and the first boot maintains one implementation.
inherited_hostname=$(head -n 1 "$rootfs_dir/etc/hostname" 2>/dev/null || true)
inherited_hostname=${inherited_hostname%%[[:space:]]*}
if [[ -n "$inherited_hostname" && "$inherited_hostname" != "$DEFAULT_HOSTNAME" ]]; then
    printf 'build-rootfs: replacing the inherited hostname %s with %s\n' \
        "$inherited_hostname" "$DEFAULT_HOSTNAME" >&2
fi
# The inherited hosts file describes the build host - its extra lines are not
# this image's - so the base entries are rendered from nothing and the result
# is a function of the profile alone.
: > "$rootfs_dir/etc/hosts"

# The library derives every path from these, and the board's own copy of it is
# the one that will run on the device; source the same file the overlay ships.
JH7110_ETC="$rootfs_dir/etc"
JH7110_STATE_DIR="$rootfs_dir/var/lib/jh7110"
readonly JH7110_ETC JH7110_STATE_DIR
# shellcheck source=../rootfs/overlay/usr/lib/jh7110/common.sh
source "$overlay_dir/usr/lib/jh7110/common.sh"
# This writes files only - it must never rename the machine doing the build.
jh7110_write_hostname_files "$DEFAULT_HOSTNAME" \
    || die "could not write the image hostname and hosts files"
if ! awk -v name="$DEFAULT_HOSTNAME" '
    $1 == "127.0.1.1" && $2 == name { found = 1 }
    END { exit !found }
' "$rootfs_dir/etc/hosts"; then
    die "$rootfs_dir/etc/hosts does not map 127.0.1.1 to $DEFAULT_HOSTNAME"
fi

printf '%s\n' "$TIMEZONE" > "$rootfs_dir/etc/timezone"
ln -sfn "/usr/share/zoneinfo/$TIMEZONE" "$rootfs_dir/etc/localtime"

# shellcheck source=../rootfs/overlay/etc/jh7110/mirrors.conf
source "$overlay_dir/etc/jh7110/mirrors.conf"
[[ "$JH7110_MIRROR_SUITE" == "$DEBIAN_SUITE" ]] || die "runtime suite differs from build suite"
env JH7110_ETC="$JH7110_ETC" "$rootfs_dir/usr/local/sbin/jh7110-mirror" auto
rm -f "$rootfs_dir/etc/apt/sources.list"
install -d -m 0755 "$rootfs_dir/etc/apt/apt.conf.d"
cat > "$rootfs_dir/etc/apt/apt.conf.d/80-jh7110-network" <<'EOF'
Acquire::Retries "5";
Acquire::http::Timeout "15";
Acquire::https::Timeout "15";
EOF

install -d -m 0755 "$rootfs_dir/etc/systemd/system/multi-user.target.wants"
ln -s ../jh7110-prepare.service \
    "$rootfs_dir/etc/systemd/system/multi-user.target.wants/jh7110-prepare.service"
# jh7110-console-setup is deliberately absent from every .wants directory: it
# is the recovery path for a board whose desktop cannot start, started by the
# greeter wrapper or by hand, and putting it in the boot path would be a way
# for the fallback to hold up the machine it is meant to rescue.

qemu_target="$rootfs_dir/usr/bin/qemu-riscv64-static"
cleanup_qemu() {
    rm -f "$qemu_target"
}
trap cleanup_qemu EXIT
install -m 0755 "$qemu_path" "$qemu_target"

gpu_deb_name=$(basename "${early_gpu_packages[0]}")
install -m 0644 "${early_gpu_packages[0]}" "$rootfs_dir/tmp/$gpu_deb_name"
mesa_deb_name=$(basename "${early_mesa_packages[0]}")
install -m 0644 "${early_mesa_packages[0]}" "$rootfs_dir/tmp/$mesa_deb_name"

chroot "$rootfs_dir" /usr/bin/env -i \
    HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin \
    LC_ALL=C DEBIAN_FRONTEND=noninteractive \
    SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" \
    DEFAULT_LOCALE="$DEFAULT_LOCALE" DEFAULT_LANGUAGE="$DEFAULT_LANGUAGE" \
    SUPPORTED_LOCALES="$SUPPORTED_LOCALES" DEFAULT_USER="$DEFAULT_USER" \
    DEFAULT_HOSTNAME="$DEFAULT_HOSTNAME" \
    GPU_DEB_NAME="$gpu_deb_name" MESA_DEB_NAME="$mesa_deb_name" \
    /bin/bash -Eeuc '
        # Almost every check below is silent when it passes, so a failure
        # would end the build with nothing but an exit status - which is how a
        # path that names a file this image does not ship took a rootfs
        # install to explain.  -E is set, so the trap reaches the loops, and
        # what it prints is the check that failed, path and all.
        trap "echo \"rootfs: check failed: \$BASH_COMMAND\" >&2" ERR
        dpkg --install "/tmp/$GPU_DEB_NAME" "/tmp/$MESA_DEB_NAME"
        rm -f "/tmp/$GPU_DEB_NAME" "/tmp/$MESA_DEB_NAME"
        for locale_name in $SUPPORTED_LOCALES; do
            LC_ALL="$locale_name" locale charmap | grep -Fx UTF-8 >/dev/null
        done
        update-locale LANG="$DEFAULT_LOCALE" LANGUAGE="$DEFAULT_LANGUAGE" \
            LC_MESSAGES="$DEFAULT_LOCALE"
        # update-locale validates the settings but writes a Perl hash in
        # random order. Canonicalize its output without replacing the PAM link.
        test /etc/default/locale -ef /etc/locale.conf
        grep -Fxq "LANG=$DEFAULT_LOCALE" /etc/locale.conf
        grep -Fxq "LANGUAGE=$DEFAULT_LANGUAGE" /etc/locale.conf
        grep -Fxq "LC_MESSAGES=$DEFAULT_LOCALE" /etc/locale.conf
        LC_ALL=C sort -o /etc/locale.conf /etc/locale.conf
        test -s /etc/dpkg/dpkg.cfg.d/60-jh7110-languages
        test -s /usr/share/locale/zh_CN/LC_MESSAGES/xfce4-session.mo
        test -s /usr/share/locale/zh_CN/LC_MESSAGES/apt.mo
        test -s /usr/share/backgrounds/jh7110/avatar.svg
        test -s /usr/share/backgrounds/jh7110/horizon.svg
        test -s /usr/share/backgrounds/jh7110/mark.svg
        test -s /etc/lightdm/lightdm-gtk-greeter.conf.d/60-jh7110.conf
        test -x /usr/bin/fcitx5
        test -s /usr/share/dbus-1/services/org.a11y.Bus.service
        # LightDM enumerates this directory before it creates per-user data.
        install -d -m 0750 -o root -g lightdm /var/lib/lightdm/data
        test -x /usr/libexec/polkit-mate-authentication-agent-1
        test -s /usr/lib/systemd/user/dbus.service
        test -s /usr/lib/systemd/user/pipewire.service
        test -s /usr/lib/systemd/system/rtkit-daemon.service
        test -x /usr/bin/xdg-open
        test -x /usr/bin/xauth
        test -x /usr/bin/zstd
        test -x /usr/bin/jh7110-gpu
        test -x /usr/libexec/jh7110-xorg
        test -x /usr/lib/xorg/Xorg
        test -s /usr/lib/xorg/modules/libglamoregl.so
        test -s /usr/share/jh7110/xorg-glamor/20-jh7110.conf
        test -s /etc/X11/xorg.conf.d/20-jh7110-safe-desktop.conf
        test -x /opt/jh7110/pvr/bin/egl-check
        test -x /usr/local/bin/jh7110-mirror
        test -x /usr/sbin/wpa_supplicant
        # The BSP trusts the upstream regdb keys in net/wireless/certs.
        # Debian installs a different signature by default. Switch both
        # files as a pair, keeping the packages upgradable via alternatives.
        update-alternatives --set regulatory.db /lib/firmware/regulatory.db-upstream
        test "$(readlink -f /lib/firmware/regulatory.db)" = /usr/lib/firmware/regulatory.db-upstream
        test "$(readlink -f /lib/firmware/regulatory.db.p7s)" = /usr/lib/firmware/regulatory.db.p7s-upstream
        test -s /usr/lib/firmware/regulatory.db
        test -s /usr/lib/firmware/regulatory.db.p7s
        test -x /usr/bin/clinfo
        test -x /usr/bin/vulkaninfo
        test -f /usr/share/fcitx5/inputmethod/pinyin.conf
        test -s /usr/lib/apt/methods/mirror
        test -s /etc/apt/mirrors/jh7110-debian.list
        test -s /etc/apt/mirrors/jh7110-security.list
        passwd --lock root
        systemctl preset-all
        systemctl enable NetworkManager systemd-timesyncd ssh lightdm jh7110-prepare jh7110-pvr zramswap
        # The wizard talks to the setup backend over this socket, so it is up
        # before the greeter session starts and the daemon behind it is started
        # by the first connection rather than at boot.
        systemctl enable jh7110-oobe-backend.socket
        # jh7110-console-setup is never enabled: it is the tty9 recovery path a
        # working desktop never needs.  preset-all could have enabled it, so it
        # is disabled and then checked - the unit has no [Install] section, and
        # `disable` on one of those succeeds without doing anything, so the
        # check is what actually establishes the state.
        systemctl disable jh7110-console-setup.service >/dev/null 2>&1 || true
        console_setup_state=$(systemctl is-enabled jh7110-console-setup.service 2>/dev/null || true)
        if [[ $console_setup_state == enabled* ]]; then
            echo "rootfs: jh7110-console-setup.service must not be enabled" >&2
            exit 1
        fi
        systemctl set-default graphical.target
        # smartd is useful when a SMART-capable disk is attached, but it is
        # not a boot prerequisite and exits noisily on SD/eMMC-only boards.
        # Keep smartmontools installed while leaving its daemon opt-in.
        #
        # systemd-networkd is the other unit this image wants off: it is a
        # second network stack next to the NetworkManager the image ships,
        # configures and writes /etc/resolv.conf for, and nothing asks for it
        # but the preset fallthrough - no package enables it, and no .network
        # file matches the ethernet on this board.  Left on it managed nothing and
        # systemd-networkd-wait-online.service spent 120 seconds of every boot
        # waiting for connectivity that never came, then failed.
        #
        # Neither of those is decided by disabling the unit here.  This image
        # ships without /etc/machine-id on purpose, systemd reads a boot with
        # no machine id as a first boot, and its preset pass rewrites the
        # enabled state of every unit from the preset policy - on the board,
        # after this build has finished.  What keeps them off is
        # /etc/systemd/system-preset/50-jh7110.preset in the overlay.
        #
        # That is not a theory: an earlier version of this script disabled
        # smartd here, removed the symlinks, read the state back, saw
        # "disabled", and shipped an image where the first boot put them back
        # and failed a unit on every boot of a board with no SMART device.
        #
        # The check below reads the state the next boot acts on, and it has to
        # stand after the `preset-all` above, because that pass is the one the
        # board repeats.  A preset file that went missing, or that named the
        # wrong unit, leaves the unit enabled here and stops the build instead
        # of the board.
        #
        # jh7110-ha.service is in this list for the opposite reason: it is
        # optional software, the image does not ship Home Assistant, and a unit
        # that is enabled on a board where the installer never ran is a failed
        # start on every boot.  Its ConditionPathExists would keep it from
        # doing anything, which is exactly why the enabled state has to be
        # checked here - the symptom of getting this wrong is silent.
        for service in \
            smartmontools.service smartd.service \
            systemd-networkd.service systemd-networkd.socket \
            systemd-networkd-wait-online.service \
            apt-daily.timer apt-daily-upgrade.timer \
            podman.socket podman.service podman-auto-update.timer \
            podman-restart.service netavark-dhcp-proxy.socket ssh.socket \
            jh7110-ha.service
        do
            service_state=$(systemctl is-enabled "$service" 2>/dev/null || true)
            if [[ $service_state == enabled* ]]; then
                echo "rootfs: $service is still enabled" >&2
                exit 1
            fi
        done
        # Validate target binaries and desktop payload before assembling an image.
        # `id`, `passwd` and `ssh-keygen` are not used by the build - they are
        # what a person runs on the board afterwards (`id jh7110`,
        # `passwd -S jh7110`) and what the first boot runs before anyone can
        # log in, so their absence is a property of this image and is checked
        # here rather than discovered on the board.
        for helper in chvt whiptail growpart resize2fs lsblk \
            useradd usermod chpasswd getent id passwd ssh-keygen; do
            command -v "$helper" >/dev/null
        done
        # The serial console ends in two programs: agetty draws the prompt and
        # /bin/login is what the prompt hands the terminal to.  Debian moved
        # login out of util-linux into a package of its own, so an image can
        # boot as far as the serial port, print the kernel log, and never
        # offer a login at all.  Both are asserted here, with the PAM stack
        # /bin/login reads - login without /etc/pam.d/login is a prompt that
        # refuses every password - because none of the three is anything the
        # image says it has: they are what the packages in the manifest
        # happened to install.
        test -x /bin/login
        test -s /etc/pam.d/login
        getty_path=
        for getty in /sbin/agetty /usr/sbin/agetty; do
            if [[ -x "$getty" ]]; then
                getty_path=$getty
            fi
        done
        if [[ -z "$getty_path" ]]; then
            echo "rootfs: agetty is missing; the serial console has nothing to draw a prompt" >&2
            exit 1
        fi
        # The unit is what starts agetty on the board.  It cannot be started
        # here - QEMU user-mode is not a booted system, which is why this is a
        # check on the units rather than on running services - so what is
        # asserted is that the unit exists and says what the boot will ask it.
        # systemctl cannot answer for a unit inside a chroot: it reports that it
        # is ignoring the command and returns success having printed nothing, so
        # the unit file is what is checked for.  The state below is a different
        # question and one systemd does answer here, from the files alone.
        test -s /usr/lib/systemd/system/serial-getty@.service
        systemctl cat serial-getty@ttyS0.service >/dev/null
        # The unit is instantiated by the systemd generator from
        # `console=ttyS0,115200` in the kernel command line, so it is static
        # rather than enabled - but a masked one would never be started, and
        # that is the state worth failing on.  The state is printed either way
        # so that a build log says which one this image has.
        getty_state=$(systemctl is-enabled serial-getty@ttyS0.service 2>/dev/null || true)
        if [[ "$getty_state" == masked ]]; then
            echo "rootfs: serial-getty@ttyS0.service is masked; nothing would start the serial console" >&2
            exit 1
        fi
        printf "rootfs: serial-getty@ttyS0.service is %s\\n" "${getty_state:-unresolved}"
        # ssh is the way into a board with no monitor and no serial cable, and
        # the enable above is what makes it reachable from the first boot.  The
        # state is read back rather than assumed: an enable that failed, or one
        # that had no unit to enable, would otherwise be an image that is only
        # reachable at the end of a serial cable.
        test -x /usr/sbin/sshd
        test -s /usr/lib/systemd/system/ssh.service
        systemctl cat ssh.service >/dev/null
        ssh_state=$(systemctl is-enabled ssh.service 2>/dev/null || true)
        if [[ "$ssh_state" != enabled ]]; then
            echo "rootfs: ssh.service is not enabled (state: ${ssh_state:-unknown})" >&2
            exit 1
        fi
        test -s /etc/systemd/system/ssh.service.d/10-jh7110.conf
        test -s /etc/ssh/sshd_config.d/90-jh7110.conf
        # The image ships no host keys and sshd will not start without them, so
        # the daemon is ordered after the unit that makes them on the first boot.
        # Both are wanted by multi-user.target: without the ordering they start
        # together, the daemon can reach its own start-up check first, exit with
        # "no hostkeys available" - and a unit that exited that way is not
        # restarted, so the board stays unreachable until someone reboots it.
        grep -qx "After=jh7110-prepare.service" /etc/systemd/system/ssh.service.d/10-jh7110.conf
        # sshd refuses to parse a configuration it has no host key for, and the
        # image deliberately ships without them, so the check runs against a
        # rendered copy of the shipped configuration with one throwaway key.
        # What is validated is the file - the drop-in included, in the position
        # sshd reads it - and not the presence of the board keys, which
        # the first boot creates and which must not exist in the image.
        #
        # sshd also refuses to be checked without the privilege separation
        # directory, and /run in a chroot that has never been booted is empty:
        # on the board systemd makes that directory from the unit drop-in before
        # sshd starts, and this makes it here so that the same configuration is
        # validated in both places.  Nothing survives the build from it - /run is
        # a tmpfs on the board and is mounted over whatever the image carries.
        install -d -m 0755 /run/sshd
        sshd_check_dir=$(mktemp -d)
        ssh-keygen -q -t ed25519 -N "" -f "$sshd_check_dir/host_key" >/dev/null
        {
            printf "HostKey %s\\n" "$sshd_check_dir/host_key"
            cat /etc/ssh/sshd_config
        } > "$sshd_check_dir/sshd_config"
        if ! sshd_output=$(sshd -t -f "$sshd_check_dir/sshd_config" 2>&1); then
            printf "%s\\n" "$sshd_output" >&2
            rm -rf "$sshd_check_dir"
            exit 1
        fi
        rm -rf "$sshd_check_dir"
        # The desktop account is created by the first-run setup, so the group
        # it uses to become an administrator has to exist in the image.
        getent group sudo >/dev/null
        # nft opens a NETLINK_NETFILTER socket even for a dry run, and QEMU
        # user-mode does not provide one, so the checker itself cannot start
        # there.  Only a real ruleset error may fail the build.
        if ! nft_output=$(nft -c -f /etc/nftables.conf 2>&1); then
            if [[ $nft_output == *"Netlink socket"* ||
                $nft_output == *"Protocol not supported"* ]]; then
                echo "rootfs: WARN nft syntax check skipped; QEMU user-mode has no netlink" >&2
            else
                printf "%s\\n" "$nft_output" >&2
                exit 1
            fi
        fi
        # The board has to be able to resolve its own name before the first
        # boot even runs, and a hosts file with no 127.0.1.1 line is the
        # `sudo: unable to resolve host` warning waiting to happen.
        # Resolving its own name is what `sudo` needs, and it is the one check
        # that reads the file the way the board will.  A failure here prints
        # what is in the file, because that is the whole diagnosis.
        if ! getent hosts "$DEFAULT_HOSTNAME" > /dev/null; then
            echo "rootfs: /etc/hosts does not resolve $DEFAULT_HOSTNAME:" >&2
            cat /etc/hosts >&2
            exit 1
        fi
        # The two boards are built from one tree by one recipe, and the profile
        # is the only thing that decides which of them this image is.  The name
        # the board answers to is written by that profile, so the check is that
        # this image carries its own name and not the other board name - a copy
        # and paste that reached /etc/hostname would otherwise ship a Mars that
        # calls itself a VisionFive 2.
        grep -qx "$DEFAULT_HOSTNAME" /etc/hostname
        if [[ "$DEFAULT_HOSTNAME" == jh7110-mars ]]; then
            other_hostname=jh7110-vf2
        else
            other_hostname=jh7110-mars
        fi
        if grep -q "$other_hostname" /etc/hostname /etc/hosts; then
            echo "rootfs: this image carries the name of the other board: $other_hostname" >&2
            exit 1
        fi
        test -s /usr/lib/xorg/modules/drivers/modesetting_drv.so
        test -s /usr/share/xsessions/xfce.desktop
        # The greeter runs the wrapper, and the wrapper execs the real greeter
        # once the setup is done, so both have to be in the image: with only
        # one of them the session either never reaches a login screen or never
        # reaches the wizard.
        test -s /usr/share/xgreeters/lightdm-gtk-greeter.desktop
        test -s /usr/share/xgreeters/jh7110-greeter.desktop
        test -x /usr/libexec/jh7110-greeter
        test -s /etc/X11/xorg.conf.d/20-jh7110-safe-desktop.conf
        # The first-run setup is how a fresh image gets an account, so the
        # pieces it is made of are build failures if they are missing rather
        # than something discovered by a board that boots to a login prompt
        # nothing can answer.  --check imports python3-gi and GTK 3 and opens
        # no display, which is what makes it usable here.
        test -x /usr/bin/jh7110-oobe
        test -x /usr/bin/jh7110-diagnostics
        test -x /usr/bin/jh7110-welcome
        # Two helpers live in /usr/libexec because the system runs them, and
        # they are also the two a person types by hand when the desktop does
        # not come up: the recovery setup and the machine preparation.  What
        # the README and the wizard print has to be a command that exists on
        # the path a person has, so the names are shipped as well.
        test -x /usr/bin/jh7110-console-setup
        test -x /usr/bin/jh7110-prepare
        # The wizard runs as lightdm inside the greeter session and appends to
        # this file.  /var/log belongs to root, so without a file that is
        # already there and already owned by lightdm, every line the wizard
        # writes about itself goes nowhere and the troubleshooting page sends
        # the reader to a file that does not exist.
        install -o lightdm -g adm -m 0640 /dev/null /var/log/jh7110-oobe.log
        [[ $(stat -c "%U %G %a" /var/log/jh7110-oobe.log) == "lightdm adm 640" ]]
        # Exercise both the desktop launcher and the non-graphical command.
        grep -Fxq "Exec=/usr/bin/jh7110-welcome --window" /usr/share/applications/jh7110-welcome.desktop
        grep -Fxq "Terminal=false" /usr/share/applications/jh7110-welcome.desktop
        LC_ALL=zh_CN.UTF-8 /usr/bin/jh7110-welcome | grep -F "jh7110-mirror status" >/dev/null
        test -x /usr/libexec/jh7110-oobe-backend
        test -s /usr/lib/jh7110/oobe.py
        # Importing the wizard module writes compiled bytecode beside it, in a
        # __pycache__ directory the tree does not otherwise have, and the header
        # of a .pyc holds the mtime of the source it was compiled from - a file
        # rsync had just brought from the build host, carrying the time of that
        # checkout.  The image build pins the metadata of every inode
        # afterwards, which is not the time the header remembers.  The import is
        # the check; the bytecode is neither wanted nor true, so the interpreter
        # is told not to write it.
        PYTHONDONTWRITEBYTECODE=1 jh7110-oobe --check
        # The socket is how the wizard reaches the backend, and the unit behind
        # it is what the first connection starts; without either the window
        # runs and every page that changes something fails.
        test -s /etc/systemd/system/jh7110-oobe-backend.socket
        test -s /etc/systemd/system/jh7110-oobe-backend.service
        # A rule file polkit will ignore is worse than none: the greeter asks
        # for the recovery unit and would be refused without a word about why.
        # polkit evaluates its javascript at runtime and ships no checker, so
        # what is checked here is what can be: the file is where polkit looks
        # and only root can rewrite it.
        test -s /etc/polkit-1/rules.d/50-jh7110-oobe.rules
        [[ $(stat -c "%U %a" /etc/polkit-1/rules.d/50-jh7110-oobe.rules) == "root 644" ]]
        # The greeter account is the one the socket is readable by and the one
        # the wizard runs as, so it has to exist in the image.
        getent passwd lightdm >/dev/null
        # The desktop GL/EGL stack is Mesa and runs on the CPU: the locked PVR
        # archive contains no EGL runtime at all (only a static libIMGeglsup.a
        # in its staging tree), so there is no vendor EGL for GLVND to load.
        # mmdebstrap also bootstraps with Apt::Install-Recommends false, which
        # means these libraries are only guaranteed by hard dependencies.  A
        # snapshot update that drops one would otherwise ship an image that
        # boots to a desktop with no GL and no EGL, so fail the build here.
        for graphics_library in libEGL.so.1 libEGL_mesa.so.0 libGLX_mesa.so.0 \
            libGLESv2.so.2 libgbm.so.1 libvulkan.so.1 libOpenCL.so.1 libxcb-dri2.so.0 \
            dri/swrast_dri.so dri/kms_swrast_dri.so; do
            graphics_matches=(/usr/lib/*-linux-gnu/$graphics_library)
            # An unmatched glob stays literal and a match can be an empty file,
            # so both cases are reported instead of failing on a bare test -s.
            if [[ ${#graphics_matches[@]} -ne 1 ||
                ! -s "${graphics_matches[0]}" ]]; then
                echo "rootfs: missing or empty graphics runtime: $graphics_library" >&2
                exit 1
            fi
        done
        # Load the ICDs inside the RISC-V chroot. This resolves transitive
        # dependencies without requiring a GPU on the build host.
        test -s /etc/vulkan/icd.d/icdconf.json
        test -s /usr/lib/libVK_IMG.so
        test -s /etc/OpenCL/vendors/IMG.icd
        test -s /usr/lib/libPVROCL.so
        python3 -B - <<"PY"
from ctypes import CDLL
CDLL("libvulkan.so.1").vkGetInstanceProcAddr
CDLL("libOpenCL.so.1").clGetPlatformIDs
CDLL("libVK_IMG.so").vk_icdGetInstanceProcAddr
CDLL("libPVROCL.so").clIcdGetPlatformIDsKHR
CDLL("libpvr_dri_support.so").PVRDRIRegisterVersionedCallbacksV2
PY
        # Resolve the private EGL stack in a separate process. No LD_LIBRARY_PATH
        # is exported to the system, the greeter or the desktop applications.
        LD_LIBRARY_PATH=/opt/jh7110/pvr/lib python3 -B - <<"PY"
from ctypes import CDLL
from pathlib import Path
prefix = Path("/opt/jh7110/pvr/lib")
for name, symbol in (("libgbm.so.1", "gbm_bo_create"),
                     ("libEGL.so.1", "eglInitialize"),
                     ("libGLESv2.so.2", "glDrawArrays"),
                     ("dri/pvr_dri.so", "__driDriverGetExtensions_pvr"),
                     ("dri/starfive_dri.so", "__driDriverGetExtensions_starfive")):
    getattr(CDLL(str(prefix / name)), symbol)
PY
        # These carry the identities and the clock of the machine that built the
        # image rather than anything the image is meant to have: dpkg and apt log
        # each step with the time it ran, and the machine id and host keys are
        # per-installation secrets.  The image build pins the metadata of every
        # inode it writes, but a log line is content and no pass can reach it, so
        # the files are removed here - systemd and the first-boot unit create
        # both identities on the board, where they belong.
        rm -f /var/log/dpkg.log /var/log/dpkg.log.* /var/log/alternatives.log \
            /var/log/alternatives.log.* /var/log/bootstrap.log
        rm -f /var/log/apt/*
        rm -f /etc/machine-id
        rm -f /etc/ssh/ssh_host_*
        # nvme-cli generates these two in its postinst, and both are random:
        # the initiator name and host id of one machine.  The image is
        # installed on many boards, so generated here they would be the same
        # identity on all of them - and a different one between two builds of
        # one commit.  The first-boot unit makes them on the board, with the
        # same "only when missing" check the package itself uses.
        rm -f /etc/nvme/hostnqn /etc/nvme/hostid
        # mmdebstrap --mode=root copies the host copy of this file into the
        # target so that the chroot can reach its mirror, and left there it is
        # two things the image should not ship: a file that differs between two
        # builds of one commit, and the resolver address of the machine that
        # built it, which answers nowhere the board is used.  NetworkManager
        # writes this file on the board when a connection comes up, so there
        # the resolver arrives with the network rather than with the image.
        rm -f /etc/resolv.conf
        # ldconfig keeps this file as a record of the directories it has
        # already scanned, so on the build host it describes the tree of that
        # copy of Debian rather than the one being assembled, and no package
        # reads it: the loader reads /etc/ld.so.cache, and ldconfig rebuilds
        # both from the library list when it next runs.  Left in, it is a file
        # that differs between two builds of one commit with nothing behind
        # the difference.
        rm -f /var/cache/ldconfig/aux-cache
        # Read back what the removals above are for.  The machine id and the
        # SSH host keys belong to the board and to no other: made at build time
        # they would be one identity shared by every board the image is written
        # to, which is why they are removed here and created on the board by
        # the first boot.  A removal that a change elsewhere quietly undid is
        # exactly the kind of thing nothing else in this build would notice -
        # openssh-server generates host keys when it is installed, so an image
        # that kept them would look entirely normal and be one machine.
        apt-get clean
        rm -rf /var/lib/apt/lists/*
        if [[ -s /etc/machine-id ]]; then
            echo "rootfs: the image ships a machine id; it belongs on the board" >&2
            exit 1
        fi
        for host_key in /etc/ssh/ssh_host_*; do
            if [[ -e "$host_key" ]]; then
                echo "rootfs: the image ships an SSH host key: $host_key" >&2
                exit 1
            fi
        done
    '
cleanup_qemu
trap - EXIT

printf 'rootfs build complete: %s\n' "$rootfs_dir"
