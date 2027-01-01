#!/usr/bin/env bash
# Sourced by the rootfs, kernel and image stages. Both boards boot ext4.

# r8169 probes before mounting root. Intel PCIe modules load from the
# installed system and can select any compatible API in firmware-iwlwifi.
root_network_firmware=(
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
    for file in "${root_network_firmware[@]}"; do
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
    # The historical merged-usr fixture predates the network firmware.
    # Keep the signed regulatory database and built-in r8169 firmware early.
    if [[ -e "$root/usr/lib/firmware/regulatory.db-upstream" ]]; then
        firmware+=(regulatory.db{,.p7s}{,-upstream})
    fi
    if [[ -e "$root/usr/lib/firmware/rtl_nic/rtl8125b-2.fw" ]]; then
        firmware+=(rtl_nic/rtl8125b-2.fw)
    fi
    if [[ "$release" == *-jh7110-* ]]; then
        grep -Eq '^alias pci:.* iwlwifi$' "$root/usr/lib/modules/$release/modules.alias" \
            || die "missing Intel PCIe Wi-Fi module aliases"
        for file in iwlwifi dvm/iwldvm mvm/iwlmvm; do
            [[ -s "$root/usr/lib/modules/$release/kernel/drivers/net/wireless/intel/iwlwifi/$file.ko" ]] \
                || die "missing runtime Wi-Fi module: $file.ko"
        done
        if grep -Eq '/(iwlwifi|iwldvm|iwlmvm|aic8800[^/]*|aic_load_fw|aic_btusb|wlan_ecr6600u_usb)\.ko(\..*)?$' <<<"$entries"; then
            die "Wi-Fi modules must load after mounting root"
        fi
    fi
    for file in "${firmware[@]}"; do
        grep -Fxq -e "lib/firmware/$file" -e "usr/lib/firmware/$file" <<<"$entries" \
            || die "initrd lacks firmware: $file"
    done
}
