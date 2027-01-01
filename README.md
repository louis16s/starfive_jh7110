# jh7110-desktop

面向 StarFive JH7110 的 Debian riscv64 桌面镜像工程，当前支持：

- StarFive VisionFive 2 8GB：visionfive2
- Milk-V Mars 8GB：mars

两块板共用 Debian Trixie riscv64 rootfs、软件包清单和构建流程，但分别使用自己的 DTB、U-Boot/启动配置、存储布局和板级参数。Mars 不会复用 VisionFive 2 的 DTB。

## 快速开始

Linux 请先按[构建说明](docs/build.md)安装依赖。Apple 芯片的 Mac 安装好 Xcode 命令行工具后，运行 `brew install qemu cdrtools`。两种主机使用相同的命令，板型可选 `mars` 或 `visionfive2`。

| 目的 | 命令 | 输出 |
| --- | --- | --- |
| 查看首次设置和板卡菜单 | `make BOARD=mars preview` | 三种屏幕尺寸的 PNG，无需内核和 root 权限 |
| 本地写卡 | `make BOARD=mars fast IMAGE_FORMAT=raw` | 校验过的 `.img` 和 SHA-256，省去压缩 |
| 打包分享 | `make BOARD=mars fast` | `.img.xz` 和 SHA-256 |
| 依次构建两块板 | `./build.sh all fast` | 两套板级产物，复用同一份 Debian 基础系统 |

只改界面时先用 `preview`，打开 `build/previews/<board>/` 即可看图。首次生成镜像需要下载锁定的 Debian 软件包并编译内核。Linux 保留 `cache/` 和 `sources/` 即可复用缓存。

在 Mac 上，构建脚本会自动准备一台 Debian 13 虚拟机，编译缓存保存在 `cache/macos-arm64-v1/`。无需在 Mac 上执行 sudo 或配置 SSH。使用本地 HTTP 代理时，可以运行 `JH7110_PROXY_PORT=10808 make BOARD=mars fast IMAGE_FORMAT=raw`。设为 `0` 可关闭代理。构建会包括已跟踪文件的本地修改。首次加入的新文件请先执行 `git add -N -- 文件路径`。

GitHub Actions 的 **Build JH7110 Desktop** 支持勾选 `preview_only`，仅运行预检并上传 `jh7110-setup-previews`，不生成镜像。生成镜像时默认勾选 `fast_build`。仅调整桌面、登录界面或运行时软件源后，缓存命中即可跳过 Debian 引导安装和内核、OpenSBI、U-Boot 编译。每次都会重新配置板型、安装驱动、检查登录所需组件并生成镜像。标签发布和 `publish_release` 始终走完整构建。

本地每次输出到新的 `build/fast-*/<board>/`，镜像和 SHA-256 位于 `image/`。镜像使用 XFCE、LightDM、Firefox ESR 中文版、Fcitx 5 拼音、PipeWire、NetworkManager 和 PowerVR 运行库。HDMI 热插拔、GPU 加速、媒体编解码和实体外设仍需在两块板上分别验收。

历史上 build-36 的根文件系统 `/lib` 链接被内核包解包破坏，缺少运行时 ELF 加载器，
那个镜像不能作为可启动版本使用；修复过程见 [启动排查](docs/boot-regression.md)。
现在的构建在解包内核包时就会拒绝损坏的 merged-usr 根目录，组装 ext4 之后还会再检查
三个兼容链接和 ELF 加载器。

串口登录曾经有同样的缺口：`/bin/login` 属于 Debian 的 `login` 包，而清单没有点名
它，于是镜像里的 agetty 起来后没有程序接管终端——串口打印完内核日志就不再出现提示。
现在 `rootfs/packages/base.list` 显式包含 `login`，rootfs 构建在 chroot 里断言
`/bin/login`、`/etc/pam.d/login`、agetty、`serial-getty@ttyS0.service` 和已 enable
的 `ssh.service`。CI 在组装镜像前还会运行
`scripts/verify-rootfs-login.sh`。

## 默认账户与开机密码

镜像不写入任何固定密码，也不预置可登录的账户：构建时 `passwd --lock root` 把
root 锁死，首次启动由用户创建一个普通账户，桌面就以这个账户运行。

