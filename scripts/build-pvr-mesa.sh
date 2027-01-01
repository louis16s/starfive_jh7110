#!/usr/bin/env bash
# Board-independent EGL stack. Never put this prefix in ld.so.conf.
set -Eeuo pipefail
export LC_ALL=C
REPO_ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$REPO_ROOT"
source configs/common.conf
case "${1:-}" in
    '') out="$PWD/$OUTPUT_ROOT/pvr-mesa" ;;
    universal|mars|visionfive2) out="$PWD/$OUTPUT_ROOT/$1/packages" ;;
    *) echo "usage: $0 [universal|mars|visionfive2]" >&2; exit 2 ;;
esac
source scripts/lib/build-timestamps.sh
pin_build_timestamps

die() { echo "build-pvr-mesa: $*" >&2; exit 1; }
for tool in curl git patch python3 mmdebstrap meson ninja pkg-config wayland-scanner \
    riscv64-linux-gnu-{gcc,g++,ar,strip} sha256sum dpkg-deb rsync flock; do
    command -v "$tool" >/dev/null || die "missing command: $tool"
done
jobs=${JOBS:-$(nproc)}
[[ "$jobs" =~ ^[1-9][0-9]*$ ]] || die "invalid JOBS"
read -r version url sha count ddk revision < <(python3 - "$SOURCE_LOCK" <<'PY'
from pathlib import Path
import sys
import yaml
lock = yaml.safe_load(Path(sys.argv[1]).read_text())
mesa = lock["pvr_mesa"]
print(mesa["version"], mesa["url"], mesa["sha256"], mesa["patch_count"],
      lock["sources"]["starfive_pvr_ddk_1_19"]["ref"], lock["sources"]["starfive_buildroot"]["commit"])
PY
)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$sha" =~ ^[0-9a-f]{64}$ ]] || die "invalid Mesa pin"

