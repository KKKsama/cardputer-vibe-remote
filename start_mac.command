#!/bin/bash
cd "$(dirname "$0")"
echo "=== Cardputer Vibe Remote (macOS) ==="

# 自动检测可用 python3（兼容全新 Mac 未装 Xcode Command Line Tools 的场景）
PY_BIN=""
for cand in /usr/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 2>/dev/null)"; do
    if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c "import sys; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then
        PY_BIN="$cand"
        break
    fi
done
if [ -z "$PY_BIN" ]; then
    echo "[错误] 未检测到可用的 Python 3.9+。请先运行 xcode-select --install 或前往 https://www.python.org/downloads/ 安装 Python 3。"
    read -n 1 -s -r -p "按任意键退出..."
    exit 1
fi

# 优雅停止已有旧实例，避免端口冲突
curl -s --max-time 2 -X POST http://127.0.0.1:18790/local/shutdown >/dev/null 2>&1 || true
sleep 0.5

# 检测辅助功能权限（首次未授权时自动弹出系统设置页）
"$PY_BIN" -c '
import ctypes, subprocess
AS = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
AS.AXIsProcessTrusted.restype = ctypes.c_bool
if not AS.AXIsProcessTrusted():
    print("[首次使用提示] 需要授予「辅助功能」权限以控制鼠标与打字，正在打开系统设置...")
    subprocess.run(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"])
'

nohup "$PY_BIN" "$(pwd)/vibe_remote_mac.py" >> "$(pwd)/vibe_remote_mac.log" 2>&1 &
READY=0
for i in $(seq 1 20); do
    if curl -s --max-time 1 http://127.0.0.1:18790/local/config | grep -q '"presets"'; then
        READY=1
        break
    fi
    sleep 0.3
done
if [ "$READY" -ne 1 ]; then
    echo "[错误] 后台服务启动超时或失败，请检查日志：$(pwd)/vibe_remote_mac.log"
    tail -n 15 "$(pwd)/vibe_remote_mac.log" 2>/dev/null || true
    read -n 1 -s -r -p "按任意键退出..."
    exit 1
fi
echo "已在后台静默运行！设置页：http://127.0.0.1:18790（可在网页底部停止服务）"
open "http://127.0.0.1:18790" >/dev/null 2>&1 || true
