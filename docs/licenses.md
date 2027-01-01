# Binary component license record

This file is an audit index, not a replacement for upstream license terms.

## StarFive IMG BXE-4-32 PVR DDK

- Component: `img-gpu-powervr-bin-1.19.6345021.tar.gz`
- Source: [StarFive soft_3rdpart](https://github.com/starfive-tech/soft_3rdpart)
- Source commit: `b60da16be1b36453aa46599889c28310fd148fb8`
- SHA256: `9dcaf2084b13e59c4e50a4a288f5de56f8e9ee631627a3e818591675bf61311a`
- License class: proprietary vendor binary; see the applicable StarFive/Imagination terms.
- Redistribution status: project owner confirmed authorization for inclusion in
  this project's Debian package, image, Actions artifact and Release.
- Packaging: `scripts/build-gpu-package.sh`
- Debian package: `jh7110-pvr-rogue`
- Installed content: PVR firmware, userspace libraries, Vulkan/OpenCL ICD and
  test utilities. The archive's `rc.pvr` init script is deliberately not
  shipped - it loads the retired `drm_starfive` module; the package enables
  `jh7110-pvr.service`, which loads `pvrsrvkm`.
- Audit record in artifact: `/usr/share/doc/jh7110-pvr-rogue/SOURCE`

The payload is intentionally downloaded from the locked source and is not
committed to Git. Any change of archive, DDK version, source commit or
redistribution scope requires updating `sources.lock`, this record and the
release review before publishing.

## Private PowerVR Mesa package

The private EGL/GLES package uses the Mesa 22.1.3 source archive and
StarFive Buildroot patches pinned in `sources.lock`. Packaging checks the
upstream license file against the vendor hash list. The Debian package
ships that file as `/usr/share/doc/jh7110-pvr-mesa/copyright` and records
the source URL, SHA-256, patch revision and DDK version in `SOURCE`.
The proprietary DDK remains a separate dependency.

## Network firmware

The locked Debian Trixie snapshot supplies `firmware-realtek` and
`firmware-iwlwifi` from `non-free-firmware`. The image retains the license
notices in `/usr/share/doc/firmware-realtek/copyright` and
`/usr/share/doc/firmware-iwlwifi/copyright`. Realtek firmware is available
in the initrd and Intel firmware loads from the root filesystem. All retain
their original filenames. No firmware binaries are stored in Git.

The additional Intel `bz-b0-hr-b0` API 93 microcode and PNVM, and the
AIC8800D80 SDIO U02 firmware and configuration, come from the pinned
[linux-firmware inventory](https://kernel.googlesource.com/pub/scm/linux/kernel/git/firmware/linux-firmware/+/9a2a3333228a853a6e1f0fbb4ce0176335c337df/WHENCE).
The [manifest](../rootfs/overlay/usr/share/jh7110/wireless.json) lists the
upstream paths, installed paths, byte counts and SHA-256 values.
The image includes the unchanged files with
[LICENCE.iwlwifi-firmware](https://kernel.googlesource.com/pub/scm/linux/kernel/git/firmware/linux-firmware/+/9a2a3333228a853a6e1f0fbb4ce0176335c337df/LICENSES/LICENCE.iwlwifi-firmware)
and [LICENSE.aic](https://kernel.googlesource.com/pub/scm/linux/kernel/git/firmware/linux-firmware/+/9a2a3333228a853a6e1f0fbb4ce0176335c337df/LICENSES/LICENSE.aic)
in `/usr/share/doc/jh7110-wireless/`.

[StarFive Buildroot](https://github.com/starfive-tech/buildroot/blob/70e7c10de57195237ee4ae95f3c87637a39429b0/package/starfive/starfive-firmware/starfive-firmware.mk#L6)
marks its firmware package proprietary. The GPU authorization above applies
only to the GPU payload. The ESWIN USB, AIC USB and optional SDIO H firmware
sets are checked in a temporary directory. The build excludes these sets
from the public image, firmware cache and release assets. The board can
retrieve the selected files from the original archive or use a local copy.

## Other components

Linux, U-Boot, OpenSBI, Mesa, FFmpeg, GStreamer, Debian packages and board
firmware retain their respective upstream or vendor licenses. New binary
components must be added here before they are included in an image or release.
