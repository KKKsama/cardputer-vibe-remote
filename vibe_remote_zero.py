#!/usr/bin/env python3
"""Cardputer Zero 端 Vibe Remote v1.0
特点：
- 同 Wi-Fi 局域网 UDP 自动发现电脑（零配置即连，同时兼容 Tailscale 远程）
- 按住 [空格] 对讲机式说话，松开电脑端 0.3s 本地离线极速识别并发送（0 API）
- 按 M 可选切换 本地ASR / 云端ASR，按 E 切换 自动发 / 手动发
- 1~4 一键切换电脑应用，OK 回车，DEL 退格，T 切窗，+/- 调音量，长按 ESC 退出
"""

import array
import hashlib
import hmac
import json
import math
import os
import queue
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

def _resolve_share_dir() -> Path:
    """多路径查找资源目录：开发覆盖 ~/.local/share → 商店标准目录 /usr/share/APPLaunch/apps → /usr/share → 源码同级目录。"""
    candidates = [
        Path.home() / ".local" / "share" / "vibe-remote",
        Path("/usr/share/APPLaunch/apps/vibe-remote"),
        Path("/usr/share/vibe-remote"),
        Path(__file__).resolve().parent,
    ]
    for p in candidates:
        if p.exists() and (
            (p / "cat_idle.png").exists()
            or (p / "assets" / "cat_idle.png").exists()
            or (p / "qr_mini.py").exists()
            or (p / "downloads").exists()
        ):
            return p
    return candidates[1] if candidates[1].exists() else candidates[0]


SHARE_DIR = _resolve_share_dir()
for _sp in (
    Path(__file__).resolve().parent,
    Path("/usr/share/APPLaunch/apps/vibe-remote"),
    Path("/usr/share/vibe-remote"),
    SHARE_DIR,
):
    if _sp.exists() and str(_sp) not in sys.path:
        sys.path.append(str(_sp))
try:
    import qr_mini
except Exception:
    qr_mini = None

PAIR_HTTP_PORT = 18792

import evdev
from evdev import ecodes
from PIL import Image, ImageDraw, ImageFont

W, H = 320, 170
FB_PATH = os.environ.get("APPLAUNCH_LINUX_FBDEV_DEVICE") or os.environ.get("LV_LINUX_FBDEV_DEVICE") or "/dev/fb0"
CONFIG_PATH = Path.home() / ".config" / "vibe-remote" / "config.json"


def _pick_font(candidates: tuple) -> str:
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[0]


FONT_REG = _pick_font((
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
))
FONT_MED = _pick_font((
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Medium.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
))
RAW_WAV = "/tmp/vibe_rec_raw.wav"
DISCOVERY_PORT = 18791

# 键盘直通模式：按 Cardputer Zero (tca8418_keypad_m5stack_keymap.map) 原生逻辑映射
# 普通层 (a-z, 0-9, Space) + SYM 层 32 个原生符号键码
EVDEV_CHAR_MAP = {
    ecodes.KEY_A: ("a", "A"), ecodes.KEY_B: ("b", "B"), ecodes.KEY_C: ("c", "C"),
    ecodes.KEY_D: ("d", "D"), ecodes.KEY_E: ("e", "E"), ecodes.KEY_F: ("f", "F"),
    ecodes.KEY_G: ("g", "G"), ecodes.KEY_H: ("h", "H"), ecodes.KEY_I: ("i", "I"),
    ecodes.KEY_J: ("j", "J"), ecodes.KEY_K: ("k", "K"), ecodes.KEY_L: ("l", "L"),
    ecodes.KEY_M: ("m", "M"), ecodes.KEY_N: ("n", "N"), ecodes.KEY_O: ("o", "O"),
    ecodes.KEY_P: ("p", "P"), ecodes.KEY_Q: ("q", "Q"), ecodes.KEY_R: ("r", "R"),
    ecodes.KEY_S: ("s", "S"), ecodes.KEY_T: ("t", "T"), ecodes.KEY_U: ("u", "U"),
    ecodes.KEY_V: ("v", "V"), ecodes.KEY_W: ("w", "W"), ecodes.KEY_X: ("x", "X"),
    ecodes.KEY_Y: ("y", "Y"), ecodes.KEY_Z: ("z", "Z"),
    ecodes.KEY_1: ("1", "!"), ecodes.KEY_2: ("2", "@"), ecodes.KEY_3: ("3", "#"),
    ecodes.KEY_4: ("4", "$"), ecodes.KEY_5: ("5", "%"), ecodes.KEY_6: ("6", "^"),
    ecodes.KEY_7: ("7", "&"), ecodes.KEY_8: ("8", "*"), ecodes.KEY_9: ("9", "("),
    ecodes.KEY_0: ("0", ")"),
    ecodes.KEY_SPACE: (" ", " "),
    # Cardputer Zero 原生 SYM 层 32 个符号 (来自 /usr/share/keymaps/tca8418_keypad_m5stack_keymap.map)
    26: ("!", "!"),   # KEY_LEFTBRACE
    27: ("@", "@"),   # KEY_RIGHTBRACE
    39: ("#", "#"),   # KEY_SEMICOLON
    40: ("$", "$"),   # KEY_APOSTROPHE
    41: ("%", "%"),   # KEY_GRAVE
    43: ("^", "^"),   # KEY_BACKSLASH
    51: ("&", "&"),   # KEY_COMMA
    52: ("*", "*"),   # KEY_DOT
    53: ("(", "("),   # KEY_SLASH
    94: (")", ")"),   # KEY_MUHENKAN
    55: ("~", "~"),   # KEY_KPASTERISK
    69: ("`", "`"),   # KEY_NUMLOCK
    70: ("_", "_"),   # KEY_SCROLLLOCK
    71: ("-", "-"),   # KEY_KP7
    72: ("+", "+"),   # KEY_KP8
    73: ("=", "="),   # KEY_KP9
    74: ("[", "["),   # KEY_KPMINUS
    75: ("]", "]"),   # KEY_KP4
    76: ("{", "{"),   # KEY_KP5
    77: ("}", "}"),   # KEY_KP6
    79: (";", ";"),   # KEY_KP1
    80: (":", ":"),   # KEY_KP2
    81: ("'", "'"),   # KEY_KP3
    82: ('"', '"'),   # KEY_KP0
    83: ("<", "<"),   # KEY_KPDOT
    85: (">", ">"),   # KEY_ZENKAKUHANKAKU
    86: ("\\", "\\"), # KEY_102ND
    89: ("|", "|"),   # KEY_RO
    90: (",", ","),   # KEY_KATAKANA
    91: (".", "."),   # KEY_HIRAGANA
    92: ("/", "/"),   # KEY_HENKAN
    93: ("?", "?"),   # KEY_KATAKANAHIRAGANA
}


def load_font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def rgb888_to_rgb565_bytes(img: Image.Image) -> bytes:
    rgb = img.convert("RGB").tobytes()
    out = array.array("H")
    out.fromlist([
        ((rgb[i] & 0xF8) << 8) | ((rgb[i + 1] & 0xFC) << 3) | (rgb[i + 2] >> 3)
        for i in range(0, len(rgb), 3)
    ])
    return out.tobytes()


def find_keyboard():
    preferred = "/dev/input/by-path/platform-3f804000.i2c-event"
    if os.path.exists(preferred):
        return evdev.InputDevice(preferred)
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        caps = dev.capabilities()
        if ecodes.EV_KEY in caps and ecodes.KEY_SPACE in caps[ecodes.EV_KEY]:
            return dev
    raise RuntimeError("未找到 Cardputer Zero 键盘设备")


def _get_zero_lan_ip() -> str:
    """获取掌机在当前 Wi-Fi 下的真实局域网 IP（跳过 lo/Meta/tailscale）。"""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=2).stdout
        for line in out.splitlines():
            if " lo " in line or " Meta " in line or " tailscale" in line:
                continue
            parts = line.split()
            if "inet" in parts:
                ip = parts[parts.index("inet") + 1].split("/")[0]
                if not ip.startswith("127.") and not ip.startswith("198.18."):
                    return ip
    except Exception:
        pass
    return "127.0.0.1"


