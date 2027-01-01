# Build Workflow

The current pipeline produces board-specific image build candidates. A successful CI build proves source, package, rootfs and image assembly; boot and hardware status still require the board acceptance tests.

## Host baseline

GitHub Actions uses Ubuntu 24.04 x86_64. A Debian 13 host with a static
`qemu-riscv64` also works. Use a full Git checkout. The local build needs
sudo for chroots, loop devices and filesystem assembly. The following
Ubuntu packages match the image job.

~~~sh
sudo apt-get update
sudo apt-get install arch-test bc binfmt-support bison build-essential ccache \
  debhelper device-tree-compiler dosfstools dwarves e2fsprogs flex gdisk \
  git curl file debian-archive-keyring initramfs-tools libelf-dev libgnutls28-dev \
  libncurses-dev libssl-dev mmdebstrap mount patch qemu-user-static rsync \
  gcc-riscv64-linux-gnu libc6-dev-riscv64-cross libpython3-dev python3-setuptools \
  g++-riscv64-linux-gnu libwayland-bin libwayland-dev wayland-protocols meson \
  ninja-build pkg-config python3-mako python3-packaging python3-ply \
  python3-yaml swig u-boot-tools util-linux xz-utils zstd
sudo update-binfmts --enable
make host-check
~~~

## Apple Silicon

Use a full Git checkout, Xcode Command Line Tools and Python 3.9 or newer.
Install the host tools once. Run the same `preview` and `fast` targets as on Linux.

~~~sh
brew install qemu cdrtools
make BOARD=visionfive2 preview
make BOARD=visionfive2 fast IMAGE_FORMAT=raw
~~~

The first command that needs Linux downloads and verifies a pinned Debian 13
cloud image. QEMU uses HVF, up to six cores, 6 GiB RAM and a sparse 50 GiB disk
in `cache/macos-arm64-v1/`. Keep this directory for later builds. The first image
for a board still needs its source downloads and BSP compilation. Subsequent
previews work offline. Builds sharing this disk run one at a time.

The guest reads a bundle of HEAD and the combined staged and unstaged changes
to tracked files. Run `git add -N -- path/to/new-file` for new inputs.
No host directories are mounted and no SSH or host sudo is required. For an
HTTP proxy on the Mac, set `JH7110_PROXY_PORT=10808` for the make command or
save the port number in `cache/macos-arm64-v1/proxy-port`. Set the variable
to `0` to disable this proxy.

The Mac verifies the returned artifacts before placing them in
`build/fast-XXXXXXXX/<board>/`. Only the requested image format is transferred.
Run `shasum -a 256 -c *.sha256` in its `image/` directory before flashing.
For troubleshooting, see `cache/macos-arm64-v1/last-failure.log` after a guest
failure. The Linux host checks and individual build targets below require Linux.

## Preview a UI change

~~~sh
# Linux only
sudo apt-get install python3-gi gir1.2-gtk-3.0 xvfb xauth fonts-noto-cjk adwaita-icon-theme librsvg2-common
make BOARD=mars preview
~~~

The preview reads the board profile and runs the GTK setup pages in Xvfb at
800×480, 1024×600 and 1366×768. It simulates networking, hardware and the
setup backend. It also renders the Chinese and English board information
windows. Look under `build/previews/mars/` for PNGs. No account is created.
On Actions, select `preview_only` to run preflight and download the images
from `jh7110-setup-previews` without starting the image jobs.

## Fast local builds

~~~sh
make BOARD=visionfive2 fast
make BOARD=mars fast
~~~

Choose one command or run `./build.sh all fast` sequentially. The console
prints the new `build/fast-XXXXXXXX/<board>` directory. Look under `image/` for
the .img.xz and its checksum, `packages/` for Debian packages and `release/` for
the selected DTB. Keep `cache/` and `sources/` to accelerate later builds.
`XZ_PRESET=6 make BOARD=mars fast` trades more compression time for a smaller
download. The normal fast preset is 1. For a local SD card, run
`make BOARD=mars fast IMAGE_FORMAT=raw` to keep the uncompressed image
and its SHA-256 without the XZ pass. From the output `image/` directory,
run `sha256sum -c *.sha256` before writing. Every build has a new directory.
Allow room for the expanded rootfs, image, kernel and archives.

If the build host uses an HTTP proxy, export `http_proxy`, `https_proxy`
and `no_proxy` before invoking `make`. The rootfs step passes those settings
through sudo to the bootstrap process. Runtime mirror settings are separate.

A full manual build uses the individual targets below in a fresh checkout.
The `image` target alone assembles previously prepared inputs.