name=jh7110-pvr-mesa
deb_version="$version-2"
package="${name}_${deb_version}_riscv64.deb"
mkdir -p "$out" cache
# Both boards use the same pinned Buildroot checkout and cross sysroot.
exec 9>cache/.pvr-mesa.lock
flock 9
work=$(mktemp -d "$out/.mesa.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
cache_dir=
if [[ -n "${1:-}" && "${FAST:-0}" == 1 ]]; then
    key=$(python3 scripts/build-cache.py keys "$1" | sed -n 's/^mesa=//p')
    [[ "$key" =~ ^pvr-mesa-[0-9a-f]{64}$ ]] || die "invalid Mesa cache key"
    cache_dir="$PWD/cache/$key"
    [[ ! -L "$cache_dir" ]] || die "unsafe Mesa cache"
    cached="$cache_dir/$package"
    if [[ -s "$cached" && -f "$cached" && ! -L "$cached" &&
          -f "$cached.sha256" && ! -L "$cached.sha256" &&
          $(<"$cached.sha256") == "$(cd "$cache_dir"; sha256sum "$package")" &&
          $(dpkg-deb -f "$cached" Package) == "$name" &&
          $(dpkg-deb -f "$cached" Version) == "$deb_version" &&
          $(dpkg-deb -f "$cached" Architecture) == riscv64 ]]; then
        install -m 0644 "$cached" "$work/$package"
        mv "$work/$package" "$out/"
        echo "PowerVR Mesa restored: $cache_dir"
        exit 0
    fi
fi

./scripts/fetch-sources.sh starfive_buildroot
bsp="$PWD/$SOURCE_ROOT/starfive_buildroot"
patchdir="$bsp/package/mesa3d"
archive="mesa-$version.tar.xz"
download="$PWD/$SOURCE_ROOT/mesa/$archive"
mkdir -p "$(dirname "$download")"
# Take only the ordered patches and hashes tracked by the pinned BSP.
mapfile -t patches < <(git -C "$bsp" ls-files 'package/mesa3d/*.patch' | sort)
[[ ${#patches[@]} -eq "$count" ]] || die "incomplete Mesa patch set"
vendor_hash=$(awk -v f="$archive" '$1=="sha256" && $3==f { print $2 }' "$patchdir/mesa3d.hash")
[[ "$vendor_hash" == "$sha" ]] || die "Mesa SHA-256 differs from BSP"
if [[ ! -s "$download" ]]; then
    curl -fsSL --retry 3 --max-time 300 "$url" -o "$work/$archive"
    (cd "$work"; echo "$sha  $archive" | sha256sum -c -)
    mv "$work/$archive" "$download"
fi
echo "$sha  $download" | sha256sum -c -
tar -C "$work" -xJf "$download"
src="$work/mesa-$version"
# The upstream archive has CRLF in this CSV, but the BSP patches use LF.
sed -i 's/\r$//' "$src/src/mesa/main/formats.csv"
for p in "${patches[@]}"; do
    patch --batch --forward --no-backup-if-mismatch -d "$src" -p1 < "$bsp/$p"
done
(cd "$src"; awk '$1=="sha256" && $3=="docs/license.rst" {print $2 "  " $3}' \
    "$patchdir/mesa3d.hash" | sha256sum -c -)

sysroot="$work/sysroot"
lib="$sysroot/usr/lib/riscv64-linux-gnu"
mkdir "$sysroot"
deps=(
    libdrm-dev libexpat1-dev libzstd-dev zlib1g-dev libwayland-dev wayland-protocols
    libwayland-egl-backend-dev libx11-dev libx11-xcb-dev libxext-dev libxfixes-dev
    libxcb1-dev libxcb-dri2-0-dev libxcb-dri3-dev libxcb-present-dev libxcb-shm0-dev
    libxcb-sync-dev libxcb-xfixes0-dev libxcb-randr0-dev libxcb-glx0-dev libxshmfence-dev
    libxxf86vm-dev libxrandr-dev libudev-dev libglvnd-dev libxrender-dev libxdamage-dev
    libpciaccess-dev libc6-dev libstdc++-14-dev
)
# No package scripts, sudo or host multiarch configuration are needed.
mmdebstrap --mode=chrootless --variant=extract --format=tar --architectures=riscv64 \
    --components=main --keyring=/usr/share/keyrings/debian-archive-keyring.gpg \
    --aptopt='Acquire::Check-Valid-Until "false"' --aptopt='Acquire::Retries "3"' \
    --include="$(IFS=,; echo "${deps[*]}")" "$DEBIAN_SUITE" - "$DEBIAN_SNAPSHOT" \
    | tar -C "$sysroot" --no-same-owner -xf - ./usr
cat >"$work/cross.ini" <<EOF
[binaries]
c = 'riscv64-linux-gnu-gcc'
cpp = 'riscv64-linux-gnu-g++'
ar = 'riscv64-linux-gnu-ar'
strip = 'riscv64-linux-gnu-strip'
pkg-config = 'pkg-config'
[host_machine]
system = 'linux'
cpu_family = 'riscv64'
cpu = 'rv64gc'
endian = 'little'
[properties]
needs_exe_wrapper = true
sys_root = '$sysroot'
pkg_config_libdir = ['$lib/pkgconfig', '$sysroot/usr/share/pkgconfig']
[built-in options]
c_args = ['--sysroot=$sysroot']
cpp_args = ['--sysroot=$sysroot']
c_link_args = ['--sysroot=$sysroot', '-Wl,-rpath-link,$lib']
cpp_link_args = ['--sysroot=$sysroot', '-Wl,-rpath-link,$lib']
EOF
prefix=/opt/jh7110/pvr
meson setup "$work/obj" "$src" --cross-file="$work/cross.ini" \
    --prefix="$prefix" --libdir=lib --buildtype=release --wrap-mode=nofallback \
    -Dplatforms=x11,wayland -Dgallium-drivers=pvr -Dgallium-pvr-alias=starfive \
    -Dvulkan-drivers=pvr -Dopengl=true -Degl=enabled -Dgles1=disabled -Dgles2=enabled \
    -Dgbm=enabled -Dglx=disabled -Dllvm=disabled -Dglvnd=false -Dshared-glapi=enabled \
    -Dbuild-tests=false -Dtools= -Dgallium-vdpau=disabled -Dgallium-xa=disabled \
    -Dgallium-va=disabled -Dgallium-xvmc=disabled -Dvalgrind=disabled -Dlibunwind=disabled
ninja -C "$work/obj" -j"$jobs"
DESTDIR="$work/install" meson install --no-rebuild --strip -C "$work/obj"
stage="$work/package"
dest="$stage$prefix"
doc="$stage/usr/share/doc/$name"
install -d "$dest/lib" "$dest/bin" "$stage/DEBIAN" "$doc"
rsync -aH --exclude=pkgconfig "$work/install$prefix/lib/" "$dest/lib/"
for f in dri/{pvr,starfive}_dri.so libEGL.so.1 libgbm.so.1 libGLESv2.so.2 \
    libglapi.so.0 libpvr_mesa_wsi.so; do
    [[ -s "$dest/lib/$f" ]] || die "missing library $f"
done
riscv64-linux-gnu-gcc --sysroot="$sysroot" -O2 -Wall -Wextra -Werror \
    -I"$work/install$prefix/include" \
    -L"$dest/lib" -Wl,-rpath-link,"$lib" -Wl,-rpath-link,"$dest/lib" \
    -o "$dest/bin/egl-check" packages/gpu/egl-check.c -lEGL -lGLESv2 -lgbm
install -m 0644 "$src/docs/license.rst" "$doc/copyright"
printf 'Mesa %s\nSource %s\nSHA256 %s\nStarFive Buildroot %s\nDDK %s\n' \
    "$version" "$url" "$sha" "$revision" "$ddk" > "$doc/SOURCE"
cat >"$stage/DEBIAN/control" <<EOF
Package: $name
Version: $deb_version
Section: libs
Priority: optional
Architecture: riscv64
Maintainer: jh7110-desktop maintainers
Depends: jh7110-pvr-rogue (= $ddk-$PVR_PACKAGE_REVISION), libc6, libgcc-s1, libstdc++6, libdrm2, libexpat1, libudev1, libwayland-client0, libwayland-server0, libx11-xcb1, libxcb1, libxcb-dri2-0, libxcb-dri3-0, libxcb-present0, libxcb-randr0, libxcb-shm0, libxcb-sync1, libxcb-xfixes0, libxshmfence1, libzstd1, zlib1g
Description: StarFive PowerVR EGL and GLES for JH7110
 Private Mesa runtime for the Xorg probe and jh7110-gpu egl.
EOF
dpkg-deb --build --root-owner-group "$stage" "$work/$package"
mv "$work/$package" "$out/"
if [[ -n "$cache_dir" ]]; then
    mkdir -p "$cache_dir"
    install -m 0644 "$out/$package" "$work/cache.deb"
    (cd "$out"; sha256sum "$package") > "$work/cache.sha256"
    mv -T "$work/cache.deb" "$cache_dir/$package"
    mv -T "$work/cache.sha256" "$cache_dir/$package.sha256"
elif [[ -z "${1:-}" ]]; then
    (cd "$out"; sha256sum "$package" > "$package.sha256")
fi
echo "PowerVR Mesa package ready: $out/$package"