首次启动会在 HDMI 上显示中文图形设置向导（GTK3，不是文本控制台），走完
「欢迎 → 网络 → 设备名称 → 账户 → 地区 → SSH → 更新 → 硬件 → 确认 → 完成」
之后才切换到真正的登录界面；每一页显示什么、默认值是什么，见下文的
「首次启动设置界面」。密码只从输入框经 Unix socket 交给 root 后端，再由管道
送给 `chpasswd`，不会出现在命令行参数、日志、临时文件或镜像文件中。

账户为：

~~~text
用户名：由用户在向导里设置（输入框提示 jh7110）
密码：首次启动时由用户设置，不少于 8 个字符
权限：sudo（sudo/video/render/audio/netdev/plugdev/bluetooth/dialout）
~~~

root 保持 locked：它不能从 LightDM 登录（greeter 只列可登录账户，手动输入用户名
已关闭），也不能通过 SSH 登录（`/etc/ssh/sshd_config.d/90-jh7110.conf` 中
`PermitRootLogin no`）。需要在串口或恢复 shell 里用 root 时，再按需
`sudo passwd root` 解锁。桌面仍默认中文、Asia/Shanghai（UTC+8）。

SSH 默认开启：镜像里 `ssh.service` 已经 enable，第一次启动用 `ssh-keygen -A`
生成这台板子自己的 host key，之后用向导里设置的账户名和密码直接登录。串口
（ttyS0，115200）也是登录口：内核命令行带 `console=ttyS0,115200`，systemd 据此
生成 `serial-getty@ttyS0.service`，最后由 Debian `login` 包提供的 `/bin/login`
接管终端。

首次启动分成两半：机器自己能做的部分由 `jh7110-prepare.service` 在无终端条件下
完成（板型 hostname 与 `/etc/hosts`、时区、locale、machine-id、SSH host key、
rootfs 扩容、硬件报告），它最多运行 5 分钟，失败也不会阻塞 LightDM；需要人的部分
由 greeter 会话里的图形向导 `jh7110-oobe` 完成。向导以 `lightdm` 账户运行，
**不是 root**，改机器的事全部通过 `/run/jh7110/oobe.sock` 交给
`jh7110-oobe-backend`（root），后端只有一张固定的方法表，没有「执行任意命令」
这一类。完整路径见 [首次启动](docs/first-boot.md)，向导设计见 [设置向导](docs/oobe.md)。

图形界面跑不起来（没有 GTK、没有显示器、只有串口）时，退到控制台恢复路径：

~~~sh
sudo systemctl start jh7110-console-setup     # 切到 tty9
sudo jh7110-console-setup                     # 就在当前终端（串口）
~~~

它**不启用**，也不在启动路径里，所以不会拖慢任何东西。

账户的创建、修复和校验只有一份实现，向导、控制台恢复和人工恢复都用它：

~~~sh
# 校验一个用户名是否可以接受（不写系统）
/usr/libexec/jh7110-account validate alice
# 创建或修复账户，密码从标准输入读入
printf '%s\n' "$password" | sudo /usr/libexec/jh7110-account create alice
# 检查账户是否真的可用（存在、家目录归属、登录 shell、sudo）
sudo /usr/libexec/jh7110-account check alice
~~~

想让向导下次登录重新跑一遍（已存在的账户会被修复，不会被删除）：

~~~sh
sudo jh7110-oobe --reset
~~~

重新执行机器初始化（hostname、时区、locale、扩容等，全部幂等）：

~~~sh
sudo rm -f /var/lib/jh7110/prepare.done
sudo jh7110-prepare
~~~

不要在公开环境中复用简单密码；桌面账户用 sudo 提权，SSH 登录后如需 root 请用
`sudo`，不要解锁 root 的 SSH 登录。

## 首次启动设置界面

第一次开机进入中文图形向导。顶部显示板卡名称、当前步骤和进度。按回车键可以在输入框之间切换或继续，完成后选择「前往登录」进入 LightDM。

