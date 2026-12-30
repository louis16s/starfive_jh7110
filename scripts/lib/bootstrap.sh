#!/usr/bin/env bash
# Shared, pre-overlay Debian base. The cache never contains a board's users,
# GPU package, local overlay, boot files, or a previous login configuration.

# A failed bootstrap can leave bind mounts. Never clean through one, including
# same-device binds or paths with spaces that findmnt escapes in raw output.
check_no_mounts() {
    findmnt --list --json --output TARGET | python3 -c '
import json, os, sys
root = os.path.realpath(sys.argv[1])
for entry in json.load(sys.stdin)["filesystems"]:
    if os.path.commonpath((root, entry["target"])) == root:
        sys.exit("build-rootfs: active mount in " + root)
' "$1"
}

bootstrap_debian() {
    local name include_list mmdebstrap_attempt locale language
    local -a packages locale_options
    # Filter gettext message catalogs only. Keep fonts, locales, timezone
    # data, dictionary files, license notices and all other resources.
    locale_options=("--dpkgopt=path-exclude=/usr/share/locale/*/LC_MESSAGES/*.mo")
    for locale in $SUPPORTED_LOCALES; do
        language=${locale%%_*}
        [[ "$language" =~ ^[a-z]{2,3}$ ]] || die "unexpected locale: $locale"
        locale_options+=("--dpkgopt=path-include=/usr/share/locale/$language*/LC_MESSAGES/*.mo")
    done
    for name in base desktop development board-tools; do
        [[ -s "$package_dir/$name.list" ]] || die "missing manifest: $name.list"
    done
    mapfile -t packages < <(
        awk '
            /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
            { print }
        ' "$package_dir/base.list" "$package_dir/desktop.list" \
          "$package_dir/development.list" "$package_dir/board-tools.list"
    )
    [[ ${#packages[@]} -gt 0 ]] || die "package manifest is empty"
    include_list=$(IFS=,; echo "${packages[*]}")

    mmdebstrap_attempt=1
    while :; do
        if SOURCE_DATE_EPOCH="$base_epoch" mmdebstrap \
            --mode=root \
            --format=directory \
            --architectures="$TARGET_ARCH" \
            --variant=apt \
            --components=main,contrib,non-free-firmware \
            --keyring="$debian_keyring" \
            --aptopt='Acquire::Check-Valid-Until "false"' \
            --aptopt='Acquire::Retries "5"' \
            --aptopt='APT::Install-Recommends "false"' \
            "${locale_options[@]}" \
            --include="$include_list" \
            "$DEBIAN_SUITE" "$rootfs_dir" "$snapshot"; then
            break
        fi
        if (( mmdebstrap_attempt >= 3 )); then
            die "mmdebstrap failed after $mmdebstrap_attempt attempts"
        fi
        printf 'build-rootfs: mmdebstrap attempt %s failed; retrying snapshot download\n' \
            "$mmdebstrap_attempt" >&2
        check_no_mounts "$rootfs_dir" || die "could not verify bootstrap mounts"
        rm -rf --one-file-system "$rootfs_dir"
        ((mmdebstrap_attempt += 1))
        sleep 10
    done
    # mmdebstrap persists --dpkgopt. Keep the same rules for APT upgrades.
    mv "$rootfs_dir/etc/dpkg/dpkg.cfg.d/99mmdebstrap" \
        "$rootfs_dir/etc/dpkg/dpkg.cfg.d/60-jh7110-languages"
}

generate_base_locales() {
    local root=$1 name
    : > "$root/etc/locale.gen"
    for name in $SUPPORTED_LOCALES; do
        printf '%s UTF-8\n' "$name" >> "$root/etc/locale.gen"
    done
    chroot "$root" /usr/bin/env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin \
        LC_ALL=C DEBIAN_FRONTEND=noninteractive SOURCE_DATE_EPOCH="$base_epoch" locale-gen
}

scrub_debian_base() {
    local root=$1
    # mmdebstrap copies the build host's network files. Individual boards get
    # their own hostname and hosts file after restore, before customization.
    rm -f "$root"/etc/{hostname,hosts,resolv.conf,machine-id} \
          "$root"/etc/ssh/ssh_host_* "$root"/etc/nvme/{hostid,hostnqn} \
          "$root"/var/lib/systemd/random-seed "$root"/var/lib/systemd/credential.secret \
          "$root"/var/log/{dpkg.log*,alternatives.log*,bootstrap.log} "$root"/var/log/apt/*
    if [[ ! -L "$root/var/lib/dbus/machine-id" ]]; then
        rm -f "$root/var/lib/dbus/machine-id"
    fi
    # The target must not inherit the snapshot expiry override.
    rm -f "$root/etc/apt/apt.conf.d/99mmdebstrap"
}

save_debian_base() (
    set -Eeuo pipefail
    local root=$1 directory=$2 staging
    mkdir -p "$(dirname "$directory")"
    staging=$(mktemp -d "$directory.XXXXXXXX")
    trap 'rm -rf "$staging"' EXIT
    # Do not hand a directory tree with special files or root-only permissions
    # to actions/cache. Preserve numeric owners, hardlinks, ACLs and caps.
    tar --numeric-owner --acls --xattrs --xattrs-include='*' --one-file-system \
        -C "$root" -cf - . | zstd -q -T2 -2 -o "$staging/base.tar.zst"
    (cd "$staging" && sha256sum base.tar.zst > base.sha256)
    chmod 0755 "$staging"
    chmod 0644 "$staging"/base.*
    if ! mv -T "$staging" "$directory" 2>/dev/null; then
        # A parallel local board build can have saved the same base first.
        [[ -s "$directory/base.tar.zst" && -s "$directory/base.sha256" ]] || return 1
    fi
)

restore_debian_base() {
    local root=$1 directory=$2
    [[ ! -L "$directory" && ! -L "$directory/base.tar.zst" && ! -L "$directory/base.sha256" &&
       -s "$directory/base.tar.zst" && -s "$directory/base.sha256" ]] || return 1
    if ! (cd "$directory" && [[ $(sha256sum base.tar.zst) == "$(cat base.sha256)" ]]); then
        echo 'build-rootfs: ignoring corrupt Debian base cache' >&2
        return 1
    fi
    mkdir "$root" || return 1
    if tar --numeric-owner --same-owner --same-permissions --acls --xattrs --xattrs-include='*' \
        -C "$root" --zstd -xf "$directory/base.tar.zst" && [[ -s "$root/var/lib/dpkg/status" ]]; then
        printf 'build-rootfs: restored %s\n' "${directory##*/}"
        return 0
    fi
    echo 'build-rootfs: incomplete Debian base cache, rebuilding' >&2
    check_no_mounts "$root" || die "could not verify restore mounts"
    rm -rf --one-file-system "$root"
    return 1
}

prepare_debian_base() (
    local base_key base_epoch base_dir cache_lock backup
    # This timestamp is derived from the Debian snapshot, not the desktop
    # commit. A warm and a cold bootstrap therefore use the same input.
    read -r base_key base_epoch < <(python3 "$REPO_ROOT/scripts/build-cache.py" base "$board")
    [[ "$base_key" =~ ^debian-riscv64-[0-9a-f]{64}$ && "$base_epoch" =~ ^[0-9]+$ ]] \
        || die "invalid Debian base key"
    base_dir="$REPO_ROOT/cache/$base_key"
    if [[ "${CACHE_BASE:-0}" == 1 ]]; then
        # A local two-board build must not download and bootstrap the same
        # Debian archive twice. The subshell releases the lock on every exit.
        mkdir -p "$REPO_ROOT/cache"
        exec {cache_lock}<"$REPO_ROOT/cache"
        flock "$cache_lock"
        if restore_debian_base "$rootfs_dir" "$base_dir"; then
            return 0
        fi
        if [[ -e "$base_dir" || -L "$base_dir" ]]; then
            backup=$(mktemp -d "$base_dir.invalid-XXXXXXXX")
            mv -T "$base_dir" "$backup/original"
            echo "build-rootfs: moved invalid Debian base to $backup" >&2
        fi
    fi
    bootstrap_debian
    generate_base_locales "$rootfs_dir"
    scrub_debian_base "$rootfs_dir"
    if [[ "${CACHE_BASE:-0}" == 1 ]]; then
        save_debian_base "$rootfs_dir" "$base_dir"
    fi
)
