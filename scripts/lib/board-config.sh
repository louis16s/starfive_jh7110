#!/usr/bin/env bash
# Sourced after board/$board/profile.conf. These are also parsed as simple
# key=value lines by the greeter. Keep machine identity separate from policy.
# shellcheck disable=SC2154
write_board_identity() {
    cat <<EOF
BOARD_ID=$BOARD_ID
BOARD_NAME='$BOARD_NAME'
DEFAULT_HOSTNAME=$DEFAULT_HOSTNAME
EOF
}

install_board_config() {
    local root=$1 profiles="$1/usr/share/jh7110/boards" target
    install -d -m 0755 "$root/etc/jh7110"
    {
        write_board_identity
        cat <<EOF
TIMEZONE=$TIMEZONE
DEFAULT_LOCALE=$DEFAULT_LOCALE
DEFAULT_LANGUAGE=$DEFAULT_LANGUAGE
SUPPORTED_LOCALES='$SUPPORTED_LOCALES'
ACCOUNT_MODEL=$ACCOUNT_MODEL
DEFAULT_USER=$DEFAULT_USER
EOF
    } > "$root/etc/jh7110/board.conf"
    chmod 0644 "$root/etc/jh7110/board.conf"
    [[ "$BOARD_ID" == universal ]] || return 0

    install -d -m 0755 "$profiles" "$root/etc/systemd/system/multi-user.target.wants"
    write_board_identity > "$profiles/universal.conf"
    for target in "${TARGET_BOARDS[@]}"; do
        (
            # shellcheck source=/dev/null
            source "$PROJECT_ROOT/configs/$target.conf"
            write_board_identity
            printf 'DT_COMPATIBLE=%s\n' "$KERNEL_DTB_COMPATIBLE"
        ) > "$profiles/$target.conf"
    done
    chmod 0644 "$profiles"/*.conf
    ln -s ../jh7110-board.service "$root/etc/systemd/system/multi-user.target.wants/jh7110-board.service"
}
