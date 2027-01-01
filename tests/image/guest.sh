#!/bin/bash
# Runs only inside the disposable, network-isolated QEMU guest.
set -Eeuo pipefail
export LC_ALL=C SYSTEMD_COLORS=0
report_failure() {
    trap - ERR
    echo "Failed image check on line $1"
    systemctl --failed --no-legend
    for log in /var/log/lightdm/{lightdm,seat0-greeter,x-0}.log; do
        if [[ -f $log ]]; then tail -10 "$log"; fi
    done
    echo "JH7110-FAIL guest check $1"
    exit 1
}
trap 'report_failure $LINENO' ERR

board=$(sed -n 's/.* test.board=\([a-z0-9]*\).*/\1/p' /proc/cmdline)
case "$board" in
    visionfive2) initial=jh7110-vf2 other=mars model=milkv,mars ;;
    mars) initial=jh7110-mars other=visionfive2 model=starfive,visionfive-2-v1.3b ;;
    *) exit 1 ;;
esac
grep -Fxq "BOARD_ID=$board" /etc/jh7110/board.conf
test "$(hostname)" = "$initial"
test -f /var/lib/jh7110/prepare.done
test ! -e /var/lib/jh7110/oobe.done
test -f /run/initramfs/fsck-root
test "$(findmnt -no FSTYPE /boot)" = vfat
test "$(findmnt -no SOURCE /)" = /dev/loop0p2
test "$(blockdev --getsize64 /dev/loop0p2)" -gt 8200000000
test "$(df -B1 --output=size / | tail -1)" -gt 7900000000
# Check the relocated backup GPT and the actual ext4 geometry, not just df.
python3 - <<'PY'
from pathlib import Path
import struct
import sys
sys.path.insert(0, "/run/ci")
from image_gpt import partitions

boot, root = partitions(Path("/dev/loop0"), 8 * 1024**3)
for index, (offset, length, ident) in enumerate((boot, root), 1):
    info = Path(f"/sys/class/block/loop0p{index}")
    assert offset == int((info / "start").read_text()) * 512
    assert length == int((info / "size").read_text()) * 512
    path = "/boot vfat" if index == 1 else "/ ext4"
    assert f"PARTUUID={ident} {path} " in Path("/etc/fstab").read_text()
with open("/dev/loop0p2", "rb") as disk:
    disk.seek(1024)
    sb = disk.read(1024)
assert sb[56:58] == b"\x53\xef"
blocks = struct.unpack_from("<I", sb, 4)[0]
block_size = 1024 << struct.unpack_from("<I", sb, 24)[0]
assert blocks == root[1] // block_size
PY
for unit in ssh nftables jh7110-prepare jh7110-pvr NetworkManager zramswap jh7110-oobe-backend.socket serial-getty@ttyS0; do
    systemctl is-active --quiet "$unit" || { echo "$unit is inactive"; false; }
done
grep -q '^/dev/zram0' /proc/swaps
test -s /etc/ssh/ssh_host_ed25519_key
sshd -t
sshd -T > /run/ci/sshd
grep -Fxq "permitrootlogin no" /run/ci/sshd
nft list table ip filter >/dev/null
nft --check --file /etc/nftables.conf
test -z "$(systemctl --failed --no-legend)"
echo "JH7110-OK rootfs"
test -z "$(dpkg --audit)"
apt-get check >/dev/null
runuser -u nobody -- env PATH=/usr/local/bin:/usr/bin:/bin jh7110-wifi-firmware --check
test "$(runuser -u lightdm -- /usr/bin/jh7110-wifi-firmware --status)" = absent
systemctl start jh7110-wifi-firmware.service
test "$(systemctl show -p ActiveState --value jh7110-wifi-firmware)" = inactive
for module in iwlwifi iwlmvm iwldvm aic_load_fw aic8800_fdrv aic8800D80_bsp aic8800D80_btlpm aic8800D80_fdrv aic_btusb wlan_ecr6600u_usb; do
    modprobe --dry-run "$module"
done
for module in iwlwifi iwlmvm iwldvm; do
    modprobe "$module"
    test -d "/sys/module/$module"
done
python3 - <<'PY'
from ctypes import CDLL
CDLL("libvulkan.so.1").vkGetInstanceProcAddr
CDLL("libOpenCL.so.1").clGetPlatformIDs
CDLL("libVK_IMG.so").vk_icdGetInstanceProcAddr
CDLL("libPVROCL.so").clIcdGetPlatformIDsKHR
CDLL("libpvr_dri_support.so").PVRDRIRegisterVersionedCallbacksV2
CDLL("libEGL.so.1").eglGetDisplay
PY
LD_LIBRARY_PATH=/opt/jh7110/pvr/lib python3 - <<'PY'
from ctypes import CDLL
for name, symbol in (("libgbm.so.1", "gbm_bo_create"), ("libEGL.so.1", "eglInitialize"),
                     ("libGLESv2.so.2", "glDrawArrays"), ("dri/pvr_dri.so", "__driDriverGetExtensions_pvr"),
                     ("dri/starfive_dri.so", "__driDriverGetExtensions_starfive")):
    getattr(CDLL("/opt/jh7110/pvr/lib/" + name), symbol)
