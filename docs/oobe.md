# 首次设置向导（jh7110-oobe）

镜像里 root 是锁定的，也没有可登录的账户，所以第一次开机必须先创建设置账户的人。
这件事由 greeter 会话里的图形向导完成；本文说明它怎么工作、权限从哪里来、
失败时会怎样。开机路径本身见 [first-boot.md](first-boot.md)。

## 为什么是图形向导

设置需要用户名、密码、设备名这些只有人知道的信息，所以它必须有界面。控制台
（whiptail）方式仍然保留，但退到恢复路径：图形界面能跑的时候，用户不应该被要求
去看 Linux 文本控制台。

## 组件

| 文件 | 身份 | 职责 |
| --- | --- | --- |
| `/usr/libexec/jh7110-greeter` | lightdm | 未设置时先跑向导，设置完成后 `exec` 真正的 greeter |
| `/usr/share/xgreeters/jh7110-greeter.desktop` | — | 让 `greeter-session=jh7110-greeter` 能解析到包装脚本 |
| `/usr/bin/jh7110-oobe` | lightdm | GTK3 窗口，只画界面，不写任何系统文件 |
| `/usr/lib/jh7110/oobe.py` | — | 全部规则：校验、状态机、硬件检查、网络查询 |
| `/usr/libexec/jh7110-oobe-backend` | root | 通过 Unix socket 提供的固定方法表 |
| `/usr/libexec/jh7110-set-hostname` | root | 把设备名同时写进 `/etc/hostname`、内核和解析器 |
| `/usr/libexec/jh7110-account` | root | 账户的唯一实现，密码从标准输入读入 |
| `/etc/polkit-1/rules.d/50-jh7110-oobe.rules` | — | 唯一两条额外授权，见下 |

界面和规则分开是有意的：`oobe.py` 不 import GTK，所以它能在没有显示器的
机器上被完整测试；`jh7110-oobe` 不持有任何规则。

## 权限模型

向导以 `lightdm` 账户运行，**不是 root**，也不调用 `sudo`。它需要的特权通过
socket 交给后端：

~~~text
/run/jh7110/oobe.sock   root:lightdm 0660
~~~

- `jh7110-oobe-backend.socket` 属于 `sockets.target`，后端由第一次连接启动；
  没有向导的板子不会运行它。`.service` 没有 `[Install]` 段，不能被装进启动路径。
- 后端除检查 socket 的属主与权限外，还用 `SO_PEERCRED` 检查连接方 uid，
  只接受两个：`lightdm`（首启时运行向导的账户）和 root（控制台恢复路径，
  以及人工以 root 运行的向导）。
- 方法表是固定的：`Ping`、`GetBoard`、`GetState`、`SetHostname`、`CreateUser`、
  `SetUserPassword`、`SetTimezone`、`SetLocale`、`SetKeymap`、`ConfigureSSH`、
  `SaveHardware`、`FinalizeSetup`。**没有** `RunArbitraryCommand` 这类方法，
  也不接受任何形式的命令字符串。

polkit 规则只给了 `lightdm` 两件事，别的都没有：

1. 连接网络（`wifi.scan`、`network-control`、`settings.modify.system`），
   这是 NetworkManager 自己的授权，向导的网络页绕不开；
2. `start` 一个单元 `jh7110-console-setup.service`，也就是下面说的恢复路径。

规则文件里没有 `polkit.spawn`，它只做判断，不做别的。

## 状态

~~~text
/var/lib/jh7110/oobe.done         设置已完成（一行 finalized=… hostname=… user=…）
/var/lib/jh7110/oobe-state.json   向导记录下来的选择，不含密码
/var/lib/jh7110/hardware.json     硬件报告
/var/lib/jh7110/prepare.done      机器准备完成（见 first-boot.md）
~~~

这些文件都不含密码。密码只在内存里从输入框走到 `CreateUser`，进了
`jh7110-account` 之后经管道交给 `chpasswd`，不写文件、不打日志、不作为参数。
它的长度按**字符**而不是字节计算，所以三个汉字不会当成九个字符通过检查。

后端在调用账户工具前先记录用户名，最后原子写入 `oobe.done`。若创建账户后中断，
下次进入向导会恢复并锁定原用户名。重试会使用本次输入的密码修复该账户。
如果创建账户之前就失败了，仍可以修改用户名。

## 页面

欢迎 → 网络 → 设备名称 → 账户 → 地区 → SSH → 更新 → 硬件 → 确认 → 应用设置。

向导和登录页使用同一套山景图案。800×480 小屏采用紧凑布局，较大的屏幕
会限制表单宽度。账户页实时显示密码长度和一致性。按「前往登录」后，
LightDM 切换到正常登录页。

