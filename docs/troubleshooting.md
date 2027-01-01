# 排查

按现象找。每条给出先看什么、再看什么，以及哪些操作**不要**做。
设置向导本身的设计见 [oobe.md](oobe.md)，开机顺序见 [first-boot.md](first-boot.md)。

## 通用镜像启动后板型不对或没有 HDMI 输出

串口连接使用 115200 波特率。检查 U-Boot 输出的 `Retrieving file:` 行，确认读到了与实物相符的 DTB。固件读取不到 EEPROM、保留旧的 `fdtfile` 或加载自身的控制设备树，都可能让系统使用错误的设备树。启动菜单默认等待 3 秒，输入 `2` 选 VisionFive 2 v1.3B，输入 `3` 选 Mars。无交互菜单时可以在 FAT 分区的 `/extlinux/extlinux.conf` 中修改 `DEFAULT`，详见[选板说明](build.md#spi-and-device-tree-selection)。

在 U-Boot 命令行运行 `printenv fdtfile fdt_addr_r pxe_label_override`。已设置的 `pxe_label_override` 可以覆盖菜单的 `DEFAULT`。缺少 `fdt_addr_r` 时，固件可能跳过外部设备树。手选的 DTB 读取失败后，还可能改试其他启动项。请核对最后一次成功加载的路径，再用以下命令查看已加载设备树、识别服务和首次设置读取的板型。

~~~sh
tr '\0' '\n' < /sys/firmware/devicetree/base/compatible
journalctl -b -u jh7110-board.service
cat /etc/jh7110/board.conf
~~~

## 先做这两件事

只要能进系统（包括串口），先收集信息：

~~~sh
jh7110-info            # 硬件：显示、GPU、内存、热区、根文件系统
jh7110-diagnostics     # 脱敏诊断包，可以附在问题报告里
~~~

`jh7110-diagnostics` 会把每个文件过一遍过滤：`psk`、`password`、`secret`、
`token`、`authorization` 这些键的**值**替换成 `REDACTED`，私钥和
`authorized_keys` 整份不收，并在包里的 `README` 中列出被略过的文件。
它只读，不改动系统。

如果连系统都进不去，用串口。串口在任何情况下都保持可用，本工程不会为了
界面好看而关掉它。

## 开机后停在标志画面 / 完全没有输出

启动链涉及 U-Boot、内核和根文件系统，先看
[boot-regression.md](boot-regression.md) 里的记录，再接串口看 U-Boot 和内核输出。

**不要**在没有串口日志的情况下改分区表或重刷启动固件。

## 有 LightDM 背景，但没有登录框，也没有向导

向导没有起来，包装脚本应该已经把控制台恢复路径叫起来了。包装脚本自己写的行
（`jh7110-greeter:` 开头）在 LightDM 的日志里，向导写的行在它自己的日志里：

~~~sh
journalctl -b -u lightdm --no-pager | tail -50     # 包装脚本说了什么
cat /var/log/jh7110-oobe.log                       # 向导说了什么
systemctl status jh7110-oobe-backend.socket
~~~

镜像里这个日志文件是预先建好的，属主是向导运行的身份（`lightdm:adm`、0640），
所以它一直是可写的。如果它不存在，或者里面有「写不进日志文件」一句话，说明
那张镜像或者那块板子上权限被改过；向导每一步都会往标准错误写同样一行，
LightDM 的会话日志里仍然找得到。

对照 `jh7110-greeter:` 后面的那句话：

| 那一行 | 含义 | 下一步 |
| --- | --- | --- |
| `the login screen is missing:` | `lightdm-gtk-greeter` 不在 | 镜像构建问题，重装 lightdm-gtk-greeter |
| `the graphical setup cannot run on this board` | `jh7110-oobe --check` 没通过，通常是 GTK 或 `python3-gi` 缺失 | 在终端跑一次 `jh7110-oobe --check` 看具体原因 |
| `the graphical setup is not installed` | `/usr/bin/jh7110-oobe` 不在 | 镜像构建问题 |
| `was started 3 times without finishing` | 三次没走完向导 | 走控制台路径，或 `sudo jh7110-oobe --reset` 之后再试 |
| `asked for the console setup on tty9` | 恢复单元已经请求成功 | 按 Ctrl+Alt+F9 |
| `cannot start tty9 setup` | 启动恢复单元被拒绝 | 检查 polkit 和单元安装情况。已有管理员时从串口登录恢复 |

什么都没有 → 看 LightDM 自己的日志，它没起来。

下列命令需要先用管理员账户登录。全新镜像没有可登录账户，首次设置请使用 HDMI 向导或 greeter 启动的 tty9。

~~~sh
sudo systemctl start jh7110-console-setup     # 切到 tty9
sudo jh7110-console-setup                     # 就在当前终端（串口）
~~~

## 向导窗口出现，但某一步失败

失败的那一页会显示步骤名和原因，已生效的部分会保留。常见的：

| 提示 | 原因 | 处理 |
| --- | --- | --- |
| 设置服务没有响应 | 后端 socket 没起来或权限不对 | `systemctl status jh7110-oobe-backend.socket`；`ls -l /run/jh7110/oobe.sock` 应该是 `root:lightdm 0660` |
| 设备名不合法 | 含下划线、以 `-` 开头结尾、超过 63 字符 | 用字母、数字和 `-` |
| 用户名已被占用 | 上一次运行已经创建过 | 换个名字，或直接完成设置后用它登录 |
| SSH 配置被拒绝 | `sshd -t` 没通过 | `sshd -t` 看具体哪一行 |
| 时区/locale 不可用 | 系统里没有这一项 | 从列表里选别的 |

## 关机重启后向导又出现了

说明 `oobe.done` 没写成功，或者被删掉了。检查：

~~~sh
ls -l /var/lib/jh7110/oobe.done
cat /var/lib/jh7110/oobe-state.json
~~~

`oobe.done` 只有在账户和设备名都设置好之后才写。如果它存在而向导仍然出现，
看 greeter 包装脚本的日志里有没有「did not finish」。

连续三次没做完向导，包装脚本会改用控制台路径，这是设计行为，不是故障。

## 登录后黑屏 / 回到登录界面

~~~sh
journalctl -b -u lightdm --no-pager | tail -80
cat ~/.xsession-errors 2>/dev/null
cat /var/log/lightdm/x-0.log /var/log/Xorg.0.log 2>/dev/null | tail -60
~~~

先确认 XFCE 会话本身能起：在 tty 上以桌面账户登录后手动跑一次 `startxfce4`。

## Xorg 日志里有 `modeset(G0): KMS doesn't support dumb interface`

**这不是故障，每次启动都出现，可以直接忽略。** 板子上有两个 DRM 节点：

~~~sh
grep -a 'using drv' /var/log/Xorg.0.log
~~~

| 节点 | 设备 | 作用 |
| --- | --- | --- |
| `/dev/dri/card1` | `/sys/devices/platform/display-subsystem/drm/card1` 显示控制器 | 被选为主设备 `modeset(0)`，HDMI 由它输出 |
| `/dev/dri/card0` | `/sys/devices/platform/soc/18000000.gpu/drm/card0` PowerVR | 只做渲染，不实现 KMS 的 dumb buffer 接口 |

Xorg 默认把第二个 DRM 设备自动加成 GPU 屏幕（AutoAddGPU），于是这次建屏尝试
必然失败，在日志里留下两行 `(EE)`。它不影响显示：紧接着 `modeset(0)` 照常
完成 EDID 读取和模式设置，`modeset(G0)` 失败后就不再使用。实板连续两次启动
（`Xorg.0.log` 与 `Xorg.0.log.old`）都选了同样的两个节点、吐出同样两行。

**不要**为了让日志干净去加 `ServerFlags` 的 `AutoAddGPU`，也不要给
`20-jh7110-safe-desktop.conf` 的 `Section "Device"` 加 `BusID`。当前配置
故意不带 BusID（`tests/test-boot-config.py` 会拦住它），主设备是在
`no primary bus or device found` 之后回落到显示控制器选出来的；改动设备
选择这条路径换来的只是日志少两行，代价却可能是**开机没有显示**。

## 桌面是软件渲染 / 很卡

~~~sh
jh7110-test-graphics
systemctl status jh7110-pvr
dmesg | grep -i -e pvr -e rgx -e gpu
~~~

先看 `jh7110-info` 的 LightDM Xorg 行。若显示 `software`，查看
`/run/jh7110-xorg/status` 和 `/var/log/lightdm/x-0.log` 查明回退原因。
探测通过后的 Xorg 日志位于 `/run/jh7110-xorg/Xorg.log`。请保留
`/etc/X11/xorg.conf.d/20-jh7110-safe-desktop.conf` 供软件回退使用。
如果出现黑屏，可通过 SSH 或串口执行 `sudo touch /etc/jh7110/disable-gpu`
并重启。详见[加速检查与恢复](graphics.md)。

先量再改。`glmark2` 已在镜像里，在桌面终端跑一次就能拿到这台板子的
基线（Mars 8GB / 1920x1080 实测 `Score: 13`）：

~~~sh
glmark2 --size 1920x1080
~~~

这组历史成绩测的是 llvmpipe。默认 GLX 客户端仍可能报告 llvmpipe，即使
Xorg 本身已启用 glamor。要单独验证私有 EGL/GLES，请运行 `jh7110-gpu egl`。
使用软件渲染时，还可以检查以下两项。

- XFCE 窗口管理器的**合成**必须是关的。实测合成类的模糊/阴影场景在
  1080p 只有 2 和 4 FPS，降到 720p 也才 5 和 9 FPS，重新打开会直接把
  桌面打到个位数帧率。
- 分辨率。填充开销随像素数涨，1440p/4K 会比 1080p 明显更慢。这是合成
  之外唯一还能拿到明显收益的旋钮：1080p→720p 总分 13→22。但上面那条
  不受影响，别指望降分辨率把合成救回来。

## `sudo` 每次都说 `unable to resolve host`

这是 `/etc/hosts` 里没有本机名字的典型症状。本工程在镜像构建、首次启动的机器
准备和设置向导里都会同时写 `/etc/hostname` 和 `/etc/hosts`，所以出现它意味着
某一步没跑完：

~~~sh
cat /etc/hostname
grep 127.0.1.1 /etc/hosts
getent hosts "$(cat /etc/hostname)"
~~~

修复（一条命令，幂等）：

~~~sh
sudo /usr/libexec/jh7110-set-hostname "$(cat /etc/hostname)"
~~~

## 没有网络

网络不是启动依赖，离线可以开机、也可以完成设置。

~~~sh
nmcli device status
nmcli connection show --active
nmcli device wifi list
~~~

Wi-Fi 从向导里连时，用的是 `nmcli --ask`，密码不经过命令行参数。

## 无线网卡固件

首次设置的网络页会提示是否缺固件。登录后用 `jh7110-wifi-firmware --status` 查看 USB 固件状态，用 `lsusb` 核对 USB ID。相同的商品名可能对应不同芯片，USB 和 SDIO 固件不能互换。

| 接口或 ID | 固件 | 获取方式 |
| --- | --- | --- |
| Intel PCIe | Debian `firmware-iwlwifi` 及额外的 `bz-b0-hr-b0-93.ucode` 与配套 PNVM | 随镜像提供 |
| AIC8800D80 SDIO 普通 U02 | `aic8800_sdio/` | 随镜像提供 |
| `3452:6600` | ESWIN ECR6600U | 设备联网后按需安装 |
| `a69c:8800`、`a69c:8801` | AIC8800 USB | 设备联网后按需安装 |
| `a69c:88dc` | AIC8800DC USB，包括 Wi-Fi 和蓝牙驱动读取的两个目录 | 设备联网后按需安装 |
| AIC8800D80 SDIO H/U02 | StarFive 的独立完整套件 | 确认硬件版本后手动选择 |

插入支持的 USB 网卡并接通网线，系统会在后台检查缺失文件。也可手动重试并查看日志。

~~~sh
sudo jh7110-wifi-firmware --auto
jh7110-wifi-firmware --check
journalctl -b -u jh7110-wifi-firmware.service --no-pager
sudo dmesg | grep -Ei 'iwlwifi|aic8800|aic_load_fw|ecr6600|firmware'
~~~

安装后重新插拔 USB 网卡或重启，用 `nmcli device wifi list` 检查扫描结果。`--check` 校验内置文件、当前识别的 USB 型号和已选用的 SDIO 套件。校验通过仍需确认设备实际加载了驱动。已有文件与清单不一致时安装器会停止，请先检查日志中列出的文件。执行 `sudo touch /etc/jh7110/disable-wifi-download` 可关闭后续自动下载，手动命令仍可用。

### 离线安装

用另一台电脑下载[固定版本的 StarFive Buildroot 源码包](https://codeload.github.com/starfive-tech/buildroot/tar.gz/70e7c10de57195237ee4ae95f3c87637a39429b0)，无需解压。把文件复制到 U 盘，在板上打开文件所在目录的终端。下面假设文件已命名为 `buildroot.tar.gz`。

~~~sh
sudo jh7110-wifi-firmware --auto --offline ./buildroot.tar.gz
~~~

网卡还没插入时把 `--auto` 换成 `--usb-all` 可预装表中的 USB 套件。只有确认使用 **SDIO H/U02** 时才用 `--sdio-h`，然后重启。此模式切换 `aic8800D80_bsp` 的固件目录，保留原来的普通 U02 套件。省略 `--offline` 和文件名即可使用在线模式。每个文件都会按清单核对长度和 SHA-256。

`a69c:8d80`、`a69c:8d81` 和 `a69c:88dd` 还没有核实匹配的 USB 固件。Intel 驱动会依次尝试兼容的固件版本，判断结果应看最终加载的版本和网卡状态。请勿把其他芯片、接口或版本的固件改名代用。

## 想让向导重新跑一遍

~~~sh
sudo jh7110-oobe --reset
~~~

它删除 `oobe.done`、`oobe-state.json` 和「连续三次没做完」的重试计数
（计数在 `lightdm` 账户的家目录里，用 sudo 运行也会清掉，下次登录才会真的重跑向导），
然后下次登录重新运行向导。
**已经存在的账户不会被删除**：向导会修复它，而不是新建一个。

## 应该附在问题报告里的东西

~~~sh
jh7110-diagnostics -o /tmp/report.tar.gz
~~~

打开确认一遍再发出去。报告里已经有 `jh7110-info` 的输出、本次启动的 journal、
各单元状态、NetworkManager 连接（密码已过滤）和设置状态。

**不要**把 `~/.ssh/id_*`、`/etc/ssh/ssh_host_*_key` 或任何私钥贴进 issue。
`jh7110-diagnostics` 不会收这些。

## 已知限制

见 [README 的已知限制](../README.md#已知限制) 和
[graphics.md](graphics.md)。
