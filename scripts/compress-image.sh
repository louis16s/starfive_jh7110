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
[[ -s "$image_path" ]] || die "missing or empty image: $image_path"
case "${IMAGE_FORMAT:-xz}" in
    raw) output=$image_path ;;
    xz)  output="$image_path.xz" ;;
    *) die "IMAGE_FORMAT must be xz or raw" ;;
esac
[[ ! -e "$output.sha256" && ! -L "$output.sha256" ]] || die "checksum exists: $output.sha256"

if [[ "$output" != "$image_path" ]]; then
    command -v xz >/dev/null 2>&1 || die "missing xz"
    [[ ! -e "$output" && ! -L "$output" ]] || die "output exists: $output"
    xz_threads=${XZ_THREADS:-2}
    [[ "$xz_threads" =~ ^[1-9][0-9]*$ ]] || die "XZ_THREADS must be a positive integer"
    xz_preset=${XZ_PRESET:-6}
    [[ "$xz_preset" =~ ^[0-9]$ ]] || die "XZ_PRESET must be an integer between 0 and 9"
    xz -T"$xz_threads" -"$xz_preset" --keep "$image_path"
    [[ -s "$output" ]] || die "xz did not create a usable compressed image"
    printf 'compressed image: %s\n' "$output"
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