| 页面 | 做什么 | 失败时 |
| --- | --- | --- |
| 欢迎 | 等后端就绪，读板卡信息 | 后端连不上就禁用「下一步」，显示原因 |
| 网络 | 自动获取有线地址，列出附近的 Wi-Fi 和当前 IPv4 地址 | **可跳过**，离线也能完成设置 |
| 设备名称 | 默认 `jh7110-mars` / `jh7110-vf2`，同步 `/etc/hosts` | 名字不合法就停在原页 |
| 账户 | 左侧设置用户名和可选显示名，右侧输入并确认密码。回车可切换输入框，离开页面时自动隐藏密码 | 密码至少 8 个字符，两次输入须一致 |
| 地区 | 语言、时区、键盘布局 | 输入无效时留在当前页，保存前再次校验 |
| SSH | 写 `/etc/ssh/sshd_config.d/90-jh7110.conf`（`PermitRootLogin no`），用 `sshd -t` 校验 | 校验不过就不写 |
| 更新 | 只显示信息，**不自动 apt upgrade** | 永远不是阻塞项 |
| 硬件 | 显示/GPU/内存/存储/网络/USB/音频/固件，结果存 `hardware.json` | 检测失败不阻塞设置 |
| 确认 | 汇总；密码不显示在这里 | — |
| 完成 | 依次应用上面所有选择，最后写 `oobe.done` | 停在做不到的步骤，可以重试 |

收尾的顺序是「设备名称 → 用户账户 → 地区设置 → SSH → 硬件报告 → FinalizeSetup」，
中途失败会停在那里并保留已经生效的部分，重试不会重复创建用户。
启用 SSH 时，完成页会重新读取已连接的以太网和 Wi-Fi 地址，显示一条局域网登录命令。
没有可用的 IPv4 地址时，可先登录桌面再联网。

应用菜单中的「JH7110 板卡信息」列出可复制的常用命令。终端运行
`jh7110-welcome` 也能看到相同信息，无需启动图形会话。

## 恢复路径（tty9 与串口）

图形向导无法启动或没有完成时，按 Ctrl+Alt+F9 查看 greeter 请求的控制台设置。新镜像没有可登录账户。下面的命令供已登录的管理员恢复使用。

~~~sh
sudo systemctl start jh7110-console-setup     # tty9，给没有可用 GUI 的机器
sudo jh7110-console-setup                     # 就在当前终端（比如串口）
~~~

`jh7110-console-setup.service` **不启用**，也不在任何 `.wants` 目录里：
它是恢复路径，放进启动路径才是它最不该做的事。单元有 `ConditionPathExists=`
`!/var/lib/jh7110/oobe.done`，所以设置完之后即使被请求也不会再运行。

greeter 包装脚本会在下面三种情况下请求它，并且**不会**消耗重试次数：

- 图形栈不可用（先跑 `jh7110-oobe --check`，它只 import 工具包，不开显示器）；
- 向导没有安装；
- 向导连续三次没有做完（计数在 `${HOME}/.jh7110-oobe-attempts`，设置完成后清除）。

如果启动单元被拒绝，先检查 polkit 规则和单元文件。控制台会检查 sudo 组里的账户是否具备有效的登录条件，已有可登录的管理员时会跳过账户创建。

控制台直接调用本地后端，与向导共用 `oobe-state.json` 和同一把锁，无需图形会话或 socket。创建新账户时，后端会先记录原本空闲的用户名。若 `useradd` 后、第一次设置密码前断电，tty9 会请求为该账户重新输入密码。提交前再次检查创建记录、本地账户和密码状态。其他锁定账户不会被自动解锁。`oobe.done` 写入后，两条路径均停止创建账户。

## 命令行

~~~sh
jh7110-oobe --check     # 图形栈能不能跑；构建期也用这个断言，不需要显示器
sudo jh7110-oobe --reset
                        # 删掉完成标记，下次登录重新运行向导；
                        # 已存在的账户会被修复，不会被删除
cat /var/log/jh7110-oobe.log
                        # 向导的日志；密码永远不在这里
~~~

## 测试

- `tests/test-oobe-backend.py`：后端的方法表、peer 检查、原子写入、状态互斥。
- `tests/test-oobe-wizard.py`：用假 GTK 真跑窗口，走完「欢迎 → … → 收尾」，
  断言密码只进入 `CreateUser` 一次、不进日志、完成后清空输入框、失败步骤可重试。
- `tests/test-greeter.sh`：包装脚本的每一个分支，包括三种回退。
- `tests/test-boot-config.py`：单元形状、polkit 规则边界、`greeter-session`
  能解析到存在的 desktop 文件。