| 页面 | 界面内容 | 默认值 |
| --- | --- | --- |
| 欢迎 | 显示板卡名称并连接设置服务，连接失败可重试 | 简体中文、北京时间、拼音输入法 |
| 网络 | 接入网线后自动通过 DHCP 获取并显示 IP 地址，也可选无线网络并输入密码 | 可跳过，支持离线设置 |
| 设备名称 | 一个名称输入框，同步更新 `/etc/hosts`；只接受字母、数字和连字符 | `jh7110-mars` / `jh7110-vf2` |
| 账户 | 左侧设置用户名和可选显示名，右侧输入并确认密码。回车可切换输入框，离开页面时自动隐藏密码 | 密码至少 8 个字符，两次输入须一致 |
| 地区 | 语言和区域、时区、键盘布局三个下拉框，后两个可以直接输入 | `zh_CN.UTF-8`、`Asia/Shanghai`、键盘 `us` |
| SSH | 一个开关，附一句「root 登录始终被拒绝」 | **开启** |
| 更新 | 只显示 `sudo apt update && sudo apt full-upgrade` 这句话，向导不会在设置过程中升级 | 永远不是阻塞项 |
| 硬件 | 显示/GPU/内存/存储/网络/USB/音频/固件的检测结果和徽标，带「重新检测」按钮 | 结果只写本机 `/var/lib/jh7110/hardware.json` |
| 确认 | 汇总设备名称、用户名、显示名称、语言、时区、键盘、SSH、网络；密码不在这里显示 | 按钮此时写着「开始设置」 |
| 完成 | 应用配置，启用 SSH 且已联网时显示局域网登录命令 | 成功后可「前往登录」，失败可「重试」 |

默认值一览，全部来自板级参数，界面上都可以改：

~~~text
设备名称   jh7110-mars / jh7110-vf2
用户名     jh7110（只是建议值，镜像里没有这个账户）
密码       由用户设置，至少 8 个字符
语言       zh_CN.UTF-8（en_US.UTF-8 同时保留）
时区       Asia/Shanghai（UTC+08:00）
键盘       us
SSH        开启，root 登录始终拒绝
~~~

「地区」页的三项都只从这个系统实际具备的值里选。界面语言是镜像生成的 locale
（`/etc/jh7110/board.conf` 的 `SUPPORTED_LOCALES`，默认 `zh_CN.UTF-8` 和
`en_US.UTF-8`；要加别的语言，在板级 profile 里把它加进这个变量），后端在最后一步
也会拒绝一个没有生成的 locale——`LANG` 指向不存在的 locale 不会得到那个语言的桌面，
只会得到 C locale。时区和键盘布局的候选来自这台机器上实际存在的
`/usr/share/zoneinfo` 和 `/usr/share/X11/xkb/symbols`，后两个下拉框里没列出的值
也输得进去。

密码按**字符**而不是字节计算长度，三个汉字算三个字符；它只从输入框走到后端，
完成后输入框立刻清空。输入框默认隐藏密码，也可点击「显示密码」检查输入。
用户名默认填入板级建议值。显示名称留空时，向导自动使用最终选定的用户名。

没有显示器、没有 GTK、只有串口时走控制台设置（whiptail 界面，提示是英文的）：
默认账户名同样取自板级 `DEFAULT_USER`，设备名默认值取自板级 `DEFAULT_HOSTNAME`，
它会先补跑一次机器准备（`jh7110-prepare`），再依次问账户名、两遍密码和设备名，
最后同样写完成标记。它和图形向导共用同一份账户实现和同一份校验规则。

## 键盘和鼠标

有线 USB 键盘和鼠标已纳入支持范围：

- 内核启用 USB HID、通用 HID 和 input 子系统
- rootfs 包含 udev、usbutils 和 xserver-xorg-input-libinput
- XFCE/X11 使用 libinput
- Weston/Wayland 使用 compositor 的 libinput 输入后端
- USB 无线键鼠接收器通常可直接工作
- Bluetooth 键盘鼠标可通过 bluez、blueman 配对

接线建议：优先连接板载 USB Host 口；如果使用 USB 3 Hub，需要保证 Hub 有足够供电。当前软件配置已具备支持，但键盘、鼠标、USB Hub 的实际兼容性仍需在两块板上分别实测。

## 已预装的基础软件

### 系统与网络

systemd、systemd-timesyncd、NetworkManager、SSH server、sudo、udev、D-Bus、polkit、journald、nftables、WireGuard、Podman、zram。

### Python 与开发工具

~~~text
python3 python3-pip python3-venv
gcc g++ make build-essential
git cmake ninja-build pkg-config
gdb strace tmux vim nano curl wget rsync
htop btop
~~~

### 桌面与浏览器

~~~text
XFCE LightDM Thunar Mousepad file-roller
Firefox ESR firefox-esr-l10n-zh-cn fcitx5 fcitx5-pinyin
network-manager-gnome blueman pavucontrol
gnome-disk-utility xfce4-terminal xfce4-power-manager xfce4-screensaver
~~~

### 音频与媒体

预装 PipeWire、WirePlumber、PulseAudio 和 ALSA 兼容层、蓝牙音频支持和 mpv。按需安装办公套件、第二套播放器或完整 XFCE 插件集。

