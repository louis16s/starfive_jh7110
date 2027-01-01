#!/usr/bin/env bash
# Resolve the riscv64 package set against signed, pinned Debian indices. Use
# an empty dpkg status file so nothing installed on the runner can satisfy it.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
# shellcheck source=../configs/common.conf
source configs/common.conf
declare -a root_network_firmware
# shellcheck source=lib/initramfs.sh
source scripts/lib/initramfs.sh
keyring=/usr/share/keyrings/debian-archive-keyring.gpg
[[ -r "$keyring" ]] || { echo "missing Debian archive keyring" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/lists/partial" "$work/archives/partial" "$work/empty"
touch "$work/status"
printf 'deb [arch=%s signed-by=%s check-valid-until=no] %s %s main contrib non-free-firmware\n' \
    "$TARGET_ARCH" "$keyring" "$DEBIAN_SNAPSHOT" "$DEBIAN_SUITE" >"$work/debian.list"
cat >"$work/apt.conf" <<EOF
Dir::Etc::main "/dev/null";
Dir::Etc::parts "$work/empty";
Dir::Etc::sourcelist "$work/debian.list";
Dir::Etc::sourceparts "$work/empty";
Dir::Etc::preferencesparts "$work/empty";
Dir::State "$work";
Dir::State::status "$work/status";
Dir::Cache "$work";
Dir::Log "$work";
APT::Architecture "$TARGET_ARCH";
APT::Architectures { "$TARGET_ARCH"; };
APT::Install-Recommends "false";
Acquire::Languages "none";
Acquire::Retries "3";
Acquire::https::Timeout "45";
EOF
export APT_CONFIG="$work/apt.conf" LC_ALL=C
mapfile -t packages < <(awk '!/^[[:space:]]*(#|$)/ {print}' rootfs/packages/{base,desktop,development,board-tools}.list)
# Read the literal sysroot list used by the Mesa recipe. Keep its build and
# cache inputs identical so this extra check does not invalidate fast builds.
mapfile -t mesa < <(awk '/^deps=\($/ {list=1; next} list && /^\)/ {exit}
    list {for (i=1; i<=NF; ++i) print $i}' scripts/build-pvr-mesa.sh)
(( ${#mesa[@]} > 0 )) || { echo "missing Mesa sysroot package list" >&2; exit 1; }
for name in "${packages[@]}" "${mesa[@]}"; do
    [[ "$name" =~ ^[a-z0-9][a-z0-9.+-]+$ ]] || { echo "bad package name $name" >&2; exit 1; }
done
apt-get -q --error-on=any update
apt-get -s --no-install-recommends install "${mesa[@]}" >"$work/mesa" \
    || { tail -50 "$work/mesa"; exit 1; }
printf 'Resolved %s Mesa build dependencies for riscv64\n' "${#mesa[@]}"
# mmdebstrap --variant=apt includes the Essential set before the requested
# packages. A plain apt install into an empty status file omits some of it.
apt-get -s --no-install-recommends install '?essential' apt "${packages[@]}" >"$work/plan" \
    || { tail -50 "$work/plan"; exit 1; }
printf 'Resolved %s riscv64 package requests, %s packages including dependencies\n' \
    "${#packages[@]}" "$(grep -c '^Inst ' "$work/plan")"

# Catch package splits and renamed files before bootstrapping the rootfs.
# apt verifies downloads against the signed index. Only inspect archive paths.
critical=(firmware-iwlwifi firmware-realtek wireless-regdb initramfs-tools-core initramfs-tools
          e2fsprogs util-linux logsave login network-manager openssh-server lightdm systemd)
for name in "${critical[@]}"; do
    grep -Fq "Inst $name " "$work/plan" || { echo "missing package from plan: $name" >&2; exit 1; }
done
cd "$work"
apt-get -q download "${critical[@]}"
for package in ./*.deb; do
    dpkg-deb --fsys-tarfile "$package" | tar -tf -
done >contents
required=(usr/share/initramfs-tools/hooks/fsck usr/sbin/{fsck,fsck.ext4,e2fsck,logsave,update-initramfs}
          usr/lib/firmware/regulatory.db{,.p7s}-upstream usr/bin/{login,nmcli,nm-online}
          etc/pam.d/{login,lightdm} usr/sbin/{agetty,sshd,lightdm}
          usr/lib/systemd/system/{serial-getty@,ssh,NetworkManager,lightdm}.service)
for name in "${root_network_firmware[@]}"; do
    required+=("usr/lib/firmware/$name")
done
for name in "${required[@]}"; do
    grep -Fxq "./$name" contents || { echo "missing Debian payload: /$name" >&2; exit 1; }
done
printf 'Verified %s critical files from %s Debian packages\n' "${#required[@]}" "${#critical[@]}"
