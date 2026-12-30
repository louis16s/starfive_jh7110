#!/usr/bin/env bash
# Debian 13 merged qemu-user-static into qemu-user. A dynamically linked
# emulator would require the host loader and libraries inside the chroot.
riscv_emulator() {
    local emulator
    if command -v qemu-riscv64-static >/dev/null; then
        command -v qemu-riscv64-static
        return
    fi
    if emulator=$(command -v qemu-riscv64) && file -L "$emulator" | grep -Eq 'static(-pie|ally) linked'; then
        printf '%s\n' "$emulator"
        return
    fi
    echo 'install a static RISC-V emulator (qemu-user-static or Debian 13 qemu-user)' >&2
    return 1
}