~~~sh
sudo apt update
sudo apt install libreoffice libreoffice-l10n-zh-cn
sudo apt install vlc xfce4-goodies
~~~

### 硬件工具

i2c-tools、GPIO/gpiod 工具、minicom、screen、picocom、ethtool、iproute2、usbutils、pciutils、mmc-utils、nvme-cli、lm-sensors、smartmontools。

### Chromium

Chromium 当前没有预装。Debian Trixie riscv64 没有可直接使用的官方 Chromium 包，因此项目不会安装来源不明的预编译 deb 或 so。Firefox ESR 是当前默认浏览器；Chromium 作为后续可选集成项，并会单独记录来源和兼容性。

## 中文环境和时区

- 默认 locale：zh_CN.UTF-8
- 保留 locale：en_US.UTF-8
- 默认时区：Asia/Shanghai
- UTC 偏移：UTC+08:00
- 默认 hostname：jh7110-vf2 或 jh7110-mars
- 默认键盘布局：us（向导「地区」页可以改成任意 xkb 布局）

`jh7110-prepare.service` 会初始化 machine-id、SSH host key、locale、板型 hostname，并尝试扩展 rootfs，写完后放下 `/var/lib/jh7110/prepare.done` 自动跳过自身；创建桌面账户的图形向导 `jh7110-oobe` 写 `/var/lib/jh7110/oobe.done`（该文件是最后一步写的，写入是原子的，掉电不会写出半成品）。

## 软件源和大陆网络适配

构建时从 `sources.lock` 指定的 Debian 快照安装软件。板上默认使用 APT 的 `mirror+file`，每个源按优先级重试，保留 Debian 签名验证。

| 用途 | 首选 | 备用 |
| --- | --- | --- |
| Debian 主仓与常规更新 | 清华 TUNA | deb.debian.org |
| 安全更新 | security.debian.org | 清华 TUNA |
| 时间同步 | ntp.aliyun.com | cn.pool.ntp.org |

以下是独立命令。`status` 只检查配置和连通性，切换后运行 `sudo apt update`。

~~~sh
jh7110-mirror status
sudo jh7110-mirror auto       # 恢复自动回退
sudo jh7110-mirror mainland   # 两个仓库均使用清华
sudo jh7110-mirror official   # 两个仓库均使用 Debian 官方源
~~~

Python 虚拟环境里的 pip 默认读取 `/etc/pip.conf` 中的清华 PyPI 镜像。临时切回官方源可用 `python -m pip install -i https://pypi.org/simple 包名`。系统 Python 由 APT 维护。

系统默认简体中文、上海时区、美国英语键盘和 Fcitx 5 拼音，保留英文界面。按 **Ctrl + 空格** 切换中英文。网线接入后自动获取地址。创建账户后，若启用了 SSH 且已获取局域网 IPv4 地址，完成页会显示登录命令。

`/etc/dpkg/dpkg.cfg.d/60-jh7110-languages` 只过滤其他语言的 gettext 翻译文件。需要新增语言时，先调整该文件，再生成相应 locale 并重新安装需要翻译的软件包。

## 下载与校验

从 GitHub Actions 的成功运行中下载对应 Artifact，解压后校验：

~~~sh
unzip jh7110-desktop-mars-release.zip
cd image
sha256sum -c jh7110-desktop-mars-8g.img.xz.sha256
~~~

快速构建使用多线程 XZ 级别 1。完整构建和正式发布使用单线程 XZ 级别 9e，压缩耗时更长，解压后的镜像大小相同。每块板的镜像、校验文件、内核包、U-Boot 和 DTB 打包在同一个 Artifact 中。

VisionFive 2 使用 jh7110-desktop-vf2-8g.img.xz，Mars 使用 jh7110-desktop-mars-8g.img.xz。不要把 VisionFive 2 镜像刷到 Mars，也不要把 Mars 镜像刷到 VisionFive 2。

## 烧录到 TF 卡

烧录会清空目标设备。先确认设备号，绝对不要凭磁盘名称猜测：

~~~sh
diskutil list                 # macOS
lsblk -o NAME,SIZE,MODEL      # Linux
~~~

macOS 示例，假设目标盘已经确认是 /dev/disk4：

~~~sh
diskutil unmountDisk /dev/disk4
unzip -p jh7110-desktop-mars-release.zip image/jh7110-desktop-mars-8g.img.xz \
  | xz -dc \
  | sudo dd of=/dev/rdisk4 bs=4m
