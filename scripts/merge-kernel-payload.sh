#!/usr/bin/env bash
set -Eeuo pipefail

[[ $# -eq 2 ]] || { echo 'usage: merge-kernel-payload.sh PAYLOAD ROOTFS' >&2; exit 1; }
payload=$1
rootfs=$2
[[ -d "$payload/lib/modules" && ! -L "$payload/lib" && ! -L "$payload/lib/modules" &&
   -d "$rootfs/usr/lib" && ! -L "$rootfs/usr" && ! -L "$rootfs/usr/lib" ]] || exit 1
# Fail on a changed package layout rather than dropping part of a new payload.
shopt -s nullglob dotglob
for entry in "$payload"/*; do
    case "${entry##*/}" in
        boot|etc|lib|usr) [[ -d "$entry" && ! -L "$entry" ]] || exit 1 ;;
        *) echo "unexpected kernel package path: $entry" >&2; exit 1 ;;
    esac
done
for entry in "$payload/lib"/*; do
    [[ "$entry" == "$payload/lib/modules" ]] \
        || { echo "unexpected kernel library path: $entry" >&2; exit 1; }
done
for alias in bin sbin; do
    [[ -L "$rootfs/$alias" && $(readlink "$rootfs/$alias") == "usr/$alias" ]] \
        || { echo "broken Debian merged-usr link: $alias" >&2; exit 1; }
done
if [[ -d "$rootfs/lib" && ! -L "$rootfs/lib" ]]; then
    # Some mmdebstrap layouts create /lib before usrmerge is finalized.
    # Accept only an empty directory or the kernel module subtree.
    for entry in "$rootfs/lib"/*; do
        [[ "$entry" == "$rootfs/lib/modules" ]] \
            || { echo "unexpected files in unmerged /lib: $entry" >&2; exit 1; }
    done
    [[ ! -L "$rootfs/lib/modules" ]] || exit 1
    mkdir -p "$rootfs/usr/lib/modules"
    if [[ -d "$rootfs/lib/modules" ]]; then
        rsync -a --remove-source-files "$rootfs/lib/modules/" "$rootfs/usr/lib/modules/"
        find "$rootfs/lib/modules" -depth -type d -empty -delete
    fi
    [[ ! -e "$rootfs/lib/modules" ]] \
        || { echo "could not move all files from unmerged /lib/modules" >&2; exit 1; }
    rmdir "$rootfs/lib"
    ln -s usr/lib "$rootfs/lib"
elif [[ ! -L "$rootfs/lib" || $(readlink "$rootfs/lib") != "usr/lib" ]]; then
    echo "broken Debian merged-usr link: lib" >&2
    exit 1
fi
# Copy to the canonical directories. rsync --keep-dirlinks can still try
# to chmod the /lib link when the two directories have different attributes.
# Do not apply the temporary extraction directory metadata to the target /.
for name in boot etc usr; do
    if [[ -d "$payload/$name" ]]; then
        rsync -a "$payload/$name" "$rootfs/"
    fi
done
rsync -a "$payload/lib/modules" "$rootfs/usr/lib/"
