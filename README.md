> 网易的“UU 远程”是个好软件，支持收费，但是本人因为股票爆仓，暂时没法支付会员费用，所以用 AI 复刻了一版用于局域网远程控制的工具，仅用于 Win 端远程控制 Mac 端。后面有条件一定支持 UU 远程。

<p align="center">
  <img src="assets/logo.png" width="120" alt="guang's 远程 Logo">
</p>

<h1 align="center">guang's 远程</h1>

<p align="center"><b>Windows 主控 → Mac 被控 · 局域网直连远程桌面</b></p>

<p align="center">
  <img src="docs/screenshots/client_connected.png" width="860" alt="guang's 远程 Windows 客户端已连接状态：工具栏、状态栏与示意远端桌面">
</p>
<p align="center">
  <img src="docs/screenshots/client_idle.png" width="420" alt="guang's 远程 Windows 客户端主界面">
</p>
<p align="center"><sub>截图为客户端真实界面离屏渲染（当前版本 UI）；已连接图中的远端桌面为示意画面，不含真实桌面内容。</sub></p>

**English** — *guang's Remote* is an open-source, self-hosted **LAN remote desktop** tool that lets you **control a Mac from Windows**: low-latency **H.264** screen sharing (ScreenCaptureKit + VideoToolbox), keyboard and mouse control, bidirectional **clipboard** sync (text / images / files), **two-way audio**, 6-digit pairing, UDP auto-discovery, automatic reconnect, and end-to-end **ChaCha20-Poly1305 encryption** — no cloud server required.

---

个人自用的局域网远程桌面工具（与网易 / UU 远程官方无任何关联）：在 Windows 上操作同一局域网里的 Mac。Mac 端是 Swift 原生 App（ScreenCaptureKit 捕获 + VideoToolbox H.264 硬件编码），Windows 端是 Python + PySide6 桌面客户端，全程局域网直连、端到端加密、不经过任何云端服务器。

> 说明：为保住 macOS 已授予的「屏幕录制 / 辅助功能」权限，内部应用标识（`com.mcode.remotehost`）和可执行文件名（`MCodeRemoteHost`）保持不变，界面与显示名称均为 **guang's 远程**。

## 功能特性

**画面**
- 原画级 H.264 视频流，六档画质：省流 960·15fps / 流畅 1280·20fps / 均衡 1600·30fps / 高清 1920·30fps / 原画 · 按窗口 / 原画 · 全分辨率；卡顿或电脑占用高时可切低档
- 编码流显式写入 BT.709 颜色元数据（原色 / 传递函数 / YCbCr 矩阵），避免 Windows 端解码时按 BT.601 猜测导致偏色
- 多显示器切换、F11 全屏（全屏时隐藏工具栏和状态栏；右上角有「退出全屏」悬浮按钮，进入全屏时短暂显示约 2.6 秒后自动隐藏，鼠标划过右上角时再出现，也可按 F11 退出）；调整窗口大小时按窗口尺寸自动重新配置编码
- 状态栏实时显示帧率 / 码率 / 延迟，画质下拉框提示当前实际传输分辨率与帧率
- Windows 端低占用优化：解码使用切片多线程（单帧内并行，不增加帧级延迟）、解码后只保留最新帧、鼠标移动仅重绘局部光标区域、画质较低时关闭缩放平滑、窗口隐藏 / 最小化到托盘时暂停视频解码（恢复窗口自动续播）
- 延迟控制：被控端按码率把发送队列积压限制在约 2 帧（超出就丢 P 帧，等队列回落后再限频请求关键帧，避免关键帧风暴）、发送/接收缓冲收紧；客户端若已有后续帧到达会一并取出解码但只转换最新一帧，避免转换旧帧拖慢显示

**控制**
- 鼠标移动 / 左键 / 右键 / 中键 / 双击 / 拖拽 / 滚轮，支持「滚轮反向」
- 键位映射：默认 **Ctrl → Command**、**Alt → Option**、**Win → Control**，Shift 不变（例如 Ctrl+C/V 就是 Mac 上的 Cmd+C/V）；工具栏「键位…」可自定义 Ctrl / Alt / Win 映射到的 Mac 修饰键，并添加任意单键映射（连接中修改立即生效，配置自动保存）
- 中文输入：Windows 输入法上屏的文字（含中文、emoji）以文字提交方式注入 Mac，不受 Mac 输入法影响