sync
diskutil eject /dev/disk4
~~~

Linux 示例，假设目标盘已经确认是 /dev/sdX：

~~~sh
unzip -p jh7110-desktop-mars-release.zip image/jh7110-desktop-mars-8g.img.xz \
  | xz -dc \
  | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
sync
~~~

镜像采用 GPT，包含 FAT32 启动分区和 ext4 根分区。当前镜像大小下限为 3.5 GiB，增加软件后会自动留出空间。首次启动时 `jh7110-prepare.service` 使用 growpart 和 resize2fs 将根分区及 ext4 文件系统扩展到目标 TF 卡的最大可用空间。完成后可用以下命令检查扩容和准备状态。

~~~sh
lsblk
df -h /
systemctl status jh7110-prepare.service
cat /var/lib/jh7110/hardware-report.txt
~~~

## 启动和桌面

U-Boot、OpenSBI 和板级启动介质配置必须按板型区分。当前配置使用：

- VisionFive 2：jh7110-starfive-visionfive-2-v1.3b.dtb
- Mars：jh7110-milkv-mars.dtb
- 启动方式：OpenSBI + U-Boot + extlinux.conf
- /boot：内核、initrd、DTB 和 extlinux 配置

如果 Mars 的 SPI-NOR 已经写入正确的 Mars SPL/FIT，且 U-Boot 环境保存为从
`mmc 1:1` 读取 `/extlinux/extlinux.conf`，以后只更新 TF/eMMC 镜像通常不需要
再次刷 U-Boot。只有 SPI-NOR 损坏、环境被清空、启动协议或分区布局改变，或明确
要升级 bootloader 时，才需要按板型重新刷写对应的 SPL 与 FIT payload。

启动介质、SPI-NOR 写入、UART 接线和板级差异请参阅
[构建与启动文档](docs/build.md)、[架构说明](docs/architecture.md)、
[研究记录](docs/research.md) 和 [图形说明](docs/graphics.md)。Mars 的 SPI-NOR
必须使用成对的 SPL 与 FIT payload：SPL 写入 `0x0`，`u-boot.itb` 写入
`0x100000`；不要把同目录的 `u-boot.img` 当作第二阶段 payload。刷写前先通过
串口确认板型和 U-Boot 环境，不要把 VisionFive 2 的 bootloader 或 DTB 写入 Mars。

## HDMI、GPU 和 VPU 状态

内核构建会检查 DRM、StarFive display controller、Inno HDMI 和 IMG/PVR 内核选项，Mars 还会单独生成和检查 Mars desktop DTB。构建同时固化几项桌面必需的内核配置并逐项断言：`CMA_SIZE_MBYTES=512`（一个 1080p XRGB8888 帧缓冲约占 7.91 MiB，内核默认的 16 MiB 刚够双缓冲，显示、GPU 和视频还需要额外空间）、`CONFIG_HZ=250`、`CPU_FREQ_DEFAULT_GOV_SCHEDUTIL`，以及 `SECCOMP`/`SECCOMP_FILTER`。生成的 DTB 还要通过断言：必须存在不少于 256 MiB 的 `linux,cma` 默认池。

本次更新将 sources.lock 固定的 StarFive PVR DDK 1.19.6345021 制作为
`jh7110-pvr-rogue` Debian 包，包含 IMG BXE-4-32 firmware、PVR userspace 和
Vulkan/OpenCL ICD（官方归档里的 `rc.pvr` 不安装，它加载的是已废弃的
`drm_starfive`，实际入口是 `jh7110-pvr.service`）。项目所有者已确认这些 GPU 包获得许可，
构建时仍会验证官方归档 SHA256，并在包内保留来源和授权记录。CI 能验证
打包和安装，不能替代 VF2/Mars 实板上的 GPU ABI、HDMI 热插拔和显示器验收。

登录后可运行：

~~~sh
jh7110-info
jh7110-test-graphics
systemctl status jh7110-pvr.service
drm_info
vulkaninfo
eglinfo
glmark2            # glmark2-x11 包提供的 X11 命令
jh7110-gpu vulkan
jh7110-gpu opencl
~~~

两板镜像均预装 `jh7110-pvr-mesa`。LightDM 默认探测 PowerVR，通过 GBM 显示缓冲绘制、像素回读和 Xorg 日志检查后启用 glamor。探测失败、启动超时或 Xorg 未确认加速时，自动回到软件显示。用 `jh7110-info` 查看状态，`jh7110-gpu egl` 测试离屏渲染。普通 GLX 应用仍使用系统 Mesa。详见[实板验收与关闭加速](docs/graphics.md)。

