#!/bin/bash
# Runs inside the private Debian builder. The Mac never mounts a guest disk.
set -Eeuo pipefail
exec >/var/log/jh7110-build.log 2>&1
report() { printf 'JH7110 %s\n' "$*" >/dev/ttyAMA0; }
report_failure() {
    local rc=$?
    if ((rc)); then
        tail -n 28 /var/log/jh7110-build.log >/dev/ttyAMA0
        report "failed ($rc)"
    fi
}
trap report_failure EXIT
read -r board target format threads preset build_type proxy < /mnt/request
case "$board:$target" in
    universal:fast|mars:fast|visionfive2:fast|mars:preview|visionfive2:preview) ;;
    *) exit 2 ;;
esac
if [[ "$proxy" != 0 ]]; then
    export http_proxy="http://10.0.2.2:$proxy" https_proxy="http://10.0.2.2:$proxy"
    export no_proxy=127.0.0.1,localhost
fi
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8
report "Debian ready"
home=/opt/jh-build
# Older builder disks already contain the offline preview dependencies.
if [[ ! -e /opt/jh-ready || ( "$target" == fast && ! -e /opt/jh-ready-mesa ) ]]; then
    report "Installing Debian build tools"
    # Debian cloud images ship HTTP URLs, which may be filtered by an
    # upstream proxy. This change is scoped to the builder only.
    sed -i 's|http://deb.debian.org/|https://deb.debian.org/|g' /etc/apt/sources.list.d/debian.sources
    apt-get -o Acquire::Retries=3 update
    apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        arch-test bc binfmt-support bison build-essential ca-certificates ccache \
        debhelper device-tree-compiler dosfstools dwarves e2fsprogs flex gdisk \
        git curl file debian-archive-keyring initramfs-tools libelf-dev libgnutls28-dev \
        gawk gpg libc6-dev-riscv64-cross libpython3-dev python3-setuptools \
        libncurses-dev libssl-dev mmdebstrap mount patch qemu-user qemu-user-binfmt \
        rsync gcc-riscv64-linux-gnu python3-yaml swig u-boot-tools util-linux xz-utils zstd \
        g++-riscv64-linux-gnu libwayland-bin libwayland-dev wayland-protocols meson \
        ninja-build pkg-config python3-mako python3-packaging python3-ply \
        python3-gi gir1.2-gtk-3.0 xvfb xauth fonts-noto-cjk adwaita-icon-theme librsvg2-common
    update-binfmts --enable
    id builder >/dev/null 2>&1 || useradd -m -s /bin/bash builder
    printf 'builder ALL=(ALL) NOPASSWD: ALL\n' >/etc/sudoers.d/jh-builder
    chmod 0440 /etc/sudoers.d/jh-builder
    install -d -o builder -g builder "$home" "$home/cache" "$home/ccache" "$home/sources"
    apt-get clean
    systemctl disable --now apt-daily.timer apt-daily-upgrade.timer
    touch /opt/jh-ready /opt/jh-ready-mesa
fi
cd "$home"
# The same work path makes compiler cache hits possible even after a reboot.
# It is disposable and is never shared with the Mac.
build_user() { sudo --preserve-env=http_proxy,https_proxy,no_proxy -H -u builder "$@"; }
clean_work() {
    if [[ -d work ]]; then
        # A failed chroot setup can leave same-device bind mounts behind.
        # shellcheck source=scripts/lib/bootstrap.sh
        source /mnt/bootstrap.sh
        check_no_mounts "$home/work"
        rm -rf --one-file-system "$home/work"
    fi
}
clean_work
build_user git clone -q /mnt/repo.bundle work
cd work
if [[ -s /mnt/work.patch ]]; then
    build_user git apply --index --whitespace=nowarn /mnt/work.patch
fi
build_user ln -s ../sources
build_user ln -s ../cache
report "$target $board"
build_user env CCACHE_DIR="$home/ccache" make BOARD="$board" IMAGE_FORMAT="$format" \
    XZ_THREADS="$threads" XZ_PRESET="$preset" BUILD_TYPE="$build_type" "$target" 2>&1 \
    | tee /tmp/jh-make.log | while IFS= read -r line; do
          case "$line" in
              "I: downloading packages with apt..."|"I: extracting archives..."|\
              "I: installing essential packages..."|"I: installing remaining packages inside the chroot..."|\
              "I: success in "*|"build-rootfs: mmdebstrap attempt "*|\
              "BSP restored:"*|"BSP cache miss:"*|"build-rootfs: restored "*|"Fast build:"*|\
              "image build complete:"*|"./scripts/"*|"kernel build complete:"*|"Previews in "*) report "$line" ;;
          esac
          printf '%s\n' "$line"
      done

# Export only the files the build actually identified and verified.
if [[ "$target" == preview ]]; then
    files=(build/previews/"$board"/*.png)
else
    read -r output < <(sed -n 's/^Fast build: //p' /tmp/jh-make.log)
    [[ "$output" =~ ^build/fast-[a-zA-Z0-9]+/$board$ ]]
    manifest="$output/build-manifest.txt"
    # The manifest was just hashed in the VM. The receiver checks its
    # hashes while copying to the Mac, so don't read the entire image again.
    mapfile -t files < <(sed '1,/^artifacts:$/d;s/^[a-f0-9]\{64\}  //g' "$manifest")
    files+=("$manifest")
fi
report "Exporting ${#files[@]} files"
tar -cf /dev/virtio-ports/jh7110.output -- "${files[@]}"
cd "$home"
clean_work
sync
fstrim / || true
report OK
