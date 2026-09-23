# Home Assistant Core on the JH7110 board

Home Assistant is an **optional** component. The image does not contain it, the
service it runs is disabled by default, and nothing about the desktop, the
first-run setup or the network depends on it. It is installed by one command on
a board that is already running:

```sh
sudo jh7110-ha install
```

The rest of this document is what that command does, why it takes as long as it
does the first time, and how to run a Tuya IR/RF remote and an Apple Home
bridge on top of it.

## What this is, and what it is not

This is **Home Assistant Core** - the Python application, its web interface and
its integrations. It is *not* Home Assistant OS and it is not Supervised:

* there is no **Supervisor** and therefore no **add-on store**. Add-ons are
  Docker containers managed by the Supervisor; this board runs Home Assistant
  directly under systemd instead.
* every integration that needs a helper program has to find it on the board.
  Those are installed as Debian packages, not as add-ons.
* updates are `jh7110-ha install <version>`, not a button in the interface.

Everything Home Assistant Core itself does - the web interface, `configuration.yaml`,
integrations, the recorder database, automations, HomeKit - works the same way
it does anywhere else.

## Before you start

| | |
|---|---|
| Disk | about 3 GiB free under `/opt` and `/var`. The interpreter is ~75 MiB, a release is 200-400 MiB before Home Assistant first runs and a little over 1 GiB after - it installs the 302 MiB frontend into it, and whatever else it compiles, `numpy` among them - and the wheelhouse beside it is another ~120 MiB. A second release for rollback needs room too. |
| Memory | 2 GiB is what Home Assistant asks for; this board has 8 GiB. |
| Network | needed for the install and for any integration that talks to the internet. |
| Time | the first install is the slow one. See below. |

Check the board before you begin:

```sh
jh7110-ha doctor
df -h /
```

What that install spends its time on is **downloading**: the interpreter
arrives already built - 25 MiB - and the rest is Home Assistant's own
dependency tree, which has to come over the network once. Expect several
minutes on a decent link and longer on a slow one. Nothing is compiled unless
it has to be; see below for the one package that is.

Its own dependencies are mostly *not* compiled. Of the C and Rust packages
Home Assistant pulls in - `cryptography`, `pillow`, `orjson`, `bcrypt`,
`pyyaml`, `ciso8601`, `ulid-transform`, `lru-dict`, `fnv-hash-fast` and the
rest - all but one have an riscv64 wheel on one index or the other, and arrive
as wheels rather than being compiled here. Several of them are on no index but
the second one, which publishes riscv64 builds of exactly the versions Home
Assistant pins:

```
https://pypi.riseproject.dev/simple/
```

