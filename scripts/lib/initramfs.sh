#!/usr/bin/env bash
# Sourced by the rootfs, kernel and image stages. Both boards boot ext4.

boot_network_firmware=(
    rtl_nic/rtl8125b-2.fw
    iwlwifi-cc-a0-77.ucode
    iwlwifi-ty-a0-gf-a0-89.ucode
    iwlwifi-ty-a0-gf-a0.pnvm
    iwlwifi-6000-4.ucode
    iwlwifi-so-a0-jf-b0-77.ucode
    iwlwifi-bz-b0-fm-c0{-93.ucode,.pnvm}
    iwlwifi-bz-b0-gf-a0{-92.ucode,.pnvm}
    iwlwifi-gl-c0-fm-c0{-92.ucode,.pnvm}
)

check_boot_inputs() {
    local root=$1 file
    for file in usr/share/initramfs-tools/hooks/fsck usr/sbin/{fsck,fsck.ext4,e2fsck,logsave}; do
        [[ -x "$root/$file" ]] || die "missing executable for ext4 root checks: /$file"
    done
    for file in "${boot_network_firmware[@]}"; do
        [[ -s "$root/usr/lib/firmware/$file" ]] || die "missing network firmware: $file"
    done
}

verify_initramfs() {
    local archive=$1 root=$2 release=$3 entries file
    local -a firmware=(rgx.fw.36.50.54.182 rgx.sh.36.50.54.182)
    entries=$(lsinitramfs "$archive") || die "cannot read initrd: $archive"
    grep -Fxq init <<<"$entries" || die "initrd lacks /init"
    grep -Fxq -e "lib/modules/$release/modules.dep" -e "usr/lib/modules/$release/modules.dep" \
        <<<"$entries" || die "initrd lacks modules.dep for kernel $release"
    # fsck.ext4 is a symlink on Debian. Check its target and the log helper too.
    for file in fsck fsck.ext4 e2fsck logsave; do
        grep -Fxq -e "sbin/$file" -e "usr/sbin/$file" <<<"$entries" \
            || die "initrd lacks $file for ext4 root checks; rerun install-kernel"
    done
    # Historical merged-usr fixtures predate the wireless packages. Require
    # each installed set in the initrd, including the signed upstream regdb.
    if [[ -e "$root/usr/lib/firmware/regulatory.db-upstream" ]]; then
        firmware+=(regulatory.db{,.p7s}{,-upstream})
    fi
    if [[ -e "$root/etc/initramfs-tools/hooks/jh7110-iwlwifi" ]]; then
        firmware+=("${boot_network_firmware[@]}")
    fi
    for file in "${firmware[@]}"; do
        grep -Fxq -e "lib/firmware/$file" -e "usr/lib/firmware/$file" <<<"$entries" \
            || die "initrd lacks firmware: $file"
    done
}