**互通**
- 剪贴板双向同步：文字 / 图片 / 文件 / 文件夹（>2GB 的文件上传前会确认）
- **互传文件与文字**：两台电脑可主动互发文字、文件、文件夹（Windows 工具栏「互传」，Mac 菜单栏「打开互传窗口（文件 / 文字）…」）；收到的文字**按条保存**为独立 `txt` 文件，文件自动落盘、同名文件自动改名不覆盖，收发记录持久化保存；互传内容完全不经过剪贴板，互传窗口里的「复制选中文字」也只在接收端本机生效，不会同步到 iPhone
- 双向声音：
  - **Mac 声音**（默认开）：把 Mac 的系统声音传回 Windows 播放
  - **麦克风**（默认关）：把 Windows 麦克风采集的声音送到 Mac 播放（需要 Mac 有可用的音频输出设备；被控端菜单里可切换「Windows 麦克风播放到：系统默认输出 / BlackHole」，装 BlackHole 虚拟声卡后可给会议软件当麦克风用）
- 局域网 UDP 广播自动发现 Mac（每 4 秒刷新，已配对会标注），也可手动输入地址；地址与设置自动记住
- 被控端崩溃 / 网络中断时自动指数退避重连；Mac 端菜单点「断开当前连接」后客户端不再重连
- 窗口关闭最小化到托盘，托盘右键可连接 · 断开 · 退出

**安全**
- 新设备首次连接时，Mac 和 Windows 两端各自根据本次握手密钥算出同一组 6 位数字（SAS），核对一致后两端分别点「允许连接」/「数字一致，继续」完成配对；已配对设备再次连接免确认（每次连接需确认默认开启）
- **配对信息持久保留**：双方的设备 ID 与配对密钥写入本机文件（Mac 端权限 0600；Windows 端用系统 DPAPI 加密后保存，依赖当前用户凭据），重启客户端或被控端后仍然免确认直连；凭据文件损坏时会先备份为 `.corrupt` 再重建，不会静默覆盖
- X25519 ECDH 握手 + HKDF-SHA256 派生会话密钥，控制 / 视频 / 文件 / 音频通道全部使用 ChaCha20-Poly1305 加密；每条辅助连接再派生独立密钥，避免 nonce 复用；辅助通道连接前用会话派生的独立认证密钥做 HMAC 挑战应答，不再在网络上传输可重放的明文 token
- 客户端会校验被控端的 HMAC 证明（`host_proof`），防止局域网内冒充被控端

## 目录结构

```
.
├── host/                  # Mac 被控端（Swift 原生 App，macOS 13+）
│   ├── Sources/           # 捕获、编码、输入注入、剪贴板、声音、配对、发现、服务端、互传（Share.swift）
│   ├── Info.plist
│   ├── build.sh           # 编译 + 签名，输出到 host/build/MCodeRemoteHost.app
│   ├── deploy.sh          # 编译并安装到 /Applications 后启动
│   └── 启动被控端.command  # 双击启动（首次自动编译）
├── client/                # Windows 主控端（Python 3.12+ / PySide6）
│   ├── run.bat            # 双击自动创建 .venv、安装依赖并启动
│   ├── run_debug.bat      # 带控制台的调试启动
│   ├── build_exe.bat      # 在 Windows 上打包成单文件 exe（需先跑过一次 run.bat）
│   ├── guangs_remote.spec # PyInstaller 打包配置（图标、assets、QtMultimedia 等）
│   ├── main.py            # 入口
│   ├── mcr_ui.py          # 主界面
│   ├── mcr_keymap.py      # 键位映射设置对话框与配置读写
│   ├── mcr_proto.py       # 协议与加密通道
│   ├── mcr_workers.py     # 视频解码、控制、文件传输线程
│   ├── mcr_audio.py       # 双向声音
│   ├── mcr_discover.py    # 局域网设备发现
│   ├── mcr_share.py       # 互传记录与文字/文件落盘（文字按条保存）
│   ├── mcr_share_dialog.py # 互传窗口（Windows）
│   ├── mcr_devices.py     # 本机设备 ID 与已配对凭证
│   ├── mcr_log.py         # 滚动日志
│   └── requirements.txt
├── assets/                # 图标、Logo、托盘图
├── docs/screenshots/      # README 展示截图
├── tests/
│   ├── gui_smoke.py          # 离屏 GUI 冒烟测试（开发用）
│   ├── pair_persist_test.py  # 跨重启配对保留测试（隔离端口与数据目录）
│   ├── share_test.py         # 互传（文字/文件/文件夹，双向）端到端测试
│   └── keymap_quality_test.py # 键位设置、六档画质切换与渲染优化测试
└── tools/make_icons.py    # 图标生成脚本
```