PAIR_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cardputer Vibe Remote — 电脑端配对下载</title>
<style>
  body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:#0f141e;color:#e2e8f0;max-width:520px;margin:36px auto;padding:0 18px}
  h2{margin:0 0 8px;color:#fff;font-size:22px}
  .sub{color:#94a3b8;font-size:14px;margin-bottom:22px;line-height:1.5}
  .card{background:#182132;border:1px solid #2a3954;border-radius:14px;padding:18px;margin-bottom:14px}
  .btn{display:block;text-align:center;text-decoration:none;padding:13px 16px;border-radius:10px;font-weight:600;font-size:15px;margin-bottom:10px;background:#263449;color:#e2e8f0;border:1px solid #384b68}
  .btn.primary{background:#3b82f6;color:#fff;border-color:#60a5fa}
  .btn:hover{opacity:.92}
  .step{font-size:13px;color:#cbd5e1;line-height:1.7;margin:6px 0}
  .tag{display:inline-block;padding:2px 8px;border-radius:99px;font-size:12px;background:#164e63;color:#67e8f9;margin-bottom:10px}
  .cmd-box{background:#0b1120;border:1px solid #334155;border-radius:10px;padding:12px;margin:10px 0 12px}
  .cmd-title{font-size:12px;color:#6ee7b7;font-weight:600;margin-bottom:6px}
  .cmd-row{display:flex;gap:8px;align-items:center}
  .cmd-code{flex:1;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;color:#f8fafc;background:#111827;padding:8px 10px;border-radius:6px;overflow-x:auto;white-space:nowrap;border:1px solid #1e293b}
  .copy-btn{padding:8px 12px;border-radius:6px;border:1px solid #38bdf8;background:#0284c7;color:#fff;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap}
  .copy-btn.ok{background:#16a34a;border-color:#4ade80}
  .note{font-size:12px;color:#94a3b8;line-height:1.55;margin-top:6px}
</style>
</head>
<body>
  <div class="tag">来自 Cardputer Zero 局域网直传</div>
  <h2>连接你的电脑</h2>
  <div class="sub">下载或运行对应系统的轻量客户端，掌机将自动发现并配对。</div>
  <div class="card">
    <a id="btnWin" class="btn" href="/download/win">下载 Windows 版（VibeRemote-Windows.zip）</a>
    <div id="macCmdBox" class="cmd-box">
      <div class="cmd-title">macOS 推荐：一键安装（零安全拦截弹窗 · 3 秒启动）</div>
      <div class="cmd-row">
        <div id="macCmd" class="cmd-code">curl -sL __BASE_URL__/install-mac.sh | bash</div>
        <button id="btnCopyMac" class="copy-btn" type="button" onclick="copyMacCmd()">复制命令</button>
      </div>
      <div class="note">打开 Mac「终端」粘贴回车即可自动安装并弹出设置页（首次运行若弹出辅助功能授权提示，勾选即可）。</div>
    </div>
    <a id="btnMac" class="btn" href="/download/mac">备用：下载 macOS 压缩包（VibeRemote-macOS.zip）</a>
    <div class="note">如通过压缩包双击提示「无法验证」，请打开 <b>系统设置 → 隐私与安全性</b>，点击底部的 <b>「仍要打开」</b>（仅首次需要）。</div>
  </div>
  <div class="card">
    <div class="step"><b>第 1 步</b>：Windows 解压双击 <code>start_win.bat</code>（首次弹窗点“是”自动放行防火墙）；macOS 推荐直接复制上方命令在终端运行。</div>
    <div class="step"><b>第 2 步</b>：浏览器会自动打开电脑设置页（首次按提示勾选辅助功能或输入 6 位配对码）。</div>
    <div class="step"><b>第 3 步</b>：掌机屏幕会自动检测到本机上线，按 <b>OK</b> 即可开始语音 / 键盘 / 飞鼠控制！</div>
  </div>
<script>
  const ua = navigator.userAgent.toLowerCase();
  if (ua.includes('win')) document.getElementById('btnWin').classList.add('primary');
  else if (ua.includes('mac')) document.getElementById('btnMac').classList.add('primary');
  else document.getElementById('btnWin').classList.add('primary');
  function copyMacCmd() {
    const txt = document.getElementById('macCmd').textContent;
    const btn = document.getElementById('btnCopyMac');
    const done = () => { btn.textContent = '已复制 ✓'; btn.classList.add('ok'); setTimeout(() => { btn.textContent = '复制命令'; btn.classList.remove('ok'); }, 2000); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done).catch(() => fallbackCopy(txt, done));
    } else { fallbackCopy(txt, done); }
  }
  function fallbackCopy(txt, cb) {
    const ta = document.createElement('textarea');
    ta.value = txt; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); cb(); } catch (e) {}
    document.body.removeChild(ta);
  }
</script>
</body>
</html>
"""


def start_pair_http_server(on_peer_ip=None):
    """掌机内置微型局域网下载服务（端口 18792），用于新电脑零外链一键下载配对，并自动记住跨子网访客 IP。"""
    dl_dir = SHARE_DIR / "downloads"

    class PairHandler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            try:
                self.connection.settimeout(10.0)
            except Exception:
                pass
        def log_message(self, fmt, *args):
            pass

        def _remember_client(self):
            if not on_peer_ip:
                return
            ip = self.client_address[0]
            if ip and not ip.startswith(("127.", "198.18.", "::")):
                try:
                    on_peer_ip(ip)
                except Exception:
                    pass

        def do_GET(self):
            self._remember_client()
            raw_host = (self.headers.get("Host") or "").strip()
            # 严格校验 Host 头，仅允许合法 IPv4/主机名与端口，彻底杜绝 HTML / Shell 命令注入
            safe_host = ""
            if raw_host and len(raw_host) <= 64 and all(c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-:" for c in raw_host):
                safe_host = raw_host
            if not safe_host:
                safe_host = f"{_get_zero_lan_ip()}:{PAIR_HTTP_PORT}"
            base_url = f"http://{safe_host}"
            if self.path in ("/", "/index.html"):
                raw = PAIR_HTML.replace("__BASE_URL__", base_url).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/install-mac.sh":
                script = (
                    "#!/bin/bash\n"
                    "set -e\n"
                    'DEST="$HOME/VibeRemote"\n'
                    'mkdir -p "$DEST"\n'
                    'TMPDIR_VIBE="$(mktemp -d /tmp/vibe_mac_XXXXXX)"\n'
                    'TMPZIP="$TMPDIR_VIBE/pkg.zip"\n'
                    "trap 'rm -rf \"$TMPDIR_VIBE\"' EXIT\n"
                    'echo "[Vibe Remote] 正在从掌机局域网直传下载 macOS 客户端..."\n'
                    f'curl -fsSL "{base_url}/download/mac" -o "$TMPZIP"\n'
                    'unzip -qo "$TMPZIP" -d "$DEST"\n'
                    'if [ -f "$DEST/VibeRemote-macOS/vibe_remote_mac.py" ]; then\n'
                    '  cp -f "$DEST/VibeRemote-macOS/vibe_remote_mac.py" "$DEST/vibe_remote_mac.py"\n'
                    '  cp -f "$DEST/VibeRemote-macOS/start_mac.command" "$DEST/start_mac.command" 2>/dev/null || true\n'
                    'fi\n'
                    'pkill -f "$DEST/vibe_remote_mac.py" 2>/dev/null || true\n'
                    'sleep 0.4\n'
                    'nohup /usr/bin/python3 "$DEST/vibe_remote_mac.py" >/dev/null 2>&1 </dev/null &\n'
                    'sleep 1.2\n'
                    'echo "[Vibe Remote] 启动成功！正在打开设置页 http://127.0.0.1:18790"\n'
                    'open "http://127.0.0.1:18790" 2>/dev/null || true\n'
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(script)))
                self.end_headers()
                self.wfile.write(script)
                return
            if self.path in ("/download/win", "/download/mac"):
                fname = "VibeRemote-Windows.zip" if self.path.endswith("/win") else "VibeRemote-macOS.zip"
                fpath = dl_dir / fname
                if not fpath.exists():
                    self.send_error(404, "package not found")
                    return
                raw = fpath.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_error(404)

    def _serve():
        try:
            srv = ThreadingHTTPServer(("0.0.0.0", PAIR_HTTP_PORT), PairHandler)
            srv.serve_forever()
        except Exception:
            pass

    threading.Thread(target=_serve, daemon=True).start()


def _get_broadcast_targets() -> list:
    targets = []
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=2).stdout
        for line in out.splitlines():
            if " brd " in line and " lo " not in line and " Meta " not in line:
                parts = line.split()
                if "brd" in parts:
                    brd = parts[parts.index("brd") + 1]
                    if brd not in targets:
                        targets.append(brd)
    except Exception:
        pass
    if "255.255.255.255" not in targets:
        targets.append("255.255.255.255")
    return targets


def _get_tailscale_peer_ips() -> list:
    """若本机运行着 Tailscale，自动获取所有在线节点的 100.x IP，用于跨网段/公司 VLAN 隔离时自动发现电脑。"""
    ips = []
    try:
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=1.5).stdout
        data = json.loads(out)
        for p in (data.get("Peer") or {}).values():
            if not p.get("Online"):
                continue
            for ip in (p.get("TailscaleIPs") or []):
                if "." in ip and ip not in ips:
                    ips.append(ip)
                    break
    except Exception:
        pass
    return ips


def discover_lan_hosts(timeout: float = 1.1, extra_ips=None) -> list:
    """发现所有在线电脑：同 Wi-Fi 广播 + 已配对跨子网内网 IP 单播 + Tailscale 在线节点（优先内网直连去重）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.25)
    found = {}
    targets = _get_broadcast_targets()
    ts_ips = _get_tailscale_peer_ips()
    all_targets = list(targets)
    for ip in (extra_ips or []):
        if ip and ip not in all_targets:
            all_targets.append(ip)
    for ip in ts_ips:
        if ip not in all_targets:
            all_targets.append(ip)
    try:
        deadline = time.monotonic() + timeout
        sent_second = False
        for t in all_targets:
            try:
                sock.sendto(b"VIBE_REMOTE_DISCOVER", (t, DISCOVERY_PORT))
            except Exception:
                pass
        while time.monotonic() < deadline:
            if not sent_second and (deadline - time.monotonic()) < (timeout - 0.18):
                sent_second = True
                for t in all_targets:
                    try:
                        sock.sendto(b"VIBE_REMOTE_DISCOVER", (t, DISCOVERY_PORT))
                    except Exception:
                        pass
            try:
                data, addr = sock.recvfrom(1024)
                info = json.loads(data.decode("utf-8"))
                # 优先使用 UDP 回包的真实源 IP，避免电脑开着 TUN 时误报 198.18.x.x
                ip = addr[0]
                port = int(info.get("port", 18790))
                url = f"http://{ip}:{port}"
                host_id = str(info.get("host_id") or "")
                is_ts = ip.startswith("100.")
                item = {
                    "host": info.get("host", ip),
                    "os": info.get("os", "mac"),
                    "ip": ip,
                    "mac_url": url,
                    "host_id": host_id,
                    "pairing_open": bool(info.get("pairing_open", False)),
                    "remote": is_ts,
                }
                # 同一台电脑（同 host_id）同时从局域网和 Tailscale 回包时，优先保留局域网低延迟地址
                key = host_id or url
                if key not in found or (found[key].get("remote") and not is_ts):
                    found[key] = item
            except socket.timeout:
                continue
            except Exception:
                continue
        # 局域网设备排在前面，Tailscale 远程设备排在后面
        return sorted(found.values(), key=lambda x: (1 if x.get("remote") else 0, x["host"]))
    finally:
        sock.close()


def discover_lan_host(timeout: float = 1.1):
    hosts = discover_lan_hosts(timeout=timeout)
    return hosts[0] if hosts else None


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_w: int, max_lines: int = 3) -> list:
    lines = []
    cur = ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            if len(lines) >= max_lines:
                break
            continue
        test = cur + ch
        if draw.textlength(test, font=font) > max_w and cur:
            lines.append(cur)
            cur = ch
            if len(lines) >= max_lines:
                break
        else:
            cur = test
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines


class VibeRemoteApp:
    def __init__(self, cfg: dict):
        if not isinstance(cfg, dict):
            cfg = {}
        self.cfg = cfg
        raw_url = cfg.get("mac_url")
        self.mac_url = (raw_url.strip().rstrip("/") if isinstance(raw_url, str) else "")
        self.mac_host = urllib.parse.urlparse(self.mac_url).hostname if self.mac_url else None
        self.remote_url = self.mac_url
        self.token = str(cfg.get("token") or "") if isinstance(cfg.get("token"), str) else ""
        self.host_id = str(cfg.get("host_id") or "") if isinstance(cfg.get("host_id"), str) else ""
        raw_dt = cfg.get("device_tokens")
        self.device_tokens = {str(k): str(v) for k, v in raw_dt.items() if isinstance(k, str) and isinstance(v, str) and v} if isinstance(raw_dt, dict) else {}
        if self.host_id and self.token:
            self.device_tokens.setdefault(self.host_id, self.token)
        self.host_name = str(cfg.get("host_name") or "Mac")
        self.host_os = str(cfg.get("host_os") or "mac")
        raw_kips = cfg.get("known_ips")
        self.known_ips = [str(ip) for ip in raw_kips if isinstance(ip, str) and ip][:16] if isinstance(raw_kips, list) else []
        self.session_gen = 1
        self.dev_mode = False
        self.dev_scanning = False
        self.dev_list = []
        self.dev_idx = 0
        self.pair_mode = False
        self.pair_gen = 0
        self.pair_url = ""
        self.pair_qr = None
        self.pair_found = None
        self.pair_known_urls = set()
        self.pin_mode = False
        self.pin_target = None
        self.pin_buf = ""
        self.pin_err = ""
        self.pin_submitting = False
        self.pin_gen = 0
        self.remote_local_asr_ready = True
        self.remote_has_cloud_asr = False
        self.remote_vmic_ready = False
        self.remote_vmic_name = ""
        self.live_mic_mode = False
        self.live_mic_gen = 0
        self.rec_snap = None
        self.live_mic_muted = False
        self.live_mic_proc = None
        self.live_mic_started_at = 0.0
        self.live_mic_wave = [0.0] * 28
        self.live_mic_gain = 3.0
        self.live_mic_gate_idx = 1  # 0=关, 1=中(防杂音打断), 2=高(强抗外放回声)
        self.udp_seq = int(time.time() * 1000)
        self.udp_seq_lock = threading.Lock()
        self.cfg_lock = threading.Lock()
        self.voice_lock = threading.Lock()
        self.rec_id = 0
        self.rec_wav_path = ""
        default_presets = [
            {"key": "1", "label": "AGY", "type": "switch", "app": "Antigravity"},
            {"key": "2", "label": "Codex", "type": "switch", "app": "Terminal"},
            {"key": "3", "label": "微信", "type": "switch", "app": "WeChat"},
            {"key": "4", "label": "Chrome", "type": "switch", "app": "Google Chrome"},
            {"key": "5", "label": "复制", "type": "key", "action": "copy"},
            {"key": "6", "label": "粘贴", "type": "key", "action": "paste"},
            {"key": "7", "label": "聚焦AI", "type": "key", "action": "focus_ai"},
            {"key": "8", "label": "继续改", "type": "text", "text": "继续，直接帮我改", "auto_enter": True},
        ]
        cleaned_p = self._sanitize_presets(cfg.get("presets"))
        self.presets = cleaned_p or default_presets
        self.auto_enter = bool(cfg.get("auto_enter", False))
        self.asr_mode = cfg.get("asr_mode", "local")  # local | cloud
        if self.asr_mode not in ("local", "cloud"):
            self.asr_mode = "local"
        self.active_idx = 0
        self.macro_hud_mode = False
        self.macro_flash_idx = -1
        self.macro_flash_until = 0.0
        self.macro_flash_timer = None
        self.online = False
        self.state = "idle"  # idle / recording / stopping / transcribing
        self.status_msg = "按住 [空格] 说话松开发 · L搜局域网"
        self.last_text = ""
        self.rec_proc = None
        self.rec_started_at = 0.0
        self.rec_handsfree = False
        self.kb_mode = False
        self.kb_buf = ""
        self.kb_paw_left = False
        self.kb_paw_right = False
        self.kb_lit_key = None
        self.kb_last_key = ""
        self.kb_paw_gen = 0
        self.mouse_mode = False
        try:
            ms = float(cfg.get("mouse_sens", 2.0))
            self.mouse_sens = max(0.4, min(3.0, ms)) if math.isfinite(ms) else 2.0
        except Exception:
            self.mouse_sens = 2.0
        try:
            self.mouse_axis_mode = int(cfg.get("mouse_axis_mode", 1)) % 4
        except Exception:
            self.mouse_axis_mode = 1
        self.mouse_vertical = bool(cfg.get("mouse_vertical", True))  # 默认竖握（屏幕在右）
        self.mouse_recal = False
        self.mouse_left_down = False
        self.mouse_right_down = False
        self.mouse_clutch = False
        self.mouse_n_last_tap = 0.0
        self.mouse_scroll_dir = 0
        self.mouse_scroll_started_at = 0.0
        self.mouse_scroll_next_at = 0.0
        self.mouse_click_guard_until = 0.0
        self.radar_trail = []
        self.radar_last_draw = 0.0
        self.radar_idle_drawn = False
        self.mic_wave = [0.0] * 28
        self.last_asr_badge = ""
        self.last_sent_at = 0.0
        self.preview_mode = False
        self.mini_cursor_rect = None   # (x0, y0, x1, y1, bg_col, accent) 供 0.1ms 局部闪烁荧光绿光标
        self.mini_cursor_on = True
        self.bat_pct = None
        self.bat_charging = False
        self._refresh_battery()
        self.gyro_dir = self._find_gyro_dir()
        self.udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.action_q = queue.Queue()
        self.stop_timer = None
        self.running = True
        self.lock = threading.Lock()
        self.f_xs = load_font(FONT_REG, 10)
        self.f_sm = load_font(FONT_REG, 11)
        self.f_md = load_font(FONT_MED, 13)
        self.f_lg = load_font(FONT_MED, 15)
        self.f_big = load_font(FONT_MED, 18)
        self.f_xl = load_font(FONT_MED, 20)
        def _asset_file(name: str) -> Path:
            for base in (
                SHARE_DIR,
                SHARE_DIR / "assets",
                Path("/usr/share/APPLaunch/apps/vibe-remote/assets"),
                Path("/usr/share/APPLaunch/apps/vibe-remote"),
                Path("/usr/share/vibe-remote/assets"),
                Path("/usr/share/vibe-remote"),
                Path(__file__).resolve().parent / "assets",
            ):
                cand = base / name
                if cand.exists():
                    return cand
            return SHARE_DIR / name

        self.retro_pc_img = None
        self.retro_pc_cache = {}
        self.cat_imgs = {}
        for _cn in ("cat_idle", "cat_listen", "cat_ask", "cat_happy"):
            _cp = _asset_file(f"{_cn}.png")
            if _cp.exists():
                try:
                    self.cat_imgs[_cn] = Image.open(_cp).convert("RGB")
                except Exception:
                    pass
        self.bongo_imgs = {}
        self.bongo_cache = {}
        for _bn in ("bongo_idle", "bongo_left", "bongo_right", "bongo_both"):
            _bp = _asset_file(f"{_bn}.png")
            if _bp.exists():
                try:
                    self.bongo_imgs[_bn] = Image.open(_bp).convert("RGB")
                except Exception:
                    pass
        _pc_path = _asset_file("retro_pc.png")
        if _pc_path.exists():
            try:
                self.retro_pc_img = Image.open(_pc_path).convert("RGB")
            except Exception:
                self.retro_pc_img = None
        self.fb = open(FB_PATH, "r+b", buffering=0)

    def save_prefs(self):
        with self.cfg_lock:
            self.cfg["mac_url"] = self.mac_url
            self.cfg["remote_url"] = self.remote_url
            self.cfg["token"] = self.token
            self.cfg["host_id"] = self.host_id
            self.cfg["device_tokens"] = dict(self.device_tokens)
            self.cfg["host_name"] = self.host_name
            self.cfg["host_os"] = self.host_os
            self.cfg["known_ips"] = self.known_ips[:16]
            self.cfg["asr_mode"] = self.asr_mode
            self.cfg["auto_enter"] = self.auto_enter
            self.cfg["mouse_sens"] = round(self.mouse_sens, 2)
            self.cfg["mouse_axis_mode"] = self.mouse_axis_mode
            self.cfg["mouse_vertical"] = self.mouse_vertical
            try:
                CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
                tmp = CONFIG_PATH.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                os.chmod(tmp, 0o600)
                os.replace(tmp, CONFIG_PATH)
            except Exception:
                pass

    def remember_peer_ip(self, ip: str):
        if not ip or ip.startswith(("127.", "198.18.", "100.")):
            return
        changed = False
        with self.lock:
            if ip in self.known_ips:
                if self.known_ips[0] != ip:
                    self.known_ips.remove(ip)
                    self.known_ips.insert(0, ip)
                    changed = True
            else:
                self.known_ips.insert(0, ip)
                self.known_ips = self.known_ips[:16]
                changed = True
        if changed:
            self.save_prefs()

    def _set_target(self, url: str, token: str = None, host_name: str = None, host_os: str = None, host_id: str = None):
        """原子更新当前目标电脑快照：在锁内比对变化并递增会话代次，彻底杜绝切机后凭据与按键串发（P0-03）。"""
        clean_url = str(url or "").strip().rstrip("/")
        with self.cfg_lock:
            changed_host = (
                (clean_url != self.mac_url)
                or (bool(host_id) and str(host_id) != self.host_id)
                or (token is not None and str(token) != self.token)
            )
            self.mac_url = clean_url
            self.mac_host = urllib.parse.urlparse(clean_url).hostname if clean_url else None
            if token is not None:
                self.token = str(token)
            if host_name is not None:
                self.host_name = str(host_name)
            if host_os is not None:
                self.host_os = str(host_os)
            if host_id:
                self.host_id = str(host_id)
                if self.token:
                    self.device_tokens[self.host_id] = self.token
            if changed_host:
                self.session_gen += 1
                self.remote_url = clean_url
                self.preview_mode = False
                self.macro_hud_mode = False
                self.last_asr_badge = ""
                while True:
                    try:
                        self.action_q.get_nowait()
                    except queue.Empty:
                        break
        if changed_host and self.live_mic_mode:
            self.stop_live_mic()

    def open_pin_mode(self, dev: dict, err_msg: str = ""):
        self.dev_mode = False
        self.pair_mode = False
        self.pin_mode = True
        self.pin_target = dev
        self.pin_buf = ""
        self.pin_err = err_msg
        self.pin_submitting = False
        self.pin_gen += 1
        self.render()

    def submit_pin(self):
        if not self.pin_target or len(self.pin_buf) != 6 or self.pin_submitting:
            return
        self.pin_submitting = True
        self.pin_gen += 1
        my_gen = self.pin_gen
        dev = self.pin_target
        code = self.pin_buf
        self.pin_err = "正在校验配对码…"
        self.render()

        def _do_pair():
            url = str(dev.get("mac_url") or "").rstrip("/") + "/pair"
            data = json.dumps({"code": code}).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=4.0) as r:
                    res = json.loads(r.read(65536).decode("utf-8"))
                if not self.pin_mode or self.pin_gen != my_gen:
                    return
                if res.get("ok") and res.get("token"):
                    hid = res.get("host_id") or dev.get("host_id") or ""
                    self.pin_mode = False
                    self.pin_target = None
                    self.pin_buf = ""
                    self.pin_err = ""
                    dev_ok = dict(dev)
                    dev_ok["host_id"] = hid
                    dev_ok["token"] = res["token"]
                    dev_ok["host"] = res.get("host") or dev.get("host", "电脑")
                    dev_ok["os"] = res.get("os") or dev.get("os", "mac")
                    self.select_device(dev_ok)
                else:
                    self.pin_buf = ""
                    self.pin_err = (res.get("error") or "配对失败")[:24]
                    self.render()
            except urllib.error.HTTPError as e:
                if not self.pin_mode or self.pin_gen != my_gen:
                    return
                err = f"配对失败({e.code})"
                try:
                    err = json.loads(e.read(65536).decode("utf-8", "ignore")).get("error", err)
                except Exception:
                    pass
                self.pin_buf = ""
                self.pin_err = err[:24]
                self.render()
            except Exception as e:
                if not self.pin_mode or self.pin_gen != my_gen:
                    return
                self.pin_buf = ""
                self.pin_err = f"连接失败: {str(e)[:16]}"
                self.render()
            finally:
                if self.pin_gen == my_gen:
                    self.pin_submitting = False

        threading.Thread(target=_do_pair, daemon=True).start()

    def select_device(self, dev: dict):
        hid = str(dev.get("host_id") or "").strip()
        tok = dev.get("token") or (self.device_tokens.get(hid) if hid else "")
        # 仅当同一台主机（host_id 一致或双方均无 host_id）且同 URL 时才允许沿用当前 token，防换机串用凭据（P0-02）
        same_host = (not hid and not self.host_id) or (bool(hid) and hid == self.host_id)
        if not tok and same_host and dev.get("mac_url", "").rstrip("/") == self.mac_url and self.token:
            tok = self.token
        if not tok:
            self.open_pin_mode(dev)
            return
        self._set_target(
            dev["mac_url"],
            token=tok,
            host_name=str(dev.get("host", "电脑")),
            host_os=str(dev.get("os", "mac")),
            host_id=hid,
        )
        with self.cfg_lock:
            my_gen = self.session_gen
            sync_url = self.mac_url
            sync_tok = self.token
        if dev.get("ip"):
            self.remember_peer_ip(dev["ip"])
        self.dev_mode = False
        self.pin_mode = False
        self.save_prefs()
        tag = "Win" if self.host_os == "win" else "Mac"
        self.status_msg = f"正在连 [{tag}] {self.host_name[:14]}"
        self.online = False
        self.render()
        def _sync():
            req = urllib.request.Request(sync_url + "/ping", headers={"X-Vibe-Token": sync_tok}, method="GET")
            ok = False
            data = {}
            try:
                with urllib.request.urlopen(req, timeout=2.0) as r:
                    data = json.loads(r.read(262144).decode("utf-8"))
                    ok = True
            except urllib.error.HTTPError as e:
                data = {"_http_code": e.code}
            except Exception as e:
                data = {"error": str(e)}
            if my_gen != self.session_gen:
                return
            if not ok and data.get("_http_code") == 401:
                self.online = False
                self.open_pin_mode(dev, "密钥已失效，请重新配对")
                return
            self.online = ok
            if ok:
                with self.cfg_lock:
                    if my_gen != self.session_gen:
                        return
                    if data.get("host_id"):
                        self.host_id = str(data["host_id"])
                        self.device_tokens[self.host_id] = sync_tok
                    cleaned = self._sanitize_presets(data.get("presets"))
                    if cleaned:
                        self.presets = cleaned
                        self.active_idx = min(self.active_idx, max(0, len(self.presets) - 1))
                    if data.get("os"):
                        self.host_os = str(data["os"])
                    self.remote_local_asr_ready = bool(data.get("local_asr_ready", True))
                    self.remote_has_cloud_asr = bool(data.get("has_cloud_asr", False))
                self.status_msg = f"已连 [{tag}] {self.host_name[:14]}"
                self.save_prefs()
            self.render()
        threading.Thread(target=_sync, daemon=True).start()

    def open_pair_mode(self):
        self.dev_mode = False
        self.pin_mode = False
        self.pair_mode = True
        self.pair_gen += 1
        my_gen = self.pair_gen
        self.pair_found = None
        self.pair_known_urls = {self.mac_url} if self.mac_url else set()
        ip = _get_zero_lan_ip()
        self.pair_url = f"http://{ip}:{PAIR_HTTP_PORT}"
        try:
            self.pair_qr = qr_mini.encode_qr(self.pair_url) if qr_mini else None
        except Exception:
            self.pair_qr = None
        self.render()

        def _watch():
            while self.running and self.pair_mode and self.pair_gen == my_gen:
                hosts = discover_lan_hosts(timeout=1.0, extra_ips=list(self.known_ips))
                picked = None
                for h in hosts:
                    if h["mac_url"] not in self.pair_known_urls:
                        picked = h
                        break
                if not picked and hosts and not self.online:
                    picked = hosts[0]
                if picked != self.pair_found and self.pair_gen == my_gen:
                    self.pair_found = picked
                    self.render()
                time.sleep(1.5)

        threading.Thread(target=_watch, daemon=True).start()

    def open_device_picker(self):
        self.dev_mode = True
        self.dev_scanning = True
        self.dev_list = []
        self.dev_idx = 0
        self.render()

        def _scan():
            hosts = discover_lan_hosts(timeout=1.1, extra_ips=list(self.known_ips))
            if self.remote_url and not any(h["mac_url"] == self.remote_url for h in hosts):
                ip = urllib.parse.urlparse(self.remote_url).hostname or self.remote_url
                hosts.append({
                    "host": "远程电脑",
                    "os": self.host_os,
                    "ip": ip,
                    "mac_url": self.remote_url,
                    "token": self.token,
                    "remote": True,
                })
            self.dev_list = hosts
            self.dev_scanning = False
            self.dev_idx = 0
            for i, h in enumerate(hosts):
                if h["mac_url"] == self.mac_url:
                    self.dev_idx = i
                    break
            self.render()

        threading.Thread(target=_scan, daemon=True).start()

    def try_discover_lan(self, announce: bool = False, allow_picker: bool = False):
        """安全发现重连：绝不静默切换到陌生电脑，仅自动跟随同一 host_id（或已保存 token 匹配）的电脑。"""
        if announce:
            self.status_msg = "正在局域网搜索附近电脑…"
            self.render()
        hosts = discover_lan_hosts(timeout=1.1, extra_ips=list(self.known_ips))
        if not hosts:
            if announce:
                self.status_msg = "未搜到局域网电脑，保持原连接"
                self.render()
            return False

        # 1) 优先匹配同一 host_id（支持电脑 DHCP 换 IP 或局域网/Tailscale 无缝切换）
        if self.host_id:
            for h in hosts:
                if h.get("host_id") == self.host_id:
                    tok = self.device_tokens.get(self.host_id) or self.token
                    self._set_target(h["mac_url"], token=tok, host_name=h["host"], host_os=h.get("os", "mac"), host_id=self.host_id)
                    self.save_prefs()
                    self.online = True
                    return True
            if allow_picker:
                self.dev_list = hosts
                self.dev_idx = 0
                self.dev_scanning = False
                self.dev_mode = True
                self.render()
                return True
            # 原电脑不在线时绝不静默切换到别人的电脑
            self.status_msg = "原电脑离线，按 L 切换设备"
            return False

        # 2) 兼容升级迁移：已有 token 但尚无 host_id 时，按 URL 或 token 匹配
        if self.token:
            for h in hosts:
                if h["mac_url"] == self.mac_url:
                    self._set_target(h["mac_url"], token=self.token, host_name=h["host"], host_os=h.get("os", "mac"), host_id=h.get("host_id") or "")
                    self.online = True
                    return True
            for h in hosts:
                hid = h.get("host_id") or ""
                if hid and hid in self.device_tokens:
                    self._set_target(h["mac_url"], token=self.device_tokens[hid], host_name=h["host"], host_os=h.get("os", "mac"), host_id=hid)
                    self.save_prefs()
                    self.online = True
                    return True

        # 3) 全新设备或明确允许选机时，弹设备列表（由用户主动选择并配对）
        if allow_picker:
            self.dev_list = hosts
            self.dev_idx = 0
            self.dev_scanning = False
            self.dev_mode = True
            self.render()
            return True
        return False

    def api_call(self, method: str, path: str, payload=None, timeout: float = 3.0):
        if not self.mac_url:
            return False, {"error": "未配置电脑地址"}
        url = self.mac_url + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"X-Vibe-Token": self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return True, json.loads(r.read(524288).decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read(65536).decode("utf-8", "ignore"))
                body["_http_code"] = e.code
                return False, body
            except Exception:
                return False, {"error": f"HTTP {e.code}", "_http_code": e.code}
        except Exception as e:
            return False, {"error": str(e)}

    def _trigger_macro_flash(self, idx: int):
        """按下 5~8 时顶栏临时闪切 1.8 秒为琥珀色 5~8 宏键栏，到期自动切回 1~4。"""
        self.macro_flash_idx = idx
        self.macro_flash_until = time.monotonic() + 1.8
        old_t = self.macro_flash_timer
        if old_t:
            try:
                old_t.cancel()
            except Exception:
                pass
        t = threading.Timer(1.85, self._clear_macro_flash)
        t.daemon = True
        self.macro_flash_timer = t
        t.start()

    def _clear_macro_flash(self):
        if time.monotonic() >= self.macro_flash_until - 0.05:
            self.macro_flash_idx = -1
            if self.running:
                self.render()

    @staticmethod
    def _preset_brief(p: dict) -> str:
        """为 5~8 速查浮层生成一行简洁的动作摘要。"""
        t = p.get("type", "switch")
        if t == "switch":
            return f"切App · {str(p.get('app', ''))[:10]}"
        if t == "key":
            kmap = {
                "copy": "复制", "paste": "粘贴", "select_all": "全选",
                "clear_input": "清空输入框", "undo": "撤销", "redo": "重做",
                "focus_ai": "聚焦AI对话", "interrupt": "终端中断",
                "close_tab": "关闭标签", "new_tab": "新建标签",
                "cmd_tab": "切上个应用", "desktop": "显示桌面",
            }
            act = str(p.get("action", ""))
            return f"动作 · {kmap.get(act, act)}"
        if t == "combo":
            mods = p.get("mods") or []
            kch = str(p.get("key_char", "")).upper()
            ms = "+".join("主" if m == "primary" else m.capitalize() for m in mods)
            return f"组合 · {ms + '+' if ms else ''}{kch}"[:14]
        txt = str(p.get("text", ""))
        return f"短语 · {txt[:8]}"

    @staticmethod
    def _sanitize_presets(raw_presets) -> list:
        """兼容旧版 1~4 切应用与新版 1~8 多类型自定义键（switch / key / combo / text）。"""
        if not isinstance(raw_presets, list) or not raw_presets:
            return []
        cleaned = []
        for i, p in enumerate(raw_presets[:8]):
            if not isinstance(p, dict):
                continue
            k = str(p.get("key") or str(i + 1))
            ptype = str(p.get("type") or "switch").strip().lower()
            if ptype == "switch":
                app = str(p.get("app") or "").replace("\r", "").replace("\n", "").strip()
                if not app:
                    continue
                lbl = str(p.get("label") or app or "APP").replace("\r", "").replace("\n", "").strip()[:8] or "APP"
                cleaned.append({"key": k, "label": lbl, "type": "switch", "app": app})
            elif ptype == "key":
                act = str(p.get("action") or p.get("key_action") or "").strip().lower()
                if not act:
                    continue
                lbl = str(p.get("label") or act).replace("\r", "").replace("\n", "").strip()[:8] or act[:6]
                cleaned.append({"key": k, "label": lbl, "type": "key", "action": act})
            elif ptype == "combo":
                raw_m = p.get("mods")
                mods = [str(m).strip().lower() for m in raw_m if str(m).strip()] if isinstance(raw_m, list) else []
                kch = str(p.get("key_char") or "").replace("\r", "").replace("\n", "").strip()[:12]
                if not kch:
                    continue
                lbl = str(p.get("label") or kch.upper()).replace("\r", "").replace("\n", "").strip()[:8] or kch.upper()[:6]
                cleaned.append({"key": k, "label": lbl, "type": "combo", "mods": mods, "key_char": kch})
            elif ptype == "text":
                txt = str(p.get("text") or "").strip()[:300]
                if not txt:
                    continue
                lbl = str(p.get("label") or txt).replace("\r", "").replace("\n", "").strip()[:8] or "短语"
                cleaned.append({"key": k, "label": lbl, "type": "text", "text": txt, "auto_enter": bool(p.get("auto_enter", True))})
        return cleaned

    def ping_loop(self):
        # 启动时：已保存设备在线则无感直连；否则按 host_id 跟随或弹选择列表
        try:
            if not self.mac_url:
                self.try_discover_lan(announce=True, allow_picker=True)
            else:
                ok, _ = self.api_call("GET", "/ping", timeout=1.5)
                if not ok:
                    self.try_discover_lan(announce=False, allow_picker=True)
        except Exception:
            pass

        fail_cnt = 0
        tick_cnt = 0
        while self.running:
            try:
                tick_cnt += 1
                if tick_cnt % 10 == 0:
                    self._refresh_battery()
                # 飞鼠、配对码或实时无线麦模式下暂停 3 秒心跳整屏重绘，避免占用 GIL 或打断界面
                if self.mouse_mode or self.pin_mode or self.live_mic_mode:
                    time.sleep(0.5)
                    continue
                req_gen = self.session_gen
                ok, data = self.api_call("GET", "/ping", timeout=2.5)
                # 切机后迟到的旧心跳直接丢弃，绝不串写设备表或覆盖在线状态（P0-01）
                if req_gen != self.session_gen:
                    continue
                changed = (ok != self.online)
                self.online = ok
                if ok and isinstance(data, dict):
                    fail_cnt = 0
                    hid = data.get("host_id")
                    if hid and (hid != self.host_id or hid not in self.device_tokens):
                        with self.cfg_lock:
                            if req_gen == self.session_gen:
                                self.host_id = hid
                                if self.token:
                                    self.device_tokens[hid] = self.token
                        self.save_prefs()
                    if data.get("os") and data["os"] != self.host_os:
                        self.host_os = data["os"]
                        changed = True
                    self.remote_local_asr_ready = bool(data.get("local_asr_ready", True))
                    self.remote_has_cloud_asr = bool(data.get("has_cloud_asr", False))
                    new_vmic = bool(data.get("virtual_mic_ready", False))
                    if new_vmic != self.remote_vmic_ready:
                        self.remote_vmic_ready = new_vmic
                        changed = True
                    self.remote_vmic_name = str(data.get("virtual_mic_name") or "")
                    cleaned = self._sanitize_presets(data.get("presets"))
                    if cleaned and cleaned != self.presets:
                        self.presets = cleaned
                        self.active_idx = min(self.active_idx, max(0, len(self.presets) - 1))
                        changed = True
                    front = data.get("frontmost")
                    if isinstance(front, str) and front:
                        fl = front.lower()
                        for i, p in enumerate(self.presets[:8]):
                            if p.get("type", "switch") != "switch":
                                continue
                            app_s = str(p.get("app", "")).lower()
                            if app_s and app_s == fl:
                                if self.active_idx != i:
                                    self.active_idx = i
                                    changed = True
                else:
                    fail_cnt += 1
                    if fail_cnt % 3 == 0 and not self.dev_mode and not self.pair_mode:
                        if self.try_discover_lan(announce=False, allow_picker=False):
                            changed = True
                if changed:
                    self.render()
            except Exception:
                pass
            time.sleep(3.0)

    def _refresh_battery(self):
        """低频读取掌机 sysfs 电池电量（如 bq27220-0），零性能开销。"""
        base = Path("/sys/class/power_supply")
        if not base.exists():
            return
        for d in base.iterdir():
            cap = d / "capacity"
            if cap.exists():
                try:
                    self.bat_pct = max(0, min(100, int(cap.read_text().strip())))
                    st = (d / "status").read_text().strip().lower() if (d / "status").exists() else ""
                    self.bat_charging = (st == "charging")
                    return
                except Exception:
                    pass

    def _read_live_mic_wave(self, bins: int = 28) -> list:
        """读取正在录制的 WAV 末尾真实 PCM 样本，提取 28 段对称示波器声波包络 (0.0~1.0)。"""
        try:
            wp = self.rec_wav_path or RAW_WAV
            if not wp or not os.path.exists(wp):
                return [0.0] * bins
            sz = os.path.getsize(wp)
            if sz <= 128:
                return [0.0] * bins
            # 取末尾 ~64ms (4096 字节 = 1024 立体声帧) 覆盖完整声波起伏
            read_n = min(4096, sz - 44)
            if read_n < bins * 4:
                return [0.0] * bins
            with open(wp, "rb") as f:
                f.seek(sz - read_n)
                chunk = f.read(read_n)
            s = array.array("h")
            s.frombytes(chunk[:len(chunk) - (len(chunk) % 2)])
            # 选有效声道（Cardputer Zero 麦在 ch1，自动挑能量更高的一路）
            ch0 = s[0::2]
            ch1 = s[1::2]
            p0 = max((abs(x) for x in ch0[::8]), default=0)
            p1 = max((abs(x) for x in ch1[::8]), default=0)
            mono = ch1 if p1 >= p0 else ch0
            n = len(mono)
            if n < bins:
                return [0.0] * bins
            step = n / bins
            out = []
            for i in range(bins):
                seg = mono[int(i * step):max(int(i * step) + 1, int((i + 1) * step))]
                pk = max((abs(x) for x in seg), default=0)
                v = min(1.0, (pk / 2400.0) ** 0.65)
                out.append(v if pk > 70 else 0.0)
            return out
        except Exception:
            return [0.0] * bins

    def _draw_battery(self, d: ImageDraw.ImageDraw, x0: int, y0: int):
        """绘制 18x10 像素极客迷你电池图标。"""
        if self.bat_pct is None:
            return
        bd = (56, 189, 248) if self.bat_charging else ((248, 113, 113) if self.bat_pct <= 20 else (100, 116, 139))
        fill_c = (56, 189, 248) if self.bat_charging else ((248, 113, 113) if self.bat_pct <= 20 else (52, 211, 153))
        d.rounded_rectangle((x0, y0, x0 + 16, y0 + 10), radius=2, outline=bd, width=1)
        d.rectangle((x0 + 17, y0 + 3, x0 + 18, y0 + 7), fill=bd)
        fw = max(1, int(12 * self.bat_pct / 100.0))
        d.rectangle((x0 + 2, y0 + 2, x0 + 2 + fw, y0 + 8), fill=fill_c)

    def _blit_mouse_key_tile(self, r: int, c: int, lit: bool):
        """仅局部刷新竖屏飞鼠 3x3 九宫格中的单颗键格（48x38px，<2ms，零卡顿实体光效反馈）。"""
        if not self.mouse_mode or not self.mouse_vertical:
            return
        grid_meta = [
            [("B", "归中", (30, 58, 138), (96, 165, 250), (59, 130, 246), (224, 242, 254)),
             ("H", "加速", (30, 41, 59), (100, 116, 139), (51, 65, 85), (226, 232, 240)),
             ("Y", "滚上", (22, 78, 99), (56, 189, 248), (14, 165, 233), (224, 242, 254))],
            [("N", "抬鼠", (120, 53, 15), (251, 191, 36), (16, 120, 82), (52, 211, 153)),
             ("J", "左键", (88, 28, 135), (192, 132, 252), (192, 38, 211), (250, 232, 255)),
             ("U", "右键", (30, 64, 175), (96, 165, 250), (37, 99, 235), (219, 234, 254))],
            [("M", "换向", (30, 41, 59), (100, 116, 139), (51, 65, 85), (226, 232, 240)),
             ("K", "减速", (30, 41, 59), (100, 116, 139), (51, 65, 85), (226, 232, 240)),
             ("I", "滚下", (22, 78, 99), (56, 189, 248), (14, 165, 233), (224, 242, 254))],
        ]
        k, lbl, bg0, bd0, bg1, bd1 = grid_meta[r][c]
        cw, ch = 48, 38
        vx0 = 10 + c * (cw + 3)
        vy0 = 150 + r * (ch + 4)
        with self.lock:
            if not self.mouse_mode or not self.mouse_vertical:
                return
            timg = Image.new("RGB", (cw, ch), (8, 12, 20))
            td = ImageDraw.Draw(timg)
            td.rounded_rectangle((0, 0, cw - 1, ch - 1), radius=5, fill=bg1 if lit else bg0, outline=bd1 if lit else bd0, width=2 if lit else 1)
            td.text((6, 3), k, font=self.f_md, fill=(255, 255, 255))
            td.text((6, 21), lbl, font=self.f_xs, fill=(255, 255, 255) if lit else (215, 228, 245))
            trot = timg.rotate(90, expand=True)
            raw = rgb888_to_rgb565_bytes(trot)
            px0 = vy0
            py0 = H - (vx0 + cw)
            rw, rh = ch, cw
            row_bytes = rw * 2
            for row in range(rh):
                off = ((py0 + row) * W + px0) * 2
                self.fb.seek(off)
                self.fb.write(raw[row * row_bytes:(row + 1) * row_bytes])

    def _get_theme_colors(self):
        """按当前选中应用 1~4 返回专属主题色 (主亮色, 屏幕暗背光, 按钮文字色)，全屏贯通联动！"""
        if self.state == "recording":
            return (248, 113, 113), (42, 10, 16), (12, 12, 16)
        if self.state == "transcribing":
            return (251, 191, 36), (40, 28, 8), (12, 12, 16)
        if not self.online:
            return (248, 113, 113), (28, 14, 18), (12, 12, 16)
        themes = [
            ((132, 255, 46),  (8, 34, 12),  (10, 14, 10)),   # 1: 荧光青绿 (小白猫)
            ((56, 189, 248),  (8, 28, 48),  (8, 14, 22)),    # 2: 电光赛博蓝 (蓝猫)
            ((52, 211, 153),  (8, 34, 26),  (8, 18, 14)),    # 3: 薄荷翡翠绿 (起司猫)
            ((250, 204, 21),  (38, 30, 8),  (16, 14, 6)),    # 4: 琥珀金黄 (暹罗猫)
            ((251, 146, 60),  (42, 20, 8),  (16, 10, 6)),    # 5: 落日珊瑚橙 (大橘猫)
            ((244, 114, 182), (42, 12, 28), (18, 8, 14)),    # 6: 樱花粉 (三花猫)
            ((192, 132, 252), (28, 14, 46), (14, 8, 20)),    # 7: 霓虹紫罗兰 (奶牛猫)
            ((34, 211, 238),  (8, 32, 40),  (8, 16, 20)),    # 8: 冰晶青 (玄猫)
        ]
        return themes[self.active_idx % len(themes)]

    def _draw_plus_spark(self, d: ImageDraw.ImageDraw, cx: int, cy: int, col: tuple, arm: int = 3):
        """绘制复古像素小十字星装饰 +。"""
        d.line((cx - arm, cy, cx + arm, cy), fill=col, width=2)
        d.line((cx, cy - arm, cx, cy + arm), fill=col, width=2)

    def _get_cat_mood(self) -> str:
        """根据当前交互状态返回小白猫情绪：listen(聆听) / ask(待确认) / happy(刚发送) / idle(打盹)。"""
        if self.state == "recording":
            return "cat_listen"
        if self.state == "transcribing":
            return "cat_ask"
        if self.last_text and not self.auto_enter and (time.monotonic() - self.last_sent_at) > 5.0:
            return "cat_ask"
        if (time.monotonic() - self.last_sent_at) <= 6.0 and self.last_sent_at > 0:
            return "cat_happy"
        return "cat_idle"

    def _get_tinted_pc(self, mood: str, scr_bg: tuple, app_idx: int = 0):
        """对 3/4 微侧复古 CRT 玻璃屏原位着色 + 4 个快捷应用专属真实猫品种（小白/蓝灰英短/美短起司/重点色暹罗，缓存零开销）。"""
        base_im = self.cat_imgs.get(mood) or self.retro_pc_img
        if base_im is None:
            return None
        coat = ("white", "blue", "cheesecat", "siamese", "orange", "calico", "tuxedo", "black")[app_idx % 8]
        key = (mood, scr_bg, coat)
        if key in self.retro_pc_cache:
            return self.retro_pc_cache[key]
        im = base_im.copy()
        px = im.load()
        src_px = base_im.load()
        w, h = im.size
        # 1. 猫咪专属花色替换（仅处理猫身/猫头 y<=34 与垂在左侧的尾巴 x<=25,y<=65，0 串色保留电脑外壳）
        if coat != "white":
            for y in range(min(66, h)):
                x_lim = w if y <= 34 else min(26, w)
                for x in range(x_lim):
                    r, g, b = src_px[x, y]
                    if r < 60 and g < 60 and b < 65:
                        continue
                    # 仅识别猫咪粉色耳朵内部/小肉垫/舌头（严格限定在猫头/举爪区 y<=23, x>=40 且偏洋红粉，绝不误伤米色电脑）
                    if y <= 23 and x >= 40 and (r - g) > 18 and r > 150 and b >= g - 12:
                        if coat == "siamese":
                            px[x, y] = (158, 102, 92)
                        continue
                    if (r - b) >= 16 and y >= 25 and not (x <= 20 and y <= 64):
                        continue
                    lum = (r * 0.299 + g * 0.587 + b * 0.114) / 255.0
                    if lum < 0.42 or (max(r, g, b) - min(r, g, b)) > 34:
                        continue
                    if coat == "blue":
                        # 2号应用：蓝灰英短猫（高级蓝灰 + 柔和银白肚皮/小爪）
                        if 27 <= y <= 34 and 50 <= x <= 84:
                            px[x, y] = (int(min(255, 186 * lum + 34)), int(min(255, 196 * lum + 34)), int(min(255, 214 * lum + 30)))
                        else:
                            px[x, y] = (int(min(255, 118 * lum + 24)), int(min(255, 136 * lum + 28)), int(min(255, 168 * lum + 32)))
                    elif coat == "cheesecat":
                        # 3号应用：美短起司猫（经典加白八字脸/大白围脖/白手套 + 银灰毛皮 + 深炭灰虎斑与环纹尾）
                        is_white_area = (
                            (24 <= y <= 34 and 46 <= x <= 86) or
                            (17 <= y <= 26 and abs(x - 66) <= (y - 15) * 1.15) or
                            (x <= 18 and y >= 54)
                        )
                        if is_white_area:
                            px[x, y] = (int(min(255, 246 * lum + 8)), int(min(255, 248 * lum + 6)), int(min(255, 250 * lum + 5)))
                        else:
                            is_dark_tabby = (
                                ((x - 36) / 6.0) ** 2 + ((y - 18) / 4.5) ** 2 <= 1.0 or
                                ((x - 48) / 5.0) ** 2 + ((y - 17) / 4.0) ** 2 <= 1.0 or
                                (x <= 22 and (31 <= y <= 34 or 42 <= y <= 45)) or
                                (y <= 11 and 56 <= x <= 74 and (x in (61, 62, 69, 70)))
                            )
                            if is_dark_tabby:
                                px[x, y] = (int(min(255, 76 * lum + 16)), int(min(255, 80 * lum + 18)), int(min(255, 88 * lum + 20)))
                            else:
                                px[x, y] = (int(min(255, 166 * lum + 22)), int(min(255, 170 * lum + 22)), int(min(255, 178 * lum + 24)))
                    elif coat == "siamese":
                        # 4号应用：重点色挖煤暹罗猫（暖奶油象牙白毛皮 + 平滑渐变焦糖棕脸/双耳/小爪/尾巴尖）
                        d_face = math.hypot((x - 63) / 11.0, (y - 20) / 7.5)
                        w_face = max(0.0, min(1.0, 1.32 - d_face))
                        w_ear = max(0.0, min(1.0, (14 - y) / 5.5)) if 40 <= x <= 82 else 0.0
                        w_tail = max(0.0, min(1.0, (y - 24) / 14.0)) if x <= 23 else 0.0
                        d_paw = min(
                            math.hypot((x - 60) / 7.0, (y - 30) / 4.5),
                            math.hypot((x - 77) / 6.5, (y - 29) / 4.5),
                            math.hypot((x - 81) / 5.5, (y - 18) / 5.5),
                        )
                        w_paw = max(0.0, 1.15 - d_paw)
                        w_pt = min(1.0, max(w_face, w_ear, w_tail, w_paw))
                        cr = 244 * (1.0 - w_pt) + 86 * w_pt
                        cg = 232 * (1.0 - w_pt) + 58 * w_pt
                        cb = 206 * (1.0 - w_pt) + 42 * w_pt
                        px[x, y] = (
                            int(min(255, cr * lum + 8)),
                            int(min(255, cg * lum + 6)),
                            int(min(255, cb * lum + 4)),
                        )
                    elif coat == "orange":
                        # 5号应用：大橘猫（暖橘金毛色 + 深焦糖橘虎斑 + 奶白下巴/小爪）
                        is_cream = (25 <= y <= 34 and 50 <= x <= 84) or (x <= 16 and y >= 55)
                        if is_cream:
                            px[x, y] = (int(min(255, 250 * lum + 6)), int(min(255, 240 * lum + 6)), int(min(255, 222 * lum + 6)))
                        else:
                            is_stripe = (
                                (y <= 12 and 54 <= x <= 74 and (x in (58, 59, 64, 65, 70, 71))) or
                                (x <= 22 and (30 <= y <= 33 or 41 <= y <= 44 or 50 <= y <= 52)) or
                                (((x - 38) / 5.5) ** 2 + ((y - 18) / 4.0) ** 2 <= 1.0)
                            )
                            if is_stripe:
                                px[x, y] = (int(min(255, 198 * lum + 10)), int(min(255, 96 * lum + 8)), int(min(255, 28 * lum + 4)))
                            else:
                                px[x, y] = (int(min(255, 245 * lum + 10)), int(min(255, 158 * lum + 10)), int(min(255, 64 * lum + 8)))
                    elif coat == "calico":
                        # 6号应用：三花猫（雪白底 + 暖橘斑块 + 深炭黑斑块）
                        in_orange = (
                            ((x - 42) / 14.0) ** 2 + ((y - 16) / 9.5) ** 2 <= 1.0 or
                            (x <= 22 and 28 <= y <= 44)
                        )
                        in_black = (
                            ((x - 75) / 10.5) ** 2 + ((y - 11) / 7.5) ** 2 <= 1.0 or
                            (x <= 20 and y >= 48)
                        )
                        if in_black:
                            px[x, y] = (int(min(255, 58 * lum + 12)), int(min(255, 58 * lum + 12)), int(min(255, 66 * lum + 14)))
                        elif in_orange:
                            px[x, y] = (int(min(255, 242 * lum + 8)), int(min(255, 138 * lum + 8)), int(min(255, 48 * lum + 6)))
                        else:
                            px[x, y] = (int(min(255, 248 * lum + 6)), int(min(255, 248 * lum + 6)), int(min(255, 250 * lum + 5)))
                    elif coat == "tuxedo":
                        # 7号应用：奶牛猫（黑丝绒头背与尾巴 + 雪白八字下巴/围脖/白手套）
                        is_white_tux = (
                            (23 <= y <= 34 and 46 <= x <= 86) or
                            (16 <= y <= 25 and abs(x - 65) <= (y - 14) * 1.15) or
                            (x <= 18 and y >= 54)
                        )
                        if is_white_tux:
                            px[x, y] = (int(min(255, 246 * lum + 8)), int(min(255, 248 * lum + 6)), int(min(255, 250 * lum + 5)))
                        else:
                            px[x, y] = (int(min(255, 56 * lum + 14)), int(min(255, 58 * lum + 14)), int(min(255, 68 * lum + 18)))
                    elif coat == "black":
                        # 8号应用：玄猫（深邃黑曜石丝绒通体，保留立体明暗）
                        px[x, y] = (int(min(255, 52 * lum + 14)), int(min(255, 54 * lum + 14)), int(min(255, 64 * lum + 18)))
            # 暹罗猫冰蓝宝石眼睛高光 / 玄猫金黄宝石眼睛高光
            if coat in ("siamese", "black"):
                for y in range(11, 25):
                    for x in range(50, 78):
                        r, g, b = src_px[x, y]
                        if r > 180 and g > 180 and b > 180:
                            dark_nb = sum(
                                1 for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                                if src_px[x + dx, y + dy][0] < 55 and src_px[x + dx, y + dy][1] < 55 and src_px[x + dx, y + dy][2] < 60
                            )
                            if dark_nb >= 3:
                                px[x, y] = (254, 249, 195) if coat == "black" else (224, 248, 255)
                                eye_c = (250, 204, 21) if coat == "black" else (56, 189, 248)
                                for dx, dy in ((1, 0), (0, 1)):
                                    if src_px[x + dx, y + dy][0] < 50:
                                        px[x + dx, y + dy] = eye_c
        # 2. 3/4 微侧立体 CRT 内屏精确连通区: x=29..73, y=35..71 (45x37) 原位主题着色 + 扫描线
        for y in range(35, min(72, h)):
            for x in range(29, min(74, w)):
                r, g, b = px[x, y]
                if r <= 54 and g <= 60 and b <= 74:
                    mul = 0.72 if (y % 3 == 0) else 1.0
                    px[x, y] = (int(scr_bg[0] * mul), int(scr_bg[1] * mul), int(scr_bg[2] * mul))
        self.retro_pc_cache[key] = im
        return im

    def _draw_pixel_heart(self, d: ImageDraw.ImageDraw, x: int, y: int, col=(251, 113, 133)):
        """绘制 9x8 可爱像素小爱心 ♥。"""
        pts = [
            "011000110",
            "111101111",
            "111111111",
            "111111111",
            "011111110",
            "001111100",
            "000111000",
            "000010000",
        ]
        for r, row in enumerate(pts):
            for c, ch in enumerate(row):
                if ch == "1":
                    d.point((x + c, y + r), fill=col)

    def _draw_mini_monitor(self, img: Image.Image, d: ImageDraw.ImageDraw, accent: tuple, scr_bg: tuple):
        """主界面左侧：四状态像素小白猫 + 3/4微侧立体复古 CRT 一体机 + 居中 `> 短名█` 与情绪符号(zZ/!/?/♥)。"""
        mood = self._get_cat_mood()
        px0, py0 = 10, 29
        pc_im = self._get_tinted_pc(mood, scr_bg, self.active_idx)
        if pc_im is not None:
            img.paste(pc_im, (px0, py0))
        else:
            d.rounded_rectangle((14, 38, 96, 118), radius=6, fill=(24, 33, 50), outline=accent, width=1)

        # 小白猫头顶右侧的专属情绪小符号（对应参考图：打盹 zZ / 聆听 \/ / 待确认 ? / 已发送 ♥）
        ex, ey = px0 + 84, py0 + 6
        if mood == "cat_idle" and self.online:
            d.text((ex, ey + 6), "z", font=self.f_xs, fill=accent)
            d.text((ex + 7, ey - 1), "Z", font=self.f_sm, fill=accent)
        elif mood == "cat_listen":
            d.line((ex + 2, ey + 10, ex + 8, ey + 2), fill=accent, width=2)
            d.line((ex + 7, ey + 12, ex + 15, ey + 8), fill=accent, width=2)
        elif mood == "cat_ask":
            d.text((ex + 4, ey + 1), "?", font=self.f_lg, fill=accent)
        elif mood == "cat_happy":
            self._draw_pixel_heart(d, ex + 4, ey + 4, (251, 113, 133))

        # 3/4 微侧立体 CRT 内屏精确坐标 (screen_box=(29,35,73,71), 45x37)
        sx0, sy0, sx1, sy1 = px0 + 29, py0 + 35, px0 + 73, py0 + 71
        self.mini_cursor_rect = None
        cur_lbl = "VIBE"
        if 0 <= self.active_idx < len(self.presets):
            cur_lbl = (self.presets[self.active_idx].get("label") or "APP")[:4]

        if not self.online:
            d.text((sx0 + 10, sy0 + 12), "OFF", font=self.f_sm, fill=(248, 113, 113))
        elif self.state == "recording":
            cx, cy = (sx0 + sx1) // 2, (sy0 + sy1) // 2
            d.ellipse((cx - 10, cy - 10, cx + 10, cy + 10), outline=(248, 113, 113), width=1)
            d.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=(254, 202, 202))
        elif self.state == "transcribing":
            d.text((sx0 + 8, sy0 + 12), "AI>>", font=self.f_sm, fill=(253, 224, 71))
        else:
            txt = f">{cur_lbl}"
            fnt = self.f_sm if len(cur_lbl) <= 3 else self.f_xs
            tw = int(d.textlength(txt, font=fnt))
            tx = sx0 + max(1, (sx1 - sx0 - tw - 5) // 2)
            ty = sy0 + 12
            d.text((tx, ty), txt, font=fnt, fill=accent)
            cx0 = min(sx1 - 5, tx + tw + 1)
            cy0 = ty + 2
            self.mini_cursor_rect = (cx0, cy0, cx0 + 3, cy0 + 8, scr_bg, accent)
            if self.mini_cursor_on:
                d.rectangle((cx0, cy0, cx0 + 3, cy0 + 8), fill=accent)

    def _cursor_blink_loop(self):
        """0.1ms 局部刷新 CRT 屏幕内主题色呼吸方块光标（仅在主待机页生效，零卡顿）。"""
        while self.running:
            time.sleep(0.65)
            if (self.state != "idle" or not self.online or self.mouse_mode or self.kb_mode
                    or self.live_mic_mode or self.dev_mode or self.pair_mode or self.pin_mode
                    or self.preview_mode or self.macro_hud_mode):
                continue
            rect = self.mini_cursor_rect
            if not rect:
                continue
            self.mini_cursor_on = not self.mini_cursor_on
            x0, y0, x1, y1, bg_c, acc_c = rect
            col = acc_c if self.mini_cursor_on else bg_c
            rw, rh = x1 - x0 + 1, y1 - y0 + 1
            if rw <= 0 or rh <= 0:
                continue
            with self.lock:
                if (self.state != "idle" or not self.online or self.mouse_mode or self.kb_mode
                        or self.live_mic_mode or self.dev_mode or self.pair_mode or self.pin_mode
                        or self.preview_mode or self.macro_hud_mode):
                    continue
                px565 = ((col[0] & 0xF8) << 8) | ((col[1] & 0xFC) << 3) | (col[2] >> 3)
                row_bytes = array.array("H", [px565] * rw).tobytes()
                for row in range(rh):
                    off = ((y0 + row) * W + x0) * 2
                    self.fb.seek(off)
                    self.fb.write(row_bytes)

    def _render_kb_paws_img(self, accent: tuple) -> Image.Image:
        """渲染 114x112 方案2大颗粒粗黑边像素猫敲 3/4 复古键盘（4品种花色 + 拍亮键帽/火花同步主题色，全缓存 3ms 局部刷新）。"""
        if self.kb_paw_left and self.kb_paw_right:
            bstate = "bongo_both"
        elif self.kb_paw_left:
            bstate = "bongo_left"
        elif self.kb_paw_right:
            bstate = "bongo_right"
        else:
            bstate = "bongo_idle"

        coat = ("white", "blue", "cheesecat", "siamese", "orange", "calico", "tuxedo", "black")[self.active_idx % 8]
        key = (bstate, coat, accent)
        if key in self.bongo_cache:
            return self.bongo_cache[key]

        base_im = self.bongo_imgs.get(bstate) or self.bongo_imgs.get("bongo_idle")
        if base_im is None:
            return Image.new("RGB", (114, 112), (0, 0, 0))

        im = base_im.copy()
        px = im.load()
        src_px = base_im.load()
        w, h = im.size

        # 1. 原位将被拍亮的荧光绿键帽与绿色击打小短线染成当前应用专属主题色 accent
        for y in range(h):
            for x in range(w):
                r, g, b = src_px[x, y]
                if g > 105 and (g - r) >= 8 and (g - b) >= 28:
                    lum = min(1.0, (r * 0.25 + g * 0.65 + b * 0.10) / 210.0)
                    px[x, y] = (int(min(255, accent[0] * lum + 12)), int(min(255, accent[1] * lum + 12)), int(min(255, accent[2] * lum + 12)))

        # 2. 4 品种精准像素换色（仅处理猫咪像素 y<=82，下方暖米色复古键盘 R-B>=16 自动免疫 0 串色）
        if coat != "white":
            for y in range(min(84, h)):
                for x in range(w):
                    r, g, b = src_px[x, y]
                    if r < 60 and g < 60 and b < 65:
                        continue
                    # 跳过已染主题色的绿色火花/键帽
                    if g > 105 and (g - r) >= 8 and (g - b) >= 28:
                        continue
                    # 识别粉色耳朵内部/肉垫/小嘴（偏洋红粉）
                    if (r - g) > 16 and r > 145 and b >= g - 15:
                        if coat == "siamese" and y <= 24:
                            px[x, y] = (158, 102, 92)
                        continue
                    # 跳过下方 3/4 暖米色复古机械键盘（y>=64 且暖黄偏色 R-B>=16）
                    if y >= 64 and (r - b) >= 16:
                        continue
                    lum = (r * 0.299 + g * 0.587 + b * 0.114) / 255.0
                    if lum < 0.42 or (max(r, g, b) - min(r, g, b)) > 34:
                        continue

                    if coat == "blue":
                        # 2: 蓝灰英短猫（通体丝滑高级蓝灰，自然保留原始像素明暗层次）
                        px[x, y] = (int(min(255, 118 * lum + 24)), int(min(255, 136 * lum + 28)), int(min(255, 168 * lum + 32)))
                    elif coat == "cheesecat":
                        # 3: 美短起司猫（经典雪白八字脸/胸口/小白手套 + 银灰头背与翘尾巴 + 深炭灰虎斑与环纹尾）
                        is_white = (
                            (y >= 46 and 32 <= x <= 98) or
                            (28 <= y <= 50 and abs(x - 62) <= (y - 25) * 1.15) or
                            (x <= 18 and y <= 34)
                        )
                        if is_white:
                            px[x, y] = (int(min(255, 246 * lum + 8)), int(min(255, 248 * lum + 6)), int(min(255, 250 * lum + 5)))
                        else:
                            is_tabby = (
                                (y <= 21 and 50 <= x <= 74 and (x in (56, 57, 62, 63, 68, 69))) or
                                (x <= 22 and (38 <= y <= 42 or 52 <= y <= 56))
                            )
                            if is_tabby:
                                px[x, y] = (int(min(255, 76 * lum + 16)), int(min(255, 80 * lum + 18)), int(min(255, 88 * lum + 20)))
                            else:
                                px[x, y] = (int(min(255, 166 * lum + 22)), int(min(255, 170 * lum + 22)), int(min(255, 178 * lum + 24)))
                    elif coat == "siamese":
                        # 4: 重点色挖煤暹罗猫（暖奶油象牙白身 + 平滑焦糖棕挖煤脸/双耳/小爪尖/翘尾巴尖）
                        d_face = math.hypot((x - 62) / 19.0, (y - 34) / 12.5)
                        w_face = max(0.0, min(1.0, 1.28 - d_face))
                        w_ear = max(0.0, min(1.0, (22 - y) / 9.0)) if 32 <= x <= 90 else 0.0
                        w_tail = max(0.0, min(1.0, (52 - y) / 22.0)) if x <= 20 else 0.0
                        d_paw = min(
                            math.hypot((x - 56) / 14.0, (y - 72) / 12.0),
                            math.hypot((x - 86) / 14.0, (y - 70) / 12.0),
                            math.hypot((x - 94) / 14.0, (y - 45) / 13.0),
                            math.hypot((x - 28) / 13.0, (y - 52) / 13.0),
                        )
                        w_paw = max(0.0, 1.12 - d_paw)
                        w_pt = min(1.0, max(w_face, w_ear, w_tail, w_paw))
                        cr = 244 * (1.0 - w_pt) + 88 * w_pt
                        cg = 232 * (1.0 - w_pt) + 60 * w_pt
                        cb = 206 * (1.0 - w_pt) + 44 * w_pt
                        px[x, y] = (int(min(255, cr * lum + 8)), int(min(255, cg * lum + 6)), int(min(255, cb * lum + 4)))
                    elif coat == "orange":
                        # 5: 大橘猫（暖橘金 + 额头/尾巴焦糖虎斑 + 奶白胸口与小爪）
                        is_cream = (y >= 48 and 34 <= x <= 96) or (x <= 16 and y <= 32)
                        if is_cream:
                            px[x, y] = (int(min(255, 250 * lum + 6)), int(min(255, 240 * lum + 6)), int(min(255, 222 * lum + 6)))
                        else:
                            is_stripe = (
                                (y <= 21 and 50 <= x <= 74 and (x in (56, 57, 62, 63, 68, 69))) or
                                (x <= 22 and (38 <= y <= 42 or 52 <= y <= 56))
                            )
                            if is_stripe:
                                px[x, y] = (int(min(255, 198 * lum + 10)), int(min(255, 96 * lum + 8)), int(min(255, 28 * lum + 4)))
                            else:
                                px[x, y] = (int(min(255, 245 * lum + 10)), int(min(255, 158 * lum + 10)), int(min(255, 64 * lum + 8)))
                    elif coat == "calico":
                        # 6: 三花猫（雪白底 + 左耳/尾巴暖橘斑 + 右耳/头顶深炭黑斑）
                        in_orange = (
                            ((x - 42) / 17.0) ** 2 + ((y - 18) / 14.0) ** 2 <= 1.0 or
                            (x <= 22 and 34 <= y <= 56)
                        )
                        in_black = (
                            ((x - 80) / 16.0) ** 2 + ((y - 18) / 13.0) ** 2 <= 1.0 or
                            (x <= 18 and y <= 30)
                        )
                        if in_black:
                            px[x, y] = (int(min(255, 58 * lum + 12)), int(min(255, 58 * lum + 12)), int(min(255, 66 * lum + 14)))
                        elif in_orange:
                            px[x, y] = (int(min(255, 242 * lum + 8)), int(min(255, 138 * lum + 8)), int(min(255, 48 * lum + 6)))
                        else:
                            px[x, y] = (int(min(255, 248 * lum + 6)), int(min(255, 248 * lum + 6)), int(min(255, 250 * lum + 5)))
                    elif coat == "tuxedo":
                        # 7: 奶牛猫（黑丝绒头背 + 雪白八字脸/胸口/小白手套）
                        is_white_tux = (
                            (y >= 46 and 32 <= x <= 98) or
                            (28 <= y <= 50 and abs(x - 62) <= (y - 25) * 1.15) or
                            (x <= 18 and y <= 34)
                        )
                        if is_white_tux:
                            px[x, y] = (int(min(255, 246 * lum + 8)), int(min(255, 248 * lum + 6)), int(min(255, 250 * lum + 5)))
                        else:
                            px[x, y] = (int(min(255, 56 * lum + 14)), int(min(255, 58 * lum + 14)), int(min(255, 68 * lum + 18)))
                    elif coat == "black":
                        # 8: 玄猫（深邃黑曜石丝绒通体）
                        px[x, y] = (int(min(255, 52 * lum + 14)), int(min(255, 54 * lum + 14)), int(min(255, 64 * lum + 18)))

            # 暹罗猫冰蓝宝石眼睛高光 / 玄猫金黄宝石眼睛高光
            if coat in ("siamese", "black") and bstate != "bongo_both":
                for y in range(22, 44):
                    for x in range(38, 86):
                        r, g, b = src_px[x, y]
                        if r > 180 and g > 180 and b > 180:
                            dark_nb = sum(
                                1 for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                                if src_px[x + dx, y + dy][0] < 55 and src_px[x + dx, y + dy][1] < 55 and src_px[x + dx, y + dy][2] < 60
                            )
                            if dark_nb >= 3:
                                px[x, y] = (254, 249, 195) if coat == "black" else (224, 248, 255)
                                eye_c = (250, 204, 21) if coat == "black" else (56, 189, 248)
                                for dx, dy in ((1, 0), (0, 1)):
                                    if src_px[x + dx, y + dy][0] < 50:
                                        px[x + dx, y + dy] = eye_c

        self.bongo_cache[key] = im
        return im

    def _blit_kb_paws(self):
        """~3.5ms 局部刷新 K 模式右侧 114x112 方案2像素猫舞台 + 左侧实时击键胶囊（打字零卡顿）。"""
        if not self.kb_mode or not self.running:
            return
        accent, _, _ = self._get_theme_colors()
        im = self._render_kb_paws_img(accent)
        raw = rgb888_to_rgb565_bytes(im)
        pw, ph = im.size
        x0, y0 = 190, 30
        kw, kh = 158, 38
        kim = Image.new("RGB", (kw, kh), (0, 0, 0))
        kd = ImageDraw.Draw(kim)
        kd.rounded_rectangle((0, 0, kw - 1, kh - 1), radius=6, fill=(14, 20, 32), outline=accent if self.kb_last_key else (36, 50, 74), width=1)
        if self.kb_last_key:
            key_lbl = self.kb_last_key[:10]
            tw = int(kd.textlength(key_lbl, font=self.f_big))
            kd.text((max(8, (kw - tw) // 2), 8), key_lbl, font=self.f_big, fill=accent)
        else:
            kd.text((16, 11), "直接敲击任意键…", font=self.f_sm, fill=(100, 116, 139))
        kraw = rgb888_to_rgb565_bytes(kim)
        with self.lock:
            if not self.kb_mode:
                return
            for row in range(ph):
                off = ((y0 + row) * W + x0) * 2
                self.fb.seek(off)
                self.fb.write(raw[row * pw * 2:(row + 1) * pw * 2])
            for row in range(kh):
                off = ((68 + row) * W + 12) * 2
                self.fb.seek(off)
                self.fb.write(kraw[row * kw * 2:(row + 1) * kw * 2])

    def _trigger_kb_paw(self, code: int, label: str = ""):
        """根据按键左右分区触发对应猫爪敲击 + 实时击键回显，120ms 后自动抬起回弹。"""
        left_codes = {
            ecodes.KEY_1, ecodes.KEY_2, ecodes.KEY_3, ecodes.KEY_4, ecodes.KEY_5,
            ecodes.KEY_Q, ecodes.KEY_W, ecodes.KEY_E, ecodes.KEY_R, ecodes.KEY_T,
            ecodes.KEY_A, ecodes.KEY_S, ecodes.KEY_D, ecodes.KEY_F, ecodes.KEY_G,
            ecodes.KEY_Z, ecodes.KEY_X, ecodes.KEY_C, ecodes.KEY_V, ecodes.KEY_B,
            ecodes.KEY_TAB, ecodes.KEY_GRAVE,
        }
        if label:
            self.kb_last_key = label
        if code == ecodes.KEY_SPACE:
            self.kb_paw_left = True
            self.kb_paw_right = True
            self.kb_lit_key = "space"
        elif code in left_codes:
            self.kb_paw_left = True
            self.kb_paw_right = False
            self.kb_lit_key = (code % 3, code % 4)
        else:
            self.kb_paw_left = False
            self.kb_paw_right = True
            self.kb_lit_key = (code % 3, 4 + (code % 4))
        self.kb_paw_gen += 1
        gen = self.kb_paw_gen
        self._blit_kb_paws()

        def _release():
            if self.kb_paw_gen == gen and self.kb_mode:
                self.kb_paw_left = False
                self.kb_paw_right = False
                self.kb_lit_key = None
                self._blit_kb_paws()

        t = threading.Timer(0.12, _release)
        t.daemon = True
        t.start()

    def _draw_corners(self, d: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int, col: tuple, arm: int = 5):
        """在卡片四角绘制极细工业准星角标。"""
        d.line((x0, y0 + arm, x0, y0, x0 + arm, y0), fill=col, width=1)
        d.line((x1 - arm, y0, x1, y0, x1, y0 + arm), fill=col, width=1)
        d.line((x0, y1 - arm, x0, y1, x0 + arm, y1), fill=col, width=1)
        d.line((x1 - arm, y1, x1, y1, x1, y1 - arm), fill=col, width=1)

    def _draw_keycaps(self, d: ImageDraw.ImageDraw, items: list):
        """底栏仿真物理小键帽胶囊：[(key, label), ...]。"""
        d.rectangle((0, H - 22, W, H), fill=(10, 14, 22))
        d.line((0, H - 22, W, H - 22), fill=(30, 41, 59), width=1)
        x = 6
        for key, lbl in items:
            kw = int(d.textlength(key, font=self.f_xs)) + 8
            if x + kw > W - 6:
                break
            # 键帽阴影 + 本体 + 顶部高光边
            d.rounded_rectangle((x, H - 18, x + kw, H - 4), radius=3, fill=(30, 41, 59), outline=(71, 85, 105), width=1)
            d.line((x + 2, H - 17, x + kw - 2, H - 17), fill=(100, 116, 139), width=1)
            d.text((x + 4, H - 17), key, font=self.f_xs, fill=(241, 245, 249))
            x += kw + 3
            if lbl:
                lw = int(d.textlength(lbl, font=self.f_xs))
                if x + lw > W - 4:
                    break
                d.text((x, H - 17), lbl, font=self.f_xs, fill=(148, 163, 184))
                x += lw + 7

    def _draw_mouse_diagram(self, d: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int):
        """飞鼠卡片右侧动态机身握持示意图（支持竖握·屏右 / 横握自动旋转及抬鼠按键联动高亮）。"""
        d.line((x0, y0 + 4, x0, y1 - 4), fill=(58, 42, 92), width=1)
        cx = (x0 + x1) // 2 + 2
        cy = (y0 + y1) // 2 - 2
        if self.mouse_vertical:
            # 顶部微小指向箭头（提示机头朝向电脑屏幕）
            d.polygon([(cx, y0 + 1), (cx - 4, y0 + 6), (cx + 4, y0 + 6)], fill=(56, 189, 248))
            # 竖立机身轮廓 (宽 44 × 高 56)
            bx0, by0, bx1, by1 = cx - 22, y0 + 9, cx + 22, y0 + 65
            d.rounded_rectangle((bx0, by0, bx1, by1), radius=5, fill=(22, 28, 45), outline=(129, 140, 248), width=1)
            # 右侧发光屏幕区（清晰标出「屏在右」）
            sx0, sy0, sx1, sy1 = bx1 - 15, by0 + 6, bx1 - 3, by1 - 6
            d.rounded_rectangle((sx0, sy0, sx1, sy1), radius=2, fill=(14, 116, 144), outline=(56, 189, 248), width=1)
            d.text((sx0 + 1, (sy0 + sy1) // 2 - 6), "屏", font=self.f_xs, fill=(224, 242, 254))
            # 左侧 3×6 迷你键盘矩阵点阵，中下部高亮 J(左键) / U(右键) / N(抬鼠)
            kx0, ky0 = bx0 + 4, by0 + 7
            for r in range(6):
                for c in range(3):
                    px = kx0 + c * 7
                    py = ky0 + r * 7
                    if r == 3 and c == 1:      # J 左键
                        col = (192, 132, 252) if not self.mouse_left_down else (244, 114, 182)
                    elif r == 3 and c == 2:    # U 右键
                        col = (96, 165, 250)
                    elif r == 3 and c == 0:    # N 抬鼠键
                        col = (52, 211, 153) if self.mouse_clutch else (251, 191, 36)
                    else:
                        col = (51, 65, 85)
                    d.rectangle((px, py, px + 4, py + 4), fill=col)
            lbl = "屏在右"
            tw = d.textlength(lbl, font=self.f_xs)
            d.text((cx - tw / 2, by1 + 2), lbl, font=self.f_xs, fill=(125, 211, 252))
        else:
            # 横握旋转 90° 示意图 (宽 62 × 高 40)
            bx0, by0, bx1, by1 = cx - 31, cy - 20, cx + 31, cy + 20
            d.rounded_rectangle((bx0, by0, bx1, by1), radius=5, fill=(22, 28, 45), outline=(129, 140, 248), width=1)
            # 上半部发光横屏
            d.rounded_rectangle((bx0 + 6, by0 + 4, bx1 - 6, by0 + 18), radius=2, fill=(14, 116, 144), outline=(56, 189, 248), width=1)
            d.text((cx - 5, by0 + 5), "屏", font=self.f_xs, fill=(224, 242, 254))
            # 下半部迷你键盘点阵
            for r in range(2):
                for c in range(7):
                    px = bx0 + 6 + c * 7
                    py = by0 + 23 + r * 7
                    col = (192, 132, 252) if (r == 0 and c in (4, 5)) else (51, 65, 85)
                    d.rectangle((px, py, px + 4, py + 4), fill=col)
            lbl = "横握"
            tw = d.textlength(lbl, font=self.f_xs)
            d.text((cx - tw / 2, by1 + 4), lbl, font=self.f_xs, fill=(148, 163, 184))

    def _draw_radar_tile(self, dx: float = 0.0, dy: float = 0.0, locked: bool = False) -> Image.Image:
        """生成 48x48 赛博雷达准星局部图（带 2 颗淡出残影拖尾与抬鼠绿锁）。"""
        sz = 48
        rimg = Image.new("RGB", (sz, sz), (7, 11, 18))
        rd = ImageDraw.Draw(rimg)
        cx, cy = sz // 2, sz // 2
        ring_c = (34, 197, 94) if locked else (58, 74, 112)
        grid_c = (20, 83, 45) if locked else (28, 38, 60)
        bd_c = (52, 211, 153) if locked else (99, 102, 241)
        rd.rounded_rectangle((0, 0, sz - 1, sz - 1), radius=5, fill=(7, 11, 18), outline=bd_c, width=1)
        # 十字刻度线 + 双同心圆
        rd.line((4, cy, sz - 5, cy), fill=grid_c, width=1)
        rd.line((cx, 4, cx, sz - 5), fill=grid_c, width=1)
        rd.ellipse((cx - 18, cy - 18, cx + 18, cy + 18), outline=ring_c, width=1)
        rd.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), outline=grid_c, width=1)
        if locked:
            # 抬鼠锁定状态：绿色准星方框 + 中心绿点
            rd.rectangle((cx - 5, cy - 5, cx + 5, cy + 5), outline=(74, 222, 128), width=1)
            rd.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), fill=(134, 239, 172))
        else:
            # 将当前角速度映射到圆内偏移（半径限幅 16px）
            ox = max(-16.0, min(16.0, dx * 0.9))
            oy = max(-16.0, min(16.0, dy * 0.9))
            dist = (ox * ox + oy * oy) ** 0.5
            if dist > 16.0:
                ox = ox * 16.0 / dist
                oy = oy * 16.0 / dist
            px, py = int(round(cx + ox)), int(round(cy + oy))
            self.radar_trail.append((px, py))
            if len(self.radar_trail) > 3:
                self.radar_trail.pop(0)
            # 先画 2 颗淡出残影拖尾，再画前景发光核心点
            trail_cols = [(22, 78, 99), (14, 165, 233)]
            for idx, (tx, ty) in enumerate(self.radar_trail[:-1]):
                tc = trail_cols[min(idx, len(trail_cols) - 1)]
                rd.ellipse((tx - 2, ty - 2, tx + 2, ty + 2), fill=tc)
            # 发光外圈 + 亮白核心
            rd.ellipse((px - 4, py - 4, px + 4, py + 4), fill=(14, 116, 144))
            rd.ellipse((px - 2, py - 2, px + 2, py + 2), fill=(224, 242, 254))
        return rimg

    def _blit_radar_partial(self, dx: float, dy: float):
        """仅局部刷新 /dev/fb0 中的 48x48 雷达区域（<4ms，零卡顿不抢占飞鼠循环）。"""
        if not self.mouse_mode or not self.mouse_vertical:
            return
        with self.lock:
            if not self.mouse_mode or not self.mouse_vertical:
                return
            rimg = self._draw_radar_tile(dx, dy, locked=self.mouse_clutch)
            # 竖屏画布位置 (vx0=108, vy0=39, vx1=156, vy1=87) 逆时针转 90° 后对应物理坐标 px0=39, py0=14
            rrot = rimg.rotate(90, expand=True)
            raw = rgb888_to_rgb565_bytes(rrot)
            px0, py0, sz = 39, 14, 48
            row_bytes = sz * 2
            for row in range(sz):
                off = ((py0 + row) * W + px0) * 2
                self.fb.seek(off)
                self.fb.write(raw[row * row_bytes:(row + 1) * row_bytes])

    def render_splash(self, kb=None):
        """1.5 秒硬件点亮仪式开屏动画（支持按任意键秒跳过，结束即释放零常驻内存）。"""
        # (step_idx, laser_ratio, show_body, show_screen, lit_keys_level, show_brand)
        steps = [
            (0, 0.25, False, False, 0, False),
            (1, 0.72, False, False, 0, False),
            (2, 1.00, True,  False, 0, False),
            (3, 1.00, True,  False, 1, False),
            (4, 1.00, True,  True,  1, False),
            (5, 1.00, True,  True,  2, False),
            (6, 1.00, True,  True,  3, True),
            (7, 1.00, True,  True,  3, True),
            (8, 1.00, True,  True,  3, True),
        ]
        for s_idx, laser, show_body, show_scr, lit_lvl, show_brand in steps:
            with self.lock:
                img = Image.new("RGB", (W, H), (5, 8, 14))
                d = ImageDraw.Draw(img)
                # 微弱工业点阵底纹
                for gx in range(16, W - 10, 16):
                    for gy in range(14, H - 12, 16):
                        d.point((gx, gy), fill=(16, 24, 38))
                # 四角青色准星随激光展开亮起
                c_arm = int(10 * laser)
                if c_arm >= 3:
                    self._draw_corners(d, 10, 10, W - 10, H - 10, (56, 189, 248), arm=c_arm)

                if not show_body:
                    # 第 1~2 帧：中央青色激光横线从中心极速向左右展开
                    half = int(125 * laser)
                    d.line((W // 2 - half, H // 2, W // 2 + half, H // 2), fill=(56, 189, 248), width=2)
                    d.ellipse((W // 2 - 4, H // 2 - 4, W // 2 + 4, H // 2 + 4), fill=(224, 242, 254))
                else:
                    # 居中大号 Cardputer Zero 实物特写 (x=96..224, y=20..104)
                    bx0, by0, bx1, by1 = 96, 20, 224, 98
                    if not show_scr and lit_lvl == 0:
                        # 工程青色线框显现阶段
                        d.rounded_rectangle((bx0, by0, bx1, by1), radius=8, outline=(56, 189, 248), width=2)
                        d.rectangle((bx0 + 24, by0 + 5, bx1 - 24, by0 + 36), outline=(56, 189, 248), width=1)
                    else:
                        # 实体双层三明治机身点亮（深炭灰底座 + 工业浅灰外壳）
                        d.rounded_rectangle((bx0 + 2, by0 + 6, bx1 + 2, by1 + 7), radius=8, fill=(45, 52, 64), outline=(28, 34, 44), width=1)
                        d.rounded_rectangle((bx0, by0, bx1, by1), radius=8, fill=(210, 216, 224), outline=(148, 163, 184), width=1)
                        # 左上 M5/ESC 区域
                        d.rectangle((bx0 + 5, by0 + 5, bx0 + 21, by0 + 34), fill=(192, 198, 208))
                        d.ellipse((bx0 + 7, by0 + 24, bx0 + 14, by0 + 31), fill=(30, 36, 46))
                        d.ellipse((bx0 + 16, by0 + 26, bx0 + 19, by0 + 29), fill=(71, 85, 105))
                        # 中间屏幕黑框
                        d.rounded_rectangle((bx0 + 24, by0 + 4, bx1 - 24, by0 + 36), radius=3, fill=(15, 23, 42), outline=(71, 85, 105), width=1)
                        if show_scr:
                            # 彩屏点亮 + 实时跳动青绿波形
                            d.rectangle((bx0 + 27, by0 + 7, bx1 - 27, by0 + 33), fill=(8, 47, 73))
                            off_y = 2 if (s_idx % 2 == 0) else -2
                            wpts = [
                                (bx0 + 31, by0 + 20), (bx0 + 40, by0 + 20),
                                (bx0 + 46, by0 + 12 + off_y), (bx0 + 53, by0 + 27 - off_y),
                                (bx0 + 61, by0 + 10 - off_y), (bx0 + 69, by0 + 26 + off_y),
                                (bx0 + 77, by0 + 15 + off_y), (bx0 + 84, by0 + 20), (bx1 - 31, by0 + 20),
                            ]
                            d.line(wpts, fill=(56, 239, 195), width=2)
                        # 右上标志性 M5 红钮 + HOME/NEXT 条
                        red_c = (239, 68, 68) if lit_lvl >= 2 else (90, 40, 46)
                        d.rounded_rectangle((bx1 - 20, by0 + 5, bx1 - 5, by0 + 17), radius=2, fill=red_c)
                        d.rectangle((bx1 - 20, by0 + 21, bx1 - 5, by0 + 26), fill=(30, 41, 59))
                        d.rectangle((bx1 - 20, by0 + 29, bx1 - 5, by0 + 34), fill=(30, 41, 59))
                        # 4 行迷你键盘 + 蓝(Aa) / 橙(fn) / 黄(ctrl) 依次点亮！
                        for r in range(4):
                            for c in range(11):
                                kx = bx0 + 6 + c * 10 + (3 if c == 10 else 0)
                                ky = by0 + 40 + r * 9
                                if r == 2 and c == 0 and lit_lvl >= 1:
                                    kcol = (37, 99, 235)     # 蓝色 Aa
                                elif r == 3 and c == 0 and lit_lvl >= 2:
                                    kcol = (249, 115, 22)    # 橙色 fn
                                elif r == 3 and c == 1 and lit_lvl >= 3:
                                    kcol = (234, 179, 8)     # 黄色 ctrl
                                else:
                                    kcol = (30, 36, 46)
                                d.rectangle((kx, ky, kx + 8, ky + 6), fill=kcol)

                    # 底部品牌字标 + 扫光
                    if show_brand:
                        brand = "VIBE REMOTE"
                        tw = d.textlength(brand, font=self.f_lg)
                        bx = (W - tw - 48) / 2
                        d.text((bx, 116), brand, font=self.f_lg, fill=(241, 245, 249))
                        d.rounded_rectangle((bx + tw + 8, 118, bx + tw + 50, 134), radius=4, fill=(217, 119, 6))
                        d.text((bx + tw + 14, 119), "ZERO", font=self.f_sm, fill=(255, 255, 255))
                        sub = "POCKET AI VOICE · KEY · AIR MOUSE"
                        sw = d.textlength(sub, font=self.f_xs)
                        d.text(((W - sw) / 2, 140), sub, font=self.f_xs, fill=(100, 116, 139))

                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)

            # 支持按任意键 0ms 跳过开屏
            wait_s = 0.14 if s_idx < 7 else 0.24
            if kb is not None:
                try:
                    rl, _, _ = select.select([kb.fd], [], [], wait_s)
                    if rl:
                        for ev in kb.read():
                            if ev.type == ecodes.EV_KEY and ev.value == 1:
                                return
                except Exception:
                    time.sleep(wait_s)
            else:
                time.sleep(wait_s)

    def _render_mouse_vertical(self):
        """飞鼠竖握(屏幕在右)专属 170x320 真竖屏仪表盘：右上内置 48x48 赛博雷达准星 + 3x3 键位矩阵！"""
        VW, VH = H, W  # 170 x 320
        vimg = Image.new("RGB", (VW, VH), (8, 12, 20))
        d = ImageDraw.Draw(vimg)

        # 顶栏（竖屏状态栏）
        d.rectangle((0, 0, VW, 26), fill=(14, 20, 34))
        d.line((0, 26, VW, 26), fill=(46, 36, 78), width=1)
        d.rectangle((0, 5, 3, 21), fill=(167, 139, 250))
        d.text((9, 6), "AIR MOUSE", font=self.f_md, fill=(216, 180, 254))
        os_lbl = "WIN" if self.host_os == "win" else "MAC"
        if self.online:
            d.rounded_rectangle((VW - 48, 5, VW - 6, 21), radius=8, fill=(15, 45, 36), outline=(52, 211, 153), width=1)
            d.ellipse((VW - 42, 10, VW - 37, 15), fill=(52, 211, 153))
            d.text((VW - 34, 6), os_lbl, font=self.f_xs, fill=(110, 231, 183))
        else:
            d.rounded_rectangle((VW - 48, 5, VW - 6, 21), radius=8, fill=(56, 20, 26), outline=(248, 113, 113), width=1)
            d.text((VW - 38, 6), "离线", font=self.f_xs, fill=(252, 165, 165))

        # 参数状态卡（左侧速度/方向 + 右侧 48x48 实时赛博雷达准星！）
        d.rounded_rectangle((8, 34, VW - 8, 92), radius=7, fill=(22, 16, 42), outline=(139, 92, 246), width=1)
        self._draw_corners(d, 8, 34, VW - 8, 92, (196, 181, 253), arm=5)
        d.text((16, 40), f"速度 {self.mouse_sens:.1f}x", font=self.f_md, fill=(241, 245, 249))
        d.text((16, 61), f"方向 #{self.mouse_axis_mode % 4}", font=self.f_sm, fill=(125, 211, 252))
        d.text((16, 77), "GYRO LIVE", font=self.f_xs, fill=(100, 116, 139))
        # 贴入 48x48 赛博雷达初始帧于 (108, 39)
        vimg.paste(self._draw_radar_tile(0.0, 0.0, locked=self.mouse_clutch), (108, 39))

        if self.mouse_clutch:
            d.rounded_rectangle((8, 100, VW - 8, 126), radius=6, fill=(15, 76, 58), outline=(52, 211, 153), width=1)
            tw = d.textlength("● 抬鼠冻结中 · 调整手位", font=self.f_sm)
            d.text(((VW - tw) / 2, 106), "● 抬鼠冻结中 · 调整手位", font=self.f_sm, fill=(167, 243, 208))
        else:
            d.rounded_rectangle((8, 100, VW - 8, 126), radius=6, fill=(14, 22, 38), outline=(38, 52, 76), width=1)
            tw = d.textlength("竖握(屏在右) · 晃动移光标", font=self.f_sm)
            d.text(((VW - tw) / 2, 106), "竖握(屏在右) · 晃动移光标", font=self.f_sm, fill=(147, 197, 253))

        # 3x3 九宫格实体按键对照面板（完全对应竖握中下部物理排列！）
        d.text((12, 134), "单手键位对照 (中下部)", font=self.f_xs, fill=(148, 163, 184))
        grid = [
            [("B", "归中", (30, 58, 138), (96, 165, 250)),  ("H", "加速", (30, 41, 59), (100, 116, 139)), ("Y", "滚上", (22, 78, 99), (56, 189, 248))],
            [("N", "抬鼠", (120, 53, 15) if not self.mouse_clutch else (16, 120, 82), (251, 191, 36) if not self.mouse_clutch else (52, 211, 153)),
             ("J", "左键", (88, 28, 135), (192, 132, 252)), ("U", "右键", (30, 64, 175), (96, 165, 250))],
            [("M", "换向", (30, 41, 59), (100, 116, 139)), ("K", "减速", (30, 41, 59), (100, 116, 139)), ("I", "滚下", (22, 78, 99), (56, 189, 248))],
        ]
        cw, ch = 48, 38
        gx0, gy0 = 10, 150
        for r in range(3):
            for c in range(3):
                k, lbl, bg, bd = grid[r][c]
                x0 = gx0 + c * (cw + 3)
                y0 = gy0 + r * (ch + 4)
                d.rounded_rectangle((x0, y0, x0 + cw, y0 + ch), radius=5, fill=bg, outline=bd, width=1)
                d.text((x0 + 6, y0 + 3), k, font=self.f_md, fill=(255, 255, 255))
                d.text((x0 + 6, y0 + 21), lbl, font=self.f_xs, fill=(215, 228, 245))

        # 底部操作提示
        d.line((10, 282, VW - 10, 282), fill=(30, 41, 59), width=1)
        d.text((12, 288), "V: 切横握   J长按: 拖动", font=self.f_xs, fill=(148, 163, 184))
        d.text((12, 303), "短按 ESC: 返回语音遥控", font=self.f_xs, fill=(125, 211, 252))

        # 逆时针旋转 90° 贴合「顺时针90°竖握(屏幕在右)」物理视角
        return vimg.rotate(90, expand=True)

    def render(self):
        with self.lock:
            # 竖握飞鼠模式：直接渲染 170x320 真竖屏遥控仪表盘（文字正对竖握视角，不再歪头看！）
            if self.mouse_mode and self.mouse_vertical and not self.pin_mode and not self.pair_mode:
                img = self._render_mouse_vertical()
                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)
                return

            # 判断是否为纯净极客主页面、沉浸式键盘模式、实时无线麦模式或设备选择页
            is_home = not (self.pin_mode or self.pair_mode or self.dev_mode or self.kb_mode or self.mouse_mode or self.live_mic_mode)
            is_kb_page = self.kb_mode and not (self.pin_mode or self.pair_mode or self.dev_mode)
            is_live_mic_page = self.live_mic_mode and not (self.pin_mode or self.pair_mode or self.dev_mode)
            is_dev_page = self.dev_mode and not (self.pin_mode or self.pair_mode)
            accent, scr_bg, btn_fg = self._get_theme_colors()

            img = Image.new("RGB", (W, H), (0, 0, 0) if (is_home or is_kb_page or is_live_mic_page or is_dev_page) else (8, 12, 20))
            d = ImageDraw.Draw(img)

            if is_dev_page:
                # 纯黑极客沉浸式设备切换页：彻底移除多余的 1~4 应用栏，释放整块大列表区（可一次展示 5 台电脑）
                d.line((7, 18, 13, 6), fill=accent, width=2)
                d.text((17, 5), "DEVICES", font=self.f_sm, fill=(248, 250, 252))
                cnt_s = "扫描中…" if self.dev_scanning else f"共 {len(self.dev_list)} 台"
                d.rounded_rectangle((84, 4, 146, 20), radius=4, fill=(18, 26, 40), outline=accent, width=1)
                d.text((90, 5), cnt_s, font=self.f_xs, fill=accent)
                self._draw_battery(d, W - 23, 7)
                d.line((6, 23, W - 6, 23), fill=accent, width=1)

                if self.dev_scanning:
                    d.text((16, 48), "正在扫描局域网与远程电脑…", font=self.f_md, fill=accent)
                    d.text((16, 74), "请确认电脑端服务已启动", font=self.f_sm, fill=(203, 213, 225))
                    d.text((16, 96), "首次连接新电脑请按 Q 扫码直传下载", font=self.f_xs, fill=(148, 163, 184))
                elif not self.dev_list:
                    d.text((16, 46), "未发现同 Wi-Fi 下的电脑", font=self.f_md, fill=(252, 165, 165))
                    d.text((16, 72), "按 Q 扫码局域网直传安装电脑端", font=self.f_sm, fill=accent)
                    d.text((16, 94), "已启动电脑端请按 R 重新扫描", font=self.f_xs, fill=(148, 163, 184))
                else:
                    max_vis = 5
                    start = max(0, min(self.dev_idx - 2, max(0, len(self.dev_list) - max_vis)))
                    y = 31
                    for idx in range(start, min(len(self.dev_list), start + max_vis)):
                        dev = self.dev_list[idx]
                        sel = (idx == self.dev_idx)
                        cur = (dev["mac_url"] == self.mac_url)
                        if sel:
                            d.rounded_rectangle((8, y - 2, W - 8, y + 18), radius=5, fill=accent)
                            fg_main, fg_sub = btn_fg, btn_fg
                        else:
                            d.rounded_rectangle((8, y - 2, W - 8, y + 18), radius=5, fill=(12, 18, 28), outline=(26, 36, 54), width=1)
                            fg_main, fg_sub = (226, 232, 240), (148, 163, 184)
                        os_s = "WIN" if dev.get("os") == "win" else "MAC"
                        tag = f"TS·{os_s}" if dev.get("remote") else os_s
                        mark = "● " if cur else "  "
                        name = f"{idx+1}.{mark}[{tag}] {dev['host'][:13]}"
                        ip_tail = "." + dev["ip"].split(".")[-1] if "." in dev.get("ip", "") else ""
                        d.text((14, y + 1), name, font=self.f_sm, fill=fg_main)
                        if ip_tail:
                            tw = d.textlength(ip_tail, font=self.f_sm)
                            d.text((W - 14 - tw, y + 1), ip_tail, font=self.f_sm, fill=fg_sub)
                        y += 22

                self._draw_keycaps(d, [("↑↓", "选"), ("OK", "连"), ("Q", "加新机"), ("R", "重扫"), ("ESC", "退")])
                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)
                return

            if is_live_mic_page:
                # 沉浸式 LIVE MIC 实时无线麦克风界面（电话 / AI 实时语音聊天收音器）
                d.line((7, 18, 13, 6), fill=accent, width=2)
                d.text((17, 5), "LIVE MIC", font=self.f_sm, fill=(248, 250, 252))
                if self.live_mic_muted:
                    st_t, st_c = "已静音", (248, 113, 113)
                elif self.remote_vmic_ready:
                    st_t, st_c = "实时收音中", (74, 222, 128)
                else:
                    st_t, st_c = "需装虚拟声卡", (251, 191, 36)
                d.rounded_rectangle((88, 4, 166, 20), radius=4, fill=(18, 26, 40), outline=st_c, width=1)
                d.text((94, 5), st_t, font=self.f_xs, fill=st_c)
                os_s = "WIN" if self.host_os == "win" else "MAC"
                d.ellipse((W - 76, 8, W - 70, 14), fill=(74, 222, 128) if self.online else (248, 113, 113))
                d.text((W - 66, 5), os_s, font=self.f_xs, fill=(148, 163, 184))
                self._draw_battery(d, W - 23, 7)
                d.line((6, 23, W - 6, 23), fill=accent, width=1)

                # 左侧：同花色复古电脑猫（睁大眼聆听态实时陪伴）
                pc_im = self._get_tinted_pc("cat_listen", scr_bg, self.active_idx)
                if pc_im is not None:
                    img.paste(pc_im, (10, 29))
                    sx0, sy0, sx1, sy1 = 39, 64, 83, 100
                    cx, cy = (sx0 + sx1) // 2, (sy0 + sy1) // 2
                    ring_c = (248, 113, 113) if self.live_mic_muted else accent
                    d.ellipse((cx - 10, cy - 10, cx + 10, cy + 10), outline=ring_c, width=1)
                    d.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=ring_c)

                # 右侧：实时通话计时 + 示波器声波区 (x=130..314, y=30..140)
                img.paste(self._render_live_mic_panel(accent), (130, 30))

                mute_lbl = "恢复开麦" if self.live_mic_muted else "闭麦静音"
                gate_lbl = ("降噪:关", "降噪:中", "降噪:强")[self.live_mic_gate_idx % 3]
                self._draw_keycaps(d, [("空格", mute_lbl), ("N", gate_lbl), ("+/-", f"{self.live_mic_gain:.0f}x"), ("ESC", "挂断")])
                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)
                return

            if is_kb_page:
                # 沉浸式极客键盘直通页：彻底去掉无用 1~4 应用条，纯黑通透 + 左侧实时击键 HUD + 右侧 Bongo Cat 敲键盘大舞台！
                d.line((7, 18, 13, 6), fill=accent, width=2)
                d.text((17, 5), "KEYBOARD", font=self.f_sm, fill=(248, 250, 252))
                cat_tags = ("小白猫", "蓝猫", "起司猫", "暹罗猫", "大橘猫", "三花猫", "奶牛猫", "玄猫")
                ctag = cat_tags[self.active_idx % 8]
                d.rounded_rectangle((96, 4, 144, 20), radius=4, fill=(18, 26, 40), outline=accent, width=1)
                d.text((102, 5), ctag, font=self.f_xs, fill=accent)
                os_s = "WIN" if self.host_os == "win" else "MAC"
                d.ellipse((W - 76, 8, W - 70, 14), fill=(74, 222, 128) if self.online else (248, 113, 113))
                d.text((W - 66, 5), os_s, font=self.f_xs, fill=(148, 163, 184))
                self._draw_battery(d, W - 23, 7)
                d.line((6, 23, W - 6, 23), fill=accent, width=1)

                # 左侧极客终端 HUD (x=12..170)
                d.text((12, 34), "> 键盘直通电脑", font=self.f_md, fill=accent)
                d.text((12, 52), "拼音 / 英文 / 符号实时输入", font=self.f_xs, fill=(148, 163, 184))
                # 实时击键回显大胶囊 (x=12..170, y=68..106)
                d.rounded_rectangle((12, 68, 169, 105), radius=6, fill=(14, 20, 32), outline=accent if self.kb_last_key else (36, 50, 74), width=1)
                if self.kb_last_key:
                    klbl = self.kb_last_key[:10]
                    tw = int(d.textlength(klbl, font=self.f_big))
                    d.text((12 + max(8, (158 - tw) // 2), 76), klbl, font=self.f_big, fill=accent)
                else:
                    d.text((28, 79), "直接敲击任意键…", font=self.f_sm, fill=(100, 116, 139))
                d.text((12, 116), "支持退格 · 回车 · 方向键", font=self.f_xs, fill=(100, 116, 139))
                d.text((12, 130), "3ms 局部刷新 · 敲字零延迟", font=self.f_xs, fill=(71, 85, 105))

                # 右侧 114x112 方案2大颗粒粗黑边像素猫敲 3/4 复古键盘舞台 (x=190..304, y=30..142)
                img.paste(self._render_kb_paws_img(accent), (190, 30))

                self._draw_keycaps(d, [("任意键", "直通电脑"), ("ESC", "返回语音遥控")])
                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)
                return

            if is_home:
                # 顶栏：当前激活 5~8 应用、按 5~8 闪切 1.8s 内或按 9 查表时显示 5~8 页，其余时间显示 1~4 页
                in_macro_flash = time.monotonic() < self.macro_flash_until
                active_in_upper = (
                    4 <= self.active_idx < len(self.presets)
                    and self.presets[self.active_idx].get("type", "switch") == "switch"
                )
                show_macro_bar = (self.macro_hud_mode or in_macro_flash or active_in_upper) and len(self.presets) > 4
                use_amber_bar = (self.macro_hud_mode or in_macro_flash) and not (active_in_upper and not self.macro_hud_mode and not in_macro_flash)
                bar_accent = (245, 158, 11) if use_amber_bar else accent
                d.line((7, 18, 13, 6), fill=bar_accent, width=2)
                d.text((16, 5), "KEY" if use_amber_bar else "VIBE", font=self.f_sm, fill=(253, 224, 71) if use_amber_bar else (241, 245, 249))
                px = 49
                max_bar_x = W - 61 if len(self.presets) > 4 else W - 36
                bar_items = [(i + 4, p) for i, p in enumerate(self.presets[4:8])] if show_macro_bar else [(i, p) for i, p in enumerate(self.presets[:4])]
                # 根据 4 项总宽度自适应间距与截断，确保永远不遮挡右侧 [9▶] 切换徽标
                cut_n = 3
                gap = 10
                total_w = sum(int(d.textlength(f"{ri+1} {p['label'][:cut_n]}", font=self.f_sm)) for ri, p in bar_items) + gap * max(0, len(bar_items) - 1)
                if px + total_w > max_bar_x:
                    gap = 7
                    total_w = sum(int(d.textlength(f"{ri+1} {p['label'][:cut_n]}", font=self.f_sm)) for ri, p in bar_items) + gap * max(0, len(bar_items) - 1)
                if px + total_w > max_bar_x:
                    cut_n = 2
                for ri, p in bar_items:
                    lbl = f"{ri+1} {p['label'][:cut_n]}"
                    tw = int(d.textlength(lbl, font=self.f_sm))
                    if px + tw > max_bar_x + 2:
                        break
                    if show_macro_bar:
                        is_flash_hit = (in_macro_flash and ri == self.macro_flash_idx)
                        is_app_hit = (ri == self.active_idx and p.get("type", "switch") == "switch")
                        if is_flash_hit and not is_app_hit:
                            d.rounded_rectangle((px - 3, 4, px + tw + 3, 20), radius=4, fill=(245, 158, 11))
                            d.text((px, 5), lbl, font=self.f_sm, fill=(11, 16, 27))
                        elif is_app_hit:
                            d.rounded_rectangle((px - 3, 4, px + tw + 3, 20), radius=4, fill=accent)
                            d.text((px, 5), lbl, font=self.f_sm, fill=btn_fg)
                        else:
                            d.text((px, 5), lbl, font=self.f_sm, fill=(203, 213, 225) if use_amber_bar else (148, 163, 184))
                    else:
                        active = (ri == self.active_idx)
                        if active:
                            d.rounded_rectangle((px - 3, 4, px + tw + 3, 20), radius=4, fill=accent)
                            d.text((px, 5), lbl, font=self.f_sm, fill=btn_fg)
                        else:
                            d.text((px, 5), lbl, font=self.f_sm, fill=(148, 163, 184))
                    px += tw + gap
                # 1~4 后面紧跟 [9▶] / [◀9] 转换标志胶囊（手绘像素三角，零字体缺失风险）
                if len(self.presets) > 4:
                    bx0, bx1 = W - 57, W - 36
                    if show_macro_bar:
                        d.rounded_rectangle((bx0, 4, bx1, 20), radius=4, fill=(14, 24, 40), outline=accent, width=1)
                        d.polygon([(bx0 + 7, 8), (bx0 + 3, 12), (bx0 + 7, 16)], fill=accent)
                        d.text((bx0 + 10, 5), "9", font=self.f_xs, fill=accent)
                    else:
                        d.rounded_rectangle((bx0, 4, bx1, 20), radius=4, fill=(38, 26, 8), outline=(245, 158, 11), width=1)
                        d.text((bx0 + 4, 5), "9", font=self.f_xs, fill=(253, 224, 71))
                        d.polygon([(bx1 - 7, 8), (bx1 - 3, 12), (bx1 - 7, 16)], fill=(251, 191, 36))
                # 右上在线绿/红微点 + 电池图标
                d.ellipse((W - 32, 9, W - 26, 15), fill=(52, 211, 153) if self.online else (248, 113, 113))
                self._draw_battery(d, W - 23, 7)
                # 顶栏下方 1px 通栏主题色细光条
                d.line((6, 23, W - 6, 23), fill=bar_accent, width=1)

                # 按 9 呼出「5~8 自定义快捷键速查浮层」（不占平时主屏空间，浮层内直按 5~8 可立即触发）
                if self.macro_hud_mode and self.state == "idle":
                    d.rounded_rectangle((8, 29, W - 8, 142), radius=7, fill=(12, 17, 28), outline=(245, 158, 11), width=1)
                    self._draw_corners(d, 8, 29, W - 8, 142, (251, 191, 36), arm=5)
                    d.text((16, 33), "5~8 自定义快捷键（直按触发）", font=self.f_xs, fill=(251, 191, 36))
                    d.text((W - 64, 33), "9/ESC 关", font=self.f_xs, fill=(148, 163, 184))
                    macros = self.presets[4:8]
                    cw, ch = 144, 41
                    for mi in range(4):
                        col = mi % 2
                        row = mi // 2
                        cx0 = 14 + col * (cw + 4)
                        cy0 = 50 + row * (ch + 5)
                        cx1 = cx0 + cw
                        cy1 = cy0 + ch
                        is_hi = (mi + 4 == self.macro_flash_idx)
                        c_bg = (42, 31, 14) if is_hi else (18, 26, 42)
                        c_bd = (251, 191, 36) if is_hi else (42, 56, 82)
                        d.rounded_rectangle((cx0, cy0, cx1, cy1), radius=5, fill=c_bg, outline=c_bd, width=1)
                        # 左上琥珀色键号徽章
                        d.rounded_rectangle((cx0 + 5, cy0 + 5, cx0 + 21, cy0 + 20), radius=4, fill=(245, 158, 11))
                        d.text((cx0 + 10, cy0 + 5), str(mi + 5), font=self.f_xs, fill=(11, 16, 27))
                        if mi < len(macros):
                            mp = macros[mi]
                            d.text((cx0 + 26, cy0 + 5), str(mp.get("label", ""))[:7], font=self.f_sm, fill=(248, 250, 252))
                            d.text((cx0 + 6, cy0 + 24), self._preset_brief(mp)[:17], font=self.f_xs, fill=(148, 163, 184))
                        else:
                            d.text((cx0 + 26, cy0 + 5), "未配置", font=self.f_sm, fill=(100, 116, 139))
                            d.text((cx0 + 6, cy0 + 24), "电脑网页端可自定义", font=self.f_xs, fill=(71, 85, 105))
                    self._draw_keycaps(d, [("5-8", "触发"), ("Y", "同意审核"), ("N", "拒绝"), ("9/ESC", "关闭")])
                    raw = rgb888_to_rgb565_bytes(img)
                    self.fb.seek(0)
                    self.fb.write(raw)
                    return

                # 左侧：精绘复古像素 CRT 电脑 + 屏幕内万能 `> 短名█`
                self._draw_mini_monitor(img, d, accent, scr_bg)

                # 右侧：极简纯黑通透交互大字区 (x=132..314, y=30..144)
                # 超长语音(>36字)自动弹出全宽主题色预览确认框，避免截断看不到全文
                if self.preview_mode and self.last_text and self.state == "idle":
                    d.rounded_rectangle((8, 29, W - 8, 142), radius=7, fill=(10, 15, 24), outline=accent, width=1)
                    self._draw_corners(d, 8, 29, W - 8, 142, accent, arm=5)
                    hdr = f"长文本预览（{len(self.last_text)}字）"
                    if self.last_asr_badge:
                        hdr += f" · {self.last_asr_badge}"
                    d.text((16, 34), hdr, font=self.f_xs, fill=accent)
                    lines = wrap_text(d, self.last_text, self.f_md, W - 32, max_lines=5)
                    y = 50
                    for ln in lines:
                        d.text((16, y), ln, font=self.f_md, fill=(248, 250, 252))
                        y += 17
                    e_lbl = "自动发" if self.auto_enter else "手动发"
                    self._draw_keycaps(d, [("OK", "发送"), ("R", "清空重说"), ("ESC", "关闭预览"), ("E", e_lbl)])
                    raw = rgb888_to_rgb565_bytes(img)
                    self.fb.seek(0)
                    self.fb.write(raw)
                    return

                rx0, rx1 = 132, W - 6
                if self.state == "recording":
                    elap = max(0.0, time.monotonic() - self.rec_started_at)
                    pulse_r = 4 if int(elap * 4) % 2 == 0 else 2
                    d.ellipse((rx0 + 5 - pulse_r, 38 - pulse_r, rx0 + 5 + pulse_r, 38 + pulse_r), fill=(248, 113, 113))
                    title = "免提录音" if self.rec_handsfree else "正在说话"
                    d.text((rx0 + 15, 31), title, font=self.f_md, fill=(254, 202, 202))
                    tm_s = f"{elap:04.1f}s"
                    tw = d.textlength(tm_s, font=self.f_md)
                    d.text((rx1 - tw, 31), tm_s, font=self.f_md, fill=(255, 255, 255))
                    # 宽幅连续示波器声波窗
                    wx0, wy0, wx1, wy1 = rx0, 56, rx1, 108
                    wmid = (wy0 + wy1) // 2
                    d.rounded_rectangle((wx0, wy0, wx1, wy1), radius=5, fill=(22, 9, 14), outline=(153, 27, 27), width=1)
                    d.line((wx0 + 4, wmid, wx1 - 4, wmid), fill=(80, 24, 34), width=1)
                    top_pts, bot_pts = [], []
                    n_w = max(1, len(self.mic_wave))
                    for bi, lv in enumerate(self.mic_wave):
                        bx = wx0 + 5 + int(bi * (wx1 - wx0 - 10) / max(1, n_w - 1))
                        amp = max(1, int(lv * 21))
                        d.line((bx, wmid - amp, bx, wmid + amp), fill=(190, 42, 62), width=2)
                        top_pts.append((bx, wmid - amp))
                        bot_pts.append((bx, wmid + amp))
                    if len(top_pts) >= 2:
                        d.line(top_pts, fill=(252, 165, 165), width=2)
                        d.line(bot_pts, fill=(248, 113, 113), width=1)
                    # 底部双胶囊按钮
                    d.rounded_rectangle((rx0, 117, rx0 + 84, 139), radius=5, fill=accent)
                    d.text((rx0 + 10, 121), "OK 发送" if self.rec_handsfree else "松空格发", font=self.f_sm, fill=btn_fg)
                    d.rounded_rectangle((rx0 + 92, 117, rx1, 139), radius=5, outline=(248, 113, 113), width=1)
                    d.text((rx0 + 106, 121), "DEL 取消", font=self.f_sm, fill=(252, 165, 165))
                elif self.state == "transcribing":
                    d.text((rx0, 34), "⚡ 正在识别…", font=self.f_lg, fill=accent)
                    d.text((rx0, 64), "本地离线转写" if self.asr_mode == "local" else "云端识别转写", font=self.f_big, fill=(241, 245, 249))
                    d.text((rx0, 96), "即将发送到当前电脑", font=self.f_sm, fill=(148, 163, 184))
                elif not self.online:
                    # 离线 / 新用户首次开箱零困惑引导区（一步直达扫码装电脑或搜局域网）
                    d.ellipse((rx0, 35, rx0 + 8, 43), fill=(251, 191, 36) if not self.mac_url else (248, 113, 113))
                    top_tip = "首次使用 · 先连电脑" if not self.mac_url else "电脑离线 · 重新连接"
                    d.text((rx0 + 13, 33), top_tip, font=self.f_sm, fill=(253, 224, 71) if not self.mac_url else (252, 165, 165))
                    if not self.mac_url:
                        d.text((rx0, 56), "① 电脑装客户端", font=self.f_lg, fill=(248, 250, 252))
                        d.text((rx0, 77), "按 Q 扫码局域网直传", font=self.f_sm, fill=accent)
                        d.text((rx0, 96), "② 已装好？按 L 搜电脑", font=self.f_sm, fill=(148, 163, 184))
                    else:
                        d.text((rx0, 58), f"未连上 {self.host_name[:9]}", font=self.f_lg, fill=(248, 250, 252))
                        d.text((rx0, 82), "请确认电脑端已运行", font=self.f_sm, fill=(148, 163, 184))
                        d.text((rx0, 99), "按 L 重搜 · 按 Q 加新机", font=self.f_xs, fill=(125, 211, 252))
                    # 底部高对比双行动主按钮：Q 扫码安装 / L 搜电脑
                    d.rounded_rectangle((rx0, 118, rx0 + 96, 140), radius=5, fill=accent)
                    d.text((rx0 + 10, 122), "Q 扫码安装", font=self.f_sm, fill=btn_fg)
                    d.rounded_rectangle((rx0 + 102, 118, rx1, 140), radius=5, outline=accent, width=1)
                    d.text((rx0 + 114, 122), "L 搜电脑", font=self.f_sm, fill=(226, 232, 240))
                else:
                    # 顶部迷你主题色声波装饰 + 状态文字 + 系统徽标
                    for bi, bh in enumerate((4, 9, 13, 8, 5, 11, 6)):
                        bx = rx0 + bi * 4
                        d.line((bx, 39 - bh // 2, bx, 39 + bh // 2), fill=accent, width=2)
                    d.line((rx0 + 32, 33, rx0 + 32, 45), fill=(71, 85, 105), width=1)
                    if self.last_asr_badge:
                        st_short = f"{self.last_asr_badge} · {'自动发' if self.auto_enter else '待确认'}"
                    else:
                        st_short = self.status_msg[:13]
                    d.text((rx0 + 38, 33), st_short, font=self.f_sm, fill=accent)
                    os_tag = "WIN" if self.host_os == "win" else "MAC"
                    tw_os = int(d.textlength(os_tag, font=self.f_xs))
                    d.text((rx1 - tw_os, 34), os_tag, font=self.f_xs, fill=(100, 116, 139))

                    # 中央智能自适应字号文字区：短句(<=16字)用18px大粗体2行，中长句(17~36字)用13px中字3~4行
                    body = self.last_text or "按住空格说话"
                    if len(body) <= 16:
                        lines = wrap_text(d, body, self.f_big, rx1 - rx0 - 6, max_lines=2)
                        y = 58
                        for li, ln in enumerate(lines):
                            d.text((rx0, y), ln, font=self.f_big, fill=(248, 250, 252))
                            if li == len(lines) - 1:
                                ltw = int(d.textlength(ln, font=self.f_big))
                                if rx0 + ltw + 6 < rx1:
                                    d.rectangle((rx0 + ltw + 3, y + 3, rx0 + ltw + 7, y + 19), fill=accent)
                            y += 26
                    else:
                        lines = wrap_text(d, body, self.f_md, rx1 - rx0 - 4, max_lines=3)
                        y = 55
                        for ln in lines:
                            d.text((rx0, y), ln, font=self.f_md, fill=(248, 250, 252))
                            y += 19

                    # 底部高对比双胶囊行动按钮（图 2 灵魂设计！）
                    if self.last_text and not self.auto_enter:
                        d.rounded_rectangle((rx0, 118, rx0 + 82, 140), radius=5, fill=accent)
                        d.text((rx0 + 16, 122), "OK 发送", font=self.f_sm, fill=btn_fg)
                        d.rounded_rectangle((rx0 + 90, 118, rx1, 140), radius=5, outline=accent, width=1)
                        d.text((rx0 + 108, 122), "R 清空", font=self.f_sm, fill=(226, 232, 240))
                    else:
                        d.rounded_rectangle((rx0, 118, rx0 + 88, 140), radius=5, fill=accent)
                        d.text((rx0 + 14, 122), "空格 说话", font=self.f_sm, fill=btn_fg)
                        d.rounded_rectangle((rx0 + 96, 118, rx1, 140), radius=5, outline=accent, width=1)
                        d.text((rx0 + 112, 122), "G 飞鼠", font=self.f_sm, fill=(226, 232, 240))

                # 极简物理键帽底栏（右侧大按钮已有 G 飞鼠，底栏腾出位置放 9:5-8 速查引导）
                if not self.online:
                    self._draw_keycaps(d, [("Q", "扫码装电脑"), ("L", "搜局域网"), ("ESC", "长按退")])
                elif self.remote_vmic_ready:
                    self._draw_keycaps(d, [("Y/N", "审核"), ("Tab", "免提"), ("K", "打字"), ("9", "宏"), ("V", "开麦"), ("L", "切机")])
                else:
                    e_lbl = "自动" if self.auto_enter else "手动"
                    self._draw_keycaps(d, [("Y/N", "审核"), ("Tab", "免提"), ("K", "打字"), ("9", "宏"), ("L", "切机"), ("E", e_lbl)])
                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)
                return

            # 顶栏（特殊子页面沿用工业极客顶栏）
            d.rectangle((0, 0, W, 24), fill=(13, 19, 32))
            d.line((0, 24, W, 24), fill=(30, 41, 59), width=1)
            d.rectangle((0, 4, 3, 20), fill=(56, 189, 248))
            d.text((8, 4), "VIBE", font=self.f_md, fill=(241, 245, 249))
            d.text((44, 5), "//", font=self.f_sm, fill=(71, 85, 105))
            m_txt = "本地" if self.asr_mode == "local" else "云端"
            e_txt = "自动发" if self.auto_enter else "手动发"
            d.rounded_rectangle((58, 4, 146, 20), radius=4, fill=(22, 32, 50), outline=(42, 58, 86), width=1)
            d.text((64, 5), f"{m_txt} · {e_txt}", font=self.f_sm, fill=(147, 197, 253))
            # 右侧迷你电池 + 在线/系统状态胶囊
            self._draw_battery(d, W - 82, 7)
            if self.online:
                os_lbl = "WIN" if self.host_os == "win" else "MAC"
                d.rounded_rectangle((W - 58, 4, W - 6, 20), radius=8, fill=(15, 45, 36), outline=(52, 211, 153), width=1)
                d.ellipse((W - 52, 9, W - 46, 15), fill=(52, 211, 153))
                d.text((W - 42, 5), os_lbl, font=self.f_sm, fill=(110, 231, 183))
            else:
                d.rounded_rectangle((W - 58, 4, W - 6, 20), radius=8, fill=(56, 20, 26), outline=(248, 113, 113), width=1)
                d.ellipse((W - 52, 9, W - 46, 15), fill=(248, 113, 113))
                d.text((W - 42, 5), "离线", font=self.f_sm, fill=(252, 165, 165))

            # 配对码输入卡片模式（连接新电脑时输入电脑设置页显示的 6 位一次性配对码）
            if self.pin_mode and self.pin_target:
                d.rounded_rectangle((8, 28, W - 8, H - 26), radius=7, fill=(14, 22, 36), outline=(56, 189, 248), width=1)
                self._draw_corners(d, 8, 28, W - 8, H - 26, (125, 211, 252), arm=6)
                t_os = "WIN" if self.pin_target.get("os") == "win" else "MAC"
                d.text((18, 35), f"安全配对 [{t_os}] {self.pin_target.get('host', '')[:12]}", font=self.f_md, fill=(125, 211, 252))
                d.text((18, 55), "请在电脑设置页点「开启配对」并输入 6 位码：", font=self.f_sm, fill=(203, 213, 225))
                code_disp = " ".join(list(self.pin_buf) + ["_"] * (6 - len(self.pin_buf)))
                d.rounded_rectangle((36, 75, W - 36, 108), radius=6, fill=(8, 13, 24), outline=(96, 165, 250), width=1)
                tw = d.textlength(code_disp, font=self.f_lg)
                d.text(((W - tw) / 2, 82), code_disp, font=self.f_lg, fill=(253, 224, 71))
                if self.pin_err:
                    d.text((18, 116), self.pin_err[:28], font=self.f_sm, fill=(252, 165, 165))
                else:
                    d.text((18, 116), "输入 6 位数字后自动提交（或按 OK）", font=self.f_sm, fill=(148, 163, 184))
                self._draw_keycaps(d, [("0-9", "输入"), ("DEL", "退格"), ("OK", "确认"), ("ESC", "取消")])
                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)
                return

            # 配对二维码全屏卡片模式（独立于 1~4 预设栏，给二维码足够清晰的大尺寸）
            if self.pair_mode:
                d.rounded_rectangle((8, 28, W - 8, H - 26), radius=7, fill=(14, 22, 36), outline=(56, 189, 248), width=1)
                self._draw_corners(d, 8, 28, W - 8, H - 26, (125, 211, 252), arm=6)
                if self.pair_qr:
                    qn = len(self.pair_qr)
                    cell = 3
                    qpx = qn * cell
                    # 标准 4 模块留白（12px），大幅提高手机反光/斜角扫码识别率（P1-14）
                    pad = min(12, max(6, (108 - qpx) // 2))
                    bx0, by0 = 14, 32 + max(0, (108 - (qpx + pad * 2)) // 2)
                    d.rectangle((bx0, by0, bx0 + qpx + pad * 2, by0 + qpx + pad * 2), fill=(255, 255, 255))
                    for r in range(qn):
                        for c in range(qn):
                            if self.pair_qr[r][c]:
                                x0 = bx0 + pad + c * cell
                                y0 = by0 + pad + r * cell
                                d.rectangle((x0, y0, x0 + cell - 1, y0 + cell - 1), fill=(0, 0, 0))
                tx = 132
                d.text((tx, 34), "添加新电脑（局域网直传）", font=self.f_md, fill=(125, 211, 252))
                d.text((tx, 54), "扫码或电脑浏览器打开：", font=self.f_sm, fill=(203, 213, 225))
                d.text((tx, 70), self.pair_url.replace("http://", ""), font=self.f_sm, fill=(253, 224, 71))
                d.text((tx, 88), "下载解压双击运行即可", font=self.f_sm, fill=(148, 163, 184))
                if self.pair_found:
                    ptag = "WIN" if self.pair_found.get("os") == "win" else "MAC"
                    d.rounded_rectangle((tx - 2, 108, W - 14, 136), radius=5, fill=(20, 83, 45), outline=(74, 222, 128), width=1)
                    d.text((tx + 4, 114), f"发现[{ptag}] {self.pair_found['host'][:9]} OK连", font=self.f_sm, fill=(187, 247, 208))
                else:
                    d.text((tx, 114), "等待新电脑上线自动发现…", font=self.f_sm, fill=(100, 116, 139))
                self._draw_keycaps(d, [("OK", "连接新电脑"), ("ESC", "返回列表")])
                raw = rgb888_to_rgb565_bytes(img)
                self.fb.seek(0)
                self.fb.write(raw)
                return

            # 全宽特殊模式（设备列表 / 键盘直通 / 横握飞鼠）与 主页面左右分屏模式（左动态迷你电脑 + 右主控文字区）
            if self.dev_mode or self.kb_mode or self.mouse_mode:
                # 4 个一键切应用预设卡片（选中态带顶部亮青高光线）
                card_w = (W - 20 - 12) // 4
                for i, p in enumerate(self.presets[:4]):
                    x0 = 10 + i * (card_w + 4)
                    x1 = x0 + card_w
                    active = (i == self.active_idx)
                    bg = (37, 99, 235) if active else (17, 24, 39)
                    bd = (96, 165, 250) if active else (36, 50, 74)
                    d.rounded_rectangle((x0, 29, x1, 53), radius=5, fill=bg, outline=bd, width=1)
                    if active:
                        d.line((x0 + 6, 30, x1 - 6, 30), fill=(125, 211, 252), width=2)
                    txt = f"{i+1}:{p['label'][:5]}"
                    tw = d.textlength(txt, font=self.f_sm)
                    d.text((x0 + max(2, (card_w - tw) / 2), 35), txt, font=self.f_sm, fill=(255, 255, 255) if active else (165, 182, 206))

                if self.dev_mode:
                    box_bg, box_bd, corner_c = (12, 34, 29), (52, 211, 153), (110, 231, 183)
                elif self.kb_mode:
                    box_bg, box_bd, corner_c = (12, 34, 48), (56, 189, 248), (125, 211, 252)
                else:
                    box_bg, box_bd, corner_c = (24, 17, 46), (167, 139, 250), (196, 181, 253)
                d.rounded_rectangle((10, 59, W - 10, 142), radius=7, fill=box_bg, outline=box_bd, width=1)
                self._draw_corners(d, 10, 59, W - 10, 142, corner_c, arm=5)

                if self.dev_mode:
                    if self.dev_scanning:
                        d.text((20, 74), "正在扫描局域网与远程电脑…", font=self.f_md, fill=(110, 231, 183))
                        d.text((20, 104), "请确认电脑端服务已启动（按 Q 可扫码下载）", font=self.f_sm, fill=(203, 213, 225))
                    elif not self.dev_list:
                        d.text((20, 74), "未发现同 Wi-Fi 下的电脑", font=self.f_md, fill=(252, 165, 165))
                        d.text((20, 104), "按 [Q] 扫码直传下载电脑端 · [R] 重扫", font=self.f_sm, fill=(203, 213, 225))
                    else:
                        d.text((18, 63), f"选择目标电脑（共 {len(self.dev_list)} 台）", font=self.f_xs, fill=(110, 231, 183))
                        start = max(0, min(self.dev_idx - 2, len(self.dev_list) - 3))
                        y = 79
                        for idx in range(start, min(len(self.dev_list), start + 3)):
                            dev = self.dev_list[idx]
                            sel = (idx == self.dev_idx)
                            cur = (dev["mac_url"] == self.mac_url)
                            if sel:
                                d.rounded_rectangle((14, y - 1, W - 14, y + 17), radius=4, fill=(37, 99, 235))
                            os_s = "Win" if dev.get("os") == "win" else "Mac"
                            tag = f"TS·{os_s}" if dev.get("remote") else os_s
                            mark = "●" if cur else " "
                            name = f"{idx+1}.{mark}[{tag}] {dev['host'][:13]}"
                            ip_tail = "." + dev["ip"].split(".")[-1] if "." in dev.get("ip", "") else ""
                            d.text((18, y), name, font=self.f_sm, fill=(255, 255, 255) if sel else (226, 232, 240))
                            if ip_tail:
                                tw = d.textlength(ip_tail, font=self.f_sm)
                                d.text((W - 18 - tw, y), ip_tail, font=self.f_sm, fill=(191, 219, 254) if sel else (148, 163, 184))
                            y += 19
                elif self.kb_mode:
                    accent, _, _ = self._get_theme_colors()
                    cur_lbl = self.presets[self.active_idx].get("label", "APP")[:5] if 0 <= self.active_idx < len(self.presets) else "APP"
                    cat_names = ("小白猫代打中", "蓝猫代打中", "起司猫代打中", "暹罗猫代打中", "大橘猫代打中", "三花猫代打中", "奶牛猫代打中", "玄猫代打中")
                    d.text((18, 66), f"KEYBOARD · {cur_lbl}", font=self.f_md, fill=accent)
                    d.text((18, 90), "直连拼音 / 英文 / 32 符号", font=self.f_sm, fill=(226, 232, 240))
                    d.text((18, 111), cat_names[self.active_idx % 8] + " · 零延迟", font=self.f_sm, fill=(148, 163, 184))
                    # 右侧 96x72 实时猫爪敲键盘动画面板 (x=212..308, y=62..134)
                    img.paste(self._render_kb_paws_img(accent), (212, 62))
                else:
                    d.text((18, 65), "AIR MOUSE", font=self.f_md, fill=(196, 181, 253))
                    d.rounded_rectangle((100, 65, 144, 80), radius=4, fill=(49, 34, 92), outline=(139, 92, 246), width=1)
                    d.text((105, 66), f"{self.mouse_sens:.1f}x #{self.mouse_axis_mode % 4}", font=self.f_xs, fill=(233, 213, 255))
                    if self.mouse_clutch:
                        d.rounded_rectangle((148, 65, 214, 80), radius=4, fill=(15, 76, 58), outline=(52, 211, 153), width=1)
                        d.text((153, 66), "抬鼠调手位", font=self.f_xs, fill=(167, 243, 208))
                    d.text((18, 88), "J 左键(拖)   U 右键", font=self.f_sm, fill=(241, 245, 249))
                    d.text((18, 105), "Y/I 滚轮    H/K 快/慢", font=self.f_sm, fill=(203, 213, 225))
                    d.text((18, 122), "按N抬鼠  B归中  M向  V横竖", font=self.f_xs, fill=(167, 178, 198))
                    self._draw_mouse_diagram(d, 220, 62, W - 14, 139)
            else:
                # 兜底防竞态：若并发状态切换落入此处，绝不调用旧版废弃签名引发 TypeError（P0-10）
                return

                # 右上：4 个紧凑精致的应用胶囊 (x=108..312, y=28..51)
                rx0, rx1 = 108, W - 8
                cw = (rx1 - rx0 - 9) // 4  # 48px
                for i, p in enumerate(self.presets[:4]):
                    x0 = rx0 + i * (cw + 3)
                    x1 = x0 + cw
                    active = (i == self.active_idx)
                    bg = (37, 99, 235) if active else (17, 24, 39)
                    bd = (96, 165, 250) if active else (36, 50, 74)
                    d.rounded_rectangle((x0, 28, x1, 51), radius=5, fill=bg, outline=bd, width=1)
                    if active:
                        d.line((x0 + 5, 29, x1 - 5, 29), fill=(125, 211, 252), width=2)
                    txt = f"{i+1}:{p['label'][:3]}"
                    tw = d.textlength(txt, font=self.f_xs)
                    d.text((x0 + max(2, (cw - tw) / 2), 34), txt, font=self.f_xs, fill=(255, 255, 255) if active else (165, 182, 206))

                # 右下：主信息/录音/识别卡片 (x=108..312, y=56..142)
                if self.state == "recording":
                    box_bg, box_bd, corner_c = (48, 14, 22), (248, 113, 113), (252, 165, 165)
                elif self.state == "transcribing":
                    box_bg, box_bd, corner_c = (44, 34, 12), (251, 191, 36), (253, 224, 71)
                else:
                    box_bg, box_bd, corner_c = (14, 20, 32), (38, 52, 76), (56, 189, 248)
                d.rounded_rectangle((rx0, 56, rx1, 142), radius=7, fill=box_bg, outline=box_bd, width=1)
                self._draw_corners(d, rx0, 56, rx1, 142, corner_c, arm=5)

                if self.state == "recording":
                    elap = max(0.0, time.monotonic() - self.rec_started_at)
                    pulse_r = 4 if int(elap * 4) % 2 == 0 else 2
                    d.ellipse((rx0 + 12 - pulse_r, 69 - pulse_r, rx0 + 12 + pulse_r, 69 + pulse_r), fill=(248, 113, 113))
                    if self.rec_handsfree and elap >= 80.0:
                        title = f"自动发送({max(0, int(90.0 - elap))}s)"
                    else:
                        title = "免提录音" if self.rec_handsfree else "按住说话"
                    d.text((rx0 + 22, 62), title, font=self.f_md, fill=(254, 202, 202))
                    tm_s = f"{elap:04.1f}s"
                    tw = d.textlength(tm_s, font=self.f_md)
                    d.text((rx1 - 10 - tw, 62), tm_s, font=self.f_md, fill=(255, 255, 255))
                    # 宽幅连续示波器声波窗 (x=116..304, y=82..120)
                    wx0, wy0, wx1, wy1 = rx0 + 8, 82, rx1 - 8, 120
                    wmid = (wy0 + wy1) // 2
                    d.rounded_rectangle((wx0, wy0, wx1, wy1), radius=4, fill=(24, 10, 16), outline=(127, 29, 29), width=1)
                    d.line((wx0 + 4, wmid, wx1 - 4, wmid), fill=(80, 24, 34), width=1)
                    top_pts, bot_pts = [], []
                    n_w = max(1, len(self.mic_wave))
                    for bi, lv in enumerate(self.mic_wave):
                        bx = wx0 + 5 + int(bi * (wx1 - wx0 - 10) / max(1, n_w - 1))
                        amp = max(1, int(lv * 16))
                        d.line((bx, wmid - amp, bx, wmid + amp), fill=(190, 42, 62), width=2)
                        top_pts.append((bx, wmid - amp))
                        bot_pts.append((bx, wmid + amp))
                    if len(top_pts) >= 2:
                        d.line(top_pts, fill=(252, 165, 165), width=2)
                        d.line(bot_pts, fill=(248, 113, 113), width=1)
                    hint = "Tab/OK发 · DEL取消" if self.rec_handsfree else "松空格发 · DEL取消"
                    d.text((rx0 + 10, 125), hint, font=self.f_xs, fill=(220, 195, 195))
                elif self.state == "transcribing":
                    lbl = "本地极速识别中…" if self.asr_mode == "local" else "云端识别中…"
                    d.text((rx0 + 12, 74), f"⚡ {lbl}", font=self.f_md, fill=(253, 224, 71))
                    d.text((rx0 + 12, 102), "正在转写并发送到电脑", font=self.f_sm, fill=(220, 210, 170))
                else:
                    sm = self.status_msg
                    if any(k in sm for k in ("失败", "出错", "未发现", "未检测", "未装", "未找到")):
                        ind_c, msg_c = (248, 113, 113), (252, 165, 165)
                    elif any(k in sm for k in ("已发送", "已粘贴", "已连", "当前窗口", "已自动")):
                        ind_c, msg_c = (52, 211, 153), (167, 243, 208)
                    elif any(k in sm for k in ("清空", "撤销", "取消", "收纳", "最小化")):
                        ind_c, msg_c = (251, 191, 36), (253, 230, 138)
                    else:
                        ind_c, msg_c = (56, 189, 248), (147, 197, 253)
                    d.ellipse((rx0 + 8, 65, rx0 + 14, 71), fill=ind_c)
                    max_chars = 10 if self.last_asr_badge else 16
                    d.text((rx0 + 19, 61), sm[:max_chars], font=self.f_sm, fill=msg_c)
                    if self.last_asr_badge:
                        bw = int(d.textlength(self.last_asr_badge, font=self.f_xs)) + 8
                        d.rounded_rectangle((rx1 - 6 - bw, 61, rx1 - 6, 75), radius=4, fill=(14, 46, 42), outline=(52, 211, 153), width=1)
                        d.text((rx1 - 2 - bw, 62), self.last_asr_badge, font=self.f_xs, fill=(110, 231, 183))
                    body = self.last_text or "按住 [空格] 说话 · 点 [Tab] 免提"
                    lines = wrap_text(d, body, self.f_md, rx1 - rx0 - 18, max_lines=3)
                    y = 82
                    for ln in lines:
                        d.text((rx0 + 9, y), ln, font=self.f_md, fill=(241, 245, 249))
                        y += 18

            # 底栏（仿真物理小键帽）
            if self.dev_mode:
                self._draw_keycaps(d, [("↑↓", "选"), ("OK", "连"), ("Q", "加新机"), ("R", "重扫"), ("ESC", "退")])
            elif self.kb_mode:
                self._draw_keycaps(d, [("直接打字→电脑", ""), ("ESC", "返回遥控")])
            elif self.mouse_mode:
                self._draw_keycaps(d, [("J", "左"), ("U", "右"), ("Y/I", "滚"), ("N", "抬鼠"), ("B", "归中"), ("ESC", "退")])
            else:
                self._draw_keycaps(d, [("空格", "说"), ("Tab", "免提"), ("K", "打字"), ("G", "飞鼠"), ("L", "切机")])

            raw = rgb888_to_rgb565_bytes(img)
            self.fb.seek(0)
            self.fb.write(raw)

    def _find_gyro_dir(self):
        base = Path("/sys/bus/iio/devices")
        if not base.exists():
            return None
        for d in sorted(base.glob("iio:device*")):
            if (d / "in_anglvel_x_raw").exists() and (d / "in_anglvel_z_raw").exists():
                return d
        return None

    def _get_mac_host(self):
        if self.mac_host:
            return self.mac_host
        if not self.mac_url:
            return None
        try:
            self.mac_host = urllib.parse.urlparse(self.mac_url).hostname
            return self.mac_host
        except Exception:
            return None

    def send_udp_mouse(self, cmd: str, *args):
        """发送 UDP 飞鼠控制包：新版电脑(带 host_id)走 HMAC-SHA256 防重放签名，自动向下兼容旧版电脑端。"""
        host = self._get_mac_host()
        if not host or not self.token:
            return
        if self.host_id:
            with self.udp_seq_lock:
                now_ms = int(time.time() * 1000)
                self.udp_seq = max(self.udp_seq + 1, now_ms)
                seq = self.udp_seq
            payload = ":".join([cmd, str(seq)] + [str(a) for a in args])
            sig = hmac.new(self.token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:12]
            msg = f"{payload}:{sig}"
        else:
            msg = ":".join([cmd, self.token] + [str(a) for a in args])
        try:
            self.udp_sock.sendto(msg.encode("utf-8"), (host, DISCOVERY_PORT))
        except Exception:
            pass

    def _send_mouse_btn_release(self, btn: str):
        """抬起按键包连发 3 次（各自递增序号），彻底避免 UDP 单包丢失导致卡键。"""
        for i in range(3):
            self.send_udp_mouse("B", btn, 0)
            if i < 2:
                time.sleep(0.004)

    def _gyro_loop(self):
        """空中飞鼠 70Hz 陀螺仪采样循环：纯手腕正交双轴（忽略拧手腕 Roll），任意抬头角度都满灵敏度指哪打哪。"""
        while self.running:
            if not self.mouse_mode or not self.gyro_dir:
                time.sleep(0.05)
                continue
            try:
                fx = open(self.gyro_dir / "in_anglvel_x_raw", "r")
                fy = open(self.gyro_dir / "in_anglvel_y_raw", "r")
                fz = open(self.gyro_dir / "in_anglvel_z_raw", "r")
            except Exception:
                time.sleep(0.2)
                continue

            def read_gyro():
                fx.seek(0); fy.seek(0); fz.seek(0)
                return int(fx.read().strip()), int(fy.read().strip()), int(fz.read().strip())

            def calibrate():
                # 仅在静止且数值合理时校准零偏，避免按按键晃动时把运动角速度误当零偏导致永久漂移
                time.sleep(0.12)
                samples = []
                for _ in range(12):
                    x, y, z = read_gyro()
                    if abs(x) < 80 and abs(y) < 80 and abs(z) < 80:
                        samples.append((x, y, z))
                    time.sleep(0.012)
                if len(samples) >= 5:
                    n = float(len(samples))
                    return (
                        sum(s[0] for s in samples) / n,
                        sum(s[1] for s in samples) / n,
                        sum(s[2] for s in samples) / n,
                    )
                return 0.0, 0.0, 0.0

            def curve(val: float, deadzone: float = 22.0) -> float:
                av = abs(val)
                if av < deadzone:
                    return 0.0
                v = av - deadzone
                # 针对 BMI270 (±2000dps, 16.4 LSB/dps) 标定：静止绝对锁死、慢移精准、快甩跨屏
                out = (v ** 1.15) * 0.0042 * self.mouse_sens
                out = min(48.0, out)
                return out if val > 0 else -out

            try:
                bx, by, bz = calibrate()
                self.mouse_recal = False
                sm_dx = 0.0
                last_drag_hb = time.monotonic()
                sm_dy = 0.0
                prev_g = None
                while self.running and self.mouse_mode:
                    if self.mouse_recal:
                        bx, by, bz = calibrate()
                        self.mouse_recal = False
                        prev_g = None
                    if self.mouse_scroll_dir != 0:
                        now_s = time.monotonic()
                        if now_s >= self.mouse_scroll_next_at:
                            # Mac 端 CGEventCreateScrollWheelEvent 使用像素单位(unit=0)，按像素级丝滑渐进加速
                            held = now_s - self.mouse_scroll_started_at
                            if held < 0.55:
                                step, interval = 28, 0.035
                            elif held < 1.1:
                                step, interval = 70, 0.032
                            elif held < 1.8:
                                step, interval = 150, 0.030
                            else:
                                step, interval = 280, 0.028
                            self.send_udp_mouse("W", self.mouse_scroll_dir * step)
                            self.mouse_scroll_next_at = now_s + interval
                    if self.mouse_clutch:
                        sm_dx = 0.0
                        sm_dy = 0.0
                        prev_g = None
                        time.sleep(0.014)
                        continue
                    gx, gy, gz = read_gyro()
                    # 静止自适应零偏跟踪：仅当三轴均极小且帧间几乎无变化时缓慢收敛零偏，彻底消除漂移
                    if prev_g is not None:
                        if (abs(gx - bx) < 24 and abs(gy - by) < 24 and abs(gz - bz) < 24
                                and abs(gx - prev_g[0]) < 10 and abs(gy - prev_g[1]) < 10 and abs(gz - prev_g[2]) < 10):
                            bx = bx * 0.96 + gx * 0.04
                            by = by * 0.96 + gy * 0.04
                            bz = bz * 0.96 + gz * 0.04
                    prev_g = (gx, gy, gz)

                    rx, ry, rz = gx - bx, gy - by, gz - bz
                    # 实测 BMI270 PCA 主轴（绝对正交，彻底忽略拧手腕 Roll）：
                    # 竖握(屏右)：左右摆手腕=rz (0.95)，上下抬手腕=rx (0.95)，拧手腕(ry)完全忽略
                    # 横握：      左右摆手腕=rz，上下抬手腕=ry，翻滚(rx)完全忽略
                    yaw = rz
                    pitch = rx if self.mouse_vertical else ry

                    # 按 M 可切换左右/上下符号方向（共 4 种，默认 0 为自然握持）
                    m = self.mouse_axis_mode % 4
                    sx = -1.0 if m in (0, 1) else 1.0
                    sy = -1.0 if m in (0, 2) else 1.0
                    # 按下按键瞬间的 65ms 防抖保护：防止点击瞬间手腕微震点偏按钮（之后长按拖动立刻恢复全速跟手）
                    dz = 75.0 if time.monotonic() < self.mouse_click_guard_until else 22.0
                    tdx = curve(yaw * sx, deadzone=dz)
                    tdy = curve(pitch * sy, deadzone=dz)
                    # 轻度低通平滑：更跟手不拖泥带水
                    sm_dx = sm_dx * 0.20 + tdx * 0.80
                    sm_dy = sm_dy * 0.20 + tdy * 0.80
                    if abs(sm_dx) >= 0.25 or abs(sm_dy) >= 0.25:
                        self.send_udp_mouse("M", f"{sm_dx:.2f}", f"{sm_dy:.2f}")
                        last_drag_hb = time.monotonic()
                        self.radar_idle_drawn = False
                        now_r = time.monotonic()
                        if self.mouse_vertical and (now_r - self.radar_last_draw) >= 0.075:
                            self.radar_last_draw = now_r
                            self._blit_radar_partial(sm_dx, sm_dy)
                    else:
                        # 静止长按拖拽时每 0.45s 补发保活包，防电脑端 2s 看门狗误松手（P1-06）
                        now_hb = time.monotonic()
                        if (self.mouse_left_down or self.mouse_right_down) and (now_hb - last_drag_hb) >= 0.45:
                            self.send_udp_mouse("M", "0.00", "0.00")
                            last_drag_hb = now_hb
                        if self.mouse_vertical and not self.radar_idle_drawn:
                            if (now_hb - self.radar_last_draw) >= 0.08:
                                self.radar_last_draw = now_hb
                                self.radar_trail.clear()
                                self._blit_radar_partial(0.0, 0.0)
                                self.radar_idle_drawn = True
                    time.sleep(0.014)
            except Exception:
                time.sleep(0.1)
            finally:
                fx.close(); fy.close(); fz.close()

    def _action_worker(self):
        while self.running:
            try:
                item = self.action_q.get(timeout=0.5)
            except queue.Empty:
                continue
            # 校验会话代次与 3 秒时效，切机后彻底丢弃旧机积压按键（P0-01）
            gen, target_url, target_tok, payload, enq_at = item
            if gen != self.session_gen or (time.monotonic() - enq_at) > 3.0 or not target_url:
                continue
            url = target_url + "/action"
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers={"X-Vibe-Token": target_tok, "Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=3.0) as r:
                    r.read(65536)
            except Exception:
                if gen == self.session_gen:
                    self.online = False
                    self.render()

    def send_action_queued(self, payload: dict):
        # 防止断网时队列无限积压导致恢复后一次性涌出过期按键
        while self.action_q.qsize() >= 20:
            try:
                self.action_q.get_nowait()
            except queue.Empty:
                break
        with self.cfg_lock:
            item = (self.session_gen, self.mac_url, self.token, payload, time.monotonic())
        self.action_q.put(item)

    def send_action_async(self, payload: dict, ok_msg: str, rollback_idx: int = None):
        with self.cfg_lock:
            req_gen = self.session_gen
            target_url = self.mac_url
            target_tok = self.token
        if not target_url:
            self.status_msg = "电脑未连接，请先按 L 搜电脑"
            self.render()
            return
        def worker():
            url = target_url + "/action"
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url, data=body,
                headers={"X-Vibe-Token": target_tok, "Content-Type": "application/json"},
                method="POST",
            )
            ok = False
            data = {}
            try:
                with urllib.request.urlopen(req, timeout=4.0) as r:
                    data = json.loads(r.read(262144).decode("utf-8"))
                    ok = bool(data.get("ok", True))
            except urllib.error.HTTPError as e:
                try:
                    data = json.loads(e.read(65536).decode("utf-8", "ignore"))
                except Exception:
                    data = {}
                data["_http_code"] = e.code
            except Exception as e:
                data = {"error": str(e)}
            if req_gen != self.session_gen:
                return
            if ok:
                self.online = True
                self.status_msg = data.get("message") or ok_msg
            elif data.get("_http_code") == 401:
                self.online = False
                if rollback_idx is not None:
                    self.active_idx = rollback_idx
                self.status_msg = "密钥已失效，请按 L 重新配对"
            elif data.get("_http_code"):
                self.online = True
                if rollback_idx is not None:
                    self.active_idx = rollback_idx
                self.status_msg = (data.get("message") or data.get("error") or "操作失败")[:26]
            else:
                self.online = False
                if rollback_idx is not None:
                    self.active_idx = rollback_idx
                self.status_msg = "连接电脑失败（按 L 搜局域网）"
            self.render()
        threading.Thread(target=worker, daemon=True).start()

    def _rec_ticker(self):
        self.mic_wave = [0.0] * 28
        while self.running and self.state == "recording":
            # 所有录音模式均设 90 秒上限，防止丢抬键撑爆 352MB 内存设备的 /tmp（P0-08）
            if (time.monotonic() - self.rec_started_at) >= 90.0:
                self.stop_voice()
                return
            w = self._read_live_mic_wave(28)
            # 轻度时间平滑，让连续波形更顺滑不闪烁
            self.mic_wave = [old * 0.25 + new * 0.75 for old, new in zip(self.mic_wave, w)]
            self.render()
            time.sleep(0.12)

    def _render_live_mic_panel(self, accent: tuple) -> Image.Image:
        """渲染 184x110 实时无线麦右侧示波器与状态面板（支持 3ms 局部刷新）。"""
        pw, ph = 184, 110
        im = Image.new("RGB", (pw, ph), (0, 0, 0))
        d = ImageDraw.Draw(im)
        elap = max(0, int(time.monotonic() - self.live_mic_started_at)) if self.live_mic_started_at > 0 else 0
        mm, ss = divmod(elap, 60)
        tm_s = f"{mm:02d}:{ss:02d}"
        dot_c = (248, 113, 113) if self.live_mic_muted else (74, 222, 128)
        d.ellipse((2, 6, 10, 14), fill=dot_c)
        title = "已闭麦静音" if self.live_mic_muted else ("无线麦直通" if self.remote_vmic_ready else "正在推流(待装声卡)")
        d.text((16, 2), title, font=self.f_sm, fill=(248, 250, 252))
        tw = int(d.textlength(tm_s, font=self.f_sm))
        d.text((pw - tw - 2, 2), tm_s, font=self.f_sm, fill=accent)

        if not self.remote_vmic_ready:
            d.rounded_rectangle((0, 24, pw - 1, 86), radius=6, fill=(20, 18, 10), outline=(251, 191, 36), width=1)
            d.text((8, 30), "电脑端未检测到虚拟声卡", font=self.f_sm, fill=(253, 224, 71))
            d.text((8, 48), "请打开电脑设置页 127.0.0.1:18790", font=self.f_xs, fill=(226, 232, 240))
            drv = "安装免费 VB-Cable 后点检测" if self.host_os == "win" else "安装免费 BlackHole 2ch 后检测"
            d.text((8, 65), drv, font=self.f_xs, fill=(148, 163, 184))
        else:
            # 28 段流畅示波器声波 (y=24..86)
            d.rounded_rectangle((0, 24, pw - 1, 86), radius=6, fill=(10, 16, 26), outline=(30, 44, 66), width=1)
            mid_y = 55
            d.line((6, mid_y, pw - 6, mid_y), fill=(26, 38, 56), width=1)
            wave_c = (100, 116, 139) if self.live_mic_muted else accent
            pts = []
            n = len(self.live_mic_wave)
            for i, amp in enumerate(self.live_mic_wave):
                vx = 8 + int(i * (pw - 16) / max(1, n - 1))
                v = 0.0 if self.live_mic_muted else amp
                dy = int(v * 24 * (1 if i % 2 == 0 else -1))
                pts.append((vx, mid_y + dy))
            if len(pts) >= 2:
                d.line(pts, fill=wave_c, width=2)
                for vx, vy in pts[::2]:
                    d.line((vx, mid_y, vx, vy), fill=wave_c, width=1)
            dev_s = f"输出: {(self.remote_vmic_name or '虚拟声卡')[:16]}"
            d.text((4, 92), dev_s, font=self.f_xs, fill=(148, 163, 184))
        if not self.remote_vmic_ready:
            d.text((4, 92), "装完声卡后即可跟AI/电话直通", font=self.f_xs, fill=(148, 163, 184))
        return im

    def _blit_live_mic_panel(self):
        if not self.live_mic_mode or not self.running:
            return
        accent, _, _ = self._get_theme_colors()
        im = self._render_live_mic_panel(accent)
        raw = rgb888_to_rgb565_bytes(im)
        pw, ph = im.size
        with self.lock:
            if not self.live_mic_mode:
                return
            for row in range(ph):
                off = ((30 + row) * W + 130) * 2
                self.fb.seek(off)
                self.fb.write(raw[row * pw * 2:(row + 1) * pw * 2])

    def start_live_mic(self):
        if self.live_mic_mode:
            return
        if not self.online:
            self.status_msg = "电脑离线，请先按 L 连接电脑"
            self.render()
            return
        # 进入前先强校验电脑在线且已就绪虚拟声卡，未就绪或失联时绝不假开麦后台推流（P0-09）
        ok, data = self.api_call("GET", "/ping", timeout=1.5)
        if not ok or not isinstance(data, dict):
            self.online = False
            self.status_msg = "连接电脑失败，请按 L 检查"
            self.render()
            return
        self.remote_vmic_ready = bool(data.get("virtual_mic_ready", False))
        self.remote_vmic_name = str(data.get("virtual_mic_name") or "")
        if not self.remote_vmic_ready:
            self.status_msg = "电脑未装虚拟声卡，请先到设置页安装"
            self.render()
            return
        self.macro_hud_mode = False
        self.preview_mode = False
        self.live_mic_mode = True
        self.live_mic_gen += 1
        my_mic_gen = self.live_mic_gen
        self.live_mic_muted = False
        self.live_mic_started_at = time.monotonic()
        self.live_mic_wave = [0.0] * 28
        self.render()
        threading.Thread(target=self._live_mic_stream_loop, args=(self.session_gen, my_mic_gen), daemon=True).start()

    def stop_live_mic(self):
        self.live_mic_mode = False
        self.live_mic_gen += 1
        proc = self.live_mic_proc
        self.live_mic_proc = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.3)
                except Exception:
                    pass

    def _live_mic_stream_loop(self, my_gen: int, my_mic_gen: int):
        """20ms 低延迟 UDP 实时音频推流：VAU2 协议（32位防回绕序号 + HMAC-SHA256 8字节认证标签，不泄露明文 token 前缀，P0-03）。"""
        with self.cfg_lock:
            host = self._get_mac_host()
            tok_bytes = (self.token or "").encode("utf-8")
        if not host or not tok_bytes:
            if self.live_mic_gen == my_mic_gen:
                self.live_mic_mode = False
            return
        env = os.environ.copy()
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        try:
            proc = subprocess.Popen(
                ["pw-cat", "--record", "--format=s16", "--rate=16000", "--channels=2", "--raw", "-"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
            )
            self.live_mic_proc = proc
        except Exception:
            if self.live_mic_gen == my_mic_gen:
                self.live_mic_mode = False
                self.status_msg = "实时麦启动失败"
                self.render()
            return
        seq = int(time.time() * 50) & 0xFFFFFFFF
        last_ui = 0.0
        silence640 = b"\x00" * 640
        gate_hold = 0
        gate_thresholds = (0, 320, 680)
        try:
            while self.running and self.live_mic_mode and self.session_gen == my_gen and self.live_mic_gen == my_mic_gen and proc.poll() is None:
                chunk = proc.stdout.read(1280)
                if not chunk or len(chunk) < 1280:
                    continue
                if self.live_mic_muted:
                    pcm_out = silence640
                    amp = 0.0
                else:
                    s = array.array("h")
                    s.frombytes(chunk)
                    ch0 = s[0::2]
                    ch1 = s[1::2]
                    p0 = max((abs(x) for x in ch0[::8]), default=0)
                    p1 = max((abs(x) for x in ch1[::8]), default=0)
                    mono = ch0 if p0 >= p1 else ch1
                    raw_peak = p0 if p0 >= p1 else p1
                    thr = gate_thresholds[self.live_mic_gate_idx % 3]
                    if thr > 0:
                        if raw_peak >= thr:
                            gate_hold = 14
                        elif gate_hold > 0:
                            gate_hold -= 1
                        else:
                            pcm_out = silence640
                            amp = 0.0
                            seq = (seq + 1) & 0xFFFFFFFF
                            hdr = b"VAU2" + seq.to_bytes(4, "big")
                            tag = hmac.new(tok_bytes, hdr + pcm_out, hashlib.sha256).digest()[:8]
                            try:
                                self.udp_sock.sendto(hdr + tag + pcm_out, (host, DISCOVERY_PORT))
                            except Exception:
                                pass
                            self.live_mic_wave.pop(0)
                            self.live_mic_wave.append(amp)
                            now = time.monotonic()
                            if now - last_ui >= 0.11:
                                last_ui = now
                                self._blit_live_mic_panel()
                            continue
                    g = self.live_mic_gain
                    peak = 0
                    out_arr = array.array("h")
                    for v in mono:
                        nv = int(v * g)
                        if nv > 32767:
                            nv = 32767
                        elif nv < -32768:
                            nv = -32768
                        out_arr.append(nv)
                        av = -nv if nv < 0 else nv
                        if av > peak:
                            peak = av
                    pcm_out = out_arr.tobytes()
                    amp = min(1.0, peak / 9000.0)
                seq = (seq + 1) & 0xFFFFFFFF
                hdr = b"VAU2" + seq.to_bytes(4, "big")
                tag = hmac.new(tok_bytes, hdr + pcm_out, hashlib.sha256).digest()[:8]
                try:
                    self.udp_sock.sendto(hdr + tag + pcm_out, (host, DISCOVERY_PORT))
                except Exception:
                    pass
                self.live_mic_wave.pop(0)
                self.live_mic_wave.append(amp)
                now = time.monotonic()
                if now - last_ui >= 0.11:
                    last_ui = now
                    self._blit_live_mic_panel()
        finally:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.4)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=0.3)
                    except Exception:
                        pass
            if self.live_mic_proc is proc:
                self.live_mic_proc = None
            if self.live_mic_mode and self.session_gen == my_gen and self.live_mic_gen == my_mic_gen:
                self.live_mic_mode = False
                self.status_msg = "实时无线麦已停止"
                self.render()

    def start_voice(self, handsfree: bool = False):
        with self.voice_lock:
            if self.stop_timer:
                self.stop_timer.cancel()
                self.stop_timer = None
            if self.state != "idle":
                return
            if not self.online or not self.mac_url:
                self.status_msg = "电脑未连接，请先按 L 搜电脑"
                self.render()
                return
            if self.asr_mode == "local" and not self.remote_local_asr_ready:
                self.status_msg = "电脑未装离线语音，请到网页点一键安装"
                self.render()
                return
            if self.asr_mode == "cloud" and not self.remote_has_cloud_asr:
                self.status_msg = "电脑未填云端 API Key，请按 M 切本地"
                self.render()
                return
            # 录音开始时即关闭失效浮层并冻结本次目标/引擎/回车策略（P0-04）
            self.macro_hud_mode = False
            self.preview_mode = False
            with self.cfg_lock:
                self.rec_snap = (self.session_gen, self.mac_url, self.token, self.asr_mode, self.auto_enter)
            self.rec_id += 1
            wav_path = f"/tmp/vibe_rec_{os.getpid()}_{self.rec_id}.wav"
            env = os.environ.copy()
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
            try:
                proc = subprocess.Popen(
                    ["pw-record", "--format=s16", "--rate=16000", "--channels=2", wav_path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
            except Exception as e:
                self.status_msg = f"录音启动失败: {str(e)[:16]}"
                self.render()
                return
            self.rec_proc = proc
            self.rec_wav_path = wav_path
            self.rec_started_at = time.monotonic()
            self.rec_handsfree = handsfree
            self.state = "recording"
        self.render()
        threading.Thread(target=self._rec_ticker, daemon=True).start()

    def schedule_stop_voice(self):
        """空格松开后延迟 250ms 再结束录音，防止微动按键抖动/手指微松导致误断。"""
        with self.voice_lock:
            if self.state != "recording" or self.rec_handsfree:
                return
            if self.stop_timer:
                self.stop_timer.cancel()
            t = threading.Timer(0.25, self.stop_voice)
            t.daemon = True
            self.stop_timer = t
            t.start()

    def _reap_proc(self, proc):
        if not proc:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1.2)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=0.5)
            except Exception:
                pass
        except Exception:
            pass

    def cancel_voice(self, msg: str = "已取消录音"):
        with self.voice_lock:
            if self.stop_timer:
                self.stop_timer.cancel()
                self.stop_timer = None
            proc = self.rec_proc
            wav_path = self.rec_wav_path
            self.rec_proc = None
            self.rec_wav_path = ""
            self.rec_handsfree = False
            self.state = "idle"
            self.status_msg = msg
        self._reap_proc(proc)
        if wav_path:
            try:
                if os.path.exists(wav_path):
                    os.remove(wav_path)
            except Exception:
                pass
        if self.running:
            self.render()

    def stop_voice(self):
        with self.voice_lock:
            if self.stop_timer:
                self.stop_timer.cancel()
                self.stop_timer = None
            if self.state != "recording":
                return
            self.state = "stopping"
            dur = time.monotonic() - self.rec_started_at
            proc = self.rec_proc
            wav_path = self.rec_wav_path
            self.rec_proc = None
            self.rec_wav_path = ""
            self.rec_handsfree = False
            # 优先使用录音开始时冻结的快照，防止录音中途按 M/E 串改本次模式（P0-04）
            if self.rec_snap:
                snap = self.rec_snap
                self.rec_snap = None
            else:
                with self.cfg_lock:
                    snap = (self.session_gen, self.mac_url, self.token, self.asr_mode, self.auto_enter)
        self._reap_proc(proc)
        if dur < 0.35:
            if wav_path:
                try:
                    if os.path.exists(wav_path):
                        os.remove(wav_path)
                except Exception:
                    pass
            with self.voice_lock:
                if self.state == "stopping":
                    self.state = "idle"
            self.status_msg = "按键太短，按住空格或点 Tab 说话"
            self.render()
            return
        with self.voice_lock:
            if self.state != "stopping":
                return
            self.state = "transcribing"
        self.render()
        threading.Thread(target=self._finish_voice, args=(wav_path, snap), daemon=True).start()

    def _finish_voice(self, wav_path: str, snap: tuple):
        req_gen, target_url, target_tok, req_asr, req_auto = snap
        try:
            if not wav_path or not os.path.exists(wav_path) or os.path.getsize(wav_path) < 256:
                self.status_msg = "未检测到声音，请重试"
                return
            if os.path.getsize(wav_path) > 7_500_000:
                self.status_msg = "录音超过上限(约90秒)，请分段说"
                return
            wav_bytes = Path(wav_path).read_bytes()
            req = urllib.request.Request(
                target_url + "/transcribe",
                data=wav_bytes,
                headers={
                    "X-Vibe-Token": target_tok,
                    "X-ASR-Mode": req_asr,
                    "X-Auto-Enter": "1" if req_auto else "0",
                    "Content-Type": "audio/wav",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=25) as r:
                res = json.loads(r.read(262144).decode("utf-8"))
            if req_gen != self.session_gen:
                return
            text = (res.get("text") or "").strip()
            ms = res.get("elapsed_ms", 0)
            if not text:
                self.status_msg = "未识别出文字，请重试"
                return
            self.last_text = text
            ok = bool(res.get("ok"))
            # 自动发送成功后不再弹带「OK 发送」的长文本预览，防重复提交（P0-05）
            self.preview_mode = (len(text) > 36) and (not (ok and req_auto))
            tag = f"{ms/1000:.2f}s" if ms else ""
            if ok:
                eng = str(res.get("engine") or req_asr)
                mode_s = "本地" if eng == "local" else "云端"
                self.last_asr_badge = f"{tag}·{mode_s}" if tag else mode_s
                if req_auto:
                    self.last_sent_at = time.monotonic()
                    self.status_msg = "已自动发送"
                else:
                    self.last_sent_at = 0.0
                    self.status_msg = "已粘贴 · 按 OK 发送"
            else:
                self.last_asr_badge = ""
                self.status_msg = "粘贴到电脑失败"
        except urllib.error.HTTPError as e:
            err_msg = ""
            try:
                body = e.read(65536).decode("utf-8", "ignore")
                err_msg = json.loads(body).get("error", "")
            except Exception:
                pass
            self.last_asr_badge = ""
            self.status_msg = err_msg[:26] if err_msg else f"识别失败({e.code})"
        except Exception as e:
            self.last_asr_badge = ""
            self.status_msg = f"识别出错: {str(e)[:18]}"
        finally:
            if wav_path:
                try:
                    if os.path.exists(wav_path):
                        os.remove(wav_path)
                except Exception:
                    pass
            with self.voice_lock:
                if self.state == "transcribing":
                    self.state = "idle"
            if self.running:
                self.render()

    def run(self):
        kb = find_keyboard()
        try:
            kb.grab()
        except Exception:
            pass
        start_pair_http_server(on_peer_ip=self.remember_peer_ip)
        threading.Thread(target=self.ping_loop, daemon=True).start()
        threading.Thread(target=self._action_worker, daemon=True).start()
        threading.Thread(target=self._gyro_loop, daemon=True).start()
        threading.Thread(target=self._cursor_blink_loop, daemon=True).start()
        self.render()

        esc_down_at = None
        shift_down = False
        _PIN_DIGIT_MAP = {
            ecodes.KEY_0: "0", ecodes.KEY_1: "1", ecodes.KEY_2: "2", ecodes.KEY_3: "3",
            ecodes.KEY_4: "4", ecodes.KEY_5: "5", ecodes.KEY_6: "6", ecodes.KEY_7: "7",
            ecodes.KEY_8: "8", ecodes.KEY_9: "9",
        }
        try:
            while self.running:
                rlist, _, _ = select.select([kb.fd], [], [], 0.2)
                if not rlist:
                    continue
                for ev in kb.read():
                    if not self.running:
                        break
                    if ev.type != ecodes.EV_KEY:
                        continue
                    code = ev.code
                    val = ev.value

                    if code in (ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT):
                        shift_down = (val != 0)
                        continue

                    if code == ecodes.KEY_ESC:
                        if val == 1:
                            esc_down_at = time.monotonic()
                        elif val == 2 and esc_down_at and (time.monotonic() - esc_down_at) >= 0.9:
                            self.running = False
                            break
                        elif val == 0 and esc_down_at:
                            dur = time.monotonic() - esc_down_at
                            esc_down_at = None
                            if dur >= 0.9:
                                self.running = False
                                break
                            # 短按 Esc 严格优先停止活跃音频采集，再退当前可见子模式，最后才关主页浮层（P0-04）
                            if self.live_mic_mode:
                                self.stop_live_mic()
                                self.status_msg = "已退出实时无线麦"
                                self.render()
                            elif self.state == "recording":
                                self.cancel_voice("已取消录音")
                            elif self.pin_mode:
                                self.pin_mode = False
                                self.pin_target = None
                                self.pin_buf = ""
                                self.pin_err = ""
                                self.open_device_picker()
                            elif self.pair_mode:
                                self.pair_mode = False
                                self.open_device_picker()
                            elif self.dev_mode:
                                self.dev_mode = False
                                self.render()
                            elif self.kb_mode:
                                self.kb_mode = False
                                self.status_msg = "已返回语音遥控模式"
                                self.render()
                            elif self.mouse_mode:
                                self.mouse_mode = False
                                self.mouse_clutch = False
                                self.mouse_scroll_dir = 0
                                if self.mouse_left_down:
                                    self.mouse_left_down = False
                                    self._send_mouse_btn_release("left")
                                if self.mouse_right_down:
                                    self.mouse_right_down = False
                                    self._send_mouse_btn_release("right")
                                self.status_msg = "已退出空中飞鼠模式"
                                self.render()
                            elif self.macro_hud_mode:
                                self.macro_hud_mode = False
                                self.render()
                            elif self.preview_mode:
                                self.preview_mode = False
                                self.render()
                            else:
                                self.send_action_async({"type": "key", "key": "escape"}, "已发送 Esc")
                        continue

                    # 6 位安全配对码输入模式
                    if self.pin_mode:
                        if val != 1:
                            continue
                        if code in _PIN_DIGIT_MAP and len(self.pin_buf) < 6:
                            self.pin_buf += _PIN_DIGIT_MAP[code]
                            self.pin_err = ""
                            self.render()
                            if len(self.pin_buf) == 6:
                                self.submit_pin()
                        elif code == ecodes.KEY_BACKSPACE and self.pin_buf:
                            self.pin_buf = self.pin_buf[:-1]
                            self.pin_err = ""
                            self.render()
                        elif code in (ecodes.KEY_ENTER, ecodes.KEY_SPACE) and len(self.pin_buf) == 6:
                            self.submit_pin()
                        continue

                    # 配对二维码模式：发现新电脑按 OK 直接进入配对/连接，短 ESC 返回设备列表
                    if self.pair_mode:
                        if val == 1 and code in (ecodes.KEY_ENTER, ecodes.KEY_SPACE) and self.pair_found:
                            target = self.pair_found
                            self.pair_mode = False
                            self.select_device(target)
                        continue

                    # 多设备选择/切换模式：上下键或数字键 1~4 选择，OK 确认连接，Q 扫码加新电脑，R 重扫，短 ESC 返回
                    if self.dev_mode:
                        if val != 1:
                            continue
                        if code in (ecodes.KEY_UP, ecodes.KEY_F) and self.dev_list:
                            self.dev_idx = (self.dev_idx - 1) % len(self.dev_list)
                            self.render()
                        elif code in (ecodes.KEY_DOWN, ecodes.KEY_X) and self.dev_list:
                            self.dev_idx = (self.dev_idx + 1) % len(self.dev_list)
                            self.render()
                        elif code in (ecodes.KEY_ENTER, ecodes.KEY_SPACE) and self.dev_list and not self.dev_scanning:
                            self.select_device(self.dev_list[self.dev_idx])
                        elif code in (ecodes.KEY_1, ecodes.KEY_2, ecodes.KEY_3, ecodes.KEY_4) and not self.dev_scanning:
                            pick = code - ecodes.KEY_1
                            if pick < len(self.dev_list):
                                self.select_device(self.dev_list[pick])
                        elif code == ecodes.KEY_Q:
                            self.open_pair_mode()
                        elif code in (ecodes.KEY_R, ecodes.KEY_L):
                            self.open_device_picker()
                        continue

                    # 实时无线麦模式：空格一键闭麦/开麦，+/- 调增益，短按 ESC 挂断退出
                    if self.live_mic_mode:
                        if val != 1:
                            continue
                        if code == ecodes.KEY_SPACE:
                            self.live_mic_muted = not self.live_mic_muted
                            self.render()
                        elif code == ecodes.KEY_N:
                            self.live_mic_gate_idx = (self.live_mic_gate_idx + 1) % 3
                            self.render()
                        elif code in (ecodes.KEY_EQUAL, ecodes.KEY_KPPLUS, 72, 73):
                            self.live_mic_gain = min(16.0, round(self.live_mic_gain + 1.0, 1))
                            self.render()
                        elif code in (ecodes.KEY_MINUS, ecodes.KEY_KPMINUS, 71):
                            self.live_mic_gain = max(1.0, round(self.live_mic_gain - 1.0, 1))
                            self.render()
                        continue

                    # 键盘直通模式：所有按键直接发给电脑，短按 ESC 返回遥控模式（4ms 局部刷新同花色猫爪敲键盘，敲字零延迟）
                    if self.kb_mode:
                        if val not in (1, 2):
                            continue
                        klbl = ""
                        if code == ecodes.KEY_BACKSPACE:
                            self.send_action_queued({"type": "key", "key": "delete"})
                            klbl = "DEL"
                        elif code == ecodes.KEY_ENTER:
                            self.send_action_queued({"type": "key", "key": "return"})
                            klbl = "ENTER"
                        elif code == ecodes.KEY_TAB:
                            self.send_action_queued({"type": "key", "key": "tab"})
                            klbl = "TAB"
                        elif code == ecodes.KEY_UP:
                            self.send_action_queued({"type": "key", "key": "up"})
                            klbl = "UP"
                        elif code == ecodes.KEY_DOWN:
                            self.send_action_queued({"type": "key", "key": "down"})
                            klbl = "DOWN"
                        elif code == ecodes.KEY_LEFT:
                            self.send_action_queued({"type": "key", "key": "left"})
                            klbl = "LEFT"
                        elif code == ecodes.KEY_RIGHT:
                            self.send_action_queued({"type": "key", "key": "right"})
                            klbl = "RIGHT"
                        elif code in EVDEV_CHAR_MAP:
                            ch = EVDEV_CHAR_MAP[code][1 if shift_down else 0]
                            self.send_action_queued({"type": "char", "char": ch})
                            klbl = "SPACE" if ch == " " else ch.upper()
                        if klbl:
                            self._trigger_kb_paw(code, klbl)
                        continue

                    # 空中飞鼠模式：默认适配竖握（顺时针90°屏幕在右，中下部黄金区），短按 TALK(ESC) 退出
                    if self.mouse_mode:
                        # 竖握中下部黄金区：J(左)=左键，U(右)=右键；兼容 OK/空格=左键，DEL=右键
                        if code in (ecodes.KEY_J, ecodes.KEY_SPACE, ecodes.KEY_ENTER):
                            if val == 1 and not self.mouse_left_down:
                                self.mouse_left_down = True
                                self.mouse_click_guard_until = time.monotonic() + 0.065
                                self.send_udp_mouse("B", "left", 1)
                                self._blit_mouse_key_tile(1, 1, True)
                            elif val == 0 and self.mouse_left_down:
                                self.mouse_left_down = False
                                self._send_mouse_btn_release("left")
                                self._blit_mouse_key_tile(1, 1, False)
                        elif code in (ecodes.KEY_U, ecodes.KEY_BACKSPACE):
                            if val == 1 and not self.mouse_right_down:
                                self.mouse_right_down = True
                                self.mouse_click_guard_until = time.monotonic() + 0.065
                                self.send_udp_mouse("B", "right", 1)
                                self._blit_mouse_key_tile(1, 2, True)
                            elif val == 0 and self.mouse_right_down:
                                self.mouse_right_down = False
                                self._send_mouse_btn_release("right")
                                self._blit_mouse_key_tile(1, 2, False)
                        # 竖握 U 上下：Y=滚轮向上，I=滚轮向下（点按45px + 长按像素级丝滑四档加速）
                        elif code in (ecodes.KEY_Y, ecodes.KEY_UP):
                            if val == 1:
                                now_s = time.monotonic()
                                self.send_udp_mouse("W", 45)
                                self.mouse_scroll_dir = 1
                                self.mouse_scroll_started_at = now_s
                                self.mouse_scroll_next_at = now_s + 0.16
                                self._blit_mouse_key_tile(0, 2, True)
                            elif val == 0 and self.mouse_scroll_dir == 1:
                                self.mouse_scroll_dir = 0
                                self._blit_mouse_key_tile(0, 2, False)
                        elif code in (ecodes.KEY_I, ecodes.KEY_DOWN):
                            if val == 1:
                                now_s = time.monotonic()
                                self.send_udp_mouse("W", -45)
                                self.mouse_scroll_dir = -1
                                self.mouse_scroll_started_at = now_s
                                self.mouse_scroll_next_at = now_s + 0.16
                                self._blit_mouse_key_tile(2, 2, True)
                            elif val == 0 and self.mouse_scroll_dir == -1:
                                self.mouse_scroll_dir = 0
                                self._blit_mouse_key_tile(2, 2, False)
                        # 空中“抬鼠”离合器：按住 N 冻结光标调手位，松手原位继续
                        elif code == ecodes.KEY_N:
                            if val == 1 and not self.mouse_clutch:
                                self.mouse_clutch = True
                                self.render()
                            elif val == 0 and self.mouse_clutch:
                                self.mouse_clutch = False
                                self.render()
                        elif val == 1:
                            # 单按 B（N 正上方，兼容 C）：一键归中校准 + 局部闪灯
                            if code in (ecodes.KEY_B, ecodes.KEY_C):
                                self.send_udp_mouse("C")
                                self.mouse_recal = True
                                self._blit_mouse_key_tile(0, 0, True)
                                threading.Timer(0.14, lambda: self._blit_mouse_key_tile(0, 0, False)).start()
                            elif code == ecodes.KEY_M:
                                self.mouse_axis_mode = (self.mouse_axis_mode + 1) % 4
                                self.save_prefs()
                                self.render()
                            elif code == ecodes.KEY_V:
                                self.mouse_vertical = not self.mouse_vertical
                                self.mouse_recal = True
                                self.save_prefs()
                                self.render()
                            # 竖握 J 上下：H(上)=加速，K(下)=减速（兼容 +/-）
                            elif code in (ecodes.KEY_H, ecodes.KEY_EQUAL, ecodes.KEY_KPPLUS, 72, 73):
                                self.mouse_sens = min(3.0, round(self.mouse_sens + 0.2, 2))
                                self.save_prefs()
                                self.render()
                            elif code in (ecodes.KEY_K, ecodes.KEY_MINUS, ecodes.KEY_KPMINUS, 71):
                                self.mouse_sens = max(0.4, round(self.mouse_sens - 0.2, 2))
                                self.save_prefs()
                                self.render()
                        continue

                    if code == ecodes.KEY_SPACE:
                        if val == 1:
                            if self.state == "recording" and self.rec_handsfree:
                                self.stop_voice()
                            else:
                                self.start_voice(handsfree=False)
                        elif val == 2:
                            if self.stop_timer:
                                self.stop_timer.cancel()
                                self.stop_timer = None
                        elif val == 0:
                            self.schedule_stop_voice()
                        continue

                    if val != 1:
                        continue

                    if code == ecodes.KEY_TAB:
                        if self.state == "recording":
                            self.stop_voice()
                        elif self.state == "idle":
                            self.start_voice(handsfree=True)
                        continue

                    if code == ecodes.KEY_K:
                        if self.state == "idle":
                            self.macro_hud_mode = False
                            self.preview_mode = False
                            self.kb_mode = True
                            self.kb_buf = ""
                            self.kb_last_key = ""
                            self.kb_paw_left = False
                            self.kb_paw_right = False
                            self.kb_lit_key = None
                            self.render()
                        continue

                    if code == ecodes.KEY_V:
                        if self.state == "idle":
                            self.start_live_mic()
                        continue

                    if code == ecodes.KEY_G:
                        if self.state == "idle":
                            self.macro_hud_mode = False
                            self.preview_mode = False
                            if self.gyro_dir:
                                self.mouse_mode = True
                                self.mouse_recal = True
                            else:
                                self.status_msg = "未检测到陀螺仪设备"
                            self.render()
                        continue

                    if code == ecodes.KEY_M:
                        self.asr_mode = "cloud" if self.asr_mode == "local" else "local"
                        self.last_asr_badge = ""
                        self.save_prefs()
                        self.status_msg = "已切:本地离线语音" if self.asr_mode == "local" else "已切:云端语音ASR"
                        self.render()
                    elif code == ecodes.KEY_E:
                        self.auto_enter = not self.auto_enter
                        self.last_asr_badge = ""
                        self.save_prefs()
                        self.status_msg = "已切:自动回车发送" if self.auto_enter else "已切:手动OK确认发"
                        self.render()
                    elif code == ecodes.KEY_L:
                        if self.state == "idle":
                            self.open_device_picker()
                    elif code == ecodes.KEY_Q:
                        if self.state == "idle":
                            self.open_pair_mode()
                    elif code == ecodes.KEY_9:
                        if self.state == "idle":
                            self.macro_hud_mode = not self.macro_hud_mode
                            self.render()
                    elif code in (
                        ecodes.KEY_1, ecodes.KEY_2, ecodes.KEY_3, ecodes.KEY_4,
                        ecodes.KEY_5, ecodes.KEY_6, ecodes.KEY_7, ecodes.KEY_8,
                    ):
                        idx = code - ecodes.KEY_1
                        if self.macro_hud_mode:
                            self.macro_hud_mode = False
                        if idx >= 4:
                            self._trigger_macro_flash(idx)
                        if idx < len(self.presets):
                            p = self.presets[idx]
                            ptype = p.get("type", "switch")
                            lbl = p.get("label") or f"键{idx + 1}"
                            if ptype == "switch":
                                prev_idx = self.active_idx
                                self.active_idx = idx
                                app = p.get("app", "")
                                self.status_msg = f"正在切换 → {lbl}"
                                self.render()
                                self.send_action_async({"type": "switch", "app": app}, f"当前窗口：{lbl}", rollback_idx=prev_idx)
                            elif ptype == "key":
                                act = p.get("action", "")
                                self.status_msg = f"执行动作 → {lbl}"
                                self.render()
                                self.send_action_async({"type": "key", "key": act}, f"已触发：{lbl}")
                            elif ptype == "combo":
                                mods = p.get("mods") or []
                                kch = p.get("key_char", "")
                                self.status_msg = f"发送组合键 → {lbl}"
                                self.render()
                                self.send_action_async({"type": "combo", "mods": mods, "key_char": kch}, f"已触发：{lbl}")
                            elif ptype == "text":
                                txt = p.get("text", "")
                                auto_ent = bool(p.get("auto_enter", True))
                                self.status_msg = f"发送短语 → {lbl}"
                                self.render()
                                self.send_action_async({"type": "text", "text": txt, "auto_enter": auto_ent}, f"已发送：{lbl}")
                    elif code == ecodes.KEY_ENTER:
                        if self.state == "recording":
                            self.stop_voice()
                        else:
                            self.preview_mode = False
                            self.last_asr_badge = ""
                            self.last_sent_at = time.monotonic()
                            self.send_action_async({"type": "key", "key": "return"}, "已发送")
                    elif code == ecodes.KEY_BACKSPACE:
                        if self.state == "recording":
                            self.cancel_voice("已取消录音，可重新按住空格")
                        else:
                            self.preview_mode = False
                            self.send_action_async({"type": "key", "key": "delete"}, "已发送 Delete")
                    elif code == ecodes.KEY_R:
                        # R 仅清空掌机本地预览草稿，避免在非输入框误触电脑端 Cmd+A 全选删除（P0-05）
                        self.last_text = ""
                        self.last_asr_badge = ""
                        self.preview_mode = False
                        self.status_msg = "已清空本地草稿"
                        self.render()
                    elif code == ecodes.KEY_U:
                        self.send_action_async({"type": "key", "key": "undo"}, "已撤销 (Cmd+Z)")
                    elif code == ecodes.KEY_Y:
                        if self.state == "idle":
                            self.status_msg = "AI审核 → 正在确认..."
                            self.render()
                            self.send_action_async({"type": "key", "key": "ai_approve"}, "已同意 AI 审核")
                    elif code == ecodes.KEY_N:
                        if self.state == "idle":
                            self.status_msg = "AI审核 → 正在拒绝..."
                            self.render()
                            self.send_action_async({"type": "key", "key": "ai_reject"}, "已拒绝 AI 审核")
                    elif code == ecodes.KEY_T:
                        self.send_action_async({"type": "key", "key": "cmd_tab"}, "已切换上一个应用")
                    elif code == ecodes.KEY_H:
                        self.send_action_async({"type": "key", "key": "desktop"}, "已切换显示桌面")
                    elif code in (ecodes.KEY_UP, ecodes.KEY_F):
                        self.send_action_async({"type": "key", "key": "up"}, "方向 ↑")
                    elif code in (ecodes.KEY_DOWN, ecodes.KEY_X):
                        self.send_action_async({"type": "key", "key": "down"}, "方向 ↓")
                    elif code in (ecodes.KEY_LEFT, ecodes.KEY_Z):
                        self.send_action_async({"type": "key", "key": "left"}, "方向 ←")
                    elif code in (ecodes.KEY_RIGHT, ecodes.KEY_C):
                        self.send_action_async({"type": "key", "key": "right"}, "方向 →")
                    elif code in (ecodes.KEY_EQUAL, ecodes.KEY_D):
                        self.send_action_async({"type": "key", "key": "vol_up"}, "音量 +")
                    elif code in (ecodes.KEY_MINUS, ecodes.KEY_S):
                        self.send_action_async({"type": "key", "key": "vol_down"}, "音量 -")
                    elif code == ecodes.KEY_A:
                        self.send_action_async({"type": "key", "key": "vol_mute"}, "静音切换")
        finally:
            self.running = False
            self.stop_live_mic()
            self.cancel_voice("程序退出")
            if self.mouse_left_down:
                self.mouse_left_down = False
                self._send_mouse_btn_release("left")
            if self.mouse_right_down:
                self.mouse_right_down = False
                self._send_mouse_btn_release("right")
            try:
                kb.ungrab()
            except Exception:
                pass
            try:
                self.udp_sock.close()
            except Exception:
                pass
            try:
                self.fb.close()
            except Exception:
                pass


def main():
    cfg = {}
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            try:
                os.replace(CONFIG_PATH, CONFIG_PATH.with_suffix(".json.bak"))
            except Exception:
                pass
            cfg = {}
    app = VibeRemoteApp(cfg)
    signal.signal(signal.SIGTERM, lambda *_: setattr(app, "running", False))
    app.run()


if __name__ == "__main__":
    main()
