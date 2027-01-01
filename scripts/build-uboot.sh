#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
readonly REPO_ROOT

die() {
    echo "build-uboot: $*" >&2
    exit 1
}

[[ $# -eq 1 ]] || die "usage: $0 BOARD"
board=$1
# GNU make exports command-line variables. Do not let the project-level
# BOARD=mars override U-Boot's Kconfig-generated BOARD=visionfive2 value.
unset BOARD

# shellcheck source=/dev/null
source "$REPO_ROOT/board/$board/profile.conf"
# shellcheck source=lib/build-timestamps.sh
source "$REPO_ROOT/scripts/lib/build-timestamps.sh"

uboot_source="$REPO_ROOT/$SOURCE_ROOT/$UBOOT_SOURCE"
output_dir="$REPO_ROOT/$OUTPUT_ROOT/$board/u-boot"
opensbi_image="$REPO_ROOT/$OUTPUT_ROOT/$board/opensbi/platform/generic/firmware/fw_dynamic.bin"
cross_compile=${CROSS_COMPILE:-riscv64-linux-gnu-}
jobs=${JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)}

[[ -d "$uboot_source" ]] || die "missing source; run make BOARD=$board fetch"
[[ -f "$opensbi_image" ]] || die "missing OpenSBI image: run make BOARD=$board opensbi"
command -v "${cross_compile}gcc" >/dev/null 2>&1 || die "missing ${cross_compile}gcc"
command -v python3 >/dev/null 2>&1 || die "missing python3"
compiler="${cross_compile}gcc"
if [[ "${USE_CCACHE:-0}" == 1 ]]; then
    command -v ccache >/dev/null 2>&1 || die "USE_CCACHE=1 requires ccache"
    compiler="ccache $compiler"
fi

# Every timestamp U-Boot embeds is derived from this; see the file for why.
pin_build_timestamps

mkdir -p "$output_dir"
# The outer project invokes this script through `make BOARD=...`. GNU make
# propagates command-line variables through MAKEFLAGS/MAKEOVERRIDES even after
# the shell variable has been unset, which makes U-Boot see BOARD=mars and
# skips the Kconfig-selected board objects. Keep the U-Boot make environment
# isolated from project-level make variables.
uboot_make() {
    env -u BOARD -u BUILD_TYPE -u MAKEFLAGS -u MFLAGS -u MAKEOVERRIDES \
        make -C "$uboot_source" O="$output_dir" ARCH=riscv \
        CROSS_COMPILE="$cross_compile" CC="$compiler" OPENSBI="$opensbi_image" "$@"
}

uboot_make "$UBOOT_DEFCONFIG"
uboot_make olddefconfig
of_list=$(sed -n 's/^CONFIG_OF_LIST="\(.*\)"$/\1/p' "$output_dir/.config")
for dtb in "${KERNEL_DTBS[@]}"; do
    [[ " $of_list " == *" starfive/${dtb%.dtb} "* ]] \
        || die "$dtb is missing from U-Boot CONFIG_OF_LIST"
done
if [[ "$board" == universal ]]; then
    for option in BOARD_LATE_INIT ID_EEPROM BOOTMETH_EXTLINUX; do
        grep -qx "CONFIG_$option=y" "$output_dir/.config" \
            || die "U-Boot automatic DTB selection requires CONFIG_$option"
    done
    ! grep -Eq '^CONFIG_DEFAULT_FDT_FILE=".+"' "$output_dir/.config" \
        || die "fixed fdtfile overrides EEPROM detection"
fi
uboot_make -j"$jobs" all

# JH7110 SPL loads the second stage as a FIT image containing OpenSBI and
# U-Boot proper.  u-boot.img is the legacy mkimage output and is not the
# SPI-NOR payload for this board; flashing it leaves SPL waiting at
# "Trying to boot from SPI".  Fail here instead of publishing a bootable-
# looking but unusable artifact.  The matching SPL has to be in the StarFive
# "normal.out" container, which is what the QSPI boot ROM expects; both files
# are binman outputs of the same build and are published as a pair.
payload="$output_dir/u-boot.itb"
[[ -s "$payload" ]] || die "missing JH7110 FIT payload: $payload"
spl_payload="$output_dir/spl/u-boot-spl.bin.normal.out"
[[ -s "$spl_payload" ]] || die "missing JH7110 SPI SPL payload: $spl_payload"

# SOURCE_DATE_EPOCH fixes the version string U-Boot embeds, but not the FIT's
# /timestamp property: binman lets `mkimage -t` stamp that property from the
# mtime of a file the build has just written (U-Boot tools/fit_image.c), which
# is the wall clock however the rest of the build is pinned.  That property is
# what made the two boards' u-boot.itb differ, and nothing reads it at boot.
# The rewrite is deliberately an in-place, four-byte overwrite: the image data
# lives after the device tree, so repacking the blob - which is what fdtput
# does - would move that data and invalidate every data-offset in the file.
python3 - "$payload" "$SOURCE_DATE_EPOCH" <<'PY' \
    || die "cannot pin the FIT timestamp: $payload"
import struct
import sys

path, epoch = sys.argv[1], int(sys.argv[2])
with open(path, 'rb') as handle:
    blob = handle.read()
magic, _totalsize, off_struct, off_strings = struct.unpack_from('>4I', blob, 0)
if magic != 0xd00dfeed:
    raise SystemExit('%s is not a device tree blob' % path)

# Walk the structure block, remembering where each property value starts.
nodes, pos, value_offset = [], off_struct, None
while pos < len(blob):
    token = struct.unpack_from('>I', blob, pos)[0]
    pos += 4
    if token == 1:                              # BEGIN_NODE
        end = blob.index(b'\0', pos)
        nodes.append(blob[pos:end].decode())
        pos = (end + 4) & ~3                    # the name is padded to four bytes
    elif token == 2:                            # END_NODE
        nodes.pop()
    elif token == 3:                            # PROP
        length, nameoff = struct.unpack_from('>II', blob, pos)
        pos += 8
        end = blob.index(b'\0', off_strings + nameoff)
        name = blob[off_strings + nameoff:end].decode()
        if len(nodes) == 1 and name == 'timestamp':
            if length != 4:
                raise SystemExit('/timestamp is %d bytes, not 4' % length)
            value_offset = pos
        pos += (length + 3) & ~3
    elif token == 4:                            # NOP
        continue
    elif token == 9:                            # END
        break
    else:
        raise SystemExit('unexpected structure token %d' % token)

if value_offset is None:
    print('u-boot: FIT carries no /timestamp property; nothing to pin',
          file=sys.stderr)
    raise SystemExit(0)

# Change only this cell. Adjacent epochs usually share their high bytes.
stamp = struct.pack('>I', epoch)
if blob[value_offset:value_offset + 4] != stamp:
    with open(path, 'r+b') as handle:
        handle.seek(value_offset)
        handle.write(stamp)
PY

dumpimage_tool="$output_dir/tools/dumpimage"
if [[ -x "$dumpimage_tool" ]] || command -v dumpimage >/dev/null 2>&1; then
    [[ -x "$dumpimage_tool" ]] || dumpimage_tool=dumpimage
    "$dumpimage_tool" -l "$payload" >/dev/null 2>&1 \
        || die "invalid JH7110 FIT payload: $payload"
fi

# An arbitrary match in the payload may come from U-Boot's own product
# table. Check the FDT that each FIT configuration actually references.
fit_dtb=$(mktemp "$output_dir/.fit-dtb.XXXXXX")
trap 'rm -f "$fit_dtb"' EXIT
for index in "${!KERNEL_DTBS[@]}"; do
    dtb=${KERNEL_DTBS[index]}
    token="starfive/${dtb%.dtb}"
    found=0
    for config in $(fdtget -l "$payload" /configurations); do
        [[ $(fdtget "$payload" "/configurations/$config" description) == "$token" ]] || continue
        node=$(fdtget "$payload" "/configurations/$config" fdt)
        [[ $(fdtget "$payload" "/configurations/$config" firmware) == opensbi &&
           $(fdtget "$payload" "/configurations/$config" loadables) == uboot &&
           $(fdtget "$payload" "/images/$node" type) == flat_dt &&
           $(fdtget "$payload" "/images/$node" description) == "$token" ]] \
            || die "wrong FDT in FIT configuration $config"
        # The pinned binman layout stores uncompressed DTBs inline.
        fdtget -t bu "$payload" "/images/$node" data |
            python3 -c 'import sys; sys.stdout.buffer.write(bytes(map(int, sys.stdin.buffer.read().split())))' > "$fit_dtb"
        read -r model _ <<< "$(fdtget "$fit_dtb" / compatible)"
        [[ "$model" == "${KERNEL_COMPATIBLES[index]}" ]] \
            || die "wrong FIT model for $dtb: $model"
        found=1
    done
    (( found )) || die "missing FIT configuration: $token"
done

printf 'U-Boot build complete: %s\n' "$board"
