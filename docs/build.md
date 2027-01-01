# Build Workflow

The default `universal` target produces one Debian image for **VisionFive 2 v1.3B 8GB** and **Milk-V Mars 8GB**. Both use the same OpenSBI, U-Boot, kernel and rootfs. The two Linux device trees carry the board-specific wiring. Test physical I/O on each board before declaring a release ready.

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
  python3-yaml swig u-boot-tools util-linux xz-utils zstd udev \
  qemu-system-misc opensbi mtools libarchive-tools
sudo update-binfmts --enable
make host-check
~~~

## Apple Silicon

Use a full Git checkout, Xcode Command Line Tools and Python 3.9 or newer.
Install the host tools once. Run the same `preview` and `fast` targets as on Linux.

~~~sh
brew install qemu cdrtools
make preview
make fast IMAGE_FORMAT=raw
~~~

The first command that needs Linux downloads and verifies a pinned Debian 13
cloud image. QEMU uses HVF, up to six cores, 6 GiB RAM and a sparse 50 GiB disk
in `cache/macos-arm64-v1/`. Keep this directory for later builds. The first image still needs source downloads and BSP compilation. Subsequent
previews work offline. Builds sharing this disk run one at a time.

The guest reads a bundle of HEAD and the combined staged and unstaged changes
to tracked files. Run `git add -N -- path/to/new-file` for new inputs.
No host directories are mounted and no SSH or host sudo is required. For an
HTTP proxy on the Mac, set `JH7110_PROXY_PORT=10808` for the make command or
save the port number in `cache/macos-arm64-v1/proxy-port`. Set the variable
to `0` to disable this proxy.

The Mac verifies the returned artifacts before placing them in
`build/fast-XXXXXXXX/universal/`. Only the requested image format is transferred.
Run `shasum -a 256 -c *.sha256` in its `image/` directory before flashing.
For troubleshooting, see `cache/macos-arm64-v1/last-failure.log` after a guest
failure. The Linux host checks and individual build targets below require Linux.

## Preview a UI change

~~~sh
# Linux only
sudo apt-get install python3-gi gir1.2-gtk-3.0 xvfb xauth fonts-noto-cjk adwaita-icon-theme librsvg2-common
make preview
~~~

The preview reads the board profile and runs the GTK setup pages in Xvfb at
800×480, 1024×600 and 1366×768. It simulates networking, hardware and the
setup backend. It also renders the Chinese and English board information
windows. Look under `build/previews/{mars,visionfive2}/` for PNGs. No account is created.
On Actions, select `preview_only` to run preflight and download the images
from `jh7110-setup-previews` without starting the image jobs.

## Fast local builds

~~~sh
make fast
~~~

`make fast`, `./build.sh universal fast` and the older `./build.sh all fast`
each produce one `build/fast-XXXXXXXX/universal/` directory. Its `image/`
contains the disk and checksum. `release/` contains the two DTBs. Keep
`cache/` and `sources/` for the next build. For board-specific diagnosis,
`BOARD=mars` or `BOARD=visionfive2` selects a local single-board target.
Use the same selection throughout a manual build.

