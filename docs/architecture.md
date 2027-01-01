# JH7110 Desktop Architecture

The `universal` image targets StarFive VisionFive 2 v1.3B and Milk-V Mars,
both with 8 GiB RAM. Hardware acceptance remains separate for each model.

## Design goals

Both boards use the same Debian Trixie riscv64 system, StarFive kernel,
OpenSBI and U-Boot. Each board retains its own Linux device tree, identity
and capability matrix. The disk can move between boards without rebuilding.

The order of priorities is:

1. Hardware functionality and recoverability.
2. Stable boot and package upgrades.
3. Reproducibility and maintainability.
4. Gradual upstreaming.

The stable BSP and mainline experimental tracks must be buildable independently. An experimental upstream GPU or VPU change must never silently become part of the stable release image.

## Layered build model

```text
sources.lock
      |
      v
source cache + verified commits + license gate
      |
      +--> universal profile --------------------------+
      |    (shared BSP and layout, two Linux DTBs)    |
      |                                                v
      +--> kernel + patches + config ----------> Debian kernel .deb
      +--> OpenSBI + U-Boot + FDTs ------------> one SPI pair
      +--> mmdebstrap/debootstrap --------------> common Debian rootfs
      +--> packaged GPU/VPU inputs --------------> optional BSP packages
      +--> image assembler ----------------------> GPT .img
                                                |
                                                +--> manifest, logs, checksums
```

The build graph is implemented as small scripts and Make targets. `build.sh` is only a user-facing dispatcher; it must not contain the implementation of rootfs, kernel, bootloader or image assembly.

## Original layout plan

```text
jh7110-desktop/
├── Makefile
├── build.sh
├── sources.lock
├── configs/
│   ├── common.conf
│   ├── visionfive2.conf
│   ├── mars.conf
│   ├── kernel-common.config
│   ├── kernel-visionfive2.config
│   ├── kernel-mars.config
│   └── hardware-matrix.yaml
├── board/
│   ├── visionfive2/
│   │   ├── profile.conf
│   │   ├── u-boot/
│   │   ├── dts/
│   │   ├── firmware/
│   │   └── layout/
│   └── mars/
│       ├── profile.conf
│       ├── u-boot/
│       ├── dts/
│       ├── firmware/
│       └── layout/
├── kernel/
│   ├── patches/common/
│   ├── patches/visionfive2/
│   ├── patches/mars/
│   └── packaging/
├── rootfs/
│   ├── packages/
│   ├── overlay/
│   ├── scripts/
│   └── services/
├── packages/
│   ├── gpu/
│   ├── vpu/
│   ├── mesa/
│   ├── ffmpeg/
│   └── gstreamer/
├── scripts/
│   ├── fetch-sources.sh
│   ├── build-rootfs.sh
│   ├── build-kernel.sh
│   ├── build-bootloader.sh
│   ├── build-packages.sh
│   ├── build-image.sh
│   ├── compress-image.sh
│   └── generate-manifest.sh
├── tools/
├── tests/
├── docs/
└── .github/workflows/
```

The tree above records the original layout plan; actual build entry points are
in `scripts/`, board profiles in `board/`, and shipped runtime files in
`rootfs/overlay/`.

## Validation and runtime boundaries

`make test` runs host-side regression tests against sandbox directories. It
requires Bash and Python, but not the Linux image-building toolchain.
`make check` additionally validates the selected board, host prerequisites and
source lock. CI uses the complete check before compilation.

The first-run GTK wizard runs as the greeter user. Machine changes are handled
by `usr/libexec/jh7110-oobe-backend`, which checks Unix socket peer credentials,
validates requests and calls narrowly scoped account and hostname helpers.

Home Assistant is optional and disabled in the shipped image. Its management
CLI uses `usr/lib/jh7110/homeassistant.sh` for release paths and state. Numeric
release identifiers are validated at the shared path boundary, so installation,
rollback and removal cannot interpret version arguments as directory paths.
The service runs as a dedicated account; its configuration survives release
switches and removals.

## Board profile contract

`configs/jh7110.conf` defines the shared defconfigs, source names, storage
layout and boot media. `board/universal/profile.conf` combines the two
physical definitions under `configs/`. `TARGET_BOARDS`, `KERNEL_DTBS` and
`KERNEL_COMPATIBLES` use the same ordering. Only physical boards appear
in `configs/hardware-matrix.yaml`. The universal target has no synthetic DTB.
Each model must pass its own profile validation.