PY
echo "JH7110-OK packages"

if [[ "$board" == mars ]]; then
    # Leave behind the exact locked, pending login produced by a chpasswd failure.
    mount --bind /usr/bin/false /usr/sbin/chpasswd
    if python3 -c "import secrets; print(secrets.token_hex(12))" |
        /usr/libexec/jh7110-oobe-backend --console-create jh7110 >/dev/null 2>&1; then
        echo 'An account was reported ready without a password'
        false
    fi
    umount /usr/sbin/chpasswd
    test "$(/usr/libexec/jh7110-oobe-backend --console-pending)" = jh7110
    test "$(passwd -S jh7110 | cut -d' ' -f2)" = L
    echo "JH7110-OK recovery"
fi

install -m 0644 /run/ci/dummy_drv.so /usr/lib/xorg/modules/drivers/
install -m 0644 /run/ci/xorg.conf /etc/X11/xorg.conf
install -m 0755 /run/ci/wizard.py /usr/local/bin/ci-wizard
install -d -o lightdm -g lightdm -m 0700 /run/ci/result
echo "$board" >/run/ci/board
(umask 077; python3 -c "import secrets; print(secrets.token_hex(12))" >/run/ci/login)
chown lightdm:lightdm /run/ci/login
cat >/etc/lightdm/lightdm.conf.d/99-ci.conf <<'EOF'
[LightDM]
logind-check-graphical=false
[Seat:*]
xserver-config=/etc/X11/xorg.conf
EOF
sed -i 's|^Exec=/usr/libexec/jh7110-greeter$|Exec=/usr/bin/env JH7110_WIZARD=/usr/local/bin/ci-wizard /usr/libexec/jh7110-greeter|' \
    /usr/share/xgreeters/jh7110-greeter.desktop
python3 /run/ci/keyboard.py &
keyboard=$!
systemctl start lightdm
wait "$keyboard"
test -e /var/lib/jh7110/oobe.done
test -e /run/ci/result/gui
test "$(hostname)" = jh7110-login
test "$(passwd -S jh7110 | cut -d' ' -f2)" = P
test "$(getent passwd jh7110 | cut -d: -f3)" = 1000
echo "JH7110-OK wizard"

desktop_ready() {
    local name
    for name in xfce4-session xfdesktop xfce4-panel xfwm4; do
        pgrep -u jh7110 -x "$name" >/dev/null || return 1
    done
}
for _ in {1..120}; do
    if desktop_ready; then break; fi
    sleep 1
done
desktop_ready || report_failure "$LINENO"
test "$(systemctl show -p NRestarts --value lightdm)" = 0
systemctl is-active --quiet lightdm
echo "JH7110-OK desktop"

# Run the installed board selector against the other compatible and restore it.
dir=/run/ci/switch
mkdir -p "$dir/sys/firmware/devicetree/base"
ln -s /etc /usr "$dir/"
printf '%s\0starfive,jh7110\0' "$model" >"$dir/sys/firmware/devicetree/base/compatible"
JH7110_ROOT=$dir /usr/libexec/jh7110-board
grep -Fxq "BOARD_ID=$other" /etc/jh7110/board.conf
/usr/libexec/jh7110-board
grep -Fxq "BOARD_ID=$board" /etc/jh7110/board.conf
test "$(hostname)" = jh7110-login
test -f /var/lib/jh7110/prepare.done
test -f /var/lib/jh7110/oobe.done
test "$(id -u jh7110)" = 1000
test "$(passwd -S jh7110 | cut -d' ' -f2)" = P
desktop_ready || report_failure "$LINENO"
echo "JH7110-OK switch"

if [[ "$board" == visionfive2 ]]; then
    python3 /run/ci/packages.py
    test -z "$(dpkg --audit)"
    apt-get check >/dev/null
    echo "JH7110-OK debs"
    release=$(uname -r)
    update-initramfs -u -k "$release"
    lsinitramfs "/boot/initrd.img-$release" >/run/ci/contents
    for file in usr/sbin/fsck.ext4 usr/lib/firmware/rtl_nic/rtl8125b-2.fw usr/lib/firmware/rgx.fw.36.50.54.182; do
        grep -Fxq "$file" /run/ci/contents
    done
    echo "JH7110-OK update"
fi
test -z "$(systemctl --failed --no-legend)"
echo "JH7110-PASS $board"
