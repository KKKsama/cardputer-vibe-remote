<p align="center">
  <img src="docs/media/icon.png" width="128" height="128" alt="Cardputer Vibe Remote Icon">
</p>

<h1 align="center">Cardputer Vibe Remote</h1>

<p align="center">
  <b>为 M5Stack CardputerZero 打造的口袋 AI Vibe Coding 语音遥控器 · 空中飞鼠 · 迷你无线键盘</b><br>
  跨 macOS &amp; Windows · 本地离线极速语音（0 API / 0 费用）· 网页可视化贴纸改键 · 8 只专属像素猫咪
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Hardware-M5Stack%20CardputerZero-38bdf8?style=flat-square" alt="CardputerZero">
  <img src="https://img.shields.io/badge/OS-macOS%20%7C%20Windows-84ff2e?style=flat-square" alt="macOS and Windows">
  <img src="https://img.shields.io/badge/ASR-SenseVoice%20Offline%20(0.3s)-f59e0b?style=flat-square" alt="Offline ASR">
  <img src="https://img.shields.io/badge/License-MIT-a855f7?style=flat-square" alt="MIT License">
</p>

<p align="center">
  <img src="docs/media/demo_handheld.gif" width="640" alt="Cardputer Vibe Remote 六合一动态演示">
</p>

---

## 核心特性

- **极速本地离线中文 / 中英混合语音（0 API · 0 费用）**
  - 内置电脑端一键安装 **SenseVoice（sherpa-onnx）** 离线识别引擎，约 `0.3s ~ 0.6s` 秒出字上屏，无需注册或付费。
  - **按住 `空格`**：对讲机式说话（内置 250ms 微动防抖 + 首尾按键咔哒声裁切），松手自动粘贴/发送。
  - **点按 `Tab`**：免提长句模式，手可松开，说完再按 `Tab` / `OK` / `空格` 发送，`DEL` / `Esc` 取消。
  - 可选填硅基流动云端 ASR Key，掌机按 **`M`** 一键切换本地离线 / 云端识别；按 **`E`** 切换「识别后自动回车发送」或「手动按 OK 确认」。

- **网页可视化贴纸改键控制台（`1 ~ 8` 自由定制）**
  - 打开本机 `http://127.0.0.1:18790` 即可在 1:1 CardputerZero 矢量贴纸图上可视化配置顶部零冲突区 **`1 ~ 8`**，保存后掌机 **3 秒自动同步**。
  - 支持 4 种跨平台动作类型（同一份配置切 Mac / Windows 自动适配键码）：
    1. **一键切应用 / 再按收纳（`switch`）**：支持自动扫描本机已装软件；应用已在前台时再按一次直接最小化/隐藏收纳，再按重新弹出并自动将光标聚焦到聊天输入框（适配 Antigravity、Cursor、VS Code、ChatGPT、微信等）。
    2. **内置跨平台动作（`key`）**：复制、粘贴、全选、清空输入框、撤销、重做、聚焦 AI 对话、终端中断、关闭/新建标签、切上个应用、显示桌面。
    3. **自由组合键（`combo`）**：支持按键盘直接录制，采用 `主修饰 (Mac:Cmd / Win:Ctrl)` 跨平台模型。
    4. **一键发送短语（`text`）**：高频 AI 指令一键上屏（如 `"继续，直接帮我改"`），可选自动回车。

- **8 只专属像素猫咪 + 按 `9` 速查浮层**
  - `1 ~ 8` 只要配置为「切应用」，切换过去自动更换专属像素猫咪与全屏主题色：**小白猫、蓝猫、起司猫、暹罗猫、大橘猫、三花猫、奶牛猫、玄猫**。
  - 按 **`9`** 随时呼出 `5 ~ 8` 自定义快捷键 2×2 速查浮层（浮层内直按 `5 ~ 8` 即可触发）。

- **Bongo Cat 键盘直通模式（按 `K` 进入）**
  - 发送系统原生虚拟键码，完整走 macOS / Windows 系统输入法（支持直接敲拼音选字打中文）与 CardputerZero `SYM` 层全部 32 个标点符号。
  - 右侧实时像素猫爪敲键盘动画（随当前应用同步 8 只猫花色），3ms 局部刷新零延迟。