## Boot chain

```text
SPI NOR: SPL
    -> FIT containing OpenSBI, U-Boot and board FDTs
    -> U-Boot fdtfile from EEPROM or a saved override
    -> FAT32 /extlinux/extlinux.conf
    -> shared kernel and initrd plus one selected Linux DTB
    -> ext4 rootfs
```

The automatic entry uses `FDTDIR /dtbs/<kernel-release>`. The manual entries
point directly at the respective `starfive/*.dtb`. All three have identical
boot arguments and PARTUUIDs. The bootloader's own control DTB and the BSP's
Linux DTB have distinct roles. The build verifies both FIT references and
Linux DTBs. See [the boot procedure](build.md#spi-and-device-tree-selection)
for EEPROM and saved-environment limitations.

## Kernel strategy

### Stable BSP

The stable branch starts from the locked StarFive 6.12 BSP. Common kernel configuration enables the JH7110 platform, SMP, 8GB-capable memory handling, CMA, DRM/KMS, HDMI/display, storage, USB, PCIe/NVMe, networking, audio, containers and diagnostics. Board fragments only change real board differences.

One `-jh7110-universal` kernel package supplies the image, module tree and
two verified DTBs. Assembly extracts the payload into a temporary tree and
merges it with Debian's merged-usr layout. Direct reinstallation on a FAT
`/boot` cannot use dpkg backup links. Only matching kernel headers and the
two PowerVR packages ship as separate Debian packages.

### Mainline experimental

The experimental branch tracks the locked upstream Linux/U-Boot references from `sources.lock`. It can be used for DTS cleanup, upstream display, upstream PowerVR and upstream media work, but it is not a release input until the hardware acceptance tests pass.

## GPU and VPU boundaries

The graphics boundary is a package interface, not a directory of copied shared objects.

Stable BSP GPU package responsibilities:

* match the StarFive PVR kernel module to the exact kernel build;
* install firmware in `/lib/firmware` with checksums;
* use Debian loaders with IMG Vulkan and OpenCL ICDs and a separate opt-in EGL/GLES package;
* provide an explicit renderer/version report;
* fail or WARN when only llvmpipe is active.

Stable BSP VPU package responsibilities:

* install WAVE511 decode and WAVE420L encode modules/firmware;
* expose the intended V4L2/codec path to FFmpeg/GStreamer/mpv/VLC;
* identify the selected hardware decoder/encoder in test output;
* reject CPU-only decoding as a hardware PASS.

The proprietary input gate is evaluated before packaging. If redistribution is disallowed, CI may build a headless or software-rendered image only when explicitly requested, but it must not publish an image that claims GPU/VPU support.

## Debian rootfs

The rootfs is generated from Debian Trixie `riscv64` using a pinned snapshot and deb822 sources:

* Debian main, contrib/non-free-firmware only when required and documented.
* Debian security updates via the signed runtime archive. The build uses the main archive snapshot.
* No copied vendor rootfs.
* `systemd`, NetworkManager, SSH, sudo, journald, udev, dbus, polkit, locales and PipeWire/WirePlumber as normal packages.
* `zh_CN.UTF-8` and `en_US.UTF-8` generated explicitly.
* The base hostname is `jh7110-universal` until hardware detection. On the
  first boot, preparation sets the board default in `/etc/hostname` and `/etc/hosts`.

The rootfs is the same package manifest for both boards. Board-specific packages are additive and selected by profile. APT remains the owner of ordinary Debian libraries and desktop components.

## Image layout

Initial image layout is GPT with a board-independent partition contract:

| Partition | Suggested size | Filesystem | Purpose |
| --- | ---: | --- | --- |
| p1 | 256 MiB | FAT32 | U-Boot-visible boot files, DTBs, kernels, initrds |
| p2 | remaining image | ext4 | Debian rootfs |

The image file is intentionally not sized to 8GB RAM. It has a minimum build size and supports larger target media. `growpart` and `resize2fs` run once by `jh7110-prepare.service`, which records
`/var/lib/jh7110/prepare.done`; the unit's `ConditionPathExists` skips it on every
later boot. Removing that file, or running `/usr/libexec/jh7110-prepare` by hand,
repeats the whole sequence. The common SPI pair is distributed separately from the disk.

## Services and first boot

On every boot `jh7110-board.service` uses the most specific compatible from
the running device tree to update board identity in `/etc/jh7110/board.conf`.
It reads only profiles installed at build time, preserves local policy and
leaves the chosen system hostname and accounts alone. Unrecognized hardware
gets the generic identity. The service runs before preparation, SSH, the
wizard backend and LightDM.

`jh7110-prepare.service` (oneshot, `TimeoutStartSec=300`, no tty,
`ConditionPathExists=!/var/lib/jh7110/prepare.done`) is the machine half:

1. Write the board's name with `jh7110_set_system_hostname`, which writes
   `/etc/hostname` **and** `/etc/hosts` and then verifies with `getent hosts`.
   A board whose two files disagree prints `sudo: unable to resolve host` on
   every command.
2. Configure timezone, locale and the default language.
3. Ensure machine-id, SSH host keys and the NVMe host NQN and host id exist
   (all four are removed from the image, and `nvme` and `uuidgen` generate the
   last two on the board exactly as nvme-cli's postinst would).
4. Grow the root filesystem (`growpart` status 1 means "nothing to do").
5. Write `/var/lib/jh7110/hardware-report.txt`.
6. Record `/var/lib/jh7110/prepare.done`.

It is ordered `Before=display-manager.service` so the greeter shows the board's
own name, and it is deliberately not a dependency of `graphical.target`: a
resize or locale failure must not cost the user the desktop.

The half that needs a person is the graphical first-run setup, which runs in the
greeter session as `lightdm` and changes the machine only through the privileged
backend's socket (see [oobe.md](oobe.md)). `jh7110-console-setup.service` is its
counterpart for a board that cannot show it: it owns tty9 for as long as it runs
- `Before=getty@tty9.service` plus `Conflicts=getty@tty9.service` is the "this
unit owns the terminal until it finishes" idiom, and adding `After=` for the
same unit would contradict the `Before=` and make systemd drop one of the jobs.
It is `Type=oneshot` with an hour's timeout rather than none: it is not in the
boot path, so a prompt nobody ever answers must not run for ever, and an hour is
long enough for a person to find a keyboard. It runs `jh7110-prepare` first when
`prepare.done` is missing, so it can complete a board whose preparation never
finished, and it is never enabled - the greeter asks for it when the wizard
cannot run or does not finish, and a person can start it by hand. It is skipped
once `/var/lib/jh7110/oobe.done` exists.

The account it creates is the image's only human account. Root ships locked
(`passwd --lock root`), the greeter lists accounts rather than offering a name
box, and `PermitRootLogin no` in `/etc/ssh/sshd_config.d/90-jh7110.conf` keeps
root off sshd, so the account that uses sudo is the only way in. Creating,
repairing and checking it is one tool, `/usr/libexec/jh7110-account`: the
console invokes the backend locally to share the wizard's account transaction
and lock without relying on a running greeter or socket. The recovery path only
retries a recorded new login that still has its initial locked password field.
Administrators can also use the account tool directly. The password is read
from standard input and handed to `chpasswd` over a pipe - never an argument,
because arguments are visible in `ps`, in the journal and in a shell history.

`jh7110-info` is an installed read-only report; `jh7110-config` and
`jh7110-selftest` are not implemented yet. A report tool reads board identity
from the DT `compatible`/`model`, kernel and firmware metadata, and never infers
Mars from a VisionFive 2 compatible string. It must exit zero on a board that is
missing an attribute, because `jh7110-prepare` runs it under `set -e` to record
the hardware report.

## CI and reproducibility

The [fast build](build.md) caches the pristine Debian base, private Mesa
runtime and universal BSP separately. The BSP cache requires one kernel
image package, one matching headers package, the two DTBs, OpenSBI and
the SPL/FIT pair. Changes to either board's build inputs invalidate the
common BSP. The compiler cache can still reuse unchanged objects. Rootfs
customization and image assembly run every time.

GitHub Actions builds on Ubuntu 24.04 x86_64. On Apple Silicon, the same
Make targets run in a private Debian 13 ARM64 guest. The guest gets the
repository history and the tracked working-tree diff on read-only media.
It returns the verified files on a virtio serial port. The host
checks the manifest and image checksum before exposing the result.

The manifest records the commit, tracked patch digest, selected board,
Debian snapshot, BSP and image timestamps, and artifact hashes. Check
`sources.lock` for upstream revisions. Equal inputs make the kernel, driver
and firmware payloads comparable across runs. Filesystem layout and generated
state can still change the disk image digest.

`scripts/lib/build-timestamps.sh` exports `SOURCE_DATE_EPOCH`,
`KBUILD_BUILD_TIMESTAMP`, `KBUILD_BUILD_USER` and `KBUILD_BUILD_HOST`.
Fast builds and CI take the BSP epoch from the last change to its build
inputs. The ESWIN Wi-Fi makefile normally embeds the clock in its compiler
flags. The Kbuild include supplies the kernel's timestamp only in that
directory. This also lets ccache match the objects across runs.

U-Boot derives its version from the epoch. The pinned binman still uses
the input mtime for the FIT root `/timestamp`. The build adjusts only that
four-byte field in place to preserve offsets into the external image data.

The initrd is the one payload that comes from a tool of the distribution's
rather than from the kernel's own build: `mkinitramfs` normalises the mtimes it
packs - and passes `cpio` the `--reproducible` flag that drops the archive's
inode and device numbers - only when `SOURCE_DATE_EPOCH` is in its own
environment, so `scripts/install-kernel-into-rootfs.sh` names the variable in
the `env -i` line that starts it. The epoch that script pins in its own
environment does not cross that boundary by itself, and an initrd built without
it is a function of the clock of the run - in the file the boot partition holds
twice. Its size and digest are printed where it is generated, because the
artifact digest cannot stand in for them.

The packages need the same value for a different reason: `dpkg-deb` stamps its
`ar` members with the packaging time, and a staged file newer than
`SOURCE_DATE_EPOCH` is archived with that time as well, so
`scripts/build-gpu-package.sh` pins the environment before it creates the
directories, the maintainer scripts and the systemd symlink that go into the
package. Two boards packaging a byte-identical vendor payload otherwise
produced `.deb` files that differed in the archive metadata alone - the same
files, the same sizes, 14 bytes and 11 seconds apart.

The image needs the same treatment at a level the payload builds never reach,
because a partition table and two filesystems carry times and identifiers of
their own. `scripts/build-image.sh` derives all of them from the build target
through `uuid5` over a reserved `.invalid` name, so the disk label, both
partition GUIDs, the FAT volume serial, the ext4 UUID and its directory hash
seed remain stable per target. Both machines use the same partition IDs for
the universal image. Avoid attaching two copies to the same board at boot.
sfdisk
is given named fields rather than positional ones - the fourth positional field
is the boot flag, and every slot sfdisk fills in itself comes out with a GUID
generated for that run - `mkfs.vfat` is called with `--invariant` and the pinned
serial, and `mkfs.ext4` with the UUID and the hash seed, without which the htree
directory checksums, and so the image, would be derived from a random value mkfs
picked.

Between partitioning and the finished image the two filesystems are mounted,
populated and unmounted, and that is where the values a build cannot choose come
from. The kernel stamps the superblock's `s_mtime`, `s_wtime` and `s_lastcheck`
when it releases a filesystem, counts what was written to it, and `ext4_new_inode`
fills every new inode's `i_generation` from `get_random_u32` - a field no
userspace interface exposes. The root filesystem is therefore made without a
journal and one is added after the passes with `tune2fs`: a journaled mount
copies every transaction it commits - inode table blocks and superblocks,
carrying the wall clock of the run - into the journal's ring buffer, and a clean
unmount does not clear that area. `jbd2` writes `s_start = 0` into the journal
superblock and leaves the transactions where they are, which is how forensic
tools recover deleted content from one, and none of the passes below can reach
it. A journal `tune2fs` creates over blocks that were still free has nothing to
replay and holds the zeros the image file was made with.

The passes that run after both devices are unmounted therefore write the
metadata directly. Every directory entry in the FAT partition is stamped with the
epoch in UTC, LFN entries excluded because their `0x0D` byte is a checksum rather
than a time, and both FSInfo free-cluster summaries are recomputed from the FAT
- `mkfs.fat` writes the boot sector and that summary twice, and an image built
before this had updated only the first, so the copy at `BPB_BkBootSec` held the
count from the empty filesystem next to a current one. Every allocated inode gets the epoch in all four of its time fields and
zeros in the four nanosecond halves and in `i_generation`. The superblock's six
time fields and its write counter are written last, `s_wtime` after everything
else, because debugfs restamps that one as it closes a filesystem it has
written; the `tune2fs` call that follows writes the epoch into it too, from
`E2FSPROGS_FAKE_TIME`, so the last writer of the superblock is still the pinned
clock. The mount count is left as the kernel left it, since both builds mount
the root filesystem exactly once.

The filesystem the kernel released is checked once before any of that, with
`e2fsck -fn`. The repair described below answers every question e2fsck asks, so
an error that was in the image before that line would be repaired rather than
reported and the build would publish it; `-n` writes nothing, and it is also
what forces the full check, since a filesystem that is marked clean is otherwise
passed over unread.

Replacing `i_generation` is not a matter between an inode and its own checksum.
The kernel folds the inode number and then the generation into the filesystem's
checksum seed, keeps the result in the inode's `i_csum_seed` (`fs/ext4/inode.c`,
"Precompute checksum seed for inode metadata") and hands it to
`ext4_dirblock_csum`, `ext4_dx_csum` and `ext4_extent_block_csum`: every
directory block, every htree index block and every extent tree block written
while the rootfs was copied in carries a checksum over the generation the pass
replaces. The first version of the pass changed the generation alone, and CI
answered with a directory block on page after page of the rootfs, thirty-four
htree roots and an extent block - every one of them sound in content and failing
only on the checksum. No debugfs command recomputes one, so `e2fsck -f -y` runs
between the inode pass and the pinning of the superblock: after the write,
because the checksums it repairs are the ones that write invalidates, and before
the pinning, because it stamps the times of what it repairs and counts what it
writes into the lifetime counter the loop below zeroes. It restamps the blocks
rather than dropping what they index - a directory that had an htree keeps it -
and a status below 4 is the build's own answer that the filesystem is in
agreement with itself again.

Each of those writes is followed by a read-back that does not trust the tool
that made it, because debugfs prints its complaint about a field it did not
accept on its opening line and then runs the next command, so its status says
nothing about whether the write took - `@1789212458` in front of a nanosecond
field is refused exactly that way, with the value left as it was. The read-backs
parse the superblock at the offsets the on-disk format defines, walk the inode
tables through the group descriptors and require the walk to find as many inodes
in use as the superblock's free-inode count leaves, and check every allocated
inode, every unused one (which has to be empty: a deletion would leave an
`i_dtime` the commit cannot produce), every copy of the superblock in the later
block groups - and the superblock for the journal inode `tune2fs` created, which
is the one thing here that e2fsck would not miss if it were absent. Those
copies are written by mkfs and then by `tune2fs`, which propagates the primary
into them; the kernel never writes them, because `ext4_commit_super` writes the
primary and nothing else. A build that pinned the primary alone would therefore
still ship the clock of the machine that made the image, in a block no tool of
ours reads. That is why `tune2fs` runs where it does, between the writes and the
read-back: before them it would propagate the times the passes replace, and
after them it would propagate unverified.

What the two identical CI runs of one commit are for is the part that cannot be
reproduced on a development host: the order a real kernel allocates inodes and
directory entries at scale, and the files some tool generated on that host while
the rootfs was assembled. That order is in the image, no pass below replaces it,
and it is the reason the digest of the assembled image is not what two builds
are compared on - the free-cluster summaries of the boot partition and every
value pinned above are, and so are the initrd digest and the payload fingerprint
the build prints into its log. That fingerprint is printed for each directory of
the tree as well, so a run whose payload value disagrees with another run's says
in the same log which branch of the tree to look in. The per-directory lines
carry the files and the bytes below them next to the digest, because a value
that moved with both of those unchanged is a file rewritten in place - a cache
whose bytes follow the order a tool walked the directory in - while one that
moved with the size is a file whose content grew. The files the run names
individually carry their mode and owner beside theirs for the same reason: a
value there is taken over the record as well as the content, so without them a
permission that moved and a byte that moved read alike.

Several entries have come off the list of files a build inherits from the host
it ran on. The journal, because a build that never journals the filesystem has
no transactions of its own to leave behind. `/etc/resolv.conf`, which
debootstrap and mmdebstrap alike copy in so that the chroot can reach its
mirror: `scripts/build-rootfs.sh` removes it, because the address it names is
the build host's rather than the image's, it is a different one from run to run,
and on the board it is NetworkManager that writes this file when a connection
comes up. `/var/cache/ldconfig/aux-cache` goes with the other caches: it is
ldconfig's record of the directories it has already scanned, so the copy in the
target describes the tree of the host that unpacked it and not the one being
assembled, and nothing in the image reads it - the loader reads
`/etc/ld.so.cache`, which is written from the library list and is the same
value in both runs. And the check on the wizard runs with
`PYTHONDONTWRITEBYTECODE=1`, so the import that is the check leaves no
`/usr/lib/jh7110/__pycache__/*.pyc` behind: the header of a `.pyc` records the
mtime of the source it was compiled from, which is the checkout's, and the
passes below replace every inode time with the epoch afterwards.

Two of the entries above are an identity rather than a leftover, which is why
the board creates them: `/etc/machine-id` and the SSH host keys, and now
`/etc/nvme/hostnqn` and `/etc/nvme/hostid` beside them. nvme-cli's postinst
generates that pair from a random source when the package is installed, so in an
image they would be the same initiator name on every board written from it, and
a different one between two builds of one commit. `scripts/build-rootfs.sh`
removes both, and `jh7110-prepare` generates each on the board with the
package's own check - only when the file is missing or empty.

The kernel's Debian packages were the one artifact group outside that
guarantee, and the source of that is now closed: `scripts/package/mkdebian`
stamps `debian/changelog` with `date -R`, which ignores `SOURCE_DATE_EPOCH` and
takes the packaging clock, so one commit packaged twice carried two changelogs -
and that line is inside the image, because the changelog ships in it as
`/usr/share/doc/linux-image-*/changelog.Debian.gz`. That one call now runs with
`scripts/lib/pinned-date.sh` first on PATH, which answers this form from the
epoch and every other form from the system clock. Whether the `.deb` files, and
the `.changes`/`.buildinfo` beside them, are byte-identical between two builds is
what the build prints - a digest for each package - and not what this document
claims. The image file is still not a thing to compare: its bytes hold the
kernel's inode and directory-entry allocation decisions rather than only what was
copied into it. What a rebuild is checked against is
what the build prints: the initrd's size and digest where it is generated, the
payload fingerprint before the tree is copied in - with its per-directory values,
which name the branch to look in when two runs disagree - and the U-Boot
payload, which the epoch and the FIT rewrite above make a function of the commit
alone.
Closing the packaging gap needs a fixed clock around `make bindeb-pkg` (a
`date` shim, or libfaketime) and two identical CI runs to prove it, which is why
it is recorded here rather than assumed.

Manual runs use one universal job. Tag releases call this same workflow.
A manual publication requires `publish_release` and a release build. The
manifest and SHA-256 checks determine the precise upload list. Publication
rechecks the downloaded files, source commit, compression policy and both
DTBs before sending any assets to GitHub Releases.

## Required validation gates

Before a board can be marked release-ready:

* static: shell syntax, ShellCheck, YAML parse, lock-file validation, DTB/model separation;
* build: kernel packages, U-Boot/SPL/OpenSBI, DTB, rootfs and GPT image;
* boot: serial boot, Debian login, 8GB RAM, SSH and network;
* display: DRM/KMS, HDMI 1080p60, desktop session;
* graphics: `/dev/dri`, PVR module, EGL/OpenGL ES/Vulkan, no llvmpipe unless explicitly WARNed;
* media: hardware H.264/H.265 decode with decoder identity and CPU budget;
* I/O: USB, SD/eMMC, VF2 NVMe, Mars SKIP for NVMe unless hardware evidence changes;
* audio: HDMI/USB/board path as applicable;
* upgrade: `apt update`, `apt upgrade`, previous-kernel boot entry and rollback;
* safety: no destructive test unless explicitly invoked by a human.

## Phased implementation map

| Phase | Deliverable | Exit evidence |
| ---: | --- | --- |
| 1 | research, lock, architecture | this commit |
| 2 | profiles, source cache, host checks | both profiles parse and refs verify |
| 3 | BSP OpenSBI/U-Boot/kernel packages | one shared kernel and two distinct DTBs |
| 4 | Debian Trixie rootfs | apt-managed headless rootfs |
| 5 | headless VF2/Mars images | UART/SSH/Ethernet/USB/storage |
| 6 | DRM/HDMI/desktop | physical 1080p60 test |
| 7 | GPU/Wayland | PVR/Vulkan/EGL test with license gate |
| 8 | VPU/media | hardware decoder evidence |
| 9 | audio/browser/camera | device-specific tests and WARN policy |
| 10 | diagnostics/selftest | safe capability-aware reports |
| 11 | GitHub Actions | clean x86_64 runner build |
| 12 | release/docs/rollback | signed-off artifacts, manifest, notes |
