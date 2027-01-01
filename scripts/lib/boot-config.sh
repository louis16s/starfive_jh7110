#!/usr/bin/env bash
# Sourced by build-image.sh after both filesystems have been mounted.
# All board, boot file and device variables come from that script.
# shellcheck disable=SC2154

verify_partuuid() {
    local device=$1 expected=$2 actual=
    # Probe this partition directly. Cached blkid/udev data can still describe
    # a previous occupant of the loop device. Low-level blkid calls the GPT
    # partition GUID PART_ENTRY_UUID, distinct from the filesystem UUID.
    for _ in {1..40}; do
        if actual=$(blkid -p -s PART_ENTRY_UUID -o value "$device") && [[ -n "$actual" ]]; then
            break
        fi
        actual=
        sleep 0.25
    done
    [[ -n "$actual" ]] || die "blkid returned no PARTUUID for $device"
    [[ "$actual" == "$expected" ]] || die "$device PARTUUID is '$actual', expected '$expected'"
}

# Keep a single kernel, initrd and command line for every menu choice.
write_universal_entry() {
    printf '\n'
    sed -e "s|@LABEL@|$1|g" -e "s|@MENU_LABEL@|$2|g" \
        -e "s|@FDT_DIRECTIVE@|$3|g" \
        -e "s|@KERNEL_RELEASE@|$kernel_release|g" \
        -e "s|@ROOT_PARTUUID@|$root_guid|g" "$template"
}

write_universal_menu() {
    local index dtb dir="/dtbs/$kernel_release"
    install -d -m 0755 "$boot_mount$dir/starfive"
    printf '%s\n' 'MENU TITLE JH7110 Desktop - Debian' 'PROMPT 1' 'TIMEOUT 30' 'DEFAULT auto'
    write_universal_entry auto 'Automatic (U-Boot fdtfile)' "FDTDIR $dir"
    for index in "${!TARGET_BOARDS[@]}"; do
        dtb=${KERNEL_DTBS[index]}
        # Mainline sets fdtfile=starfive/<name>. Some older environments
        # set just <name>. FAT cannot symlink the two names.
        install -m 0644 "$kernel_dir/arch/riscv/boot/dts/starfive/$dtb" "$boot_mount$dir/starfive/$dtb"
        install -m 0644 "$boot_mount$dir/starfive/$dtb" "$boot_mount$dir/$dtb"
        write_universal_entry "${TARGET_BOARDS[index]}" "${BOARD_NAMES[index]}" "FDT $dir/starfive/$dtb"
    done
}

write_boot_config() (
    shopt -s nocasematch
    verify_partuuid "$boot_device" "$esp_guid"
    verify_partuuid "$root_device" "$root_guid"
    install -d -m 0755 "$root_mount/boot" "$boot_mount/extlinux" "$boot_mount/dtbs/$kernel_release"

    # Debian's linux-version list (used by update-initramfs -k all) finds
    # vmlinuz-<release>. Keep /Image for manual U-Boot commands. FAT cannot
    # symlink a second initrd, so extlinux reads the file Debian updates.
    local image="$kernel_dir/arch/riscv/boot/Image"
    install -m 0644 "$image" "$boot_mount/vmlinuz-$kernel_release"
    install -m 0644 "$image" "$boot_mount/Image"
    # mkinitramfs consults the matching config for decompressor support.
    install -m 0644 "$rootfs_dir/boot/config-$kernel_release" "$boot_mount/config-$kernel_release"
    install -m 0644 "${initrds[0]}" "$boot_mount/initrd.img-$kernel_release"
    if [[ "${BOARD_ID:-}" == universal ]]; then
        write_universal_menu > "$boot_mount/extlinux/extlinux.conf"
    else
        install -m 0644 "$kernel_dir/arch/riscv/boot/dts/starfive/$KERNEL_DTB" \
            "$boot_mount/dtbs/$kernel_release/$KERNEL_DTB"

        sed \
            -e "s|@KERNEL_RELEASE@|$kernel_release|g" \
            -e "s|@KERNEL_DTB@|$KERNEL_DTB|g" \
            -e "s|@ROOT_PARTUUID@|$root_guid|g" \
            "$template" > "$boot_mount/extlinux/extlinux.conf"
    fi
    cat > "$root_mount/etc/fstab" <<FSTAB
PARTUUID=$root_guid / ext4 defaults,noatime 0 1
PARTUUID=$esp_guid /boot vfat umask=0077 0 2
FSTAB
)