- **竖握 / 横握空中飞鼠（按 `G` 进入）**
  - 基于板载 BMI270 6 轴陀螺仪 + 低延迟 UDP 注入，默认竖握（屏在右）单手操作：
    - `J` 左键（支持双击与长按拖拽）、`U` 右键、`Y / I` 渐进加速滚轮、`H / K` 调快/慢、`N` 空中抬鼠调手位、`B` 归中校准、`M` 换向、`V` 切横竖握。

- **实时无线麦克风（按 `V` 进入，可选进阶）**
  - 配合开源免费虚拟声卡（macOS `BlackHole 2ch` / Windows `VB-Cable`），20ms 低延迟 UDP 加密校验推流，在微信 / ChatGPT 语音对话中直接把掌机当无线麦克风使用。

- **零配置局域网发现 & 多设备秒切（按 `L` / `Q`）**
  - 同 Wi-Fi 自动发现所有在线 Mac / Windows 电脑，支持 Tailscale 远程连接；按 **`L`** 秒切电脑并自动同步目标机的 `1 ~ 8` 配置。
  - 按 **`Q`** 弹出二维码，新电脑扫码局域网直传下载客户端，通过 **6 位一次性安全配对码** 绑定。

---

## 界面预览

### 电脑端网页管理控制台（`http://127.0.0.1:18790`）
<p align="center">
  <img src="docs/media/web_console.png" width="880" alt="电脑端网页管理控制台">
</p>

### CardputerZero 掌机端实机画面（`320 × 170` 无损渲染）

| 主页（本地离线语音 + 小白猫） | 按 `9` 呼出 `5~8` 速查浮层 | 按 `K` Bongo Cat 键盘直通 |
| :---: | :---: | :---: |
| <img src="docs/media/screen_home.png" width="280" alt="主页"> | <img src="docs/media/screen_macro_hud.png" width="280" alt="5~8速查"> | <img src="docs/media/screen_keyboard.png" width="280" alt="键盘直通"> |

| 按 `G` 竖握空中飞鼠 + 雷达 | 按 `L` 多设备秒切（Mac/Win/TS） | 切到 `5~8` 应用自动换大橘猫 |
| :---: | :---: | :---: |
| <img src="docs/media/screen_airmouse.png" width="280" alt="竖握飞鼠"> | <img src="docs/media/screen_devices.png" width="280" alt="多设备切换"> | <img src="docs/media/screen_orange_cat.png" width="280" alt="大橘猫主题"> |

---

## 3 步快速上手

### 第 1 步：掌机端安装与启动
- **推荐**：在 CardputerZero 内置应用商店（AppStore）搜索并安装 **Vibe Remote**，从桌面图标直接启动。
- **手动开发部署**：将 `vibe_remote_zero.py` 放到 `/usr/local/bin/vibe-remote`（或 `~/.local/bin/vibe-remote`），将 `qr_mini.py`、`assets/*` 和 `downloads/*` 放到 `~/.local/share/vibe-remote/` 后运行即可（依赖 `python3-pil`、`python3-evdev`、`pipewire-bin`、`fonts-noto-cjk`）。

### 第 2 步：电脑端启动服务（支持 macOS & Windows）
- **方式 A（最省事）**：在掌机上按 **`Q`** 弹出二维码，用电脑浏览器访问屏幕上的局域网地址直接下载对应安装包；
- **方式 B（本仓库直接运行）**：
  - **macOS**：解压 `downloads/VibeRemote-macOS.zip` 并双击 `start_mac.command`（首次运行按系统提示授予「辅助功能」权限，随后自动打开 `http://127.0.0.1:18790`）。
  - **Windows**：解压 `downloads/VibeRemote-Windows.zip` 并双击 `start_win.bat`（首次弹窗点「是」放行局域网端口 `18790/18791`，若本机无 Python 会自动下载绿色便携版 Python 3.11 并静默后台启动）。
- 在自动打开的网页管理台点击 **「一键安装本地离线语音（免费）」**，约 1 分钟装完 228MB SenseVoice 模型即可永久离线使用。

### 第 3 步：安全配对并开用
1. 在电脑网页管理台点击 **「开启配对」** 生成 6 位一次性配对码；
2. 掌机按 **`L`** 选择你的电脑，输入 6 位配对码完成绑定；
3. 按住 **`空格`** 说话松手即上屏，按 **`1 ~ 8`** 切换应用或触发自定义快捷键！

---

## 掌机完整快捷键速查表

### 主模式（语音与遥控）

