# BJTU-Network-autologin

北京交通大学校园网自动登录程序，适用于校园有线网及 `web.wlan.bjtu` 无线网。 | Automatic login for the wired and wireless campus networks at Beijing Jiaotong University.

## 1.项目目的

电脑开机后，或是校园网掉线后，往往需要打开浏览器重新登录。对于放在宿舍的电脑、实验室的服务器和树莓派等设备，掉线后可能连远程登录都成了问题。

第一次安装时填好学号（或工号）和密码，以后由程序在后台检查网络，需要时自动登录。平时不用开着管理窗口。

## 2.网络情况

- 有线网。宿舍网口一般通过 DHCP 分配 `172.*` 的 IPv4 地址，登录页为 `10.10.42.3` 或 `10.10.43.3`。程序还会检查登录页，避免仅凭 IP 地址判断是否接入校园网。
- 无线网。连接 `web.wlan.bjtu` 后，即使电脑显示 WiFi 已连接，也可能需要通过 ePortal 认证。有线和无线使用不同的登录方法。
- 其他网络。默认保留已连接的家庭 WiFi 和手机热点。家中常见的 `192.168.*` 有线地址不在默认认证范围内。

## 3.使用教程

当前版本为 V4.3.0。Windows 用户任选一种安装方式即可。

| 使用环境 | 安装入口 | 平时如何管理 |
| --- | --- | --- |
| Windows，无需另装 Python | `BJTU-Autologin.exe` | 右下角系统托盘，图标可能在“隐藏的图标”中 |
| Windows，已有 Python 环境 | `install.bat` | 在 CMD 或 PowerShell 中输入 `bjtu` |
| Linux 服务器、树莓派 | `sudo bash install.sh` | 在终端或 SSH 中输入 `sudo bjtu` |

### 3.1 Windows 独立版

