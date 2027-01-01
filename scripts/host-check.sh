#!/usr/bin/env bash
set -Eeuo pipefail

# On Debian a regular user often lacks /usr/sbin in PATH even though all
# privileged stages will run through sudo.
export PATH="$PATH:/usr/sbin:/sbin"
readonly REQUIRED_COMMANDS=(
    bash git python3 curl file make awk sed find sort rsync mmdebstrap arch-test tar zstd patch flock dpkg-query
    riscv64-linux-gnu-gcc riscv64-linux-gnu-g++ meson ninja pkg-config wayland-scanner
    dtc dpkg-deb depmod chroot sfdisk losetup truncate
    mkfs.vfat mkfs.ext4 debugfs dumpe2fs e2fsck fsck.fat tune2fs mount umount findmnt
    blkid realpath xz sha256sum sync fdtget fdtput lsinitramfs
)
missing=0
# shellcheck source=lib/qemu.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/lib/qemu.sh"
riscv_emulator >/dev/null || missing=1

for command_name in "${REQUIRED_COMMANDS[@]}"; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        echo "MISSING command: $command_name" >&2
        missing=1
    fi
done

python3 - <<'PY'
try:
    import yaml
except ImportError as exc:
    raise SystemExit(f"MISSING Python module: yaml ({exc})")
print("OK Python module: yaml")
PY

if [[ "$missing" -ne 0 ]]; then
    exit 1
fi

host_arch=$(uname -m)
if [[ "$host_arch" != x86_64 ]]; then
    echo "WARN host architecture is $host_arch; CI baseline is x86_64" >&2
fi

echo "host prerequisites OK: $host_arch"