| 按键 | 功能说明 |
| :--- | :--- |
| **`1 ~ 4`** | 默认一键切应用 / 再按收纳（可在网页端自定义任意动作） |
| **`5 ~ 8`** | 扩展自定义区：内置跨平台动作 / 组合键 / 短语 / 额外应用 |
| **`9`** | 弹出 / 关闭 `5 ~ 8` 自定义快捷键 2×2 速查浮层 |
| **按住 `Space`** | 对讲机式说话，松手自动识别并上屏 |
| **点按 `Tab`** | 免提长句说话（再按 `Tab` / `OK` / `Space` 发送，`DEL` / `Esc` 取消） |
| **`K`** | 进入 **Bongo Cat 键盘直通模式**（短按 `Esc` 返回） |
| **`G`** | 进入 **空中飞鼠模式**（短按 `Esc` 返回） |
| **`V`** | 进入 **实时无线麦克风模式**（需安装 BlackHole 2ch / VB-Cable） |
| **`L`** | 打开 **多设备切换列表**（Mac / Windows / Tailscale 秒切） |
| **`Q`** | 打开 **二维码局域网直传下载页**（添加新电脑） |
| **`OK` / `DEL`** | 发送回车（Enter） / 退格（Backspace，录音中为取消录音） |
| **`Y` / `N`** | **AI 审核一键同意 / 拒绝**（终端发 Enter/Esc，Antigravity 等 IDE 自动点确认/取消按钮，兜底 Cmd/Ctrl+Enter 与 Esc） |
| **`R` / `U`** | 清空掌机本地预览草稿 / 发送撤销（`Cmd+Z` / `Ctrl+Z`） |
| **`T` / `H`** | 切换上一个应用（`Cmd+Tab` / `Alt+Tab`） / 显示桌面 |
| **`E` / `M`** | 切换「自动回车 / 手动 OK 发送」 / 切换「本地离线 / 云端语音」 |
| **`F / X / Z / C`** | 方向键 `↑` `↓` `←` `→` |
| **`A / S / D`** | 系统静音 / 音量 - / 音量 + |
| **短按 / 长按 `Esc`** | 取消录音或退出子模式 / 长按 1 秒退出 App |

### 空中飞鼠模式（按 `G` 进入）

| 按键 | 功能说明 |
| :--- | :--- |
| **手腕摆动** | BMI270 陀螺仪体感移动光标 |
| **`J` / `U`** | 鼠标左键（支持双击与长按拖拽） / 鼠标右键 |
| **`Y` / `I`** | 向上 / 向下渐进加速滚轮 |
| **`N` / `B`** | 按住空中抬鼠调手位 / 单按归中校准 |
| **`H` / `K`** | 灵敏度加快 / 减慢 |
| **`M` / `V`** | 切换手腕方向 / 切换竖握与横握 |

---

## 项目结构

```text
cardputer-vibe-remote/
├── vibe_remote_zero.py       # CardputerZero 掌机端主程序（帧缓冲 UI / 录音 / 飞鼠 / 直通）
├── vibe_remote_mac.py        # macOS 端后台服务 + 网页管理控制台 + CoreGraphics 注入
├── vibe_remote_win.py        # Windows 端后台服务 + 网页管理控制台 + Win32 SendInput 注入
├── qr_mini.py                # 零依赖纯 Python QR 编码器
├── start_mac.command         # macOS 双击启动脚本
├── start_win.bat             # Windows 静默启动脚本（自动放行防火墙与便携 Python）
├── scripts/build_zips.py     # 一键重打双端 downloads/*.zip 安装包
├── assets/                   # 掌机像素猫咪与复古 CRT 素材
├── downloads/                # 供掌机局域网扫码直传的双端安装包
└── docs/media/               # 图标、脱敏截图与动态演示 GIF
```

---

## 隐私与使用边界说明

- 本项目为**面向个人极客与开发者的开源局域网工具**，默认所有语音识别均在你的电脑本地离线完成，不上传第三方服务器；仅当你主动配置并按 `M` 切换到云端 ASR 时才会调用第三方识别接口。
- 掌机与电脑端采用局域网 HTTP / UDP 通信并配合 6 位一次性配对码与令牌校验，**建议仅在受信任的家庭/个人局域网或 Tailscale 私有内网中使用**，请勿暴露到公网或不受信任的公共 Wi-Fi。

---

## 致谢与许可

- 离线语音模型：[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) & SenseVoice
- 作者：**penn**
- 开源协议：[MIT License](LICENSE)
