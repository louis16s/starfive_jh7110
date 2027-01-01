#!/usr/bin/env bash
# A local equivalent of fast_build. Never reuse a writable rootfs or replace
# a previous image. All privileged commands use this build's output tree.
set -Eeuo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
case "${1:-}" in
    universal|mars|visionfive2) board=$1 ;;
    *) echo "usage: $0 {universal|mars|visionfive2}" >&2; exit 2 ;;
esac
export BOARD="$board"
image_format=${IMAGE_FORMAT:-xz}
case "$image_format" in
    xz|raw) ;;
    *) echo "IMAGE_FORMAT must be xz or raw" >&2; exit 2 ;;
esac
make host-check profile
OFFLINE=1 make verify-sources
make test
bash scripts/check-debian-inputs.sh
make prepare-inputs
sudo -v
mkdir -p build cache
output=$(mktemp -d build/fast-XXXXXXXX)
JH7110_BUILD_ID=${output##*/}
export JH7110_BUILD_ID
echo "Fast build: $output/$board"
epoch=$(python3 scripts/build-cache.py keys "$board" | sed -n 's/^epoch=//p')
[[ "$epoch" =~ ^[0-9]+$ ]] || exit 1
export BSP_SOURCE_DATE_EPOCH="$epoch"
as_root() {
    local stage=$1
    shift
    local sudo_options=()
    # Only mmdebstrap needs the proxy. Keep its value out of argv and logs.
    if [[ "$stage" == rootfs ]]; then
        sudo_options+=("--preserve-env=http_proxy,https_proxy,no_proxy,HTTP_PROXY,HTTPS_PROXY,NO_PROXY")
    fi
    sudo "${sudo_options[@]}" make BOARD="$board" JH7110_BUILD_ID="$JH7110_BUILD_ID" \
        BUILD_TYPE="${BUILD_TYPE:-release}" BSP_SOURCE_DATE_EPOCH="$epoch" "$@" "$stage"
}
# dpkg uses slow XZ by default on Debian. Zstd keeps the installed payload
# identical and also speeds up unpacking it under RISC-V emulation.
FAST=1 DPKG_DEB_COMPRESSOR_TYPE=zstd DPKG_DEB_COMPRESSOR_LEVEL=3 make gpu-package
as_root rootfs CACHE_BASE=1
./scripts/verify-rootfs-login.sh "$board"
if ! python3 scripts/build-cache.py restore "$board"; then
    make fetch
    if command -v ccache >/dev/null; then
        export USE_CCACHE=1 CCACHE_BASEDIR="$PWD" CCACHE_COMPILERCHECK=content
    fi
    for stage in opensbi uboot kernel; do
        SOURCE_DATE_EPOCH="$epoch" make "$stage"
    done
    python3 scripts/build-cache.py save "$board"
fi
as_root install-kernel
make stage-dtb
as_root image
preset=${XZ_PRESET:-1}
threads=${XZ_THREADS:-}
if [[ -z "$threads" ]]; then
    if [[ "$preset" == 9e ]]; then
        threads=1
    else
        threads=$(nproc)
    fi
fi
as_root compress IMAGE_FORMAT="$image_format" XZ_THREADS="$threads" XZ_PRESET="$preset"
as_root manifest IMAGE_FORMAT="$image_format" XZ_PRESET="$preset"
if [[ "$board" == universal ]]; then
    python3 scripts/verify-universal.py "$output/$board" --image-format "$image_format"
fi
printf 'Image and SHA-256: %s/%s/image/\n' "$output" "$board"
