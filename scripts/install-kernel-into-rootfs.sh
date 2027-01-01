#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
readonly REPO_ROOT

die() {
    echo "install-kernel-into-rootfs: $*" >&2
    exit 1
}

# shellcheck source=lib/build-timestamps.sh
source "$REPO_ROOT/scripts/lib/build-timestamps.sh"
# shellcheck source=lib/initramfs.sh
source "$REPO_ROOT/scripts/lib/initramfs.sh"

[[ $# -eq 1 ]] || die "usage: $0 BOARD"
board=$1

# shellcheck source=/dev/null
source "$REPO_ROOT/board/$board/profile.conf"

# mkinitramfs is the one tool in this script that writes the wall clock into
# what it produces unless it is told not to.  With SOURCE_DATE_EPOCH set it
# touches every file newer than the epoch to that second and passes cpio
# --reproducible, which drops the inode and device numbers the archive would
# otherwise carry; without it, it does neither, and the initrd it writes is a
# function of when the build ran.
pin_build_timestamps

for command_name in dpkg-deb depmod chroot lsinitramfs sha256sum stat cmp; do
    command -v "$command_name" >/dev/null 2>&1 || die "missing command: $command_name"
done

readonly rootfs_dir="$REPO_ROOT/$OUTPUT_ROOT/$board/rootfs/rootfs"
readonly kernel_dir="$REPO_ROOT/$OUTPUT_ROOT/$board/kernel"
readonly package_dir="$REPO_ROOT/$OUTPUT_ROOT/$board/packages"

[[ -d "$rootfs_dir" ]] || die "missing rootfs: run make BOARD=$board rootfs"

shopt -s nullglob
image_packages=("$package_dir"/linux-image-*.deb)
shopt -u nullglob
[[ ${#image_packages[@]} -eq 1 ]] || die "expected exactly one linux-image package in $package_dir"

kernel_release_file="$kernel_dir/include/config/kernel.release"
[[ -s "$kernel_release_file" ]] || die "kernel release file is missing: $kernel_release_file"
kernel_release=$(<"$kernel_release_file")
# The separately checksum-pinned Mars regression fixture predates the suffix.
[[ "$kernel_release" == *"-jh7110-$BOARD_ID" ||
    ( "${JH7110_LEGACY_FIXTURE:-0}" == 1 && "$board" == mars && "$kernel_release" == 6.12.5+ ) ]] \
    || die "kernel $kernel_release does not match board $BOARD_ID"
[[ $(dpkg-deb -f "${image_packages[0]}" Package) == "linux-image-$kernel_release" &&
   $(dpkg-deb -f "${image_packages[0]}" Architecture) == riscv64 &&
   $(dpkg-deb -f "${image_packages[0]}" Version) == "$KERNEL_PACKAGE_VERSION" ]] \
    || die "unexpected kernel package for $BOARD_ID ($kernel_release)"
target_loader="$rootfs_dir/usr/lib/ld-linux-riscv64-lp64d.so.1"
compat_loader="$rootfs_dir/lib/ld-linux-riscv64-lp64d.so.1"
if [[ ! -f "$target_loader" ]]; then
    target_loader=$(find "$rootfs_dir/usr/lib" "$rootfs_dir/lib" \
        -type f -name 'ld-linux-riscv64*.so*' -print -quit 2>/dev/null || true)
fi
[[ -n "$target_loader" && -f "$target_loader" ]] \
    || die "riscv64 dynamic loader is missing from $rootfs_dir"
printf 'install-kernel: riscv64 loader %s -> %s\n' \
    "$target_loader" "pending merged-usr repair"

printf 'install-kernel: extracting %s\n' "${image_packages[0]}"
kernel_payload=$(mktemp -d "$package_dir/.kernel-payload.XXXXXX")
trap 'rm -rf "$kernel_payload"' EXIT
dpkg-deb --extract "${image_packages[0]}" "$kernel_payload"
# bindeb-pkg runs dtbs_install. Catch a packaging rebuild that has
# replaced our selected display, audio or memory configuration.
for dtb in "${KERNEL_DTBS[@]}"; do
    cmp "$kernel_dir/arch/riscv/boot/dts/starfive/$dtb" \
        "$kernel_payload/usr/lib/linux-image-$kernel_release/starfive/$dtb" \
        || die "kernel package and boot DTB differ: $dtb"
done
bash "$REPO_ROOT/scripts/merge-kernel-payload.sh" "$kernel_payload" "$rootfs_dir"
if [[ ! -e "$compat_loader" ]]; then
    compat_target=$(realpath --relative-to="$rootfs_dir/lib" "$target_loader")
    ln -s "$compat_target" "$compat_loader"
fi
[[ -e "$compat_loader" ]] || die "could not provide $compat_loader"
[[ -L "$rootfs_dir/lib" && -e "$compat_loader" ]] \
    || die "kernel extraction broke merged-usr or the ELF interpreter"
printf 'install-kernel: running depmod for %s\n' "$kernel_release"
depmod -b "$rootfs_dir" "$kernel_release"
if [[ "$kernel_release" == *-jh7110-* ]]; then
    python3 "$REPO_ROOT/scripts/image_inputs.py" verify --root "$rootfs_dir" --kernel "$kernel_release"
fi
# fstab is generated later, once the GPT exists. Auto-detection inside this
# chroot silently omits fsck. Persist the setting for updates on the board.
install -d -m 0755 "$rootfs_dir/boot" "$rootfs_dir/etc/initramfs-tools/conf.d"
printf 'FSTYPE=%s\n' "$ROOT_FILESYSTEM" > "$rootfs_dir/etc/initramfs-tools/conf.d/jh7110-root"
# Debian's qemu binfmt wrapper uses /etc/qemu-binfmt/<arch> as its ELF
# interpreter prefix. That prefix is host-specific, so provide the equivalent
# target-root mapping temporarily while mkinitramfs launches target helpers
# such as ldconfig. Without it, GitHub's Ubuntu runner reports that
# /lib/ld-linux-riscv64-lp64d.so.1 cannot be opened from nested target execs.
# shellcheck source=lib/qemu.sh
source "$REPO_ROOT/scripts/lib/qemu.sh"
qemu_path=$(riscv_emulator)
qemu_target="$rootfs_dir/usr/bin/qemu-riscv64-static"
qemu_binfmt_dir="$rootfs_dir/etc/qemu-binfmt"
qemu_binfmt_link="$qemu_binfmt_dir/riscv64"
qemu_binfmt_link_created=0
cleanup_qemu() {
    rm -rf "$kernel_payload"
    rm -f "$qemu_target"
    if [[ "$qemu_binfmt_link_created" -eq 1 ]]; then
        rm -f "$qemu_binfmt_link"
        rmdir --ignore-fail-on-non-empty "$qemu_binfmt_dir"
    fi
}
trap cleanup_qemu EXIT
install -m 0755 "$qemu_path" "$qemu_target"
if [[ ! -e "$qemu_binfmt_link" && ! -L "$qemu_binfmt_link" ]]; then
    install -d -m 0755 "$qemu_binfmt_dir"
    ln -s /usr "$qemu_binfmt_link"
    qemu_binfmt_link_created=1
fi
[[ -e "$qemu_binfmt_link" ]] || die "could not provide $qemu_binfmt_link"
# Exercise the actual runtime /lib interpreter path. The /usr QEMU prefix
# used by mkinitramfs below can otherwise conceal a broken target /lib.
chroot "$rootfs_dir" /usr/bin/qemu-riscv64-static -L / /bin/true
# The init alias dispatches compatibility/telinit options outside PID 1.
# Check the real systemd executable instead of passing it init-only argv[0].
[[ -L "$rootfs_dir/sbin/init" ]] || die "systemd init link is missing"
chroot "$rootfs_dir" /usr/bin/qemu-riscv64-static -L / /usr/lib/systemd/systemd --version
printf 'install-kernel: generating initrd for %s\n' "$kernel_release"
# env -i drops everything that is not named here, the epoch included, which is
# why the variable is passed explicitly: the man page's "attempts to generate a
# reproducible initramfs image" is the setting, not the default.
chroot "$rootfs_dir" /usr/bin/qemu-riscv64-static -L /usr /usr/bin/env -i \
    HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin \
    LC_ALL=C DEBIAN_FRONTEND=noninteractive QEMU_LD_PREFIX=/usr \
    SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" \
    /usr/sbin/mkinitramfs -o "/boot/initrd.img-$kernel_release" "$kernel_release"
initrd="$rootfs_dir/boot/initrd.img-$kernel_release"
verify_initramfs "$initrd" "$rootfs_dir" "$kernel_release"
# The initrd is generated by mkinitramfs. Its size and digest are printed so that
# two build logs can be compared without the artifact around them: if they
# agree here, the tool that used to stamp the build clock into this file has
# stopped doing that.
printf 'install-kernel: initrd %s is %s bytes, sha256 %s\n' \
    "$kernel_release" "$(stat -c %s "$initrd")" \
    "$(sha256sum "$initrd" | cut -d' ' -f1)"
printf 'kernel installed into rootfs: %s (%s)\n' "$board" "$kernel_release"