## 构建

代码回归测试可单独运行 `make test`，不需要交叉编译器、QEMU 或镜像制作工具。`make check` 在回归测试之外，还检查板级配置、构建主机工具和锁定的源码记录。

以下完整构建和检查命令在 Linux 上运行，推荐 Ubuntu 24.04 x86_64。需要 mmdebstrap、QEMU riscv64 用户态、riscv64 交叉编译器、dtc、dpkg-deb 和常用构建工具。

~~~sh
./build.sh visionfive2 check
./build.sh mars check
make BOARD=visionfive2 fast
make BOARD=mars fast
~~~

源码版本固定在 sources.lock，不得使用 floating branch 或未锁定的 HEAD。
GitHub Actions 支持 workflow_dispatch，可选择 visionfive2、mars 或 all，
并上传镜像、内核 deb、GPU deb、SHA256、manifest 和构建信息。单独构建
GPU 包可执行 `make BOARD=mars gpu-package`。

## 诊断和测试

当前可用的系统工具（`jh7110-config` 与 `jh7110-selftest` 尚未发布）：

~~~sh
jh7110-info            # 板型、内存与 CMA、CPU 调频、内核项、DRM/HDMI、GPU、温度
jh7110-test-graphics   # 桌面会话内的 DRM/HDMI/Vulkan/OpenGL 验收
jh7110-diagnostics     # 脱敏诊断包，可以直接附在问题报告里
jh7110-welcome         # 桌面里的板卡说明（应用菜单 → JH7110 板卡信息）
~~~

`jh7110-diagnostics` 只读，产出一个 tar.gz：每个文件都经过过滤而不是原样复制，
`psk`、`password`、`secret`、`token`、`authorization` 这些键的值替换成
`REDACTED`；私钥和 `authorized_keys` 整份不收，并在包内的 README 中列出被略过的
文件，收件人能分清「没有问题」和「没有读」。

`jh7110-info` 是只读报告，缺失属性一律打印 unknown 或 SKIP，因为首次启动
服务在 `set -e` 下用它记录硬件报告，诊断工具不能让启动失败。硬件不存在的
能力显示为 SKIP。默认图形测试要求连接 HDMI 并识别可用的 PowerVR Vulkan 设备。串口或 SSH 环境可运行 `jh7110-test-graphics --headless`，略过显示器和图形会话检查。软件 GLX/EGL 会发出警告，不能作为硬件加速通过的证据。

## 目录和文档

- docs/first-boot.md：从通电到桌面，每一步和各步失败时的行为
- docs/oobe.md：图形设置向导、权限模型和 tty9 恢复路径
- docs/troubleshooting.md：按现象排查
- docs/research.md：官方来源、版本、许可证和风险
- docs/architecture.md：构建图和板级分离原则
- docs/build.md：本地构建和 CI
- docs/graphics.md：HDMI/DRM/GPU 当前状态
- docs/boot-regression.md：启动链回归记录
- docs/licenses.md：GPU 等二进制组件的来源、哈希和授权记录
- docs/homeassistant.md：可选安装的 Home Assistant Core、Tuya 红外/射频遥控和 HomeKit
- sources.lock：源码 commit/tag 锁定
- configs/hardware-matrix.yaml：板级能力矩阵

## 已知限制

1. 桌面账户必须在首次启动时创建。正常路径是 HDMI 上的图形向导；没有可用图形界面时，串口或 tty9 上用 `jh7110-console-setup` 做同样的最小设置，详见 [首次启动](docs/first-boot.md)。启动异常见 [HDMI 启动排查](docs/boot-regression.md)。
2. PVR 包已纳入构建，但 HDMI、Wayland、Vulkan、VPU、音频和 USB 键鼠仍需真实硬件验收。
3. Mars 的 NVMe 默认按能力矩阵报告为 SKIP，不能套用 VisionFive 2 的 NVMe 结论。
4. Chromium 暂未提供官方 riscv64 Trixie 安装包。

## 许可证

本工程脚本、配置和文档按仓库中的 LICENSE 发布。Linux、U-Boot、OpenSBI、Debian、Mesa、PVR 和 VPU 组件分别遵循各自上游或厂商许可证。PVR
再分发授权由项目所有者确认，并在生成包的 SOURCE 文件中留痕；其他
vendor GPU/VPU 二进制仍须单独核查许可证。