## Validate a profile

```sh
./build.sh visionfive2 profile
./build.sh mars profile
```

## Validate the Phase 2 environment and sources

```sh
./build.sh visionfive2 check
./build.sh mars check
```

`verify-source-lock.sh` resolves the recorded branch/tag and reports when that human-readable reference has moved. The full commit SHA remains authoritative; `fetch-sources.sh` must fetch and verify that exact SHA before any build. A missing or moved reference therefore does not silently change the build. The PVR archive is downloaded separately by the `gpu-package` target and is verified against its locked SHA256 before packaging.

## Phase 3 source and build entry points

The source fetcher checks out the exact SHA from `sources.lock` in `sources/`:

```sh
make BOARD=visionfive2 fetch
make BOARD=mars fetch
```

Then the individual BSP components can be built when an Ubuntu x86_64 host with a RISC-V cross toolchain is available:

```sh
make BOARD=visionfive2 opensbi
make BOARD=visionfive2 uboot
make BOARD=visionfive2 kernel
make BOARD=visionfive2 gpu-package
```

The kernel target also invokes the kernel `bindeb-pkg` target with a fixed Debian package version and copies the resulting `.deb` files to `build/<board>/packages/`. The locked vendor kernel generates a Debian build dependency on the historical `debhelper-compat (= 12)` and an unqualified target-architecture `libssl-dev`; Ubuntu 24.04 does not satisfy that exact cross-architecture metadata even when the native build tools are installed, so the CI installs the current debhelper implementation and passes `DPKG_FLAGS=-d` only to skip the metadata pre-check. The actual Debian packaging rules still run and failures remain fatal. The kernel release ends in `-jh7110-visionfive2` or `-jh7110-mars`. This selects distinct image and header packages, boot paths and module trees. Each image package must contain exactly the selected 8 GiB board DTB. The installer compares its bytes to the boot DTB and rejects packages for the other board.

Mars uses the locked upstream U-Boot reference because the StarFive vendor U-Boot tree does not contain the Mars DTB in its board configuration. The Mars profile and build checks reject a missing Mars DTB rather than silently falling back to VisionFive 2.

Both boards build `uboot_upstream`. The `starfive_uboot` entry in `sources.lock`
is reference-only: its defconfig at the pinned commit sets
`CONFIG_SPL_FIT_SOURCE="jh7110-uboot-fit-image.its"`, a file that exists only in
the vendor SDK's `conf/` directory and never in the U-Boot tree, so a build from
it produces neither `u-boot.itb` nor `spl/u-boot-spl.bin.normal.out`.

### Kernel configuration the desktop depends on

`scripts/build-kernel.sh` starts from the locked board defconfig and then forces
a small set of options, each with a build-time assertion so a silent regression
fails the build instead of the board:

| Option | Why |
| --- | --- |
| `CMA_SIZE_MBYTES=512` | The vendor defconfig sets no CMA option, so the kernel falls back to its own 16 MiB default - two 1080p XRGB8888 framebuffers (7.91 MiB each) - for a driver stack that allocates every scanout buffer from CMA. |
| `CONFIG_HZ=250` | The locked defconfig sets `HZ_100`, which caps timer resolution for interactivity and USB/audio latency. |
| `CPU_FREQ_DEFAULT_GOV_SCHEDUTIL` | The defconfig defaulted to `ondemand`; `schedutil` uses the scheduler's own utilisation signal. |
| `SECCOMP`/`SECCOMP_FILTER` | Absent from the vendor defconfig (it also sets `CONFIG_EXPERT`, which makes SECCOMP default off), so every sandboxed service - and most of the desktop stack - ran with syscall filtering unavailable. |

The built DTB must additionally carry a `linux,cma` default pool of at least
256 MiB; the check reads it back out of the compiled blob with `fdtget`. On a
running board `jh7110-info` reports the same pool as `CmaTotal`.

The JH7110 SPI-NOR boot chain has two separate files. The SPL file is
`u-boot/spl/u-boot-spl.bin.normal.out` and is written at offset `0x0`; the
second-stage payload is `u-boot/u-boot.itb` and is written at offset
`0x100000`. `u-boot.img`/`u-boot-dtb.img` are legacy U-Boot outputs and must
not be flashed as the Mars SPI payload. The build now fails if the FIT
payload is missing or invalid and CI publishes `u-boot.itb` explicitly.

From an already booted Mars Linux system, use the board's MTD partitions:

```sh
sudo apt install mtd-utils
cat /proc/mtd
sudo flashcp -v mars_u-boot-spl.bin.normal.out /dev/mtd0
sudo flashcp -v mars_visionfive2_fw_payload.img /dev/mtd1
```

The two official `mars_*` files above are the vendor recovery/update pair.
For this project's build, use the locked project SPL and `u-boot.itb` pair,
then reset the saved U-Boot environment with `env default -f -a` and
`env save`. If SPI boot is already damaged, follow the official Mars UART
recovery procedure and hold the Mars upgrade key while powering the board;
the serial port must show the XMODEM `CCCC` prompt before sending the SPL.
Do not use a VisionFive 2 bootloader or DTB on Mars.

## Phase 4 Debian rootfs

The rootfs builder uses the Debian Trixie snapshot recorded in `configs/common.conf` and installs the same package manifests for both boards. Board identity is written separately to `/etc/jh7110/board.conf`; no VisionFive 2 DTB or board-specific rootfs is reused for Mars.

The Linux build host must provide `mmdebstrap`, `qemu-riscv64-static`, `rsync`, the `riscv64-linux-gnu` cross compiler and `dtc`:

```sh
make BOARD=visionfive2 gpu-package
sudo make BOARD=visionfive2 rootfs
./scripts/verify-rootfs-login.sh visionfive2
```

The result is a directory rootfs under `build/<board>/rootfs/rootfs`. The builder removes machine-id, SSH host keys and the dpkg/apt logs that record when each package was installed, enables the common services, creates a locked `root` account, installs the selected board's licensed `jh7110-pvr-rogue` package when it has been built, and installs `jh7110-prepare.service` plus the graphical setup (`jh7110-oobe`, its socket-activated root backend, and the greeter wrapper). `jh7110-console-setup.service` is installed but deliberately not enabled: it is the recovery path for a board whose desktop will not start. The logs go because a log line is content and the image passes that pin timestamps can only reach metadata; machine-id and host keys are per-installation secrets that systemd and the preparation unit create on the board. The builder also writes the board's own `/etc/hostname` and `/etc/hosts` with the same functions the board runs, over the copies mmdebstrap takes from the build host, so the image carries the board's name rather than the runner's.

On local first boot the preparation unit runs without a terminal - board hostname, timezone, locale, machine-id, SSH host keys, root filesystem growth, hardware report via `jh7110-info` - and the greeter session then runs the GTK setup wizard before the real greeter, because the image ships locked and with no loginable account, so the account has to exist before anything can log in. The wizard runs as `lightdm`, never as root; the privileged half is a fixed method table behind `/run/jh7110/oobe.sock`. The password is counted in characters rather than in bytes, so a short CJK password cannot pass an eight-character check, and it reaches `chpasswd` over a pipe rather than through a command line. The chroot also asserts the payload it just built - the wizard, the backend, the socket unit, the polkit rule, the greeter desktop file - so a rootfs that would come up without a way to create an account fails the build instead. See [first-boot.md](first-boot.md) and [oobe.md](oobe.md).

The default timezone is `Asia/Shanghai` (UTC+8). Both `zh_CN.UTF-8` and
`en_US.UTF-8` are generated; the default locale is `zh_CN.UTF-8` with the
English fallback chain `zh_CN:zh:en_US:en`. These values are written to the
rootfs and recorded in `build-manifest.txt`.

The build uses a pinned Debian snapshot and generates the configured locales.
The installed system uses signed APT archives with `mirror+file` priorities.
Tsinghua is first for regular updates, Debian is first for security updates.
Use `sudo jh7110-mirror auto` to restore failover. The `mainland` and `official`
modes select one provider. pip uses the Tsinghua index in `/etc/pip.conf`.
The dpkg rules in `60-jh7110-languages` keep Chinese and English gettext
catalogs during installation and upgrades.

## Phase 5 removable-media image

The image assembler creates a GPT image with a 256 MiB FAT32 `/boot` partition and an ext4 root partition. The image size is a board-profile setting, not a target storage assumption. OpenSBI/U-Boot remain in the board's SPI-NOR boot path; the image carries the kernel, initrd, DTB and `extlinux.conf` only.

Once the board's SPI-NOR contains a working board-specific U-Boot and its saved
environment selects `mmc 1:1` `/extlinux/extlinux.conf`, updating the image on
TF/eMMC only replaces the kernel, initrd, DTB and root filesystem. A normal
image update therefore does not require flashing U-Boot again. Reflash the
board-specific SPL/FIT pair only after SPI-NOR corruption, an erased U-Boot
environment, a changed partition/boot protocol, or an explicitly selected
bootloader update. Never use the other board's payload.