## 快速开始

### 1. Mac 被控端（macOS 13 及以上）

1. 在项目根目录执行下面的命令编译（首次编译前先建好 `host/build` 目录），或者直接双击 `host/启动被控端.command` 自动编译并启动：

   ```bash
   mkdir -p host/build
   (cd host && ./build.sh)
   open host/build/MCodeRemoteHost.app
   ```

   也可以直接安装到「应用程序」：`(cd host && ./deploy.sh)`。

2. 首次启动按系统提示授予两项权限（菜单栏图标里也能看到权限状态，点击未授权项可跳到对应设置页）：
   - 系统设置 → 隐私与安全性 → **辅助功能** → 打开 guang's 远程被控端（列表里也可能显示为 MCodeRemoteHost）
   - 系统设置 → 隐私与安全性 → **录屏与系统录音** → 打开 guang's 远程被控端
3. 启动后会打开「guang's 远程被控端」主窗口（Dock 中也会出现图标）：显示等待连接 / 被控中状态、本机地址（可一键复制，如 `192.168.1.20:47800`）、已配对设备数量、每次连接需确认 / 同步剪贴板 / Windows 麦克风播放到（系统默认输出 / BlackHole）开关、辅助功能与屏幕录制权限状态，以及「断开当前连接」「打开互传窗口」「刷新显示器列表」「退出」等操作。
4. 顶部菜单栏同时保留「guang's 远程」图标（点击可打开主窗口，也有同样的菜单项）。**关闭主窗口（点红叉）不会退出程序**：Dock 图标会隐藏，程序继续只在菜单栏运行并保持监听；需要再次查看时点菜单栏图标 →「打开主窗口」，窗口和 Dock 图标会重新出现。退出请用主窗口 / 菜单栏的「退出 guang's 远程」或 ⌘Q。

> 被控端没有做 Apple 公证。如果 macOS 提示无法打开或已损坏，执行 `xattr -cr /Applications/MCodeRemoteHost.app`，或在「系统设置 → 隐私与安全性」里点「仍要打开」。
>
> 重新编译 / 重新部署后，如果签名发生变化（回退到 ad-hoc 签名），macOS 会作废已授权的辅助功能与录屏权限，需要把这两个开关分别关掉再重新打开。使用仓库里固定的签名证书（`host/signing/`）时重编译不需要重新授权。

### 2. Windows 主控端

**方式 A：源码运行（推荐先用这个确认能跑通）**

1. 安装 Python 3.12（64 位，安装时勾选 **Add python.exe to PATH**）。
2. 把 `client/` 整个文件夹（`assets/` 可一并放在同级，或用方式 B 打包进去）复制到 Windows，双击 `run.bat`。首次运行会自动创建 `.venv` 并通过清华镜像安装依赖（约 1–3 分钟，失败时自动改用官方源重试）。如果程序刚启动就退出，`run.bat` 会自动改用控制台方式重跑并停住显示错误信息；也可以直接双击 `run_debug.bat` 查看详细日志。
3. 在顶部「发现设备」下拉框里选择自动搜索到的 Mac；或者手动在「Mac 地址」填入 Mac 主窗口 / 菜单栏显示的地址（如 `192.168.1.20:47800`），点「连接」。
4. 首次连接时，Mac 会弹出「配对确认」窗口并显示 6 位数字，Windows 客户端也会弹出同一组数字；核对两端一致后，分别在 Windows 点「数字一致，继续」、在 Mac 点「允许连接」完成配对（数字不一致请点取消 / 拒绝）。之后同一台 Windows 再连接无需再确认。

