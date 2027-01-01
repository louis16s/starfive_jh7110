#!/bin/sh
# Sourced by Debian initramfs-tools. /run follows the root across run-init.
# This BSP has virtio-blk but no virtio transport on the QEMU virt machine.
# Keep the real partition table and let the shipped initramfs discover it.
mkdir -p /run/ci /run/systemd/system/multi-user.target.wants
for file in /ci/*; do
    cat "$file" > "/run/ci/${file##*/}" || panic JH7110-FAIL-copy
done
cat /ci/ci.service > /run/systemd/system/jh7110-test.service
ln -s ../jh7110-test.service /run/systemd/system/multi-user.target.wants/jh7110-test.service
/usr/bin/truncate -s 8G /checkdisk.img || panic JH7110-FAIL-grow
losetup /dev/loop0 /checkdisk.img || panic JH7110-FAIL-loop
udevadm settle --timeout=15 || panic JH7110-FAIL-udev
echo 'JH7110 disk attached'
