#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
readonly REPO_ROOT

die() {
    echo "compress-image: $*" >&2
    exit 1
}

[[ $# -eq 1 ]] || die "usage: $0 BOARD"
board=$1
# shellcheck source=/dev/null
source "$REPO_ROOT/board/$board/profile.conf"
command -v sha256sum >/dev/null 2>&1 || die "missing sha256sum"

readonly image_dir="$REPO_ROOT/$OUTPUT_ROOT/$board/image"
readonly image_path="$image_dir/$IMAGE_BASENAME.img"
[[ -f "$image_path" && -s "$image_path" ]] || die "missing or empty image: $image_path"
case "${IMAGE_FORMAT:-xz}" in
    raw) output=$image_path ;;
    xz)  output="$image_path.xz" ;;
    *) die "IMAGE_FORMAT must be xz or raw" ;;
esac
[[ ! -e "$output.sha256" && ! -L "$output.sha256" ]] || die "checksum exists: $output.sha256"

if [[ "$output" != "$image_path" ]]; then
    command -v xz >/dev/null 2>&1 || die "missing xz"
    [[ ! -e "$output" && ! -L "$output" ]] || die "output exists: $output"
    [[ "$XZ_THREADS" =~ ^[1-9][0-9]*$ ]] || die "XZ_THREADS must be a positive integer"
    [[ "$XZ_PRESET" =~ ^([0-9]|9e)$ ]] || die "XZ_PRESET must be 0 through 9 or 9e"
    xz -T"$XZ_THREADS" -"$XZ_PRESET" --keep "$image_path"
    [[ -s "$output" ]] || die "xz did not create a usable compressed image"
    size=$(wc -c < "$output")
    printf 'compressed image: %s (%d bytes, xz -%s -T%s)\n' "$output" "$size" "$XZ_PRESET" "$XZ_THREADS"
else
    printf 'raw image: %s\n' "$output"
fi
(
    cd "$image_dir"
    temporary=$(mktemp .checksum-XXXXXXXX)
    trap 'rm -f "$temporary"' EXIT
    sha256sum "${output##*/}" > "$temporary"
    chmod 0644 "$temporary"
    ln "$temporary" "$output.sha256"
)