`XZ_PRESET=6 make fast` trades more compression time for a smaller
download. The normal fast preset is 1. For a local SD card, run
`make fast IMAGE_FORMAT=raw` to keep the uncompressed image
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
make profile
```

## Validate the Phase 2 environment and sources

```sh
make check
```

`verify-source-lock.sh` resolves the recorded branch/tag and reports when that human-readable reference has moved. The full commit SHA remains authoritative; `fetch-sources.sh` must fetch and verify that exact SHA before any build. A missing or moved reference therefore does not silently change the build. The PVR archive is downloaded separately by the `gpu-package` target and is verified against its locked SHA256 before packaging.

## Phase 3 source and build entry points

The source fetcher checks out the exact SHA from `sources.lock` in `sources/`:

```sh
make fetch
```

Then the individual BSP components can be built when an Ubuntu x86_64 host with a RISC-V cross toolchain is available:

```sh
make opensbi
make uboot
make kernel
make gpu-package
```

The kernel target also invokes the kernel `bindeb-pkg` target with a fixed Debian package version and copies the resulting `.deb` files to `build/universal/packages/`. The locked vendor kernel generates a Debian build dependency on the historical `debhelper-compat (= 12)` and an unqualified target-architecture `libssl-dev`; Ubuntu 24.04 does not satisfy that exact cross-architecture metadata even when the native build tools are installed, so the CI installs the current debhelper implementation and passes `DPKG_FLAGS=-d` only to skip the metadata pre-check. The actual Debian packaging rules still run and failures remain fatal. The shared kernel release ends in `-jh7110-universal`. The image package must contain exactly the selected pair of 8 GiB DTBs. The installer compares both with the kernel build directory byte for byte before extracting the module tree. The package is an intermediate build input. Do not reinstall it with `dpkg -i` on a FAT32 `/boot`, which cannot create dpkg backup hard links. The download contains matching kernel headers. Debian supplies `linux-libc-dev`.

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

Each built DTB must additionally carry a `linux,cma` default pool of at least
256 MiB; the check reads it back out of the compiled blob with `fdtget`. On a
running board `jh7110-info` reports the same pool as `CmaTotal`.

### SPI and device-tree selection

A board already running compatible SPI firmware can normally boot a fresh
TF/eMMC disk without any SPI writes. When an SPI upgrade is necessary, use
the matched `u-boot/spl/u-boot-spl.bin.normal.out` and `u-boot/u-boot.itb` from
the same universal build. The FIT contains OpenSBI and U-Boot. Verify the
board's SPI layout and recovery procedure first. Keep vendor recovery files
and third-party board-specific bootloaders separate.

The [pinned board code](https://github.com/u-boot/u-boot/blob/ece349ade2973e220f524ce59e59711cc919263f/board/starfive/visionfive2/starfive_visionfive2.c#L40-L95)
sets `fdtfile` from EEPROM only when the variable is unset. Product IDs
beginning with `VF7110B` select `starfive/jh7110-starfive-visionfive-2-v1.3b.dtb`.
`MARS` selects `starfive/jh7110-milkv-mars.dtb`. The
[extlinux loader](https://github.com/u-boot/u-boot/blob/ece349ade2973e220f524ce59e59711cc919263f/boot/pxe_utils.c#L696-L765)
appends that path to `FDTDIR /dtbs/<release>`. The FAT partition also
includes identical copies for firmware that supplies only a bare filename.

Use a 115200 baud serial console. At the U-Boot prompt check
`printenv fdtfile fdt_addr_r pxe_label_override`. The loader needs
`fdt_addr_r` to read an external DTB. An existing `pxe_label_override`
can take precedence over `DEFAULT`. The normal menu waits three seconds.
If the saved name is stale or EEPROM cannot be read, reboot and choose
**2** for VisionFive 2 v1.3B or **3** for Mars. For firmware without a menu,
edit `/extlinux/extlinux.conf` on the FAT partition and set `DEFAULT visionfive2`
or `DEFAULT mars`. Restore `DEFAULT auto` before moving the card.

Confirm that the correct `Retrieving file:` line is followed by a successful
load. An unresolved `FDTDIR` can leave Linux with U-Boot's control tree, and
a failed explicit load may send U-Boot to another menu entry. A menu choice
alone does not prove which tree booted. These checks do not require erasing
saved SPI settings.

## Phase 4 Debian rootfs

The Debian snapshot and packages are common. The untouched image starts with
`jh7110-universal`. At boot `jh7110-board.service` matches the first NUL-delimited
model in `/sys/firmware/devicetree/base/compatible` to a packaged identity.
It updates the board fields in `/etc/jh7110/board.conf` before first-run setup.
Unknown models retain a generic identity. The identity reflects the selected
DTB, so it cannot correct a wrong tree after the kernel has started.

The Linux build host must provide `mmdebstrap`, `qemu-riscv64-static`, `rsync`, the `riscv64-linux-gnu` cross compiler and `dtc`:

```sh
make gpu-package
sudo make rootfs
./scripts/verify-rootfs-login.sh universal
```

The result is a directory rootfs under `build/universal/rootfs/rootfs`. The builder removes machine-id, SSH host keys and the dpkg/apt logs that record when each package was installed, enables the common services, creates a locked `root` account, installs the selected board's licensed `jh7110-pvr-rogue` package when it has been built, and installs `jh7110-prepare.service` plus the graphical setup (`jh7110-oobe`, its socket-activated root backend, and the greeter wrapper). `jh7110-console-setup.service` is installed but deliberately not enabled: it is the recovery path for a board whose desktop will not start. The logs go because a log line is content and the image passes that pin timestamps can only reach metadata; machine-id and host keys are per-installation secrets that systemd and the preparation unit create on the board. The builder also writes the board's own `/etc/hostname` and `/etc/hosts` with the same functions the board runs, over the copies mmdebstrap takes from the build host, so the image carries the board's name rather than the runner's.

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

The disk uses GPT, a 256 MiB FAT32 `/boot` and an ext4 root partition.
It grows from a 3584 MiB floor with the installed rootfs. OpenSBI and
U-Boot remain in SPI-NOR. Both Linux DTBs are on the removable disk.

Before assembly, install one kernel package into the rootfs so that an initrd exists. Use the same board at every stage. To supply an existing initrd, pass `INITRD_PATH=/absolute/path/to/initrd.img` to the image target.

```sh
sudo make install-kernel
make stage-dtb
sudo make image
sudo make compress
sudo make manifest
python3 scripts/verify-universal.py build/universal
```

The assembler checks both DTBs, the kernel and initrd, then verifies the two
GPT partition IDs. All three boot menu entries use the same root PARTUUID
as `fstab`. The IDs are stable across universal builds. Avoid connecting two
copies of a universal disk to the same board at boot.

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
from Debian's `firmware-iwlwifi` or the pinned `bz-b0-hr-b0` additions.
The build checks the Intel, AIC and ESWIN drivers, aliases and firmware paths. Check the exact add-in card and loaded firmware with
`dmesg | grep -E 'iwlwifi|r8169'` on the board.

## Image acceptance

On Ubuntu 24.04 run the following checks from the repository root as an
ordinary user. The first two commands are offline. The third reads signed
Debian snapshot indices, inspects the packages providing boot, login and
network files, checks pinned upstream files and exercises the production
boot menu with small stand-in files. No BSP compilation is needed.

~~~sh
OFFLINE=1 make verify-sources
make test
python3 -B scripts/verify-image.py --preflight
~~~

Local `make fast` runs the package solver and `make prepare-inputs` before
the GPU and kernel stages. The latter checks firmware sizes and SHA-256,
the two BSP patches against their target files, the vendor defconfig,
and Mesa patch count and source hash. Only the redistributable
linux-firmware files and their notices are installed in the rootfs.
The StarFive archive is checked in a temporary directory. The device can
fetch the files it needs later. See [wireless setup](troubleshooting.md#无线网卡固件).

To repeat the CI acceptance test on the **build runner**, keep the raw
disk, compressed disk, manifest, packages, boot files, source lock and
the preflight inputs together. Run the following in the same checkout.

~~~sh
python3 -B scripts/verify-image.py build/universal
~~~

The verifier compares the XZ stream byte for byte with the raw disk, checks
the manifest and source lock, both GPT copies, FAT, ext4, first-boot state,
firmware and boot artifacts. A QEMU-specific RISC-V U-Boot tests the real
extlinux menu with both DTB path forms and both manual choices when the
firmware supplies a missing or wrong name. The board SPL, OpenSBI and FIT
are inspected separately.

The shipped kernel and initrd must reach an early shell unchanged. Full
system tests then append a temporary initramfs with a private copy of the
disk, a loop device, an Xorg dummy driver and test controls. The virtual
machine has no network and uses the QEMU virt DTB with each board's
compatible string. The guest checks root expansion to 8 GiB, SSH policy,
software packages, graphics libraries, first account setup, password
recovery, LightDM and XFCE login, and persistence across board selection.
One guest also compares the installed PowerVR files and links with both
distributed packages, installs the matching kernel headers, verifies their
RISC-V helper binaries and rebuilds the initramfs. No CI scripts or test
credentials go into the published disk. The current
test requires a raw image below 4 GiB and allocates 7 GiB of guest RAM,
one guest at a time. Verify EEPROM detection, SPI boot, HDMI, actual GPU
rendering, wireless and Bluetooth on physical boards.

## CI and releases

**Build JH7110 Desktop** runs checks and GTK previews for both hardware
profiles. Select `preflight_only` to check online inputs and the boot menu
without building or publishing. Pull requests touching the build inputs run
these checks as well. `preview_only` and `publish_release` are incompatible
with `preflight_only`. Normal builds run the online checks on the image
runner before compiling. Image acceptance is mandatory before upload.
Read the Actions job summary for the verified kernel, image size, SHA-256
and per-board results. Manual dispatch has no board
selector. Reusable callers can omit `board` or pass `universal` or `all`.
`build_type` controls artifact naming. A normal run produces
`jh7110-desktop-universal-release` or `jh7110-desktop-universal-debug`.
The upload list comes from the verified manifest. Tag builds call the
same workflow and recheck all downloaded files before publishing.

Manual dispatch defaults to `fast_build`. Both fast modes use zstd level 3 for
the PVR runtime packages to speed up packing and installation. Tag releases, `publish_release`
and calls without fast mode use a fresh Debian bootstrap, a full BSP compile
and single-threaded XZ compression at preset 9e. Quick builds use preset 1
with multiple threads. Both paths keep the image checksum, kernel headers,
U-Boot and both DTBs in the same artifact and verify the pinned PVR download.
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

`make gpu-package` builds
both the DDK and the private PowerVR Mesa runtime. The fast path checks
the cached package's SHA-256, name, version and architecture before reuse.
For the standalone Mesa package and its checksum, run `make pvr-mesa` or
the **Build JH7110 PowerVR Mesa** workflow. See [the GPU notes](graphics.md).