**方式 B：打包成单个 exe（在 Windows 上执行）**

> 本仓库在 macOS 上开发，PyInstaller 不能跨平台生成 Windows exe，所以 **exe 必须在 Windows 上打包**；打包脚本与配置已经写好，但尚未在真实 Windows 环境验证过产物。

1. 先在 Windows 上双击一次 `run.bat`，准备好 `.venv` 和依赖（确认能正常连接）。
2. 双击 `client/build_exe.bat`：会检查 / 安装 PyInstaller，执行 `guangs_remote.spec`（内嵌 `assets/` 与 `PySide6.QtMultimedia`、`av`、`numpy`、`cryptography`）生成单文件程序，并复制为 `client\dist\guang's 远程.exe`。
3. 把这个 exe 复制到任意 Windows 电脑双击即可运行，无需安装 Python。重复双击同一 exe 时，如果已有实例在运行，只会把已有窗口唤到前台，不会重复启动。日志位于 `%LOCALAPPDATA%\MCodeRemote\logs\client.log`。

## 操作说明

- **鼠标**：移动 / 左键 / 右键 / 中键 / 双击 / 拖拽 / 滚轮。滚轮方向与预期相反时，点亮工具栏的「滚轮反向」。
- **键盘 / 键位映射**：Tab / Shift+Tab 等按键也会原样发给 Mac（不会被本地控件焦点切换吞掉）。默认 Windows 按键自动映射为 Mac 键位：**Ctrl → Command**、**Alt → Option**、**Win → Control**，Shift 不变。例如 Ctrl+A / C / V / Z 对应 Mac 的 Cmd+A / C / V / Z。点击工具栏「键位…」可修改这三个修饰键对应的 Mac 修饰键（Command / Control / Option / Shift / 不映射），也可以添加单键映射：点击左侧「Windows 按键」和右侧「映射为 Mac 按键」后分别按下要对应的键，保存后在连接中立即生效并写入本机设置。
- **中文输入**：Windows 输入法上屏的文字（含中文、emoji）以文字提交方式注入 Mac，不受 Mac 输入法影响；普通字母数字走物理按键（若 Mac 当前是中文输入法，物理字母会进入 Mac 的中文输入法，与在 Mac 上直接打字一致）。
- **剪贴板**：文字 / 图片 / 文件 / 文件夹自动双向同步。Windows 复制 → Mac 直接 Cmd+V；Mac 复制 → Windows 直接 Ctrl+V。Mac 端落地位置为 `~/Library/Caches/MCodeRemote/Clipboard/<uuid>/`，Windows 端为临时目录（自动清理）。Windows → Mac 的自动剪贴板写入只在本机生效，不参与 iPhone 通用剪贴板（避免频繁触发 iPhone 的「从这台电脑粘贴」提示）；Mac 自己按 Cmd+C 和 iPhone 上复制仍会照常经系统通用剪贴板互通。互传内容不会写入共享剪贴板。
- **互传**：点击 Windows 工具栏的「互传」按钮（或 Mac 菜单栏「打开互传窗口（文件 / 文字）…」）打开互传窗口，两端都可发送文字（支持多行，Ctrl+Enter 发送）、文件和文件夹；记录列表显示方向、时间与状态（发送中… / 已发出 / 已送达 / 发送失败）。收到的文字按条保存为 `texts/年-月-日-时间-随机.txt`，文件保存到 `files/`（同名自动改名为 `名字 (1).ext`），窗口里的「打开保存文件夹」可直接打开存储位置。保存目录：Mac 为 `~/Library/Application Support/MCodeRemote/share/`，Windows 为 `%APPDATA%\MCodeRemote\share\`。互传独立于剪贴板同步，关闭剪贴板同步后仍可正常使用。
- **声音**：勾选「Mac 声音」把 Mac 的系统声音传回 Windows 播放；勾选「麦克风」把 Windows 麦克风的声音送到 Mac 播放。若 Windows 电脑没有麦克风输入设备，「麦克风」勾选框会自动置灰。
- **画质 / 显示器**：工具栏可切换六档画质与显示器，F11 全屏（全屏时自动隐藏工具栏和状态栏，右上角悬浮「退出全屏」按钮：进入全屏先短暂显示约 2.6 秒后自动隐藏，鼠标划过右上角热区才再次出现，鼠标停在按钮上时不会消失；也可按 F11 退出）。默认「均衡 1600·30fps」；如果 Windows 电脑仍然卡或发热，优先选「省流 960·15fps」或「流畅 1280·20fps」，画质下拉框的提示会显示当前实际编码分辨率和帧率。窗口隐藏到托盘或最小化时会自动暂停视频解码，恢复窗口后自动继续。
- **自动重连**：连接意外中断后状态栏会显示「连接中断，x 秒后自动重连…」，重连间隔逐步退避（0.6s → 1.2s → 2s → 3s → 5s → 8s），最多次数 30 次；被 Mac 端主动断开、或用户自己点「断开」时不会重连。
- **托盘**：关闭窗口会最小化到托盘；托盘图标右键可显示主窗口、连接 / 断开、退出。地址、画质、键位映射、滚轮反向、剪贴板与声音开关等设置会自动记住。
- **单实例**：打包好的 exe（或 `run.bat` / `main.py`）每次启动前先检查是否已有客户端在运行；已有则直接把已有窗口带到前台（最小化到托盘时也会恢复显示）并退出，不会再开第二个实例；进程异常退出残留的锁文件会在下次启动时自动识别清理。
- **发现设备**：启动后自动搜索，每 4 秒刷新一次，也可点「搜索」手动广播；发现列表里已配对设备标注「已配对」，新设备标注「新设备 · 需确认」，选中即填入地址并尝试连接。

## 安全说明（请务必阅读）

- 无云端中转，数据只在局域网内直连。握手使用 X25519 ECDH → HKDF-SHA256 派生会话密钥，控制 / 视频 / 文件 / 音频通道全部使用 ChaCha20-Poly1305 加密（每条消息带单调递增计数器 nonce）。
- 设备配对（协议 v3）：首次连接时双方各自用本次握手会话密钥派生 6 位 SAS 数字（HKDF `pair-sas`，不在网络上传输），两端核对一致并分别确认后完成配对（120 秒内有效）；配对成功后双方保存设备级长期密钥，下次握手用 HMAC 证明身份（`mcr-client-v1` / `mcr-host-v1` 绑定双方随机数），不传输原始密钥。客户端与被控端需同为 v3 版本，旧版客户端会被明确提示「被控端版本过旧」。
- 端口：`47800` 控制、`47801` 视频、`47802` 文件、`47803` 音频，`47899/UDP` 用于局域网设备发现。Mac 防火墙首次可能询问是否允许传入连接，请选择允许。
- 如实说明的限制：
  - 被控端监听 `0.0.0.0`（所有本机接口），**没有 IP 白名单**：同一局域网内任何设备都能发起连接请求。
  - 配对采用 SAS 数字比对（不是 PAKE）：若存在主动中间人，两端各自与中间人握手会得到不同的会话密钥，屏幕上的 6 位数字大概率不一致（两端恰好算出同一数字的概率约为百万分之一）。请务必先核对两端数字一致再点确认；不要在公共 Wi-Fi 下配对或关闭「每次连接需确认」。
  - 同一个被控端同一时刻只处理一个配对请求，配对结束后同一 IP 有 3 秒冷却，避免配对弹窗被并发连接刷屏；默认调试日志不记录 SAS（自动化测试需显式设置 `MCR_TEST_PAIR_CODE_LOG=1` 才输出 `sas=`，测试用 `MCR_TEST_AUTO_ALLOW_PAIRING=1` 自动放行被控端确认，正式运行不要设置这两个变量）。
  - 上传配额：单次上传最多 4 GB、5000 个文件，并要求磁盘至少保留 256 MB 空闲空间；剪贴板临时文件保留 3 天，并每 6 小时清理一次。
  - 准入门槛靠「每次连接需确认」（默认开启）：新设备必须在 Windows 与 Mac 两端核对同一组 6 位数字并分别确认才能配对，配对成功后该设备会保存密钥、之后免确认连接。**关闭「每次连接需确认」后，局域网内任何设备都能直接连上来**——请不要关闭，或只在可信网络短暂使用。
  - 不支持跨公网 / 内网穿透，仅建议在家庭 / 个人可信局域网使用；公共 Wi-Fi 下请退出被控端。
  - 已配对设备密钥保存在本机（Mac：`~/Library/Application Support/MCodeRemote/trusted_devices.json`（权限 0600），Windows：`%APPDATA%\MCodeRemote\devices.json`（已配对密钥用系统 DPAPI 加密保存，旧版明文文件在加载时自动迁移；文件本身依赖用户目录 ACL）或 `~/Library/Application Support/MCodeRemote/devices.json`），重启后保留；不再信任某台设备时在 Mac 菜单里点「清除所有已配对设备」。互传接收的文件与文字存放在 `MCodeRemote/share/`（Mac 为 Application Support，Windows 为 `%APPDATA%`），同样每一条单独保存，不会被覆盖。

## 已知限制

本项目主要在 Mac 上开发。Mac 被控端已在真机做过端到端实测（原画捕获、键鼠真实注入、剪贴板文字 / 图片 / 文件双向、Mac 系统声音回传、Windows 麦克风 PCM 播放到 Mac、SAS 数字比对配对流程、断线自动重连、Mac 端主动断开、跨重启配对保留、互传双向文字/文件/文件夹等）。

**Windows 真机尚未完整实测**（目前只验证了 win_amd64 依赖 wheel 解析、离屏 GUI 冒烟测试与协议层测试），以下行为可能需要真实 Windows 环境继续确认：

- Windows 资源管理器粘贴文件时的 CF_HDROP / 文件列表读取；
- Windows 微软拼音等输入法的上屏行为；
- 真实局域网 Wi-Fi 带宽 / 延迟下的原画流畅度（画质为固定档位，无自适应）；
- Windows 真机上的自定义键位注入效果与 CPU / 内存占用数值（Mac 端映射逻辑与协议下发已通过隔离测试，Windows 渲染优化与画质切换已通过离屏测试，但未在真实 Windows 电脑上测量占用）；
- Windows 端麦克风采集与播放的设备兼容性（开发机没有麦克风输入设备，只验证了无设备时的置灰逻辑与合成 PCM 的协议链路）；
- Windows 真机上的互传文件夹选择对话框、接收路径 `%APPDATA%\MCodeRemote\share` 与资源管理器打开行为（协议与离屏 GUI 已通过测试）；
- Windows 端 DPAPI 加密已配对密钥及旧明文自动迁移（macOS 上无法调用 DPAPI，仅验证了非 Windows 路径不回归，Windows 分支需真机确认）；
- Windows 下接收文件的非法文件名净化、保留设备名（CON / NUL / COM1 等）加前缀与大小写不敏感去重（单元测试在 macOS 上按 Windows 规则覆盖，未在真实 Windows NTFS 上端到端验证）；
- Mac 端用 BlackHole 虚拟声卡接收 Windows 麦克风的选项（开发机未安装 BlackHole，代码路径未实测，默认走系统默认输出）；
- `client/build_exe.bat` 打包出的 exe（脚本按 PyInstaller 官方写法编写，但本机没有 Windows / PyInstaller，未实际打包验证）。

其他限制：

- 仅支持 Windows 控制 Mac，不支持反向控制，也不支持 macOS / Linux 作为主控端；
- 被控端仅支持 macOS 13 及以上；
- 被控时 Mac 保持亮屏、不休眠（会话期间持有 IOPMAssertion），键鼠注入期间 Mac 端系统设置里需保持「辅助功能」授权。

## 开发与调试

- **重新部署被控端**：`(cd host && ./deploy.sh)` 会编译并安装到 `/Applications` 后启动。若本机还没有导入固定签名证书，`build.sh` 会从 `signing/mcr.p12` 导入，密码通过环境变量 `MCR_P12_PASS` 或本地被忽略的 `host/signing/p12.pass` 提供（都不提供时跳过导入并回退 ad-hoc 签名）。签名身份变化后如权限失效，可执行：
  ```bash
  tccutil reset Accessibility com.mcode.remotehost
  tccutil reset ScreenCapture com.mcode.remotehost
  ```
  再重启 App 按提示重新授权。
- **被控端调试日志 + 自动批准（仅测试用）**：
  ```bash
  launchctl setenv MCR_DEBUG 1
  launchctl setenv MCR_LOG_FILE /tmp/mcr_host_debug.log
  launchctl setenv MCR_AUTO_APPROVE 1
  open host/build/MCodeRemoteHost.app
  # 测完恢复默认（每次连接需确认）：
  launchctl unsetenv MCR_DEBUG
  launchctl unsetenv MCR_LOG_FILE
  launchctl unsetenv MCR_AUTO_APPROVE
  pkill -f MCodeRemoteHost
  ```
- **测试（使用隔离端口与数据目录，不会动正式配对/互传记录）**：
  - GUI 冒烟（需被控端以 `MCR_AUTO_APPROVE=1` 运行）：`QT_QPA_PLATFORM=offscreen MCR_TEST_HOST=127.0.0.1:47910 client/.venv/bin/python tests/gui_smoke.py`
  - 跨重启配对保留：`MCR_TEST_PORT=47900 MCR_TEST_DATA_DIR=/tmp/mcr_pair_persist_data client/.venv/bin/python tests/pair_persist_test.py`（测试自身会设置 `MCR_TEST_AUTO_ALLOW_PAIRING=1` 与 `MCR_TEST_PAIR_CODE_LOG=1` 并断言两端 SAS 一致；三个 GUI 测试都使用隔离的 QSettings 文件，不会读写正式设置）
  - Windows 文件名净化单测：`client/.venv/bin/python tests/filename_test.py`
  - 互传端到端（文字按条保存 / 文件 / 文件夹 / 双向 / 重名 / 异常上传）：`MCR_TEST_PORT=47910 MCR_TEST_DATA_DIR=/tmp/mcr_share_test_data client/.venv/bin/python tests/share_test.py`
  - 测试用 `MCR_DATA_DIR` 可把被控端/客户端的设备记录、互传历史重定向到临时目录；`MCR_TEST_SHARE_HOOK` 仅测试互传接口用（轮询一个 JSON 文件触发 Mac → Windows 发送）。
  - 被控端主窗口测试钩子（仅测试用）：`MCR_TEST_MAIN_SNAPSHOT=/tmp/main.png` 显示主窗口并渲染截图；再加 `MCR_TEST_MAIN_AUTOSEQ=1` 会自动「关窗口 → 重新打开」验证 Dock 图标隐藏（进程类型变为 UIElement）与恢复；`MCR_NO_PROMPT=1` 时既跳过权限提示也不显示主窗口（保持纯菜单栏运行）。
- **客户端测试钩子环境变量**：`MCR_AUTOCONNECT=地址:端口`（启动后自动连接）、`MCR_TEST_SHOT=路径`（窗口截图）、`MCR_TEST_QUIT=秒`（延时退出）。
- **客户端日志**：`%LOCALAPPDATA%\MCodeRemote\logs\client.log`（非 Windows 环境为 `~/.local/state/MCodeRemote/logs/client.log`），滚动保留 3 个 2MB 文件。
- **提交仓库前请注意**：不要提交 `host/signing/` 下的签名证书与私钥（`mcr.p12`、`*.pem`）、`client/.venv/`、`__pycache__/` 以及编译产物 `host/build/`、`build/compile.log`、`client/build/`、`client/dist/` 等本机文件；发布的 zip 里也不要包含 `host/signing/`。

## 声明

- 本项目为个人自用和学习交流用途，由 AI 辅助复刻编写，与网易及「UU 远程」官方没有任何关联。
- 软件按「现状」提供，不保证稳定性与兼容性，使用风险自负。

## 开源协议

本项目采用 [MIT License](LICENSE) 开源。