Before assembly, install one kernel package into the rootfs so that an initrd exists. Use the same board at every stage. To supply an existing initrd, pass `INITRD_PATH=/absolute/path/to/initrd.img` to the image target.

```sh
sudo make BOARD=visionfive2 install-kernel
make BOARD=visionfive2 stage-dtb
sudo make BOARD=visionfive2 image
sudo make BOARD=visionfive2 compress
sudo make BOARD=visionfive2 manifest
```

The assembler checks the board DTB, kernel and initrd, then verifies both GPT
partition IDs on disk. In `fstab`, `/` and `/boot` use the respective board's
PARTUUIDs. The root ID also appears in `extlinux.conf`. Images for the same
board have reproducible IDs. Avoid connecting two clones of the same board's
image simultaneously, as they share those IDs.

Both boards boot `vmlinuz-<release>` and `initrd.img-<release>` from the FAT
partition. Debian uses the matching `config-<release>` to check decompression
support when it refreshes the initrd. `/Image` remains available for manual
U-Boot commands.

The build sets `FSTYPE=ext4` before generating the initrd because the target
has no `fstab` yet. Both kernel installation and image assembly check for
the matching kernel module index, ext4 tools and early firmware. If an
old `INITRD_PATH` lacks these files, unset it and run the kernel
installation step again.

The onboard ports use StarFive DWMAC. The built-in r8169 driver can use
Realtek firmware from the initrd. Intel PCIe Wi-Fi is unnecessary for a
local ext4 root. After mounting root, udev uses the PCI aliases to load
`iwlwifi`, which selects `iwldvm` or `iwlmvm` and the compatible firmware
from Debian's `firmware-iwlwifi`. The build checks all three modules and
sample firmware files. Check the exact add-in card and loaded firmware with
`dmesg | grep -E 'iwlwifi|r8169'` on the board.

## CI and releases

Select `all`, `visionfive2` or `mars` in **Build JH7110 Desktop**. Reusable
calls default to `all` when the board is omitted. An explicitly empty board
fails preflight. CI runs host regressions and headless GTK checks, then
starts one job per requested board.
Each job checks the actual rootfs it will assemble. A cold `all` build can
bootstrap both boards at once. One job uploads the shared Debian cache.
The artifact contains a manifest, checksummed image, packages and boot files.
`build_type` changes artifact naming only.

Manual dispatch defaults to `fast_build`. Both fast modes use zstd level 3 for
the PVR runtime packages to speed up packing and installation. Tag releases, `publish_release`
and calls without fast mode use a fresh Debian bootstrap, a full BSP compile
and single-threaded XZ compression at preset 9e. Quick builds use preset 1
with multiple threads. Both paths keep the image checksum, kernel packages,
U-Boot and board DTB in the same artifact and verify the pinned PVR download.
A successful build still requires verification on the board.

| Input change | Work on the next fast run |
| --- | --- |
| Wizard, systemd units, desktop or mirror config | Apply the current overlay, install packages, check login, create a new initrd and image |
| PowerVR probe, Mesa recipe, patches or cross tools | Rebuild the private Mesa package shared by the two boards |
| Debian snapshot, package lists, supported locales or bootstrap tools | Also refresh the common pre-overlay Debian base |
| Kernel, bootloader, toolchain, board DTS, patches or compiler flags | Also rebuild board binaries with ccache where available |

The base uses the snapshot timestamp. It excludes board identity, host keys and
login state. A tar archive preserves hardlinks, owners, ACLs and capabilities.
BSP timestamps come from the most recent commit touching its build scripts or
board inputs. The keys also cover the selected locked references, compiler and
package versions. The ESWIN Wi-Fi module uses the BSP timestamp so a new
wall-clock time cannot invalidate its compiler cache. The manifest records
both image and BSP epochs and the SHA-256 of any tracked working-tree patch.
A SHA-256 mismatch triggers reconstruction. Locally, damaged entries are kept
alongside the replacement under an `.invalid-` suffix. Actions restores the
newest generation for the same input key, falling back to the original key
for older builds. A rebuilt base or BSP is saved under a fresh run and attempt
number. A validated cache is reused without another upload. Use only trusted caches.

`make BOARD=mars gpu-package` and `make BOARD=visionfive2 gpu-package` build
both the DDK and the private PowerVR Mesa runtime. The fast path checks
the cached package's SHA-256, name, version and architecture before reuse.
For the standalone Mesa package and its checksum, run `make pvr-mesa` or
the **Build JH7110 PowerVR Mesa** workflow. See [the GPU notes](graphics.md).