1. 从[发行页面](https://github.com/Cttangg/BJTU-Network-autologin/releases/latest)下载 `BJTU-Autologin.exe`。源码压缩包不含 EXE。
2. 双击运行，选择一个空文件夹，例如 `D:\BJTU-Autologin`，输入账号和密码，根据需要勾选“登录 Windows 时启动”。
3. 安装程序会检查后台和管理器能否启动。安装成功后，在“概览”中查看联网状态。账号和密码要等到实际认证时才能验证。

程序、账号配置和日志保存在所选目录，下载目录里的安装包可以删除。

安装和管理使用同一个 EXE。再次双击已安装的程序可打开管理器。关闭窗口后可从托盘重新打开。选择“退出管理器”后，后台仍可运行。要暂停自动登录，请在托盘菜单中选择“暂停自动登录”。

如果检测到当前用户的脚本版计划任务，可勾选迁移，账号和密码留空可沿用原账号。迁移会停用原计划任务，原脚本和数据仍留在原目录。请勿再同时启用两套自启动。

### 3.2 Windows 脚本版

1. 安装 [Python](https://www.python.org/downloads/) 3.7 或更高版本，确保命令行可以使用 `py` 或 `python`。脚本版只用 Python 标准库。
2. 将脚本包 `BJTU-Autologin-Scripts.zip` 或完整源码解压到准备长期使用的文件夹，双击 `install.bat`，按提示输入账号和密码。
3. 安装后新开一个 CMD 或 PowerShell 窗口，输入 `bjtu` 打开管理器。

**脚本就在解压目录中运行。** 安装后请勿删除或移动该目录。登录 Windows 时，计划任务 `BJTU-Autologin` 调用 `pythonw.exe` 启动后台，不显示命令行窗口。

### 3.3 Linux 服务器及树莓派

适用于使用 systemd 的系统。下载[脚本包](https://github.com/Cttangg/BJTU-Network-autologin/releases/latest/download/BJTU-Autologin-Scripts.zip)或完整源码，解压并进入项目目录，执行

```sh
sudo bash install.sh
```

按提示输入账号和密码。程序安装在 `/opt/bjtu-autologin`，通过 `bjtu-autologin.service` 开机启动，无需登录桌面。需要带 SSL 支持的 Python 3.7 或更高版本和 `ip` 命令。Debian、Ubuntu 等系统会尝试通过 apt 补齐缺少的工具。

使用 NetworkManager 时，安装脚本会保留已有的校园 WiFi 配置。若树莓派已配置好网络，可改用下面的命令，跳过安装时的无线配置。

```sh
sudo BJTU_KEEP_NETWORK=1 bash install.sh
```

这个选项只在安装时生效。只用网线的服务器，可在管理器中将连接模式设为“仅有线”。通过无线 SSH 管理时，可以关闭“有线恢复后断开 WiFi”。

### 3.4 日常管理

脚本版在终端输入 `bjtu`，用方向键选择，空格切换开关，Enter 修改，按 S 保存，Esc 返回或退出。Linux 下在命令前加 `sudo`。退出管理器不影响后台运行。

| 命令 | 用途 |
| --- | --- |
| `bjtu status` | 查看后台及联网状态 |
| `bjtu check` | 让后台立即重新检测网络 |
| `bjtu passwd` | 修改校园网账号和密码 |
| `bjtu logs -n 20` | 查看最近 20 条日志 |
| `bjtu start`、`bjtu stop`、`bjtu restart` | 启动、停止、重启后台 |
| `bjtu enable`、`bjtu disable` | 开启、关闭自启动 |

“自动登录”控制当前后台，“登录时启动”或“开机时自动启动”控制下次启动。要长期停用，请将两项都关闭。停止后台不会主动注销当前校园网连接。

独立版在“概览”中修改账号，点击“保存更改”。Windows 使用当前用户的 DPAPI 加密保存凭据，Linux 将凭据以明文保存在仅 root 可读写的 `credentials.json` 中。程序认证时会向学校门户提交账号和密码。请勿分享凭据文件，反馈问题前请遮盖日志中的账号、IP 和设备信息。

### 3.5 修复、更新和卸载

- Windows 独立版更新。运行新版安装包，按提示更新。新版未通过启动检查时，安装程序会尝试恢复原版本和后台运行状态。同版本修复可在安装包所在目录执行 `.\BJTU-Autologin.exe --repair`。
- Windows 独立版卸载。在“服务管理”中选择保留数据卸载或彻底清除。选择彻底清除时，卸载程序会先删除 EXE，再清理账号、配置和日志。若窗口关闭后提示卸载未完成，请按提示检查安装目录。
- Windows 脚本版。重新运行原目录的 `install.bat` 可进入维护菜单。双击 `uninstall.bat` 移除计划任务和命令注册。
- Linux。用新源码重新执行 `sudo bash install.sh` 可进入维护菜单。执行 `sudo bash uninstall.sh` 移除服务和管理命令。
- 脚本版普通卸载保留账号、配置、日志及程序文件。要同时清除账号、配置、状态和日志，请在卸载前直接执行 `bjtu uninstall --purge`，Linux 使用 `sudo bjtu uninstall --purge`。系统中的 WiFi 配置仍会保留。

迁移、更新前请备份安装目录中的 `config.json` 和 `credentials.json`。完成后请打开管理器确认后台状态。若原先已联网，需等到下一次认证才能确认新账号是否有效。

管理器中的“离线安装包”和命令行 `bjtu update --offline FILE` 目前只检查所选文件的路径、扩展名及是否为空，不会安装或联网下载。

## 4.处理逻辑

1. 程序定期检查网卡和 IP，正常联网时默认每 60 秒检测一次外网。若安装前已经联网，程序不会为验证密码而重复登录。
2. 有线网口接通后，先等待 DHCP 分配地址。确认校园网登录页后，通过 HTTPS 向 `/drcom/login` 提交认证。若门户显示已登录，仍会检查能否访问外网。
3. 无线网从登录跳转地址取得 IP、MAC 和 AC 地址，核对本机 IP 后通过 ePortal 认证。认证后再次检查外网是否已经放行。
4. 自动模式优先有线。拔线后若未连接其他 WiFi，程序可尝试连接校园 WiFi。有线恢复后，间隔至少 20 秒两次验证通过，才断开由程序自动连接的校园 WiFi。
5. Windows 从休眠中唤醒时，原本使用有线或其他 WiFi 的设备会先等待原网络恢复。原本使用校园 WiFi 的设备直接恢复检测。
6. 门户明确提示账号或密码错误时，程序会暂停认证。请修改账号或密码并保存。需要排查时可查看安装目录下的 `logs/autologin.log`。

## 5.高级功能

一般情况下使用默认设置即可。多网卡用户可在“高级设置”中指定网卡。脚本版也可以用 `bjtu devices` 查看网卡名称，用 `bjtu config` 查看配置。

例如，Linux 服务器只使用 `eth0` 认证有线网，可执行

```sh
sudo bjtu config wired_iface eth0
sudo bjtu config mode wired
```

以下环境变量优先于配置文件。Windows 在当前用户的环境变量中设置，Linux 可通过 `sudo systemctl edit bjtu-autologin` 设置服务环境变量，修改后重启后台。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `BJTU_MODE` | `auto` | `wired` 只认证有线网，`wireless` 只认证无线网 |
| `BJTU_WIRED_IFACE` | 自动选择 | 指定有线网卡，如 `以太网 2`、`eth0` |
| `BJTU_WLAN_IFACE` | 自动选择 | 指定无线网卡，如 `WLAN`、`wlan1` |
| `BJTU_WIRED_PREFIXES` | `172.` | 有线 IPv4 前缀，多个前缀用英文逗号分隔 |
| `BJTU_SSID` | `web.wlan.bjtu` | 指定校园 WiFi 名称 |
| `BJTU_PROBE_INTERVAL` | `60` | 外网检测间隔，5 至 3600 秒 |
| `BJTU_AUTO_CONNECT_WIFI` | `1` | 设为 `0` 后只认证已连接的校园 WiFi |
| `BJTU_PREFER_WIRED` | `1` | 设为 `0` 后有线恢复时保留无线连接 |
| `BJTU_FORCE_WIFI` | `0` | 设为 `1` 允许主动从其他 WiFi 切换到校园网 |
| `BJTU_ALLOW_LOGOUT` | `0` | 设为 `1` 后，遇到 IP 冲突时，核对本机账号和地址后尝试注销本机无线会话 |

认证和联网检测会绑定选定的物理网卡，减少 TUN、VPN 等虚拟网卡的影响。远程管理设备时请谨慎使用主动切换 WiFi 和注销会话的选项。

### 从源码构建 Windows 独立版

安装 Python 3.12 后，在项目根目录的 PowerShell 中执行

```powershell
.\src\windows\build.ps1
```

构建脚本会创建 `.venv-build`，安装 PyInstaller 和 PySide6 Essentials，生成 `dist\BJTU-Autologin.exe`。自检通过后会输出文件大小和 SHA256 校验值。

### 当前验证范围

Windows 无 Python 的全新系统、重启后的自启动、真实脚本版迁移和多设备超限仍待实机验证。

## 6.更新日志

- V4.3.0　加入 Windows 独立版安装向导、托盘和图形管理器。脚本版可通过 `bjtu` 管理后台、修改账号和连接设置。改进有线与无线切换及休眠唤醒后的网络判断。
- V4.2　改用 Windows 原生接口读取网卡状态，增加有线 DHCP 等待和休眠唤醒检查。Linux 安装时按需补齐依赖，支持 NetworkManager 无线配置和 journalctl 查看日志。
- V4.1　有线和无线分别认证，增加外网检查、网卡选择及有线恢复后的自动切换，修复连接其他 WiFi 时反复尝试连接校园网的问题。
- V4　合并 Windows 和 Linux 版本，使用 Python 标准库，支持有线和无线网络。
- V3　增加 Linux 和树莓派无线认证，支持 systemd 开机自启。
- V2　增加 Windows 无线认证，支持后台运行。
- V1　通过判断登录页和注销页实现有线网自动登录。