That is [RISE](https://riseproject.dev/), the RISC-V Software Ecosystem project
under the Linux Foundation. It is a genuine third party in the path between you
and the code that runs your house, so it is worth saying plainly what it is and
is not:

* PyPI stays the primary index and is still what everything is resolved
  against. This second index is only consulted for what PyPI cannot serve.
* **Its files are hosted on github.com, which is a different host from the
  index.** The index pages come from `pypi.riseproject.dev`, on GitHub Pages;
  every download link on them points at a GitHub release, so fetching one of
  these wheels is a download from a host the index does not control. The two
  hosts do not fail together. Measured on one board within the same hour: the
  index answered in 2.3 seconds and the mainland mirror in 4.8, while
  `github.com` refused TCP connections outright for thirty seconds at a time
  and `release-assets.githubusercontent.com` - where those links redirect to -
  still answered. So the index can look perfectly healthy while none of its
  files can be fetched, which is a worse failure than a slow one, because pip
  has candidates it cannot download rather than none at all.

  The installer gives pip a sixty-second deadline and ten retries rather than
  the defaults, which is what gets a merely slow or briefly-stalling link
  through; both are `JH7110_HA_PIP_TIMEOUT` and `JH7110_HA_PIP_RETRIES` in the
  same configuration file. If the files cannot be fetched at all, the installer
  notices, retries **without** the second index, and compiles those packages
  instead. On this release that second attempt fails - see the `orjson` entry
  under troubleshooting - so a blocked `github.com` means a failed install
  rather than a slow one. Whatever route it takes, the message on the terminal
  says which.
* The **version** is still Home Assistant's. Where Home Assistant pins an
  exact version, that is the version that gets installed whichever index it
  comes from. Where it states a *range* rather than a pin, the installer passes
  pip `--prefer-binary`, without which the second index would not help at all
  in that case. pip otherwise takes the highest version it can see and only
  prefers a wheel among the candidates for that one version — so `grpcio`,
  which `hass-nabucasa` asks for as `grpcio<2,>=1.75.1`, matched the second
  index's 1.83.1 wheel and PyPI's 1.84.0 source release, and pip chose to
  compile 1.84.0: hours of C++ on this board, for a version nothing had asked
  for. With the flag the 1.83.1 wheel wins, which is inside the range Home
  Assistant stated. The flag changes which candidate is preferred, never which
  indexes are searched, and never a pin.
* What is not pinned either way is the hash: a wheel is trusted to have been
  built from the source it claims to be built from, which is true of every
  other `pip install` you have ever run and is worth knowing here.
* What is different is that **these are binaries someone else compiled**, and
  you are installing them on a board where you would otherwise have compiled
  them yourself. There is a knob for refusing them:

```sh
sudo sh -c 'umask 022; printf "JH7110_HA_PIP_EXTRA_INDEX=\n" > /etc/jh7110/homeassistant.conf'
```

On this release that knob buys a failed install rather than a slower one, and
it is worth being plain about that. The installer does know how to build these
extensions itself — measured on a Mars it compiled all of them it was given,
cffi in three seconds and cryptography in seven minutes, using the headers and
the Rust toolchain it installs for the purpose — but `orjson`, which
`homeassistant==2026.9.3` depends on directly, needs `rustc` 1.95 to build, and
Debian trixie ships 1.85.1. That is a toolchain wall rather than a missing
package, so without the second index the install stops on orjson and does not
finish. The knob still does what it says and is still how you would watch that
happen; it is not a way to a working install with no third party in the path.

`annotatedyaml` is the exception in the other direction: the one dependency
with no riscv64 wheel on either index, and it is compiled here either way. It
is not what it sounds like — it is a small pure-Python package with an
*optional* Cython extension, whose build falls back to the pure-Python modules
if Cython or the compiler is missing. So it needs a C compiler, not a Rust one.

Everything after the first install is fast. The interpreter and the downloaded
wheels are kept, so an upgrade reuses both and normally only installs Python
files.

## Installing

```sh
sudo jh7110-ha install
```

With no argument, the newest release pip offers for the interpreter is used.
To pin one:

```sh
sudo jh7110-ha install 2026.9.2
```

The command:

1. installs CPython into `/opt/homeassistant/python/` if it is not there yet
2. creates the `homeassistant` system account and `/var/lib/homeassistant`
3. builds a release under `/opt/homeassistant/releases/<version>/`
4. points `/opt/homeassistant/current` at it
5. enables and starts `jh7110-ha.service`

Everything it needs from Debian - `libatomic1`, and the compiler and header
packages if the interpreter has to be built here - is installed with `apt-get`
at that point, and only then. If the board has no package lists yet, which is
how the image ships, they are fetched first: with none, `apt-get install`
answers "Unable to locate package" for every package, however ordinary. That is
one explicit fetch inside a command you typed, not the daily timer coming back:
the image keeps `apt-daily` and `apt-daily-upgrade` disabled on purpose, because
they assume a machine that is always on, always online and has the right time,
and this board is none of those. Fetching by hand is the intended way to update
it, and `jh7110-ha install` is doing that on your behalf. Once the lists are
there they are left alone, so a second install pays for them only if they have
gone stale.

Then open `http://<board-name>:8123/`. The first start takes many minutes, and
the service reports `active` the whole time: Home Assistant installs the
frontend and each integration's requirements before it starts answering, and it
does not call `listen()` on port 8123 until that is done. Watch it with:

```sh
jh7110-ha logs -f
```

If you would rather watch something that moves, `ss -ltn | grep 8123` printing
`LISTEN` is the moment it is up. The troubleshooting section below covers the
first start that does not get there.

### How Python is handled

Home Assistant pins its own floor - the 2026.9 releases require **Python 3.14.2
or newer** - and it moves that floor faster than Debian does. Debian trixie
ships Python 3.13.5, so the interpreter the rest of the system uses is not and
will never be new enough for a current Home Assistant.

Worth knowing before you commit to this: Home Assistant officially supports
**Home Assistant OS and the Supervised or Container installs**, and since
December 2025 it no longer accepts issues about a Core install into a virtual
environment like this one - and riscv64 is not one of the architectures it
supports in any case. This setup is therefore yours to maintain: it is a
straightforward `pip` install of the released package, and everything in Home
Assistant itself works, but a bug that turns out to be about this install
method is a bug you will be diagnosing rather than reporting.

The system interpreter is therefore **left completely alone**. Replacing
`/usr/bin/python3`, changing the `python3` alternative or dropping a newer
Python over Debian's would break `apt`, `dpkg`, the `jh7110-*` tools and part of
the desktop, all of which are written against 3.13.

Instead, CPython 3.14.7 gets a prefix of its own:

```
/opt/homeassistant/python/3.14.7/
```

Nothing is installed over the system's Python to make that happen. The
interpreter is [python-build-standalone](https://github.com/astral-sh/python-build-standalone)'s
riscv64 build, unpacked into that prefix. Its `bin/python3.14` is the name the
installer uses throughout, so no unversioned `python3` is ever created.

That build is **downloaded, not compiled here**. Compiling CPython on a 1.5 GHz
RISC-V core is slow enough that it was worth taking off the default path.

What the download costs in trust terms is worth stating plainly: the tarball is
checked against a **SHA-256 pinned in `/usr/lib/jh7110/homeassistant.sh`**
before anything is unpacked, so the bytes are the bytes - but those bytes are
someone else's compilation of CPython, not a Debian package with a
distribution's signature behind it.

If that is not a trade you want to make, one line turns the download off and the
interpreter is compiled here from the source tarball that
`JH7110_HA_PYTHON_URL`/`JH7110_HA_PYTHON_SHA256` name:

```sh
sudo sh -c 'umask 022; printf "JH7110_HA_PYTHON_PREBUILT_URL=\n" > /etc/jh7110/homeassistant.conf'
```

It is built with `make altinstall`, which is what keeps `/usr/bin/python3` out
of it. The fallback is automatic as well: if the downloaded interpreter unpacks
and then will not start, the installer says which shared library the loader
could not find and builds from source instead of leaving a board with no
interpreter.

### Where everything lives

```
/opt/homeassistant/
├── python/3.14.7/       the interpreter, installed once
├── releases/<version>/  one virtual environment per version
├── current -> releases/<version>
├── wheelhouse/          every wheel, fetched or built, shared by all releases
└── cache/               the interpreter tarball, and the source tree if it was built here

/var/lib/homeassistant/  configuration, database, custom components
```

The split is the point. Releases are root-owned and read-only; the
configuration is owned by the service account and is **never written to by an
install**. `configuration.yaml`, the recorder database, your integrations and
your pairing data all live in `/var/lib/homeassistant` and survive every
upgrade, rollback and removal.

## Configuration

```sh
jh7110-ha config            # print the directory
sudo jh7110-ha config --edit  # edit configuration.yaml
```

Most things are set up in the web interface rather than in the file. The
installer writes a `configuration.yaml` with `default_config:` and a recorder
with a ten-day retention only if the file does not already exist - a re-install
never overwrites it.

The recorder keeps a local SQLite database in the configuration directory.
Deleting `home-assistant_v2.db` costs you history, not setup. The installed
template sets `commit_interval: 30` on the recorder: Home Assistant flushes
state to disk every five seconds by default, which on a board that boots from an
SD card is a write every few seconds for as long as the board is powered, and
thirty is the interval Home Assistant's own documentation suggests for flash
storage. It costs at most half a minute of history if the board loses power.

### Changing how the installer behaves

There is one optional file, `/etc/jh7110/homeassistant.conf`, for changing what
`jh7110-ha install` does on this board - which pip indexes it uses, which
interpreter version it installs, whether that interpreter is downloaded or built
here. It is absent by default and is not created by anything. It holds
`KEY=value` lines and the keys are the `JH7110_HA_*` variables in
`/usr/lib/jh7110/homeassistant.sh`, so:

```sh
sudo sh -c 'umask 022; printf "JH7110_HA_PIP_EXTRA_INDEX=\n" > /etc/jh7110/homeassistant.conf'
```

The `umask` is in there on purpose. Because the installer reads that file **as
root**, it is only read when it is a regular file, owned by root, and not
writable by group or others - so a shell whose umask is `002` would create a
file the installer then refuses. Anything else is refused too, with a message
naming the file, and the defaults are used instead. That check is not
decoration: a file a local user can edit would otherwise be a way to run code
as root by waiting for the next install.

## Tuya IR/RF remotes

The integration to use is **[tuya-local](https://github.com/make-all/tuya-local)**.
It talks to Tuya devices over your LAN instead of through the Tuya cloud, which
is what makes a remote usable without an internet round trip.

```sh
sudo jh7110-ha install-tuya-local
```

With no argument the newest **tag** is used. You can pin one:

```sh
sudo jh7110-ha install-tuya-local 2026.9.1
```

The tag is asked of `git` first, and on this board git answers: a measured
`git ls-remote` returns all 239 tags in about three seconds. It is not the only
way, because the git transport has no retry of its own and this board's link to
GitHub is slow enough, and drops connections often enough, that a fetch which
cannot be retried is worth having an alternative to. If git does not get
through, the same tag is resolved from the GitHub API and the tree fetched from
`codeload` over plain HTTPS - both measured here answering in about a second and
half a minute respectively. Either way what is installed is a tag and the commit
it points at; nothing is fetched from a branch.

It is installed into `/var/lib/homeassistant/custom_components/tuya_local`, not
into a release, so it survives upgrades the same way the rest of the
configuration does. **A tag is always used, never a branch** - two boards
installed a month apart must not run different code under the same recorded
version. `status` shows the installed tag and the first twelve characters of
its commit, so you can tell them apart later:

```sh
jh7110-ha status
```

Then, in the web interface: **Settings → Devices & Services → Add Integration →
Tuya Local**, and enter the device's ID, local key and IP address. Those three
values come from the Tuya IoT platform and are **stored by Home Assistant in
`/var/lib/homeassistant/.storage/`** - they are never written into this
repository, into a template, or onto a command line.

Once the remote is added it appears as a `remote` entity, and the standard
`remote` services are how you learn and send codes.

Learning a code:

```yaml
service: remote.learn_command
target:
  entity_id: remote.living_room
data:
  device: air_conditioner
  command: power
```

Sending one:

```yaml
service: remote.send_command
target:
  entity_id: remote.living_room
data:
  device: air_conditioner
  command: power
```

For an **RF** remote, say so - the two are learned and transmitted differently,
and a code learned as IR will not send as RF:

```yaml
service: remote.learn_command
target:
  entity_id: remote.living_room
data:
  command_type: rf
  device: ceiling_fan
  command: power
```

If your remote has separate IR and RF halves, the `device` is what keeps them
apart; `command_type` is how each one is sent. The `remote` service schema also
takes `timeout` and `hold_secs`, and **tuya-local ignores both** - learning
stops when the remote sends something or after 30 seconds, whichever comes
first, so there is nothing to tune: press the button on the physical remote
within half a minute of starting the service call.

You can also send a bare code you already know:

```yaml
service: remote.send_command
target:
  entity_id: remote.living_room
data:
  command: "raw:..."
```

The exact set of `device` and `command` values a particular remote understands
depends on the device and on the codes you have learned. Home Assistant turns
each learned command into a `button` entity as well, which is what makes them
reachable from Apple Home and from Siri.

## Apple Home, Siri and Shortcuts

Home Assistant bridges its entities to Apple Home through the built-in
**HomeKit Bridge** integration (`homekit`). It is part of Home Assistant Core -
there is nothing extra to install.

In the web interface:

1. **Settings → Devices & Services → Add Integration → HomeKit Bridge**
2. Choose the entity domains to expose. For a Tuya remote, `button` and
   `remote` are the ones that matter; `script` and `scene` are useful for
   grouping several codes into one action.
3. Home Assistant shows a **pairing code**. In the Home app on your iPhone:
   **Add Accessory → More options**, pick the bridge that appeared, and enter
   the code.

After that:

* **Siri** controls whatever the bridge exposes. "Hey Siri, turn on the air
  conditioner" works if the command is exposed as a button or a switch with
  that name.
* **Apple Shortcuts** reaches the same entities through the Home app's actions.
  A shortcut can fire a learned IR code the same way it turns on a light.
* **Automations** in the Home app can trigger those codes by time, by location
  or by another accessory's state.

Things to know:

* The pairing code and the pairing data are generated by Home Assistant and
  stored in `/var/lib/homeassistant/.storage/`. **They are not in this
  repository and must never be copied into one** - they are the credentials for
  controlling your home.
* If the bridge is removed and re-added, the pairing code changes and the
  accessory has to be paired again in the Home app.
* The bridge listens on **port 21063**, not the 51827 that older guides name.
  Its pairing is discovered over mDNS, so the board and the iPhone have to be on
  the same network segment with multicast reaching both - a guest SSID with
  client isolation is the usual reason a bridge never appears in the Home app.
* The service is sandboxed without `PrivateNetwork=yes`, deliberately. That
  option would give the service a network namespace of its own and HomeKit
  would never be discovered.

## The service

```sh
jh7110-ha status          # what is installed and whether it is running
jh7110-ha logs -f         # follow the log
sudo jh7110-ha restart    # start | stop | restart
```

`jh7110-ha.service` runs Home Assistant as the unprivileged `homeassistant`
account with a hardened sandbox: a private `/tmp`, a read-only system, no new
privileges, and write access to exactly two paths - `/var/lib/homeassistant`,
which is everything the administrator owns, and `/opt/homeassistant/releases`,
which is where Home Assistant installs the requirements of an integration the
first time that integration is set up. `/dev` is left alone deliberately - a
Zigbee stick, a serial adapter or a USB IR blaster plugged into the board has to
be visible to the service. The unit also grants `CAP_NET_RAW`, the narrow
capability libpcap needs to capture DHCP packets for network discovery; it does
not grant `CAP_NET_ADMIN`.

That second path is worth knowing about, because it makes the first start of an
integration do network work. Home Assistant runs `uv pip install` into its own
environment for each integration it brings up, and the frontend it installs on
the very first start is 302 MiB. Those installs do not read
`/etc/jh7110/homeassistant.conf` and they do not go through pip: uv takes its
indexes from the environment, so the unit sets `UV_DEFAULT_INDEX` to the same
mirror the installer uses, and `UV_FIND_LINKS` to the installer's wheelhouse so
that nothing compiled here is compiled twice. The troubleshooting section below
covers the two ways that can still fail.

The unit is **disabled when the image is written** and is enabled by
`jh7110-ha install`. It carries a `ConditionPathExists` on
`/opt/homeassistant/current`, so on a board that never installed Home Assistant
it is skipped rather than started into a missing interpreter.

It is also **not a dependency of anything that boots**. It is ordered after the
first-run setup and nothing is ordered after it, so a slow or failing Home
Assistant can never hold up the desktop or the network.

## Upgrading

```sh
sudo jh7110-ha install 2026.10.0
```

An upgrade builds a completely new release directory and only moves the
`current` symlink once it is complete. The installer never changes the release
that is running while it builds the next one, so a build failure leaves the
previous version active. After activation, Home Assistant can add integration
requirements to its own environment; the service account owns each release for
that reason. The wheels the attempt did earn are kept, because those are what
make the next attempt cheaper.

The wheel cache is shared between releases, so the wheels are reused and only
what actually changed is fetched again. In practice an upgrade is minutes: the
interpreter is not touched, and `annotatedyaml` - the one package that is
compiled even on a network where the second index works - is compiled once and
then sits in the wheel cache like any other wheel.

Configuration, the database and custom components are untouched by an upgrade.

## Rolling back

```sh
sudo jh7110-ha rollback           # back to the release that ran before this one
sudo jh7110-ha rollback 2026.9.2  # or to a specific one
jh7110-ha releases                # what is installed, * marks the running one
```

A rollback switches the symlink and restarts the service. It never downloads or
builds anything: a command called "roll back" that silently installed something
new would be the opposite of what it promises.

Rolling back has a cost worth knowing: the recorder database is shared, and a
newer Home Assistant may have migrated its schema. Rolling back to a version
older than the database schema will not start cleanly; the fix is to move
`home-assistant_v2.db` aside, which costs history but not configuration. This
is a general Home Assistant property, not something specific to this board.

## Removing a release

```sh
sudo jh7110-ha remove 2026.9.1
```

This deletes one release directory. It refuses to remove the release that is
running and refuses to remove the last complete release, because either would
leave the service with nothing to start. The wheel cache and your configuration
are not touched.

## Troubleshooting

Start with:

```sh
jh7110-ha doctor
```

It checks the interpreter, the release, the configuration, the service account
and the unit, and it names what is wrong instead of leaving you to guess.

The problems worth knowing about:

**The web interface does not answer.** The service can report `active` for
several minutes before it answers anything, and on a first start that is the
normal shape of it rather than a fault. Home Assistant binds port 8123 early
and only calls `listen()` once the integrations are set up, and before that it
installs their requirements - on a first start that is many minutes, most of it
the 302 MiB frontend. So the thing to watch is `ss -ltn | grep 8123`: printing
nothing early on is expected, and printing `LISTEN` is the moment it is up.

`jh7110-ha logs` shows the startup, and a start that is *stuck* looks different
from one that is slow - the journal names a package or an integration and
repeats it. The two failures a real board hit are the next two entries.

**The service is "enabled" but not running.** Check
`systemctl status jh7110-ha.service`. On a board where the installer never ran,
the unit is skipped by its `ConditionPathExists` and the journal says so
explicitly - that is the intended state, not a fault.

**An integration's requirements cannot be installed.** These installs do not go
through pip and they do not read `/etc/jh7110/homeassistant.conf`: Home
Assistant runs `uv pip install` into its own environment, and uv takes its
indexes from the environment the service was started with. That is what the
`UV_DEFAULT_INDEX` line in the unit is for. The journal shows the failures as
`Unable to install package <name>`, and the ones worth separating are:

- A name that ends in `github.com`. uv found a riscv64 wheel, preferred it, and
  could not fetch it, because the riscv64 index publishes its files on GitHub
  while the index itself is elsewhere. Retries take eighty seconds each. The
  unit deliberately does not point uv at that index for this reason - the whole
  list of packages a real board lost this way were ones the mirror could have
  built from source.
- A name that ends in a compile error. The mirror carries source for these, so
  uv is building them here, which is minutes for `cffi` and much longer for
  `numpy`. A wheel dropped into `/opt/homeassistant/wheelhouse` is picked up
  without any further configuration, and that is the way to avoid the build.

Nothing here needs the unit edited. Both are about where the bytes come from,
and both are fixed by putting them where uv already looks.

**`av` does not build, and the `camera` and `stream` integrations go with it.**
`default_config:` pulls in `stream`, and `stream` requires three packages -
`PyTurboJPEG`, `numpy` and `av`. None of the three has a riscv64 wheel on either
index, so all three are compiled here, and two of them succeed:

- `numpy` builds from source. It is the long one, tens of minutes, and it needs
  nothing this image does not already ship. numpy's build system never asks for
  a Fortran compiler, in any configuration: with a BLAS present it links that,
  and the library it falls back to when there is none is `f2c`-generated C. A
  board that has `libopenblas-dev` installed gets `numpy` linked against
  OpenBLAS; a board that does not gets numpy's own routines, which numpy's build
  options describe as possibly a hundred times slower for linear algebra. That
  is a speed difference, not a reason an install fails.
- `PyTurboJPEG` installs. Its import name is `turbojpeg`, not the distribution
  name, which is worth knowing before concluding from an `import PyTurboJPEG`
  that it is missing.
- `av` fails, and the reason is upstream rather than this board. `av==17.0.1`
  ships its Cython sources as `.py` files paired with `.pxd` files, declares
  `cython>=3.1.0,<4`, and the version that range resolves to - 3.3.0 - rejects
  one of them: `av/container/pyio.py:40:12: 'seek_func' redeclared`, a name that
  is assigned in one branch and then declared with a C type in another. Nothing
  about riscv64 is involved; the same sdist fails the same way anywhere that
  Cython is new enough.

Home Assistant logs the failure, sets up everything else and serves the
interface, and the board ends up without the camera and streaming integrations -
which a Tuya remote and a HomeKit Bridge do not use.

A wheel built anywhere else and dropped into `/opt/homeassistant/wheelhouse` is
picked up with no further configuration, and for `av` that is the way to have
them: the unit points `UV_FIND_LINKS` at that directory, so a wheel that
satisfies the version Home Assistant asked for is preferred over the sdist that
cannot be built.

**An integration cannot find a program it needs.** There is no add-on store
here; install the helper as a Debian package (`sudo apt-get install ...`) and
restart the service.

**The install fails while fetching or building.** `jh7110-ha install` is
re-runnable: run it again and it picks up the interpreter, the wheels that did
download and the ones that were built. The log is on the terminal, and the
caches mean a retry does not start from nothing.

**The interpreter will not start.** This is the one failure with a message worth
reading twice: the installer prints which shared library the loader could not
find - `the loader cannot find: ...` - and then builds CPython from source
instead of leaving the board with nothing. The interpreter needs only glibc's
own libraries and `libatomic`. On this image `libatomic1` is already installed -
`libglib2.0`, `libllvm19` and `libgcc-14-dev` each pull it in - and the installer
asks for it explicitly anyway, before it downloads anything, so that the
dependency does not rest on some other package continuing to want it. If a
message names a library, the fix is that package:
`sudo apt-get install --reinstall libatomic1`, then install again.

**The install fails reaching an index.** Both indexes are plain HTTPS, but they
are not equally far away: the second one's files are on `github.com`, and on a
slow or filtered international link that is the host that gives out. The symptom
is `error: connection-timeout` after a `ReadTimeoutError` and a run of
`ConnectTimeoutError`s, each one pip's default fifteen seconds - which is short
enough that a link that is merely slow ends the install. Raise
`JH7110_HA_PIP_TIMEOUT` and `JH7110_HA_PIP_RETRIES` in the configuration file
first; the mainland PyPI mirror is the index that will not time out. Pointing
both indexes at a mirror you can reach is the other answer. Turning the second
one off entirely is not one on this release - see the next entry for why.

**The install says it built the wheels with and without the second index, and
failed.** That message means pip could not fetch from GitHub either, so it
compiled the packages instead - and then hit something the board's toolchain
cannot build. The log names it. The one that does this on the current release is
`orjson`, whose 3.11.9 declares `rustc 1.95` against trixie's 1.85.1:

```
error: rustc 1.85.1 is not supported by the following packages:
  orjson@3.11.9 requires rustc 1.95
```

There is no way round it on the board as shipped, and nothing to fix: Home
Assistant depends on `orjson` directly, so the second index has to be reachable.
Getting the link to GitHub working is the answer, not turning the index off.

**Out of disk space.** An upgrade needs room for a second release, and a
working release is a little over 1 GiB - measured at 1.1 GiB on a board that had
run once and had compiled `numpy` into it, most of the rest of it the 302 MiB
frontend Home Assistant installs on its first start. `jh7110-ha doctor` warns
before it becomes a problem. Removing an old release with `jh7110-ha remove` is
the way to get the space back.

## What has and has not been verified

This integration is checked by `tests/test-homeassistant.py` on every build:
the unit's contract with the CLI, the preset rule that keeps the service off,
the guard rails on removal and rollback, the arguments the installer passes to
pip, and the library's behaviour in a sandbox - including the interpreter
download, where a checksum that does not match, an archive that is not the
interpreter and a prebuilt that will not run are each tested to end in the
right place rather than in a half-installed prefix. That is what runs in CI.

It has since been run on a real JH7110 board, and the board disagreed with
this document in four places. All four are fixed, and all four are the kind
CI cannot produce, because each one is about what the machine around Home
Assistant does rather than about the code:

- Home Assistant installs an integration's requirements into its own
  environment the first time that integration is set up. That environment was
  owned by root underneath `ProtectSystem=strict`, so every one of those
  installs died with `Read-only file system`, core initialization aborted into
  recovery mode, and the board served nothing while `systemctl status` said
  `active`. `otp` is part of `default_config`, so this was the first start of a
  board with the configuration the installer writes.
- Those installs run `uv pip install`, and uv reads its indexes from the
  environment rather than from pip's configuration, so the installer's mirror
  did not apply to them. With nothing set they went to pypi.org, which this
  board cannot reach in reasonable time: the 302 MiB frontend had not arrived
  after three minutes. The service binds 8123 before that install and listens
  after it, so this failure has the same shape as the one above.
- The riscv64 index the installer depends on is a liability at run time. Its
  files are hosted on github.com, which this board cannot open a connection to,
  so uv found wheels there, preferred them, and then could not fetch them -
  losing `cached-ipaddress`, `cffi` and `numpy` at eighty seconds of retries
  each, while every package the mirror alone carried installed without
  complaint.
- The board could not notice a device that joined its network, and nothing in
  the log said so. `dhcp` is part of `default_config` and watches for the DHCP
  request a device sends when it appears, and every integration that registers
  a MAC prefix there is discovered by it - the official `tuya` integration
  registers eleven. Before it listens it compiles a BPF filter, through scapy,
  which loads libpcap with ctypes when `scapy.libs.winpcapy` is imported and
  raises `Cannot find libpcap.so library` when it cannot. The image ships
  neither libpcap nor tcpdump, so the filter did not compile, the watcher
  logged `Cannot watch for dhcp packets without a functional packet filter`,
  and DHCP discovery was off for everything that uses it. The wheel step now
  installs `libpcap0.8t64` - the t64 suffix because Debian's time_t transition
  renamed the package and `libpcap0.8` is in no trixie index - and the same
  call that raised on the board compiles the filter. The journal line is the
  controlled half of that: one occurrence in the start before the package was
  installed, none at all in the start after it, past the point in the boot
  where the first one appeared. It is not what
  tuya-local uses: that one is set up by entering a device's ID, local key and
  address, and its manifest registers no DHCP matcher at all.

With those fixed the board comes up and stays up: the service reaches `active`
and `enabled`, 8123 listens thirty seconds after a restart, `/manifest.json` and
`/api/onboarding` both answer, and the onboarding flow is where a board with no
configuration should be - four steps, none of them done.

The journal is not empty on that run. Its largest group of `ERROR` lines is
one failure repeated: `av` is retried three times at about twenty-five seconds
an attempt before `default_config` gives up on `stream`, which is fifty
seconds of the four and a half minutes between that start and its last log
line. Beyond that, and beside the DHCP line the fourth item above accounts
for, the entries are these - and one of them is the board describing this
unit's own choice:

- `habluetooth` can log a `PermissionError` asking for `NET_ADMIN` and
  `NET_RAW`; this unit grants only `CAP_NET_RAW`, which DHCP packet discovery
  needs, and does not grant `CAP_NET_ADMIN`. Bluetooth adapter recovery may
  therefore be unavailable. Neither a Tuya remote nor a HomeKit Bridge needs
  that recovery.
- `aiohttp_fast_zlib` reports that `zlib_ng` and `isal` are not installed and
  compression falls back to zlib. Both are optional accelerators Home Assistant
  does not require, and neither has a riscv64 wheel.
- `pyroute2` reports `/proc/net/psched` missing, twice, and the traffic-control
  subsystem limited. This image's kernel does not provide it.
- The recorder reports that it could not validate a clean shutdown of its SQLite
  database, on the start that followed a restart issued while the board was
  compiling at full load. The database is present and written to afterwards.
- `tuya_local` is reported as an untrusted custom integration, which is what a
  custom component is.

The one limit the board established is `av`, which does not build here and takes
`camera` and `stream` with it; the troubleshooting section above has the details
and the way around it. That `numpy` does build - tens of minutes of compiling,
against what the image already ships - is measured, not assumed.

Of the unit's own settings, `UV_FIND_LINKS` is now verified rather than argued:
with a wheel that exists on no index placed in `/opt/homeassistant/wheelhouse`,
an install run with the service's environment resolves it from that directory,
and the same install with the variable removed reports that the package was not
found in any registry.

What is still unverified on hardware is the two integrations themselves:
HomeKit Bridge and tuya-local have not been set up and paired, so the pairing
flow and a real Tuya device are untested.

The half of HomeKit that does not need a configured bridge has since been
measured, because a bridge is found over mDNS and Home Assistant advertises
through the same zeroconf stack. A query sent from another machine on the
network is answered, and the answer is a complete record chain rather than a
partial one: a PTR for `_home-assistant._tcp.local` naming an instance, an SRV
giving that instance port 8123, and the A record for the hostname in that SRV
resolving to the board's address. That last record is the one that decides
whether pairing can happen - a controller that finds a service and cannot
resolve the host it names has found nothing, and it fails as an accessory that
never appears. `_hap._tcp` is absent, which is the correct state for a bridge
that has not been configured. This image installs no mDNS daemon, so
`jh7110-mars.local` answers nothing; the socket on UDP 5353 belongs to the Home
Assistant process, and its own advertisement is what replies.

The install that succeeded did so with the riscv64 index disabled and a
pre-populated wheelhouse, because the index was unreachable from the board at
the time, so a bare board walking to a running service over that index alone is
still not something a board has done.

The interpreter download is the one part of that which has been checked off the
board, since it is a plain HTTPS file: the published riscv64 build's SHA-256
matches the pin, it unpacks to the layout the installer expects, everything Home
Assistant imports from C (`ssl`, `sqlite3`, `hashlib`, `ctypes`, `lzma`, `bz2`,
`multiprocessing`, `socket`) is linked into the interpreter rather than left as a
separate file, and the shared libraries it needs are glibc's own plus
`libatomic` - which this image already has.
