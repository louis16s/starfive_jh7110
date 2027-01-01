# HDMI 与 GPU 集成状态

本次补齐显示启动条件和诊断工具。默认 LightDM 启动 XFCE X11，
systemd 默认目标为 graphical.target。Weston 保留为手动测试会话。
中文字体包含 Noto CJK。显示器模式由 EDID 协商，不强制不受支持的 4K 模式。

## Mars 显示设备树

锁定的 6.12 Mars DTS 仅包含 common.dtsi，显示、HDMI、GPU 节点原本关闭。
`dts/mars/desktop.dts` 包含原 Mars DTS，增加显示、GPU 和 HDMI 音频配置；保留 Mars
Ethernet PHY、PCIe、USB、电源和板型信息。DC endpoint 1 与 HDMI 互连。
6.12 HDMI 驱动要求 HPD GPIO 和电源属性，不能仅将 status 改成 okay。

### HDMI 音频

[Milk-V Mars 硬件资料](https://milkv.io/docs/mars/getting-started/hardware)中的
V1.11 和 V1.21 原理图第 7 页均显示 U2 通过 R10 向 GPIO4 提供 12.288 MHz
主时钟。Mars 设备树把这个引脚设为 MCLK 输入，用 I2STX0 向片内 HDMI
发送器提供音频。构建会检查最终 DTB 中的时钟频率、主从关系、DMA 控制器、
CPU 和 codec 两端的引用，并核对内核包与启动分区使用同一份板级 DTB。

连接带扬声器的 HDMI 显示器后，运行 `aplay -l` 和 `wpctl status`。
确认 HDMI 声卡和输出设备均可见，再在音量设置中选中该设备，低音量运行
`speaker-test -c 2 -t wav -l 1`。分别验证热插拔后的画面和左右声道。

### CMA 预留区

`dts/mars/desktop.dts` 还补上了 VF2 已验证的 `reserved-memory/linux,cma`
节点（512 MiB，`shared-dma-pool` + `reusable` + `linux,cma-default`，
`alloc-ranges` 限定在 4 GiB 以下的 `0x70000000`–`0x90000000`）。

Mars 的 DTS 链（`jh7110-milkv-mars.dts` → `jh7110-common.dtsi` → `jh7110.dtsi`）
里原本没有任何 reserved-memory 节点，而厂商 defconfig 也没有 CMA 条目：
`kernel/dma/Kconfig` 的 `CMA_SIZE_MBYTES` 在内核里默认只有 16 MiB。
显示、GPU、VPU 驱动都通过 CMA 分配扫描输出缓冲，一个 1080p XRGB8888
帧缓冲就是 7.91 MiB（8,294,400 字节），16 MiB 池在桌面会话下会立刻耗尽。
`scripts/build-kernel.sh` 现在设置 `CMA_SIZE_MBYTES=512` 并断言生成的
DTB 里存在 `linux,cma` 默认池且不小于 256 MiB，构建期就会拦住回退。
运行期可用 `jh7110-info` 的 `CmaTotal` 字段核对（健康值 524288 kB）。

依据：

- [Milk-V 官方 Mars DTS](https://github.com/milkv-mars/mars-buildroot-sdk/blob/1fd6bac9f2efde47fbb8afd28d2903c49f893e3f/linux/arch/riscv/boot/dts/starfive/jh7110-milkv-mars.dtsi)：HDMI endpoint 1 和 GPU 启用。
- [Mars V1.21 原理图](https://github.com/milkv-mars/mars-files/blob/main/Mars_Hardware_Schematics/Milk-V_Mars_SCH_V1.21_2024-0510.pdf)：DDC GPIO0/1、HPD GPIO15。
- [StarFive 6.12 HDMI 驱动](https://github.com/starfive-tech/linux/blob/4cecf169f38eb94b40e307f5f870055e4d9d64f1/drivers/gpu/drm/verisilicon/inno_hdmi.c)：HPD 和 regulator 获取要求。

VF2 使用原 BSP v1.3B DTS。两个板型都需实际确认 HDMI 1080p60 和热插拔。
Mars 其他 PCB 修订版引脚与电源对应关系尚需核对。

## GPU 集成

[Mesa PowerVR 支持表](https://docs.mesa3d.org/drivers/powervr.html) 将 BXE-4-32
（BVNC 36.50.54.182）列为未支持。已有设备信息和固件，尚不能据此替换 BSP 驱动。
诊断时查看 Vulkan 的 `deviceName` 和 GL 的 renderer 字段。加载器日志出现
PowerVR 字样并不能确认设备可用。枚举成功后仍需运行实际渲染负载验证性能。

构建检查 DRM、Verisilicon、HDMI 和 IMG Rogue 必须启用。工程从
`sources.lock` 中固定的 StarFive `img-gpu-powervr-bin-1.19.6345021.tar.gz`
生成 `jh7110-pvr-rogue_1.19.6345021-4_riscv64.deb`，构建时校验归档
SHA256，并通过 dpkg 安装 firmware、PVR userspace、Vulkan 和 OpenCL ICD。厂商归档
里的 `rc.pvr` 不安装：它加载的是已废弃的 `drm_starfive`，实际入口是
`jh7110-pvr.service`。用户已确认该 GPU 包具备镜像分发许可；包内 `SOURCE` 文件仍
记录来源、版本、哈希和授权说明，便于审计。

安装包会启用 `jh7110-pvr.service`，仅请求加载 `pvrsrvkm`（也支持
内建驱动）。锁定的 6.12 显示驱动是 `vs_drm`，不再调用旧版
`rc.pvr` 加载不存在的 `drm_starfive`，关机时也不主动卸载显示驱动。Mesa 的 GBM/EGL、Wayland
和通用 Vulkan loader 默认来自 Debian。LightDM 单独为通过探测的 Xorg 选择私有
Mesa。PowerVR 渲染取决于选中的
6.12 BSP 内核、Mars/VF2 DTB、firmware 和 DDK ABI 是否匹配。CI 能验证
打包和安装，不能代替两块实板的 DRM/Vulkan/HDMI 验收。

## 实板检查

在桌面终端运行 `jh7110-test-graphics`，保存完整输出。它检查 PVR 内核
模块、firmware、DRM 节点、HDMI 状态与模式、Vulkan、EGL 和 OpenGL。
`drm_info` 成功和 `/dev/dri/card0` 存在只能说明 DRM 路径存在，必须核对
Vulkan device 和 GL renderer，不能把 llvmpipe 当作 GPU 通过。分别检查
Xorg 加速、Vulkan 枚举、EGL 绘制和 HDMI 连接。

黑屏时从串口查看 `journalctl -b -u lightdm` 和
`journalctl -b -k`，关注 drm/hdmi/pvr、deferred probe 和电源错误。
HDMI 输出与 GPU 渲染是两条不同路径，软件渲染也可能显示 XFCE。

镜像不预置可登录账户：root 在构建时被锁定。机器初始化由
`jh7110-prepare.service` 在无终端条件下完成（hostname、时区、locale、
machine-id、SSH host key、rootfs 扩容），创建账户的图形向导
`jh7110-oobe` 在 greeter 会话里运行，写完 `/var/lib/jh7110/oobe.done` 之后才
切到真正的登录界面；LightDM 只列出可登录账户（手动输入用户名已关闭），因此
root 不能从图形界面登录。没有写入任何固定默认密码。没有可用图形界面时
（或向导连续三次没做完），由 greeter 请求 tty9 上的 `jh7110-console-setup`，
详见 [首次启动](first-boot.md) 和 [设置向导](oobe.md)；`jh7110-prepare`
可以随时重跑，重新初始化机器。

## 使用 PowerVR

镜像使用 Debian 的 Vulkan 和 OpenCL 加载器。`jh7110-gpu` 只在要运行的
进程里选择 IMG 驱动。串口或 SSH 中可以先运行以下检查。

~~~sh
jh7110-test-graphics --headless
jh7110-gpu vulkan
jh7110-gpu opencl
~~~

Vulkan 需要显示 PowerVR 设备。OpenCL 需要列出具体设备，单独的平台名
不能证明计算可用。可以在 `vulkan` 或 `opencl` 后面追加待测程序和参数。

### 默认尝试 PowerVR 加速

两板镜像都预装 `jh7110-pvr-mesa`。它由
[StarFive Buildroot 的 Mesa 补丁集](https://github.com/starfive-tech/buildroot/tree/70e7c10de57195237ee4ae95f3c87637a39429b0/package/mesa3d)
和锁定的 Mesa 22.1.3 构建，依赖 `jh7110-pvr-rogue (= 1.19.6345021-4)`。

LightDM 在启动 Xorg 前按 HDMI 接口选择显示控制器，设备编号可变。
`egl-check --gbm` 最多用 6 秒检查 GLES 扩展，把 XRGB8888 扫描输出缓冲
导入 EGL，绘制三角形并读取三角形内外两个像素。只有 PowerVR 渲染器通过
检查，启动器才为本次 Xorg 进程加载 `/opt/jh7110/pvr` 下的库。
Xorg 须在 15 秒内报告就绪，且本次日志须同时确认主屏使用 PowerVR 和
glamor 初始化成功。失败时，启动器保留原来的显示号、认证文件、VT 和
输入设置，用系统库和 `AccelMethod "none"` 重启 Xorg。本次开机不再重试加速。
已配置其他 Xorg 配置文件的系统保留原设置。

在桌面终端运行以下命令。SSH 下可先用 `jh7110-info` 查看登录显示状态。

~~~sh
jh7110-info
jh7110-test-graphics
jh7110-gpu egl
~~~

`/run/jh7110-xorg/status` 中的 `PowerVR glamor` 表示本次启动通过检查，
`software` 后面会列出回退原因。检查 `/run/jh7110-xorg/Xorg.log` 和
`/var/log/lightdm/x-0.log`，再实测 HDMI 热插拔、注销重登、窗口拖动和播放视频。
通用 QEMU 没有 JH7110 GPU，无法确认加速、帧率和 HDMI 稳定性。

如果画面异常，可在启动参数中追加 `jh7110.gpu=off`。也可以通过 SSH 或
串口执行 `sudo touch /etc/jh7110/disable-gpu`，下次启动将直接使用软件显示。
要恢复自动探测，删除这个标记文件并重启，确保没有上述启动参数。

### 应用 EGL/GLES

`jh7110-gpu egl` 会建立离屏
EGL 上下文、编译 GLES 着色器、绘制三角形并检验内部和外部像素。
驱动初始化失败、像素不符或使用软件渲染器都会返回非零。硬件通过后，
可以用 `jh7110-gpu egl 程序 参数` 试用支持 EGL 的应用。GLX 应用不会因此
切换为硬件渲染。只在需要验证的程序上使用这一旧版厂商兼容栈。

### XFCE 默认设置

X11 保留 modesetting 的软件回退路径，并默认关闭 XFWM 合成，减少
窗口移动与重绘的额外合成开销。内存交换采用 LZ4 zram，逻辑容量为
内存的 25%，物理内存按需占用。

**不要轻易在 XFCE 窗口管理器微调里把合成重新打开。** 2026-09-14 实板
测量（Mars 8GB）里，glmark2 模拟合成窗口管理器的那两个场景正是最慢的。
下表是同一块板子、同一套软件栈在两个分辨率下跑完整套件的结果：

| 场景 | 1920x1080 | 1280x720 |
| --- | --- | --- |
| `glmark2 Score` | 13 | 22 |
| `desktop effect=blur:windows=4` | 2 FPS / 520 ms | 5 FPS / 201 ms |
| `desktop effect=shadow:windows=4` | 4 FPS / 251 ms | 9 FPS / 116 ms |
| `shading` 各档 | 11–19 FPS | 16–24 FPS |
| `texture` 各档 | 25–33 FPS | 39–52 FPS |

这是原版 X11 软件渲染栈的历史数据。降低分辨率可减少像素填充开销，
实际帧率因显示模式、应用和驱动而异。新扩展的性能需在相同板型和模式下
单独测试。不要用这些历史分数估算硬件加速收益。

图形诊断在没有 HDMI 连接、缺少任一 GPU 固件、缺少检测命令，
或 Vulkan 报软件渲染 / 没有 PowerVR 证据时返回失败；无相关 dmesg 行
不会提前退出。两处判定按"是否属于本镜像的设计路径"区分：

- 系统 GLX 与 EGL 报 llvmpipe 时记 WARN。应用的 GLX 渲染器和 Xorg 的
  glamor 加速相互独立。另看 LightDM Xorg 状态和 PowerVR GLES 绘制结果。
  **这一路的判据是输出里的 renderer 证据而不是退出码**：没有 DRI2 screen
  可挂时 `eglinfo -B` 会打完一整份 llvmpipe 报告再以 2 退出，所以退出码只在
  输出里没有任何 renderer 证据时用来区分"工具自己坏了"和"工具没认出 GPU"。
  只看退出码会让正常配置的板子恒定 `FAIL EGL`（2026-09-14 实板复现）。
- 未设置 `DISPLAY` 时（串口或 SSH 会话）只记 WARN 并跳过 X11 检测。
  这项检查在无桌面会话时无从执行，报成失败会让整份诊断恒定非零。

完整 X11 验收需在已登录的桌面终端运行。详细审查记录见
[代码审查](audit-20260912.md)。
