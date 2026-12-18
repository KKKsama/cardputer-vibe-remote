#!/usr/bin/env python3
"""Windows 端 Cardputer Vibe Remote v1.0
特点：
1. 与 Mac 端 100% 兼容同一套协议（HTTP 18790 + UDP 18791 自动发现与飞鼠）
2. 纯原生 user32 SendInput 控制鼠标/左中右键/双击/拖拽/滚轮/键盘直通（支持微软拼音/搜狗打中文）
3. 内置常驻内存本地离线语音识别（sherpa-onnx SenseVoice，0 API），并兼容可选硅基流动云端 ASR
4. 极简本地网页设置页：http://127.0.0.1:18790
"""

import array
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import logging.handlers
import math
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import uuid
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if sys.platform != "win32":
    print("提示：vibe_remote_win.py 仅供 Windows 系统运行，macOS 请运行 vibe_remote_mac.py。")

BASE_DIR = Path(__file__).resolve().parent
MODEL_SHA256 = "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"
TOKENS_SHA256 = "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"

_LOG = logging.getLogger("vibe_remote_win")
_LOG.setLevel(logging.INFO)
if not _LOG.handlers:
    try:
        _fh = logging.handlers.RotatingFileHandler(
            BASE_DIR / "vibe_remote_win.log", maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
        )
        _fh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
        _LOG.addHandler(_fh)
    except Exception:
        pass
    if sys.stdout is not None:
        _sh = logging.StreamHandler(sys.stdout)
        _sh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
        _LOG.addHandler(_sh)


class _LogStream:
    def write(self, msg):
        s = (msg or "").strip()
        if s:
            _LOG.info("%s", s)

    def flush(self):
        pass


# pythonw.exe 无黑框后台运行时 stdout/stderr 为 None，重定向到带轮转的日志避免无限增长与报错
if sys.stdout is None:
    sys.stdout = _LogStream()
if sys.stderr is None:
    sys.stderr = _LogStream()

for _sp in (
    BASE_DIR / ".venv" / "Lib" / "site-packages",
    BASE_DIR / ".pyembed" / "Lib" / "site-packages",
):
    if _sp.exists() and str(_sp) not in sys.path:
        sys.path.insert(0, str(_sp))

CONFIG_PATH = BASE_DIR / "config_win.json"
MODEL_DIR = BASE_DIR / "models" / "sense-voice"
DISCOVERY_PORT = 18791

CFG_LOCK = threading.Lock()
INJECT_LOCK = threading.Lock()
MOUSE_LOCK = threading.Lock()
LOCAL_CSRF = secrets.token_hex(16)

DEFAULT_CONFIG = {
    "port": 18790,
    "token": "",
    "host_id": "",
    "paired_once": False,
    "siliconflow_api_key": "",
    "presets": [
        {"key": "1", "label": "Cursor", "type": "switch", "app": "Cursor"},
        {"key": "2", "label": "VSCode", "type": "switch", "app": "Code"},
        {"key": "3", "label": "微信", "type": "switch", "app": "WeChat"},
        {"key": "4", "label": "Chrome", "type": "switch", "app": "chrome"},
        {"key": "5", "label": "复制", "type": "key", "action": "copy"},
        {"key": "6", "label": "粘贴", "type": "key", "action": "paste"},
        {"key": "7", "label": "聚焦AI", "type": "key", "action": "focus_ai"},
        {"key": "8", "label": "继续改", "type": "text", "text": "继续，直接帮我改", "auto_enter": True},
    ],
}

# ============================================================================
# Windows 原生 Win32 API (ctypes) —— 零额外第三方依赖，无需辅助功能弹窗
# ============================================================================
if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    # 严格声明 64 位 Windows HANDLE / HWND / HMONITOR 返回值与参数类型，彻底杜绝指针截断崩溃
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    except Exception:
        dwmapi = None
else:
    user32 = None
    kernel32 = None
    dwmapi = None

ULONG_PTR = ctypes.c_size_t
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", ctypes.c_ulong), ("_u", _INPUT_UNION)]


def _send_inputs(*inputs) -> bool:
    if not user32 or not inputs:
        return False
    arr = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    return sent == len(inputs)


_MOUSE_LEFT_DOWN = False
_MOUSE_RIGHT_DOWN = False
_MOUSE_ACC_X = 0.0
_MOUSE_ACC_Y = 0.0
_LAST_MOUSE_PKT_AT = 0.0


def move_mouse_rel(dx: float, dy: float):
    """通过 Windows 原生 SendInput 发送相对鼠标移动（左/右键按住时原生支持拖拽）。"""
    global _MOUSE_ACC_X, _MOUSE_ACC_Y
    if not (math.isfinite(dx) and math.isfinite(dy)):
        return
    dx = max(-200.0, min(200.0, dx))
    dy = max(-200.0, min(200.0, dy))
    with MOUSE_LOCK:
        _MOUSE_ACC_X += dx
        _MOUSE_ACC_Y += dy
        ix = int(_MOUSE_ACC_X)
        iy = int(_MOUSE_ACC_Y)
        if ix == 0 and iy == 0:
            return
        _MOUSE_ACC_X -= ix
        _MOUSE_ACC_Y -= iy
        inp = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=ix, dy=iy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0))
        _send_inputs(inp)


def mouse_button(btn: str, down: bool):
    """完整模拟鼠标左/右键按下与抬起（Windows 系统原生自动识别单击/双击/三击/拖拽）。"""
    global _MOUSE_LEFT_DOWN, _MOUSE_RIGHT_DOWN
    with MOUSE_LOCK:
        if btn == "right":
            if down == _MOUSE_RIGHT_DOWN:
                return
            _MOUSE_RIGHT_DOWN = down
            flag = MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
        else:
            if down == _MOUSE_LEFT_DOWN:
                return
            _MOUSE_LEFT_DOWN = down
            flag = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
        inp = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flag, time=0, dwExtraInfo=0))
        _send_inputs(inp)


def mouse_scroll(dy: int):
    """鼠标滚轮滚动（掌机发来的像素级 dy 换算为 Windows WHEEL_DELTA，正数向上，负数向下）。"""
    dy = max(-2000, min(2000, int(dy)))
    delta = int(dy * 2.5)
    if delta == 0:
        return
    with MOUSE_LOCK:
        inp = INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(dx=0, dy=0, mouseData=ctypes.c_ulong(delta & 0xFFFFFFFF).value, dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=0),
        )
        _send_inputs(inp)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def center_mouse():
    """将光标瞬间归中到当前所在显示器的正中央（多屏友好，不乱跳屏）。"""
    global _MOUSE_ACC_X, _MOUSE_ACC_Y
    with MOUSE_LOCK:
        _MOUSE_ACC_X = 0.0
        _MOUSE_ACC_Y = 0.0
        if not user32:
            return
        try:
            pt = wintypes.POINT()
            if user32.GetCursorPos(ctypes.byref(pt)):
                hmon = user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
                if hmon:
                    mi = _MONITORINFO()
                    mi.cbSize = ctypes.sizeof(_MONITORINFO)
                    if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                        rc = mi.rcMonitor
                        user32.SetCursorPos((rc.left + rc.right) // 2, (rc.top + rc.bottom) // 2)
                        return
        except Exception:
            pass
        w = user32.GetSystemMetrics(0)
        h = user32.GetSystemMetrics(1)
        user32.SetCursorPos(w // 2, h // 2)


# Windows 虚拟键码常量
VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_LWIN = 0x5B
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

# 字符 → (Windows VK, need_shift)，完整走微软拼音 / 搜狗等系统输入法
CHAR_VK_MAP = {
    **{chr(c): (c - 32, False) for c in range(ord("a"), ord("z") + 1)},
    **{str(i): (0x30 + i, False) for i in range(10)},
    " ": (VK_SPACE, False),
    ";": (0xBA, False), ":": (0xBA, True),
    "=": (0xBB, False), "+": (0xBB, True),
    ",": (0xBC, False), "<": (0xBC, True),
    "-": (0xBD, False), "_": (0xBD, True),
    ".": (0xBE, False), ">": (0xBE, True),
    "/": (0xBF, False), "?": (0xBF, True),
    "`": (0xC0, False), "~": (0xC0, True),
    "[": (0xDB, False), "{": (0xDB, True),
    "\\": (0xDC, False), "|": (0xDC, True),
    "]": (0xDD, False), "}": (0xDD, True),
    "'": (0xDE, False), '"': (0xDE, True),
    "!": (0x31, True), "@": (0x32, True), "#": (0x33, True),
    "$": (0x34, True), "%": (0x35, True), "^": (0x36, True),
    "&": (0x37, True), "*": (0x38, True), "(": (0x39, True),
    ")": (0x30, True),
}


def _send_vk_unlocked(vk: int, mod_vk: int = 0) -> tuple:
    try:
        seq = []
        if mod_vk:
            seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=mod_vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)))
        seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)))
        seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
        if mod_vk:
            seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=mod_vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
        if not _send_inputs(*seq):
            return False, "按键注入被系统拦截（可能目标窗口为管理员权限）"
        return True, "ok"
    except Exception as e:
        return False, str(e)


def send_vk(vk: int, mod_vk: int = 0) -> tuple:
    with INJECT_LOCK:
        return _send_vk_unlocked(vk, mod_vk)


COMBO_SPECIAL_VK = {
    "return": VK_RETURN, "enter": VK_RETURN, "tab": VK_TAB, "space": VK_SPACE,
    "delete": VK_BACK, "backspace": VK_BACK, "escape": VK_ESCAPE, "esc": VK_ESCAPE,
    "left": VK_LEFT, "right": VK_RIGHT, "down": VK_DOWN, "up": VK_UP,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}


def send_win_combo(mods: list, key_char: str) -> tuple:
    """发送跨平台自定义组合键（primary/ctrl→Ctrl, alt→Alt, shift→Shift, meta→Win）。"""
    k = str(key_char or "").strip().lower()
    if not k:
        return False, "组合键主按键为空"
    need_shift = False
    if k in COMBO_SPECIAL_VK:
        vk = COMBO_SPECIAL_VK[k]
    elif len(k) == 1 and k in CHAR_VK_MAP:
        vk, need_shift = CHAR_VK_MAP[k]
    else:
        return False, f"不支持的组合键主按键: {key_char}"
    mod_vks = []
    if need_shift:
        mod_vks.append(VK_SHIFT)
    for m in (mods or []):
        ml = str(m).strip().lower()
        mv = 0
        if ml in ("primary", "ctrl"):
            mv = VK_CONTROL
        elif ml in ("alt", "option"):
            mv = VK_MENU
        elif ml == "shift":
            mv = VK_SHIFT
        elif ml in ("meta", "win", "cmd"):
            mv = VK_LWIN
        if mv and mv not in mod_vks:
            mod_vks.append(mv)
    try:
        with INJECT_LOCK:
            seq = []
            for mv in mod_vks:
                seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=mv, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)))
            seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)))
            seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
            for mv in reversed(mod_vks):
                seq.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=mv, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)))
            if not _send_inputs(*seq):
                return False, "组合键注入被系统拦截（可能目标窗口权限更高）"
        return True, "ok"
    except Exception as e:
        return False, str(e)


def type_win_char(text: str) -> tuple:
    """发送原生 Windows 虚拟键码，完整走系统输入法（支持敲拼音选字打中文）。"""
    if not text:
        return True, "ok"
    try:
        with INJECT_LOCK:
            for ch in text:
                low = ch.lower()
                if ch in CHAR_VK_MAP:
                    vk, need_shift = CHAR_VK_MAP[ch]
                elif low in CHAR_VK_MAP:
                    vk, need_shift = CHAR_VK_MAP[low][0], ch.isupper()
                else:
                    # 非 ASCII 字符回退 Unicode 注入
                    code = ord(ch)
                    _send_inputs(
                        INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)),
                        INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)),
                    )
                    continue
                _send_vk_unlocked(vk, VK_SHIFT if need_shift else 0)
                time.sleep(0.008)
        return True, "ok"
    except Exception as e:
        return False, str(e)


def set_clipboard_text(text: str) -> bool:
    """先分配并写好全局内存，再短时打开剪贴板并校验 EmptyClipboard 返回值，失败绝不清空原剪贴板（P1-09）。"""
    if not user32 or not kernel32:
        return False
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    data = (text + "\0").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not hmem:
        return False
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return False
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(hmem)

    hwnd = 0
    try:
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        hwnd = user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, 0, 0, 0, 0) or 0
    except Exception:
        hwnd = 0
    try:
        for _ in range(5):
            if user32.OpenClipboard(hwnd or None):
                try:
                    if not user32.EmptyClipboard():
                        continue
                    res = user32.SetClipboardData(CF_UNICODETEXT, hmem)
                    if res:
                        hmem = None  # 所有权已移交系统，绝不自行释放
                        return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.02)
    finally:
        if hwnd:
            try:
                user32.DestroyWindow(hwnd)
            except Exception:
                pass
    if hmem:
        kernel32.GlobalFree(hmem)
    return False


def paste_text(text: str, auto_enter: bool = False) -> tuple:
    if not text:
        return True, "空文本"
    with INJECT_LOCK:
        if not set_clipboard_text(text):
            return False, "写入剪贴板失败（已中止粘贴，防误粘旧内容）"
        time.sleep(0.04)
        ok, msg = _send_vk_unlocked(ord("V"), VK_CONTROL)
        if not ok:
            return False, msg or "Ctrl+V 粘贴失败"
        if auto_enter:
            time.sleep(0.15)
            e_ok, e_msg = _send_vk_unlocked(VK_RETURN)
            if not e_ok:
                return False, f"已粘贴但回车发送失败: {e_msg}"
        return True, msg or "已粘贴"


# ============================================================================
# Windows 窗口枚举与一键切换
# ============================================================================
def _get_process_stem(pid: int) -> str:
    if not kernel32 or not pid:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return Path(buf.value).stem
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(h)
    return ""


APP_ALIASES = {
    "wechat": ("wechat", "weixin", "微信"),
    "weixin": ("weixin", "wechat", "微信"),
    "微信": ("weixin", "wechat", "微信"),
    "chrome": ("chrome", "google chrome"),
    "edge": ("msedge", "microsoft edge"),
    "msedge": ("msedge", "microsoft edge"),
    "vscode": ("code", "visual studio code"),
    "code": ("code", "visual studio code"),
    "feishu": ("feishu", "lark", "飞书"),
    "dingtalk": ("dingtalk", "钉钉"),
    "chatgpt": ("chatgpt",),
    "cursor": ("cursor",),
    "antigravity": ("antigravity",),
}


def _enum_windows() -> list:
    """严格只枚举真实可见的顶层窗口（含最小化到任务栏的窗口），绝不触碰系统隐藏辅助窗口/透明层。"""
    if not user32:
        return []
    wins = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        if dwmapi:
            cloaked = ctypes.c_int(0)
            if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                return True
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if exstyle & WS_EX_TOOLWINDOW:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = _get_process_stem(pid.value)
        wins.append((hwnd, proc, title))
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return wins


def _scan_shortcuts() -> dict:
    """扫描开始菜单与桌面快捷方式（.lnk），返回 {小写名称: Path}，用于零弹窗精准启动未打开的应用。"""
    found = {}
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("PROGRAMDATA", "C:\\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("USERPROFILE", "")) / "Desktop",
        Path(os.environ.get("PUBLIC", "C:\\Users\\Public")) / "Desktop",
    ]
    for root in roots:
        if not root.exists():
            continue
        try:
            for p in root.rglob("*.lnk"):
                stem = p.stem.strip()
                if stem and "uninstall" not in stem.lower() and "卸载" not in stem:
                    found.setdefault(stem.lower(), p)
        except Exception:
            pass
    return found


def _find_running_process_exe(keys: tuple):
    """通过 Win32 CreateToolhelp32Snapshot 查找已在后台/托盘运行的匹配进程真实 .exe 路径（通杀任意盘符的微信/Weixin/QQ/飞书）。"""
    if not kernel32:
        return None
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ULONG_PTR),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return None
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            return None
        while True:
            stem = Path(pe.szExeFile).stem.lower()
            if any(k == stem for k in keys) or any(k in stem and "helper" not in stem and "crash" not in stem and "web" not in stem for k in keys):
                h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pe.th32ProcessID)
                if h:
                    try:
                        buf = ctypes.create_unicode_buffer(512)
                        sz = wintypes.DWORD(512)
                        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                            p = buf.value
                            if p and os.path.exists(p):
                                return p
                    finally:
                        kernel32.CloseHandle(h)
            if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                break
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(snap)
    return None


def _find_exe_in_registry(keys: tuple):
    """查询 App Paths 与 Uninstall 注册表（DisplayIcon/InstallLocation），通杀 C/D/E 任意盘符已安装软件。"""
    if sys.platform != "win32":
        return None
    try:
        import winreg
        # 1) App Paths
        sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, sub) as root:
                    i = 0
                    while True:
                        try:
                            name = winreg.EnumKey(root, i)
                            i += 1
                        except OSError:
                            break
                        nl = name.lower()
                        if nl.endswith(".exe"):
                            nl = nl[:-4]
                        if any(k == nl for k in keys):
                            try:
                                with winreg.OpenKey(root, name) as sk:
                                    val, _ = winreg.QueryValueEx(sk, "")
                                    if val:
                                        p = val.strip().strip('"')
                                        if os.path.exists(p):
                                            return p
                            except OSError:
                                pass
            except OSError:
                pass

        # 2) Uninstall 注册表（通杀微信/Weixin/QQ/飞书等安装在任意盘符的软件）
        uninst_paths = [
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for hive, upath in uninst_paths:
            try:
                with winreg.OpenKey(hive, upath) as root:
                    i = 0
                    while True:
                        try:
                            kname = winreg.EnumKey(root, i)
                            i += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(root, kname) as sk:
                                dname = ""
                                try:
                                    dname, _ = winreg.QueryValueEx(sk, "DisplayName")
                                except OSError:
                                    pass
                                kl, dl = kname.lower(), str(dname).lower()
                                if not any(k in kl or k in dl for k in keys):
                                    continue
                                # 优先 DisplayIcon（通常直接指向主程序 .exe）
                                try:
                                    icon, _ = winreg.QueryValueEx(sk, "DisplayIcon")
                                    ip = str(icon).split(",")[0].strip().strip('"')
                                    if ip.lower().endswith(".exe") and os.path.exists(ip) and "unins" not in ip.lower():
                                        return ip
                                except OSError:
                                    pass
                                # 其次 InstallLocation 目录下找匹配 .exe
                                try:
                                    loc, _ = winreg.QueryValueEx(sk, "InstallLocation")
                                    lp = Path(str(loc).strip().strip('"'))
                                    if lp.exists() and lp.is_dir():
                                        for exe in lp.glob("*.exe"):
                                            el = exe.stem.lower()
                                            if "unins" not in el and "update" not in el and any(k in el for k in keys):
                                                return str(exe)
                                except OSError:
                                    pass
                        except OSError:
                            pass
            except OSError:
                pass
    except Exception:
        pass
    return None


def _find_exe_in_local_programs(keys: tuple):
    """扫描 %LOCALAPPDATA%\\Programs 与 Program Files 常见目录，命中 Antigravity/Cursor/WeChat 等。"""
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
        Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Tencent",
        Path(os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)")) / "Tencent",
    ]
    for root in roots:
        if not root.exists():
            continue
        try:
            for d in root.iterdir():
                if not d.is_dir():
                    continue
                dl = d.name.lower()
                for exe in d.glob("*.exe"):
                    el = exe.stem.lower()
                    if "unins" in el or "update" in el or "crash" in el:
                        continue
                    if any(k == el or k in el or k in dl for k in keys):
                        return str(exe)
        except Exception:
            pass
    return None


def get_autostart() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            winreg.QueryValueEx(k, "CardputerVibeRemote")
            return True
    except Exception:
        return False


def set_autostart(enabled: bool) -> tuple:
    if sys.platform != "win32":
        return False, "非 Windows 环境"
    try:
        import winreg
        run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                pyw = sys.executable
                if pyw.lower().endswith("python.exe"):
                    cand = str(Path(pyw).with_name("pythonw.exe"))
                    if os.path.exists(cand):
                        pyw = cand
                cmd = f'"{pyw}" "{Path(__file__).resolve()}"'
                winreg.SetValueEx(k, "CardputerVibeRemote", 0, winreg.REG_SZ, cmd)
                return True, "已开启开机自动启动（后台静默）"
            else:
                try:
                    winreg.DeleteValue(k, "CardputerVibeRemote")
                except FileNotFoundError:
                    pass
                return True, "已关闭开机自动启动"
    except Exception as e:
        return False, str(e)


def get_frontmost_app() -> str:
    if not user32:
        return ""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return _get_process_stem(pid.value)


def list_installed_apps() -> list:
    priority = [
        "Antigravity", "Cursor", "Code", "WeChat", "Weixin", "chrome", "msedge",
        "WindowsTerminal", "ChatGPT", "Claude", "Feishu", "DingTalk", "Notion", "Slack",
    ]
    running = [proc for _, proc, _ in _enum_windows() if proc]
    found = set(priority) | set(running)
    ordered = [a for a in priority if a in found]
    rest = sorted(a for a in found if a not in ordered)
    return ordered + rest


def _activate_hwnd(hwnd) -> None:
    """安全激活真实窗口（不用 AttachThreadInput 也不发 Alt，避免触发菜单栏焦点）。"""
    SW_RESTORE = 9
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    # 轻发一次未分配虚拟键 0xE8 解锁前台焦点限制（不激活菜单栏、不锁死输入队列）
    _send_vk_unlocked(0xE8)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)


def switch_app(app_name: str) -> tuple:
    if not app_name:
        return False, "应用名为空"
    if not user32:
        return False, "非 Windows 环境"
    low = app_name.strip().lower()
    keys = APP_ALIASES.get(low, (low,))
    word_pats = [re.compile(r"(?:^|\b)" + re.escape(k) + r"(?:\b|$)", re.IGNORECASE) for k in keys]

    with INJECT_LOCK:
        # 1) 仅匹配真实可见顶层窗口：按 进程名精确匹配 -> 标题词边界匹配 分层查找，避免 "Code" 误中其他窗口
        wins = _enum_windows()
        target_hwnd = None
        for hwnd, proc, title in wins:
            pl = proc.lower()
            if any(k == pl for k in keys):
                target_hwnd = hwnd
                break
        if not target_hwnd:
            for hwnd, proc, title in wins:
                if any(pat.search(title) for pat in word_pats):
                    target_hwnd = hwnd
                    break

        if target_hwnd:
            # 若该应用当前已在前台，再按一次相同按键则最小化收到底部任务栏（Toggle 收纳）
            fg_now = user32.GetForegroundWindow()
            if fg_now == target_hwnd and not user32.IsIconic(target_hwnd):
                user32.ShowWindow(target_hwnd, 6)  # SW_MINIMIZE
                return True, f"已最小化 {app_name}"
            _activate_hwnd(target_hwnd)
            time.sleep(0.15)
            if "antigravity" in low or "cursor" in low:
                _send_vk_unlocked(ord("L"), VK_CONTROL)
            return True, f"已切换到 {app_name}"

        # 2) 未打开或缩在托盘时，先查后台已运行进程的精确 .exe 路径（微信/QQ 缩在托盘时二次拉起自身可 100% 安全弹出主窗）
        running_exe = _find_running_process_exe(keys)
        if running_exe:
            try:
                subprocess.Popen([running_exe], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
                return True, f"已唤起 {Path(running_exe).stem}"
            except Exception:
                pass

        # 3) 进程未启动时，依次搜 开始菜单/桌面快捷方式 -> 注册表 App Paths -> LocalAppData/Tencent
        shortcuts = _scan_shortcuts()
        for name_low, lnk_path in shortcuts.items():
            if any(k == name_low or pat.search(name_low) for k, pat in zip(keys, word_pats)):
                try:
                    os.startfile(str(lnk_path))
                    return True, f"正在启动 {lnk_path.stem}"
                except Exception as e:
                    return False, f"打开失败: {e}"

        exe_path = _find_exe_in_registry(keys) or _find_exe_in_local_programs(keys)
        if exe_path:
            try:
                subprocess.Popen([exe_path], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
                return True, f"正在启动 {Path(exe_path).stem}"
            except Exception as e:
                return False, f"启动失败: {e}"

        return False, f"未找到运行中的窗口或已安装程序: {app_name}"


# ============================================================================
# 网页设置页 / 离线 SenseVoice / UDP 发现 / HTTP 服务（与 Mac 端完全一致）
# ============================================================================
SETTINGS_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cardputer Vibe Remote (Windows) · 管理控制台</title>
<style>
  *{box-sizing:border-box}
  body{font-family:"Segoe UI",system-ui,sans-serif;background:#0b101b;color:#e2e8f0;margin:0;padding:24px 16px 40px;font-size:14px}
  .wrap{max-width:1120px;margin:0 auto;display:flex;flex-direction:column;gap:16px}
  .topbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding-bottom:14px;border-bottom:1px solid #1e293b}
  .brand{display:flex;align-items:center;gap:12px}
  .logo{width:38px;height:38px;border-radius:11px;background:#162033;border:1px solid #2a3a57;display:flex;align-items:center;justify-content:center;font-weight:800;color:#60a5fa;letter-spacing:.5px}
  h1{margin:0;font-size:18px;font-weight:700;color:#f8fafc}
  .badges{display:flex;flex-wrap:wrap;gap:6px;margin-top:5px}
  .badge{display:inline-flex;align-items:center;padding:2px 9px;border-radius:99px;font-size:12px;background:#17263f;color:#93c5fd;border:1px solid #243b61}
  .top-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  .save-btn{padding:9px 18px;border:0;border-radius:9px;background:#3b82f6;color:#fff;font-weight:600;font-size:14px;cursor:pointer;transition:.15s}
  .save-btn:hover{background:#2563eb}
  .save-btn.dirty{background:#f59e0b;color:#0b101b;box-shadow:0 0 0 3px rgba(245,158,11,.25)}
  #msg{font-size:13px;color:#34d399;min-height:18px}

  .card{background:#131b2c;border:1px solid #22304a;border-radius:14px;padding:16px}
  .card-hd{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}
  .card-title{font-size:15px;font-weight:600;color:#f1f5f9}
  .card-sub{font-size:12px;color:#94a3b8;margin-top:2px}
  .btn-ghost{padding:6px 12px;border-radius:8px;border:1px solid #2c3d5c;background:#0f172a;color:#cbd5e1;font-size:12px;cursor:pointer;transition:.15s}
  .btn-ghost:hover{border-color:#60a5fa;color:#fff}
  .btn-primary{padding:9px 14px;border:0;border-radius:8px;background:#3b82f6;color:#fff;font-weight:600;font-size:13px;cursor:pointer}
  .btn-primary:hover{background:#2563eb}
  .btn-danger{padding:8px 14px;border:1px solid #7f1d1d;border-radius:8px;background:#2a1215;color:#fca5a5;font-size:12px;cursor:pointer}
  .btn-danger:hover{background:#451a1f}
  .toggle-btn{padding:6px 14px;border-radius:99px;border:0;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap}
  .toggle-btn.on{background:#10b981;color:#fff}
  .toggle-btn.off{background:#2c3a52;color:#cbd5e1}
  .toggle-row{display:flex;justify-content:space-between;align-items:center;gap:12px}
  input,select{width:100%;padding:8px 10px;border-radius:8px;border:1px solid #334155;background:#0b1220;color:#f8fafc;font-size:13px;outline:none}
  input:focus,select:focus{border-color:#60a5fa}

  .asr-card{background:#102238;border:1px solid #2563eb;border-radius:14px;padding:16px}
  .bar-bg{height:8px;background:#0b1220;border-radius:99px;overflow:hidden;margin-top:10px;display:none}
  .bar-fg{height:100%;width:0%;background:#38bdf8;transition:width .25s}

  .stage{position:relative;display:flex;flex-direction:column;align-items:center;gap:34px;padding:6px 0 4px}
  .wire-svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;z-index:5;overflow:visible}
  .wire-path{fill:none;stroke:#2c3d5c;stroke-width:1.5;opacity:.65;transition:stroke .16s,stroke-width .16s,opacity .16s}
  .wire-path.dim{opacity:.18}
  .wire-path.act-app{stroke:#3b82f6;stroke-width:2.5;opacity:1;filter:drop-shadow(0 0 4px rgba(59,130,246,.7))}
  .wire-path.act-macro{stroke:#f59e0b;stroke-width:2.5;opacity:1;filter:drop-shadow(0 0 4px rgba(245,158,11,.7))}
  .wire-dot{fill:#64748b;opacity:.7;transition:fill .16s,opacity .16s}
  .wire-dot.dim{opacity:.18}
  .wire-dot.act-app{fill:#60a5fa;opacity:1}
  .wire-dot.act-macro{fill:#fbbf24;opacity:1}

  .groups-grid{width:100%;display:grid;grid-template-columns:1fr 1fr;gap:16px;position:relative;z-index:10}
  @media(max-width:920px){.groups-grid{grid-template-columns:1fr}}
  .group-lbl{display:flex;align-items:center;justify-content:space-between;font-size:12px;color:#94a3b8;margin-bottom:8px;padding:0 2px}
  .dot{display:inline-block;width:8px;height:8px;border-radius:99px;margin-right:6px}
  .cards-4{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
  @media(max-width:600px){.cards-4{grid-template-columns:repeat(2,minmax(0,1fr))}}

  .map-card{background:#0f172a;border:1px solid #263550;border-radius:11px;padding:9px;display:flex;flex-direction:column;gap:7px;cursor:pointer;transition:.15s;min-width:0}
  .map-card.g-app:hover,.map-card.g-app.active{border-color:#3b82f6;box-shadow:0 0 0 1px rgba(59,130,246,.45),0 6px 18px -6px rgba(59,130,246,.4);transform:translateY(-2px)}
  .map-card.g-macro:hover,.map-card.g-macro.active{border-color:#f59e0b;box-shadow:0 0 0 1px rgba(245,158,11,.45),0 6px 18px -6px rgba(245,158,11,.35);transform:translateY(-2px)}
  .mc-top{display:flex;align-items:center;justify-content:space-between;gap:4px}
  .mc-id{display:flex;align-items:center;gap:6px;min-width:0}
  .knum{width:20px;height:20px;border-radius:6px;font-size:12px;font-weight:700;display:flex;align-items:center;justify-content:center;flex-shrink:0}
  .knum.app{background:#3b82f6;color:#fff}
  .knum.macro{background:#f59e0b;color:#0b101b}
  .mc-name{font-size:12px;font-weight:600;color:#f1f5f9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .mc-test{padding:2px 6px;border-radius:5px;border:1px solid #334155;background:#1e293b;color:#cbd5e1;font-size:11px;cursor:pointer;flex-shrink:0}
  .mc-test:hover{border-color:#60a5fa;color:#fff}
  .mc-val{padding:5px 7px;border-radius:7px;background:#141e33;border:1px solid #1f2e47;font-size:12px;color:#cbd5e1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

  .shell-wrap{width:100%;display:flex;justify-content:center;overflow-x:auto;position:relative;z-index:10;padding-bottom:2px}
  .shell{width:760px;min-width:760px;border-radius:20px;border:2px solid #2b3b58;background:#162033;padding:14px;box-shadow:0 16px 36px rgba(0,0,0,.45);user-select:none}
  .shell-top{display:flex;align-items:stretch;gap:12px;margin-bottom:10px}
  .side-col{width:148px;display:flex;flex-direction:column;justify-content:space-between;gap:8px}
  .brand-box{flex:1;border-radius:10px;border:1px solid #283754;background:#0e1524;padding:8px 10px;display:flex;flex-direction:column;justify-content:space-between}
  .lcd{flex:1;min-width:0;height:132px;border-radius:11px;border:2px solid #2a3a58;background:#070a10;color:#f1f5f9;padding:10px 12px;display:flex;flex-direction:column;justify-content:space-between;overflow:hidden}
  .lcd-hd{display:flex;justify-content:space-between;align-items:center;font-size:12px;border-bottom:1px solid rgba(255,255,255,.1);padding-bottom:5px}
  .lcd-ft{display:flex;justify-content:space-between;font-size:11px;color:#94a3b8;border-top:1px solid rgba(255,255,255,.1);padding-top:4px;font-family:Consolas,monospace}
  .top-r-keys{display:grid;grid-template-columns:1fr 1fr;gap:6px}
  .lock-ind{height:44px;border-radius:7px;border:1px dashed #334155;background:#0e1524;display:flex;flex-direction:column;align-items:center;justify-content:center;opacity:.7;font-size:11px;color:#94a3b8}

  .matrix{display:flex;flex-direction:column;gap:6px}
  .mrow{display:grid;grid-template-columns:repeat(11,minmax(0,1fr));gap:6px}
  .cp-key{position:relative;height:48px;border-radius:7px;border:1px solid #2a3a57;background:#111929;display:flex;flex-direction:column;align-items:center;justify-content:space-between;padding:3px 2px 4px;transition:.14s}
  .cp-key.c-app{cursor:pointer;border-color:rgba(59,130,246,.6);background:rgba(59,130,246,.12)}
  .cp-key.c-macro{cursor:pointer;border-color:rgba(245,158,11,.6);background:rgba(245,158,11,.12)}
  .cp-key.c-app:hover,.cp-key.c-app.active{border-color:#60a5fa;background:rgba(59,130,246,.28);box-shadow:0 0 0 2px rgba(59,130,246,.35);transform:translateY(-1px) scale(1.04);z-index:20}
  .cp-key.c-macro:hover,.cp-key.c-macro.active{border-color:#fbbf24;background:rgba(245,158,11,.28);box-shadow:0 0 0 2px rgba(245,158,11,.35);transform:translateY(-1px) scale(1.04);z-index:20}
  .cp-key.sys{cursor:help;opacity:.82}
  .cp-key.sys:hover{opacity:1;border-color:#64748b;background:#1c2840}
  .cp-key.idle{opacity:.38}
  .pill{width:76%;height:10px;border-radius:99px;background:linear-gradient(180deg,#384152 0%,#151922 100%);border:1px solid rgba(255,255,255,.14);box-shadow:inset 0 1px 1px rgba(255,255,255,.16),0 1px 2px rgba(0,0,0,.45);flex-shrink:0}
  .cp-key.c-app.active .pill{background:linear-gradient(180deg,#60a5fa 0%,#1d4ed8 100%)}
  .cp-key.c-macro.active .pill{background:linear-gradient(180deg,#fbbf24 0%,#b45309 100%)}
  .mod-tag{width:100%;text-align:center;font-size:11px;font-weight:700;border-radius:4px;padding:1px 2px;line-height:1.25}
  .m-sym{background:#2563eb;color:#fff}.m-shift{background:#9333ea;color:#fff}.m-fn{background:#ea580c;color:#fff}.m-ctrl{background:#eab308;color:#111827}.m-alt{background:#10b981;color:#fff}.m-dark{background:#1e293b;color:#f1f5f9}
  .k-line{width:100%;display:flex;align-items:baseline;justify-content:space-between;padding:0 2px;line-height:1}
  .k-fn{font-size:10px;color:#fb923c;font-weight:600}.k-main{font-size:13px;font-weight:700;color:#f1f5f9}.k-sym{font-size:10px;color:#60a5fa;font-weight:600}
  .k-sys-wrap{display:flex;flex-direction:column;align-items:center;line-height:1.1;width:100%}
  .k-sys-tag{font-size:10px;color:#94a3b8;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

  .settings-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
  @media(max-width:860px){.settings-grid{grid-template-columns:1fr}}
  .col-stack{display:flex;flex-direction:column;gap:14px}

  .modal-bg{position:fixed;inset:0;background:rgba(5,9,16,.72);display:none;align-items:center;justify-content:center;z-index:100;padding:16px}
  .modal-bg.open{display:flex}
  .modal{width:100%;max-width:460px;background:#131b2c;border:1px solid #2b3d5c;border-radius:16px;padding:18px;box-shadow:0 24px 50px rgba(0,0,0,.6);display:flex;flex-direction:column;gap:14px}
  .tabs{display:grid;grid-template-columns:repeat(4,1fr);gap:4px;background:#0b1220;padding:4px;border-radius:10px;border:1px solid #24334d}
  .tab{padding:6px 4px;border:0;border-radius:7px;background:transparent;color:#94a3b8;font-size:12px;font-weight:600;cursor:pointer}
  .tab.active{background:#3b82f6;color:#fff}
  .preset-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;max-height:210px;overflow-y:auto}
  .p-item{padding:7px 9px;border-radius:8px;border:1px solid #263550;background:#0b1220;color:#e2e8f0;font-size:12px;text-align:left;cursor:pointer;display:flex;flex-direction:column;gap:2px}
  .p-item:hover,.p-item.sel{border-color:#3b82f6;background:#14233f}
  .chips{display:flex;flex-wrap:wrap;gap:6px}
  .chip{padding:5px 10px;border-radius:8px;border:1px solid #2c3d5c;background:#0b1220;color:#94a3b8;font-size:12px;cursor:pointer}
  .chip.on{border-color:#3b82f6;background:rgba(59,130,246,.2);color:#fff;font-weight:600}
</style>
</head>
<body>
<div class="wrap">

  <header class="topbar">
    <div class="brand">
      <div class="logo">VR</div>
      <div>
        <h1>Cardputer Vibe Remote · Windows 控制台</h1>
        <div class="badges">
          <span class="badge" id="asrStatus">本地离线ASR加载中...</span>
          <span class="badge" id="lanIp">局域网自动发现已开启</span>
        </div>
      </div>
    </div>
    <div class="top-actions">
      <div id="msg"></div>
      <button id="btnSaveTop" class="save-btn" type="button" onclick="save()">保存并同步到掌机</button>
    </div>
  </header>

  <div class="asr-card" id="asrInstallCard" style="display:none">
    <div style="font-size:15px;font-weight:600;color:#93c5fd;margin-bottom:4px">一键开启免费本地离线语音（0 API · 0 费用）</div>
    <div style="font-size:13px;color:#cbd5e1;margin-bottom:12px;line-height:1.5">首次使用无需注册任何 API Key，点击下方按钮自动安装离线识别引擎与 SenseVoice 模型（约 230MB），装完立即可用。</div>
    <button class="btn-primary" id="btnInstallAsr" onclick="installAsr()">一键安装本地离线语音（免费）</button>
    <div class="bar-bg" id="asrBarBg"><div class="bar-fg" id="asrBarFg"></div></div>
    <div id="asrLog" style="font-size:12px;color:#7dd3fc;margin-top:8px;min-height:16px"></div>
  </div>

  <section class="card">
    <div class="card-hd">
      <div>
        <div class="card-title">按键映射与快捷速查（开放顶部零冲突区 1 ~ 8）</div>
        <div class="card-sub">1~4 默认一键切应用/收纳，5~8 自由扩展快捷键/组合键/短语；下方字母区为内置系统功能，悬停可看说明</div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:#cbd5e1;cursor:pointer;padding:5px 10px;border-radius:8px;border:1px solid #2c3d5c;background:#0f172a">
          <input id="toggleSysLabels" type="checkbox" checked style="width:auto;margin:0">
          显示系统键功能标
        </label>
        <button class="btn-ghost" type="button" onclick="resetDefaultPresets()">恢复默认 1~8</button>
      </div>
    </div>

    <div class="stage" id="stage">
      <svg class="wire-svg" id="wireSvg"></svg>

      <div class="groups-grid">
        <div>
          <div class="group-lbl">
            <span><span class="dot" style="background:#3b82f6"></span>1 ~ 4 · 应用切换区（点击卡片或键帽编辑）</span>
            <span>支持再按收纳</span>
          </div>
          <div class="cards-4" id="appCards"></div>
        </div>
        <div>
          <div class="group-lbl">
            <span><span class="dot" style="background:#f59e0b"></span>5 ~ 8 · 扩展自定义区（内置动作 / 组合键 / 短语）</span>
            <span>单按即触发</span>
          </div>
          <div class="cards-4" id="macroCards"></div>
        </div>
      </div>

      <div class="shell-wrap">
        <div class="shell">
          <div class="shell-top">
            <div class="side-col">
              <div class="brand-box">
                <div style="display:flex;justify-content:space-between;font-size:11px;color:#64748b;font-weight:700"><span>M5</span><span>C154</span></div>
                <div>
                  <div style="font-size:10px;font-weight:700;letter-spacing:1px;color:#94a3b8">CARDPUTER</div>
                  <div style="font-size:18px;font-weight:900;color:#f8fafc;line-height:1">ZERO</div>
                </div>
              </div>
              <div class="cp-key sys" data-key="ESC" style="height:44px">
                <span class="mod-tag m-dark">ESC · 退出</span>
                <div class="pill"></div>
              </div>
            </div>

            <div class="lcd">
              <div class="lcd-hd">
                <span><b style="color:#fbbf24">VIBE</b> <span id="lcdBadge" style="color:#94a3b8;margin-left:6px">1~8 可自定义</span></span>
                <span style="font-family:Consolas,monospace;color:#34d399">● WIN</span>
              </div>
              <div style="margin:auto 0;padding:4px 0">
                <div id="lcdSub" style="font-size:11px;color:#94a3b8">悬停上方卡片或机身键帽查看详情</div>
                <div id="lcdTitle" style="font-size:15px;font-weight:700;color:#fff;margin-top:2px">点击 1~8 卡片自定义按键动作</div>
                <div id="lcdDesc" style="font-size:12px;color:#7dd3fc;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">底部字母区为内置快捷键速查（防冲突只读）</div>
              </div>
              <div class="lcd-ft">
                <span id="lcdProto">POST /action</span>
                <span>0 冲突分区</span>
              </div>
            </div>

            <div class="side-col" style="width:154px">
              <div class="brand-box">
                <div style="display:flex;justify-content:space-between;align-items:center">
                  <span style="display:inline-block;width:18px;height:12px;border-radius:3px;background:#ea580c"></span>
                  <span style="font-size:10px;font-weight:700;color:#fb923c;border:1px solid rgba(251,146,60,.5);padding:1px 6px;border-radius:99px">ON</span>
                </div>
                <div style="font-size:11px;font-weight:700;color:#94a3b8">POWER SWITCH</div>
                <div style="font-size:10px;color:#64748b;font-family:Consolas,monospace">USB-C2 5V CHG</div>
              </div>
              <div class="top-r-keys">
                <div class="lock-ind" title="LOCK 仅硬件丝印指示，无快捷键"><b>LOCK</b><span>纯丝印</span></div>
                <div class="cp-key sys" data-key="TAB" style="height:44px">
                  <span class="mod-tag m-dark">TAB</span>
                  <div class="pill"></div>
                </div>
              </div>
            </div>
          </div>

          <div class="matrix" id="kbMatrix"></div>
        </div>
      </div>
    </div>
  </section>

  <section class="settings-grid">
    <div class="col-stack">
      <div class="card" id="pairCard">
        <div class="toggle-row">
          <div>
            <div class="card-title">安全配对新掌机（6 位配对码）</div>
            <div class="card-sub">已配对的掌机可直接连接；添加新掌机时点击右侧生成一次性配对码</div>
          </div>
          <button id="btnPair" class="toggle-btn off" type="button" onclick="openPair()">开启配对</button>
        </div>
        <div id="pairCodeBox" style="display:none;margin-top:12px;padding:10px 14px;background:#0b1220;border:1px solid #38bdf8;border-radius:10px;text-align:center">
          <div style="font-size:12px;color:#94a3b8">请在掌机上输入此 6 位配对码（<span id="pairRemain">120</span>s 内有效）</div>
          <div id="pairCodeVal" style="font-size:28px;font-weight:700;letter-spacing:8px;color:#38bdf8;margin-top:4px">------</div>
        </div>
      </div>

      <div class="card">
        <div class="toggle-row" style="margin-bottom:14px">
          <div>
            <div class="card-title">开机自动后台启动</div>
            <div id="autoDesc" class="card-sub">开启后电脑开机即自动静默就绪，无需手动双击</div>
          </div>
          <button id="btnAuto" class="toggle-btn off" type="button" onclick="toggleAutostart()">已关闭</button>
        </div>
        <div style="padding-top:12px;border-top:1px solid #1e293b;display:flex;justify-content:space-between;align-items:center;gap:12px">
          <span style="font-size:12px;color:#94a3b8">需要彻底退出后台监听进程时可点击右侧按钮</span>
          <button class="btn-danger" type="button" onclick="shutdownSvc()">停止后台服务</button>
        </div>
      </div>
    </div>

    <div class="col-stack">
      <div class="card">
        <div class="toggle-row">
          <div>
            <div class="card-title">实时无线麦克风（可选进阶 · 电话 / AI 语音直通）</div>
            <div id="vmicDesc" class="card-sub">正在检测虚拟声卡…</div>
          </div>
          <button id="btnVmic" class="toggle-btn off" type="button" onclick="refreshVmic()">检测声卡</button>
        </div>
        <div id="vmicHelp" style="display:none;margin-top:10px;font-size:12px;color:#93c5fd;line-height:1.65">
          本功能需配合免费虚拟声卡 <b>VB-Cable</b>（不影响核心语音输入/飞鼠/键盘）：<br>
          ① 前往 <a href="https://vb-audio.com/Cable/" target="_blank" rel="noopener" style="color:#38bdf8;font-weight:600">VB-Cable 官方免费下载页 ↗</a>，下载解压后右键管理员运行 <b>VBCABLE_Setup_x64.exe</b><br>
          ② 装完点右侧「检测声卡」变绿后，在微信 / ChatGPT 中将麦克风选为 <b>CABLE Output</b>，掌机按 <b>V</b> 即可无线开麦。
        </div>
      </div>

      <div class="card">
        <div class="card-title" style="margin-bottom:4px">云端语音 API Key（选填）</div>
        <div class="card-sub" style="margin-bottom:10px">不填即可使用本机离线 SenseVoice；填写硅基流动 API Key 后可在掌机按 M 切云端</div>
        <input id="sfkey" type="password" placeholder="选填：硅基流动 API Key (SenseVoiceSmall)">
      </div>
    </div>
  </section>
</div>

<div class="modal-bg" id="editModal">
  <div class="modal">
    <div style="display:flex;justify-content:space-between;align-items:center">
      <div>
        <div id="mTitle" style="font-size:15px;font-weight:700;color:#fff">编辑按键</div>
        <div id="mSub" style="font-size:12px;color:#94a3b8;margin-top:2px">保存后点右上角「保存并同步到掌机」生效</div>
      </div>
      <button class="btn-ghost" type="button" onclick="closeModal()">✕</button>
    </div>

    <div class="tabs" id="mTabs">
      <button class="tab" data-t="switch" type="button">切应用</button>
      <button class="tab" data-t="key" type="button">内置动作</button>
      <button class="tab" data-t="combo" type="button">组合键</button>
      <button class="tab" data-t="text" type="button">发短语</button>
    </div>

    <div style="display:grid;grid-template-columns:86px 1fr;gap:8px;align-items:center">
      <span style="font-size:12px;color:#94a3b8">掌机短名称</span>
      <input id="mLabel" maxlength="10" placeholder="如：Cursor / 复制">
    </div>

    <div id="mBody" style="display:flex;flex-direction:column;gap:10px"></div>

    <div style="display:flex;justify-content:space-between;align-items:center;padding-top:10px;border-top:1px solid #1e293b">
      <button class="btn-ghost" type="button" onclick="testEditing()">立即测试</button>
      <div style="display:flex;gap:8px">
        <button class="btn-ghost" type="button" onclick="closeModal()">取消</button>
        <button class="btn-primary" type="button" onclick="applyModal()">确定</button>
      </div>
    </div>
  </div>
</div>

<script>
const CSRF_TOKEN = "__CSRF_TOKEN__";
const HOST_OS = "win";
let cfg = {};
let presets = [];
let installedApps = [];
let pairTimer = null;
let autoOn = false;
let activeKey = null;
let showSysLabels = true;
let editingIdx = -1;
let draft = null;

const SEMANTIC_KEYS = {
  copy:        { name: '复制',       win: 'Ctrl + C',        mac: 'Cmd + C' },
  paste:       { name: '粘贴',       win: 'Ctrl + V',        mac: 'Cmd + V' },
  select_all:  { name: '全选',       win: 'Ctrl + A',        mac: 'Cmd + A' },
  clear_input: { name: '清空输入框', win: 'Ctrl + A → Back', mac: 'Cmd + A → Del' },
  undo:        { name: '撤销',       win: 'Ctrl + Z',        mac: 'Cmd + Z' },
  redo:        { name: '重做',       win: 'Ctrl + Y',        mac: 'Cmd + Shift + Z' },
  focus_ai:    { name: '聚焦AI对话', win: 'Ctrl + L',        mac: 'Cmd + L' },
  ai_approve:  { name: 'AI同意审核', win: '智能点确认/Ctrl+↵', mac: '智能点确认/Cmd+↵' },
  ai_reject:   { name: 'AI拒绝审核', win: '智能点拒绝/Esc',  mac: '智能点拒绝/Esc' },
  interrupt:   { name: '终端中断',   win: 'Ctrl + C',        mac: 'Ctrl + C' },
  close_tab:   { name: '关闭标签',   win: 'Ctrl + W',        mac: 'Cmd + W' },
  new_tab:     { name: '新建标签',   win: 'Ctrl + T',        mac: 'Cmd + T' },
  cmd_tab:     { name: '切上个应用', win: 'Alt + Tab',       mac: 'Cmd + Tab' },
  desktop:     { name: '显示桌面',   win: 'Win + D',         mac: 'F11' }
};

const DEFAULT_8 = [
  { key: '1', label: 'Cursor', type: 'switch', app: 'Cursor' },
  { key: '2', label: 'VSCode', type: 'switch', app: 'Code' },
  { key: '3', label: '微信',   type: 'switch', app: 'WeChat' },
  { key: '4', label: 'Chrome', type: 'switch', app: 'chrome' },
  { key: '5', label: '复制',   type: 'key',    action: 'copy' },
  { key: '6', label: '粘贴',   type: 'key',    action: 'paste' },
  { key: '7', label: '聚焦AI', type: 'key',    action: 'focus_ai' },
  { key: '8', label: '继续改', type: 'text',   text: '继续，直接帮我改', auto_enter: true }
];

const SYSTEM_KEYS = {
  ESC:   { tag: '退出',   title: 'ESC · 取消 / 退出',      desc: '短按取消录音或退出子模式；长按 1 秒退出 App' },
  '9':   { tag: '5-8表',  title: '9 · 5~8 快捷键速查',     desc: '在掌机屏幕上弹出/关闭 5~8 自定义快捷键 2×2 速查浮层' },
  TAB:   { tag: '免提',   title: 'TAB · 免提语音开关',     desc: '点按免提说长句，再按 TAB / OK / 空格 发送' },
  DEL:   { tag: '删除',   title: 'DEL · 退格 / 取消录音',  desc: '录音中取消录音；空闲时发送 Backspace' },
  Q:     { tag: '扫码',   title: 'Q · 扫码配对模式',       desc: '打开掌机二维码供扫码配对或下载电脑端' },
  E:     { tag: '回车',   title: 'E · 切换自动回车发送',   desc: '在「识别后自动回车」与「手动 OK 确认」间切换' },
  R:     { tag: '清草稿', title: 'R · 清空掌机本地草稿',   desc: '仅清空掌机预览草稿，防误删电脑内容' },
  T:     { tag: '上个App',title: 'T · 切换上一个应用',     desc: '发送 cmd_tab → Windows 映射为 Alt + Tab' },
  Y:     { tag: '同意',   title: 'Y · AI 审核一键同意',    desc: '自动点击当前 AI 审核确认按钮（终端发 Enter，IDE 无按钮时兜底 Ctrl+Enter）' },
  U:     { tag: '撤销',   title: 'U · 撤销 (Ctrl+Z)',      desc: '快速撤回刚粘贴的语音文字' },
  A:     { tag: '静音',   title: 'A · 系统静音切换',       desc: '发送 VK_VOLUME_MUTE' },
  S:     { tag: '音-',    title: 'S · 音量减小',           desc: '发送 VK_VOLUME_DOWN' },
  D:     { tag: '音+',    title: 'D · 音量增大',           desc: '发送 VK_VOLUME_UP' },
  F:     { tag: '↑',      title: 'F · 方向 ↑',             desc: '发送 VK_UP' },
  G:     { tag: '飞鼠',   title: 'G · 空中飞鼠模式',       desc: '竖握陀螺仪飞鼠（J 左键 / U 右键 / YI 滚轮 / N 抬鼠 / B 归中）' },
  H:     { tag: '桌面',   title: 'H · 显示桌面 (Win+D)',   desc: '切换显示/隐藏桌面' },
  K:     { tag: '打字',   title: 'K · 键盘直通模式',       desc: '原生虚拟键码直通，完整支持中文输入法与 SYM 标点' },
  L:     { tag: '切设备', title: 'L · 多设备切换列表',     desc: '秒切局域网/Tailscale 下的 Windows 或 Mac' },
  OK:    { tag: '确认',   title: 'OK · 回车 / 结束录音',   desc: '发送 Enter，或在免提录音时结束并识别' },
  Z:     { tag: '←',      title: 'Z · 方向 ←',             desc: '发送 VK_LEFT' },
  X:     { tag: '↓',      title: 'X · 方向 ↓',             desc: '发送 VK_DOWN' },
  C:     { tag: '→',      title: 'C · 方向 →',             desc: '发送 VK_RIGHT' },
  V:     { tag: '实时麦', title: 'V · 实时麦克风流',       desc: '配合 VB-Cable 实时无线开麦' },
  N:     { tag: '拒绝',   title: 'N · AI 审核一键拒绝',    desc: '自动点击当前 AI 审核拒绝/取消按钮（兜底发送 Esc）' },
  M:     { tag: '切ASR',  title: 'M · 切换离线 / 云端语音',desc: '在本机 SenseVoice 与云端硅基流动 ASR 间切换' },
  SPACE: { tag: '对讲',   title: 'Space · 按住对讲说话',   desc: '按住说话、松手识别粘贴上屏' }
};

const MATRIX_ROWS = [
  [{id:'1',m:'1',f:'F1',s:'!'},{id:'2',m:'2',f:'F2',s:'@'},{id:'3',m:'3',f:'F3',s:'#'},{id:'4',m:'4',f:'F4',s:'$'},{id:'5',m:'5',f:'F5',s:'%'},{id:'6',m:'6',f:'F6',s:'^'},{id:'7',m:'7',f:'F7',s:'&'},{id:'8',m:'8',f:'F8',s:'*'},{id:'9',m:'9',f:'F9',s:'('},{id:'0',m:'0',f:'F10',s:')'},{id:'DEL',m:'⌫',f:'DEL',s:''}],
  [{id:'SYM',m:'sym',mc:'m-sym'},{id:'Q',m:'Q',f:'⏯',s:'~'},{id:'W',m:'W',f:'⏪',s:'`'},{id:'E',m:'E',f:'⏩',s:'_'},{id:'R',m:'R',f:'',s:'-'},{id:'T',m:'T',f:'',s:'+'},{id:'Y',m:'Y',f:'',s:'='},{id:'U',m:'U',f:'☀-',s:'['},{id:'I',m:'I',f:'☀+',s:']'},{id:'O',m:'O',f:'F11',s:'{'},{id:'P',m:'P',f:'F12',s:'}'}],
  [{id:'SHIFT',m:'shift',mc:'m-shift'},{id:'A',m:'A',f:'🔇',s:';'},{id:'S',m:'S',f:'🔉',s:':'},{id:'D',m:'D',f:'🔊',s:"'"},{id:'F',m:'F',f:'▲',s:''},{id:'G',m:'G',f:'',s:'"'},{id:'H',m:'H',f:'HELP',s:'<'},{id:'J',m:'J',f:'PRSC',s:'>'},{id:'K',m:'K',f:'HOME',s:'\\'},{id:'L',m:'L',f:'PGUP',s:'|'},{id:'OK',m:'OK',f:'↵',s:''}],
  [{id:'FN',m:'fn',mc:'m-fn'},{id:'CTRL',m:'ctrl',mc:'m-ctrl'},{id:'ALT',m:'alt',mc:'m-alt'},{id:'Z',m:'Z',f:'◀',s:''},{id:'X',m:'X',f:'▼',s:''},{id:'C',m:'C',f:'▶',s:''},{id:'V',m:'V',f:'',s:','},{id:'B',m:'B',f:'INS',s:'.'},{id:'N',m:'N',f:'END',s:'/'},{id:'M',m:'M',f:'PGDN',s:'?'},{id:'SPACE',m:'␣',f:'',s:''}]
];

function localPost(url, data) {
  return fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Local-CSRF': CSRF_TOKEN},
    body: JSON.stringify(data || {})
  });
}
function formatCombo(mods, keyChar, os) {
  const safeMods = Array.isArray(mods) ? mods : [];
  const mp = (m) => {
    if (m === 'primary') return os === 'mac' ? 'Cmd' : 'Ctrl';
    if (m === 'ctrl') return 'Ctrl';
    if (m === 'alt') return os === 'mac' ? 'Option' : 'Alt';
    if (m === 'shift') return 'Shift';
    if (m === 'meta') return os === 'mac' ? 'Cmd' : 'Win';
    return m;
  };
  const arr = safeMods.map(mp);
  if (keyChar) arr.push(String(keyChar).toUpperCase());
  return arr.join(' + ') || '未设置';
}
function describePreset(p) {
  const t = p.type || 'switch';
  if (t === 'switch') return { detail: p.app || '未选应用', proto: JSON.stringify({type:'switch', app: p.app || ''}) };
  if (t === 'key') {
    const m = SEMANTIC_KEYS[p.action];
    return { detail: m ? `${m.name} (${m[HOST_OS]})` : (p.action || ''), proto: JSON.stringify({type:'key', key: p.action || ''}) };
  }
  if (t === 'combo') {
    const mods = Array.isArray(p.mods) ? p.mods : [];
    const s = formatCombo(mods, p.key_char, HOST_OS);
    return { detail: s, proto: JSON.stringify({type:'combo', mods, key_char: p.key_char || ''}) };
  }
  return { detail: p.text ? `“${p.text}”` : '未填短语', proto: JSON.stringify({type:'text', text: p.text || '', auto_enter: p.auto_enter !== false}) };
}
function markDirty(on) {
  const b = document.getElementById('btnSaveTop');
  b.classList.toggle('dirty', !!on);
  b.textContent = on ? '保存修改并同步到掌机 *' : '保存并同步到掌机';
}
function escapeHtml(s) {
  return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function buildKeyboard() {
  const box = document.getElementById('kbMatrix');
  box.innerHTML = '';
  MATRIX_ROWS.forEach(row => {
    const r = document.createElement('div');
    r.className = 'mrow';
    row.forEach(k => {
      const idx = ['1','2','3','4','5','6','7','8'].indexOf(k.id);
      const sys = SYSTEM_KEYS[k.id];
      const el = document.createElement('div');
      let cls = 'cp-key ';
      if (idx >= 0 && idx < 4) cls += 'c-app';
      else if (idx >= 4) cls += 'c-macro';
      else if (sys) cls += 'sys';
      else cls += 'idle';
      el.className = cls;
      el.dataset.key = k.id;
      if (k.mc) {
        el.innerHTML = `<span class="mod-tag ${k.mc}">${k.m}</span><div class="pill"></div>`;
      } else if (sys && showSysLabels) {
        el.innerHTML = `<div class="k-sys-wrap"><span class="k-main" style="font-size:12px">${k.m}</span><span class="k-sys-tag">${sys.tag}</span></div><div class="pill"></div>`;
      } else {
        el.innerHTML = `<div class="k-line"><span class="k-fn">${k.f || ''}</span><span class="k-main">${k.m}</span><span class="k-sym">${k.s || ''}</span></div><div class="pill"></div>`;
      }
      r.appendChild(el);
    });
    box.appendChild(r);
  });
  document.querySelectorAll('.cp-key').forEach(el => {
    const kid = el.dataset.key;
    el.addEventListener('mouseenter', () => { activeKey = kid; syncVisual(); });
    el.addEventListener('mouseleave', () => { activeKey = null; syncVisual(); });
    const idx = ['1','2','3','4','5','6','7','8'].indexOf(kid);
    if (idx >= 0) el.addEventListener('click', () => openModal(idx));
  });
}
function renderCards() {
  const appBox = document.getElementById('appCards');
  const macBox = document.getElementById('macroCards');
  appBox.innerHTML = '';
  macBox.innerHTML = '';
  presets.forEach((p, i) => {
    const isApp = i < 4;
    const info = describePreset(p);
    const card = document.createElement('div');
    card.className = `map-card ${isApp ? 'g-app' : 'g-macro'}`;
    card.dataset.cardKey = String(i + 1);
    card.innerHTML = `
      <div class="mc-top">
        <div class="mc-id">
          <span class="knum ${isApp ? 'app' : 'macro'}">${i + 1}</span>
          <span class="mc-name">${escapeHtml(p.label || ('键' + (i + 1)))}</span>
        </div>
        <button class="mc-test" type="button">测试</button>
      </div>
      <div class="mc-val" title="${escapeHtml(info.detail)}">${escapeHtml(info.detail)}</div>
    `;
    card.addEventListener('mouseenter', () => { activeKey = String(i + 1); syncVisual(); });
    card.addEventListener('mouseleave', () => { activeKey = null; syncVisual(); });
    card.addEventListener('click', () => openModal(i));
    card.querySelector('.mc-test').addEventListener('click', (e) => {
      e.stopPropagation();
      testPresetObj(p, e.currentTarget);
    });
    (isApp ? appBox : macBox).appendChild(card);
  });
  requestAnimationFrame(drawWires);
}
function drawWires() {
  const stage = document.getElementById('stage');
  const svg = document.getElementById('wireSvg');
  if (!stage || !svg) return;
  const sr = stage.getBoundingClientRect();
  svg.innerHTML = '';
  for (let i = 1; i <= 8; i++) {
    const k = String(i);
    const cEl = document.querySelector(`[data-card-key="${k}"]`);
    const kEl = document.querySelector(`.cp-key[data-key="${k}"]`);
    if (!cEl || !kEl) continue;
    const cr = cEl.getBoundingClientRect();
    const kr = kEl.getBoundingClientRect();
    const x1 = cr.left + cr.width / 2 - sr.left;
    const y1 = cr.bottom - sr.top;
    const x2 = kr.left + kr.width / 2 - sr.left;
    const y2 = kr.top - sr.top;
    const cy1 = y1 + (y2 - y1) * 0.45;
    const cy2 = y1 + (y2 - y1) * 0.55;
    const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    g.dataset.wk = k;
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${x1.toFixed(1)} ${cy1.toFixed(1)}, ${x2.toFixed(1)} ${cy2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`);
    path.setAttribute('class', 'wire-path');
    const d1 = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
    d1.setAttribute('cx', x1.toFixed(1)); d1.setAttribute('cy', y1.toFixed(1)); d1.setAttribute('r', '3'); d1.setAttribute('class', 'wire-dot');
    const d2 = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
    d2.setAttribute('cx', x2.toFixed(1)); d2.setAttribute('cy', y2.toFixed(1)); d2.setAttribute('r', '3.5'); d2.setAttribute('class', 'wire-dot');
    g.append(path, d1, d2);
    svg.appendChild(g);
  }
  syncVisual();
}
function syncVisual() {
  const idx = ['1','2','3','4','5','6','7','8'].indexOf(activeKey);
  const isCustom = idx >= 0;
  const sys = activeKey ? SYSTEM_KEYS[activeKey] : null;
  document.querySelectorAll('.cp-key').forEach(el => el.classList.toggle('active', isCustom && el.dataset.key === activeKey));
  document.querySelectorAll('.map-card').forEach(el => el.classList.toggle('active', isCustom && el.dataset.cardKey === activeKey));
  const svg = document.getElementById('wireSvg');
  document.querySelectorAll('[data-wk]').forEach(g => {
    const k = g.dataset.wk;
    const m = isCustom && k === activeKey;
    const actCls = Number(k) <= 4 ? 'act-app' : 'act-macro';
    g.querySelector('.wire-path').setAttribute('class', `wire-path ${m ? actCls : (isCustom ? 'dim' : '')}`);
    g.querySelectorAll('.wire-dot').forEach(d => {
      d.setAttribute('class', `wire-dot ${m ? actCls : (isCustom ? 'dim' : '')}`);
      d.setAttribute('r', m ? '4.5' : '3');
    });
    if (m) svg.appendChild(g);
  });
  const badge = document.getElementById('lcdBadge');
  const sub = document.getElementById('lcdSub');
  const title = document.getElementById('lcdTitle');
  const desc = document.getElementById('lcdDesc');
  const proto = document.getElementById('lcdProto');
  if (isCustom && presets[idx]) {
    const p = presets[idx];
    const info = describePreset(p);
    badge.textContent = `自定义键 [${activeKey}]`;
    sub.textContent = '点击卡片或键帽修改 · 点「测试」立即验证';
    title.textContent = `${p.label} → ${info.detail}`;
    desc.textContent = info.proto;
    proto.textContent = `type: "${p.type || 'switch'}"`;
  } else if (sys) {
    badge.textContent = '系统保留 · 只读';
    sub.textContent = '内置快捷键（防冲突，不开放覆盖）';
    title.textContent = sys.title;
    desc.textContent = sys.desc;
    proto.textContent = '内置系统逻辑';
  } else {
    badge.textContent = '1~8 可自定义';
    sub.textContent = '悬停上方卡片或机身键帽查看详情';
    title.textContent = '点击 1~8 卡片自定义按键动作';
    desc.textContent = '底部字母区为内置快捷键速查（防冲突只读）';
    proto.textContent = 'POST /action';
  }
}

function openModal(idx) {
  editingIdx = idx;
  draft = JSON.parse(JSON.stringify(presets[idx]));
  if (!draft.type) draft.type = 'switch';
  document.getElementById('mTitle').textContent = `编辑按键 [ ${idx + 1} ]`;
  document.getElementById('mLabel').value = draft.label || '';
  renderModalBody();
  document.getElementById('editModal').classList.add('open');
}
function closeModal() {
  document.getElementById('editModal').classList.remove('open');
  editingIdx = -1;
  draft = null;
}
function renderModalBody() {
  document.querySelectorAll('#mTabs .tab').forEach(b => b.classList.toggle('active', b.dataset.t === draft.type));
  const body = document.getElementById('mBody');
  body.innerHTML = '';
  if (draft.type === 'switch') {
    const list = installedApps.includes(draft.app) ? installedApps : (draft.app ? [draft.app, ...installedApps] : installedApps);
    body.innerHTML = `
      <div>
        <div style="font-size:12px;color:#94a3b8;margin-bottom:6px">选择本机已扫描应用，或直接输入进程名 / 窗口关键词</div>
        <select id="mAppSel" style="margin-bottom:8px"></select>
        <input id="mAppInp" value="${escapeHtml(draft.app || '')}" placeholder="也可手动输入进程名，如 chrome / Code / WeChat">
      </div>
    `;
    const sel = document.getElementById('mAppSel');
    const inp = document.getElementById('mAppInp');
    list.forEach(a => {
      const opt = document.createElement('option');
      opt.value = a; opt.textContent = a;
      if (a === draft.app) opt.selected = true;
      sel.appendChild(opt);
    });
    if (!draft.app && list.length) { draft.app = list[0]; inp.value = list[0]; }
    sel.addEventListener('change', () => {
      draft.app = sel.value; inp.value = sel.value;
      document.getElementById('mLabel').value = sel.value.slice(0, 6);
    });
    inp.addEventListener('input', () => {
      draft.app = inp.value;
      const hit = list.find(a => a.toLowerCase() === inp.value.trim().toLowerCase());
      if (hit) sel.value = hit;
    });
  } else if (draft.type === 'key') {
    if (!draft.action) draft.action = 'copy';
    body.innerHTML = `<div style="font-size:12px;color:#94a3b8">选择跨平台语义动作（Windows / macOS 自动适配键码）：</div><div class="preset-grid" id="mSemGrid"></div>`;
    const g = document.getElementById('mSemGrid');
    Object.entries(SEMANTIC_KEYS).forEach(([k, m]) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'p-item' + (draft.action === k ? ' sel' : '');
      btn.innerHTML = `<b>${m.name}</b><span style="color:#94a3b8;font-family:Consolas,monospace">${m[HOST_OS]}</span>`;
      btn.addEventListener('click', () => {
        draft.action = k;
        document.getElementById('mLabel').value = m.name.slice(0, 5);
        renderModalBody();
      });
      g.appendChild(btn);
    });
  } else if (draft.type === 'combo') {
    if (!Array.isArray(draft.mods)) draft.mods = ['primary'];
    if (!draft.key_char) draft.key_char = 'C';
    body.innerHTML = `
      <div style="font-size:12px;color:#94a3b8">勾选修饰键 + 主按键（推荐用「主修饰」实现双端通用）：</div>
      <div class="chips" id="mChips"></div>
      <div style="display:grid;grid-template-columns:86px 1fr;gap:8px;align-items:center">
        <span style="font-size:12px;color:#94a3b8">主按键</span>
        <input id="mComboKey" value="${escapeHtml(draft.key_char)}" maxlength="10" placeholder="如 C / V / Tab / F5" style="text-transform:uppercase;font-family:Consolas,monospace">
      </div>
      <div id="mComboPrev" style="font-size:12px;color:#93c5fd;background:#0b1220;border:1px solid #24334d;padding:7px 10px;border-radius:8px;font-family:Consolas,monospace"></div>
    `;
    const modsMeta = [
      {id:'primary', txt:'主修饰 (Win:Ctrl / Mac:Cmd)'},
      {id:'ctrl', txt:'Ctrl'},
      {id:'alt', txt:'Alt'},
      {id:'shift', txt:'Shift'},
      {id:'meta', txt:'Win'}
    ];
    const chips = document.getElementById('mChips');
    const prev = document.getElementById('mComboPrev');
    const updPrev = () => {
      prev.textContent = `Win: ${formatCombo(draft.mods, draft.key_char, 'win')}  |  Mac: ${formatCombo(draft.mods, draft.key_char, 'mac')}`;
    };
    modsMeta.forEach(m => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'chip' + (draft.mods.includes(m.id) ? ' on' : '');
      b.textContent = m.txt;
      b.addEventListener('click', () => {
        if (draft.mods.includes(m.id)) draft.mods = draft.mods.filter(x => x !== m.id);
        else draft.mods.push(m.id);
        renderModalBody();
      });
      chips.appendChild(b);
    });
    const kInp = document.getElementById('mComboKey');
    kInp.placeholder = '点击此处直接按键盘组合键（如 Ctrl+Shift+P）';
    kInp.addEventListener('keydown', (e) => {
      if (['Control','Meta','Alt','Shift'].includes(e.key)) return;
      e.preventDefault();
      const mapSpecial = {
        'Enter':'ENTER', 'Tab':'TAB', ' ':'SPACE', 'Backspace':'BACKSPACE',
        'Escape':'ESC', 'ArrowUp':'UP', 'ArrowDown':'DOWN', 'ArrowLeft':'LEFT', 'ArrowRight':'RIGHT'
      };
      let norm = mapSpecial[e.key] || (/^F([1-9]|1[0-2])$/i.test(e.key) ? e.key.toUpperCase() : (e.key.length === 1 ? e.key.toUpperCase() : ''));
      if (norm) {
        if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) {
          const recMods = [];
          if (e.ctrlKey) recMods.push('primary');
          if (e.altKey) recMods.push('alt');
          if (e.shiftKey) recMods.push('shift');
          if (e.metaKey) recMods.push('meta');
          draft.mods = recMods;
        }
        draft.key_char = norm;
        renderModalBody();
      }
    });
    kInp.addEventListener('input', () => { draft.key_char = kInp.value.trim(); updPrev(); });
    updPrev();
  } else {
    body.innerHTML = `
      <div>
        <div style="font-size:12px;color:#94a3b8;margin-bottom:6px">一键粘贴发送的常用短语（适合高频 AI 指令）</div>
        <input id="mTextInp" value="${escapeHtml(draft.text || '')}" placeholder="如：继续，直接帮我改">
      </div>
      <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:#cbd5e1;cursor:pointer">
        <input id="mAutoEnter" type="checkbox" ${draft.auto_enter !== false ? 'checked' : ''} style="width:auto;margin:0">
        粘贴后自动回车发送（auto_enter）
      </label>
    `;
    document.getElementById('mTextInp').addEventListener('input', e => { draft.text = e.target.value; });
    document.getElementById('mAutoEnter').addEventListener('change', e => { draft.auto_enter = e.target.checked; });
  }
}
document.querySelectorAll('#mTabs .tab').forEach(b => {
  b.addEventListener('click', () => {
    if (!draft) return;
    draft.type = b.dataset.t;
    renderModalBody();
  });
});
function applyModal() {
  if (editingIdx < 0 || !draft) return;
  const k = String(editingIdx + 1);
  const lbl = document.getElementById('mLabel').value.trim() || ('键' + k);
  const t = draft.type || 'switch';
  let clean = { key: k, label: lbl, type: t };
  if (t === 'switch') clean.app = (draft.app || '').trim();
  else if (t === 'key') clean.action = draft.action || 'copy';
  else if (t === 'combo') { clean.mods = Array.isArray(draft.mods) ? draft.mods : []; clean.key_char = (draft.key_char || '').trim(); }
  else { clean.text = (draft.text || '').trim(); clean.auto_enter = draft.auto_enter !== false; }
  presets[editingIdx] = clean;
  closeModal();
  renderCards();
  markDirty(true);
}
async function testPresetObj(p, btnEl) {
  if (btnEl) { btnEl.blur(); btnEl.disabled = true; }
  const payload = { type: p.type || 'switch' };
  if (payload.type === 'switch') payload.app = p.app || '';
  else if (payload.type === 'key') payload.key = p.action || '';
  else if (payload.type === 'combo') { payload.mods = Array.isArray(p.mods) ? p.mods : []; payload.key_char = p.key_char || ''; }
  else { payload.text = p.text || ''; payload.auto_enter = false; }
  try {
    const r = await localPost('/local/test_action', payload);
    const d = await r.json();
    const info = describePreset(p);
    if (d.ok) {
      document.getElementById('msg').textContent = payload.type === 'switch'
        ? ('测试成功：已切换到 ' + info.detail)
        : (payload.type === 'text'
            ? ('已复制到剪贴板测试：' + info.detail + '（测试模式不自动回车，防重复触发）')
            : (d.message && d.message !== 'ok'
                ? ('测试成功：' + d.message)
                : ('已发送：' + info.detail + '（需在目标窗口/输入框触发可见效果）')));
      if (btnEl) {
        if (btnEl._t) clearTimeout(btnEl._t);
        btnEl.textContent = '已发✓';
        btnEl.style.borderColor = '#10b981';
        btnEl.style.color = '#6ee7b7';
        btnEl._t = setTimeout(() => { btnEl.textContent = '测试'; btnEl.style.borderColor = ''; btnEl.style.color = ''; }, 1200);
      }
    } else {
      document.getElementById('msg').textContent = '测试失败: ' + (d.error || '');
    }
  } catch (e) {
    document.getElementById('msg').textContent = '测试请求失败';
  } finally {
    if (btnEl) btnEl.disabled = false;
  }
}
function testEditing() {
  if (!draft) return;
  draft.label = document.getElementById('mLabel').value.trim() || draft.label;
  testPresetObj(draft);
}
function resetDefaultPresets() {
  presets = JSON.parse(JSON.stringify(DEFAULT_8));
  renderCards();
  markDirty(true);
}

function updatePairUI(p) {
  const box = document.getElementById('pairCodeBox');
  const btn = document.getElementById('btnPair');
  if (pairTimer) { clearInterval(pairTimer); pairTimer = null; }
  if (p && p.open && p.code) {
    box.style.display = 'block';
    document.getElementById('pairCodeVal').textContent = p.code;
    let rem = Math.max(0, Math.floor(p.remaining || 0));
    document.getElementById('pairRemain').textContent = rem;
    btn.className = 'toggle-btn on'; btn.textContent = '刷新配对码';
    pairTimer = setInterval(() => {
      rem -= 1;
      if (rem <= 0) {
        clearInterval(pairTimer); pairTimer = null;
        box.style.display = 'none'; btn.className = 'toggle-btn off'; btn.textContent = '开启配对';
      } else {
        document.getElementById('pairRemain').textContent = rem;
      }
    }, 1000);
  } else {
    box.style.display = 'none'; btn.className = 'toggle-btn off'; btn.textContent = '开启配对';
  }
}
async function openPair() {
  const r = await localPost('/local/pair_open', {});
  const d = await r.json();
  if (d.ok) updatePairUI(d.pairing);
  else document.getElementById('msg').textContent = '开启配对失败: ' + (d.error || '');
}
function updateVmicUI(ready, name) {
  const desc = document.getElementById('vmicDesc');
  const help = document.getElementById('vmicHelp');
  const btn = document.getElementById('btnVmic');
  if (ready) {
    desc.textContent = '已就绪 (' + (name || 'CABLE Input') + ') · 掌机按 V 即可实时开麦（通话软件选 CABLE Output）';
    desc.style.color = '#6ee7b7'; help.style.display = 'none';
    btn.className = 'toggle-btn on'; btn.textContent = '已就绪';
  } else {
    desc.textContent = '未检测到 VB-Cable 虚拟声卡（可选功能，按需安装）';
    desc.style.color = '#fbbf24'; help.style.display = 'block';
    btn.className = 'toggle-btn off'; btn.textContent = '检测声卡';
  }
}
async function refreshVmic() {
  const btn = document.getElementById('btnVmic');
  btn.textContent = '检测中…';
  try {
    const r = await fetch('/local/vmic_refresh');
    const d = await r.json();
    updateVmicUI(d.virtual_mic_ready, d.virtual_mic_name);
  } catch (e) { btn.textContent = '检测声卡'; }
}
function updateAutoUI(on) {
  autoOn = !!on;
  const b = document.getElementById('btnAuto');
  b.className = 'toggle-btn ' + (autoOn ? 'on' : 'off');
  b.textContent = autoOn ? '已开启' : '已关闭';
}
async function toggleAutostart() {
  const r = await localPost('/local/autostart', {enabled: !autoOn});
  const d = await r.json();
  if (d.ok) { updateAutoUI(d.autostart); document.getElementById('msg').textContent = d.message; }
  else document.getElementById('msg').textContent = '设置失败: ' + d.error;
}
function updateAsrUI(ready, st) {
  const badge = document.getElementById('asrStatus');
  const card = document.getElementById('asrInstallCard');
  const btn = document.getElementById('btnInstallAsr');
  const barBg = document.getElementById('asrBarBg');
  const barFg = document.getElementById('asrBarFg');
  const log = document.getElementById('asrLog');
  if (ready) { badge.textContent = '本地离线ASR就绪 (0 API)'; card.style.display = 'none'; return; }
  badge.textContent = st.running ? ('安装中 ' + (st.progress || 0) + '%') : '未安装本地离线语音';
  card.style.display = 'block';
  if (st.running) {
    btn.disabled = true; btn.textContent = '正在自动安装，请稍候…';
    barBg.style.display = 'block'; barFg.style.width = (st.progress || 5) + '%';
    log.textContent = st.message || '准备中…';
    setTimeout(pollAsr, 1000);
  } else {
    btn.disabled = false;
    btn.textContent = st.error ? '重试一键安装本地离线语音' : '一键安装本地离线语音（免费）';
    if (st.error) { barBg.style.display = 'none'; log.textContent = '安装提示：' + st.error; }
  }
}
async function pollAsr() {
  try {
    const r = await fetch('/local/asr_status');
    const d = await r.json();
    updateAsrUI(d.local_asr_ready, d.asr_install || {});
  } catch (e) {}
}
async function installAsr() {
  const r = await localPost('/local/install_asr', {});
  const d = await r.json();
  updateAsrUI(d.local_asr_ready, d.asr_install || {running:true, progress:5, message:'正在启动安装…'});
}
async function load() {
  const r = await fetch('/local/config');
  cfg = await r.json();
  installedApps = cfg.installed_apps || [];
  updateAsrUI(cfg.local_asr_ready, cfg.asr_install || {});
  updateVmicUI(cfg.virtual_mic_ready, cfg.virtual_mic_name);
  document.getElementById('lanIp').textContent = '局域网: ' + (cfg.lan_ip || '未知') + ':' + cfg.port;
  updatePairUI(cfg.pairing || {});
  const raw = Array.isArray(cfg.presets) ? cfg.presets : [];
  presets = DEFAULT_8.map((def, i) => {
    const cur = raw[i];
    if (!cur) return JSON.parse(JSON.stringify(def));
    return Object.assign({ type: 'switch' }, cur, { key: String(i + 1) });
  });
  buildKeyboard();
  renderCards();
  markDirty(false);
  const sf = document.getElementById('sfkey');
  sf.value = '';
  sf.placeholder = cfg.has_cloud_asr ? ('已配置: ' + (cfg.siliconflow_api_key_masked || '****') + '（留空保持不变）') : '选填：硅基流动 API Key (SenseVoiceSmall)';
  updateAutoUI(!!cfg.autostart);
}
async function save() {
  const body = { presets };
  const sfVal = document.getElementById('sfkey').value.trim();
  if (sfVal) body.siliconflow_api_key = sfVal;
  const r = await localPost('/local/config', body);
  const d = await r.json();
  document.getElementById('msg').textContent = d.ok ? '已保存！掌机 3 秒内自动同步。' : ('保存失败: ' + d.error);
  if (d.ok) { markDirty(false); if (sfVal) load(); }
}
async function shutdownSvc() {
  if (!confirm('确定要停止 Cardputer Vibe Remote 后台服务吗？')) return;
  try { await localPost('/local/shutdown', {}); } catch (e) {}
  document.getElementById('msg').textContent = '后台服务已停止，可关闭此页面。';
}
document.getElementById('toggleSysLabels').addEventListener('change', (e) => {
  showSysLabels = e.target.checked;
  buildKeyboard();
  requestAnimationFrame(drawWires);
});
window.addEventListener('resize', () => requestAnimationFrame(drawWires));
load();
</script>
</body>
</html>
"""


class LocalASR:
    def __init__(self):
        self.recognizer = None
        self.lock = threading.Lock()
        self.ready = False
        self.install_state = {"running": False, "progress": 0, "message": "", "error": ""}

    def load_async(self):
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        model_file = MODEL_DIR / "model.int8.onnx"
        tokens_file = MODEL_DIR / "tokens.txt"
        if not model_file.exists() or not tokens_file.exists():
            print("[ASR] 未找到本地 SenseVoice 模型，可在网页设置页一键安装", flush=True)
            return False
        for _sp in (
            BASE_DIR / ".venv" / "Lib" / "site-packages",
            BASE_DIR / ".pyembed" / "Lib" / "site-packages",
        ):
            if _sp.exists() and str(_sp) not in sys.path:
                sys.path.insert(0, str(_sp))
        try:
            import importlib
            importlib.invalidate_caches()
            import sherpa_onnx
            t0 = time.monotonic()
            self.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model_file),
                tokens=str(tokens_file),
                num_threads=4,
                use_itn=True,
                debug=False,
            )
            self.ready = True
            print(f"[ASR] 本地 SenseVoice 加载完成 ({time.monotonic()-t0:.2f}s)", flush=True)
            return True
        except Exception as e:
            print(f"[ASR] 本地引擎加载失败: {e}", flush=True)
            return False

    def start_install(self):
        if self.ready or self.install_state["running"]:
            return
        self.install_state = {"running": True, "progress": 5, "message": "正在准备离线语音环境…", "error": ""}
        threading.Thread(target=self._install_worker, daemon=True).start()

    def _set_st(self, prog: int, msg: str, err: str = "", running: bool = True):
        self.install_state = {"running": running, "progress": prog, "message": msg, "error": err}

    def _download_with_progress(self, urls: list, dest: Path, p_start: int, p_end: int, label: str, expected_sha256: str = "", min_bytes: int = 1024 * 1024):
        last_err = None
        part = dest.with_suffix(dest.suffix + ".part")
        for u in urls:
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "CardputerVibeRemote/1.0"})
                h = hashlib.sha256()
                with urllib.request.urlopen(req, timeout=30) as resp:
                    total = int(resp.headers.get("Content-Length", "0") or "0")
                    got = 0
                    with open(part, "wb") as f:
                        while True:
                            chunk = resp.read(262144)
                            if not chunk:
                                break
                            f.write(chunk)
                            h.update(chunk)
                            got += len(chunk)
                            if total > 0:
                                pct = p_start + int((p_end - p_start) * min(1.0, got / total))
                                self._set_st(pct, f"{label} ({got/1048576:.1f}/{total/1048576:.1f} MB)")
                if total > 0 and got != total:
                    raise RuntimeError(f"下载不完整 ({got}/{total} bytes)")
                if got < min_bytes:
                    raise RuntimeError(f"文件体积异常 ({got} bytes)")
                if expected_sha256 and h.hexdigest().lower() != expected_sha256.lower():
                    raise RuntimeError("SHA256 校验失败，已丢弃文件")
                os.replace(part, dest)
                return
            except Exception as e:
                last_err = e
                if part.exists():
                    try:
                        part.unlink()
                    except Exception:
                        pass
        raise RuntimeError(f"下载失败: {last_err}")

    def _ensure_embed_pip(self, py_exe: str):
        # 便携版 Python 需开启 _pth 中的 import site 才能加载 pip / sherpa_onnx
        py_dir = Path(py_exe).parent
        for pth in py_dir.glob("python*._pth"):
            txt = pth.read_text(encoding="utf-8", errors="ignore")
            if "#import site" in txt:
                pth.write_text(txt.replace("#import site", "import site"), encoding="utf-8")
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        chk = subprocess.run([py_exe, "-m", "pip", "--version"], capture_output=True, creationflags=cf)
        if chk.returncode == 0:
            return
        self._set_st(12, "正在初始化便携版 pip 工具…")
        gp = BASE_DIR / "get-pip.py"
        for u in (
            "https://mirrors.aliyun.com/pypi/get-pip.py",
            "https://bootstrap.pypa.io/get-pip.py",
        ):
            try:
                urllib.request.urlretrieve(u, str(gp))
                break
            except Exception:
                pass
        if not gp.exists():
            raise RuntimeError("无法下载 get-pip.py，请检查网络")
        try:
            r = subprocess.run(
                [py_exe, str(gp), "-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "--no-warn-script-location"],
                capture_output=True, text=True, creationflags=cf, timeout=180,
            )
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout)[-200:])
        finally:
            if gp.exists():
                gp.unlink()

    def _install_worker(self):
        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            # 1) 定位可用的 console python.exe 来装 sherpa-onnx
            py_exe = sys.executable
            if py_exe.lower().endswith("pythonw.exe"):
                cand = str(Path(py_exe).with_name("python.exe"))
                if os.path.exists(cand):
                    py_exe = cand

            need_pkg = False
            try:
                import sherpa_onnx  # noqa: F401
            except Exception:
                need_pkg = True

            if need_pkg:
                self._ensure_embed_pip(py_exe)
                self._set_st(20, "正在安装离线语音引擎 sherpa-onnx（清华源）…")
                r = subprocess.run(
                    [py_exe, "-m", "pip", "install", "-i", "https://pypi.tuna.tsinghua.edu.cn/simple",
                     "--no-warn-script-location", "sherpa-onnx==2.0.4"],
                    capture_output=True, text=True, creationflags=cf, timeout=300,
                )
                if r.returncode != 0:
                    self._set_st(24, "清华源失败，正在尝试官方 PyPI…")
                    r = subprocess.run(
                        [py_exe, "-m", "pip", "install", "--no-warn-script-location", "sherpa-onnx==2.0.4"],
                        capture_output=True, text=True, creationflags=cf, timeout=300,
                    )
                if r.returncode != 0:
                    raise RuntimeError("安装 sherpa-onnx 失败: " + (r.stderr or r.stdout)[-180:])

            # 2) 下载 SenseVoice 离线量化模型（优先单文件直下仅 228MB，校验 SHA256，失败自动回退官方压缩包）
            model_file = MODEL_DIR / "model.int8.onnx"
            tokens_file = MODEL_DIR / "tokens.txt"
            if not model_file.exists() or not tokens_file.exists():
                MODEL_DIR.mkdir(parents=True, exist_ok=True)
                hf_base = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main"
                single_ok = False
                try:
                    self._set_st(28, "正在下载并校验词表 tokens.txt…")
                    self._download_with_progress(
                        [f"https://hf-mirror.com/{hf_base}/tokens.txt", f"https://huggingface.co/{hf_base}/tokens.txt"],
                        tokens_file, 28, 30, "正在下载词表",
                        expected_sha256=TOKENS_SHA256, min_bytes=10000,
                    )
                    if tokens_file.exists():
                        self._set_st(30, "正在直连下载并校验 SenseVoice 量化模型 (228MB)…")
                        self._download_with_progress(
                            [f"https://hf-mirror.com/{hf_base}/model.int8.onnx", f"https://huggingface.co/{hf_base}/model.int8.onnx"],
                            model_file, 30, 92, "正在下载 SenseVoice 离线模型",
                            expected_sha256=MODEL_SHA256, min_bytes=100 * 1048576,
                        )
                        single_ok = model_file.exists() and model_file.stat().st_size > 100 * 1048576
                except Exception:
                    single_ok = False

                if not single_ok:
                    archive = BASE_DIR / "sense-voice.tar.bz2"
                    urls = [
                        "https://ghfast.top/https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2",
                        "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2",
                    ]
                    self._set_st(30, "正在通过备用源下载 SenseVoice 模型包…")
                    self._download_with_progress(urls, archive, 30, 88, "正在下载 SenseVoice 模型包")
                    self._set_st(90, "正在解压并校验 228MB 量化模型…")
                    expected = {"model.int8.onnx": MODEL_SHA256, "tokens.txt": TOKENS_SHA256}
                    with tarfile.open(archive, "r:bz2") as tf:
                        for m in tf.getmembers():
                            bn = Path(m.name).name
                            if bn in expected:
                                src = tf.extractfile(m)
                                if src:
                                    raw = src.read()
                                    if hashlib.sha256(raw).hexdigest().lower() != expected[bn]:
                                        raise RuntimeError(f"{bn} SHA256 校验失败")
                                    part = (MODEL_DIR / bn).with_suffix(".part")
                                    part.write_bytes(raw)
                                    os.replace(part, MODEL_DIR / bn)
                    try:
                        archive.unlink()
                    except Exception:
                        pass

            # 3) 热加载进内存，无需重启
            self._set_st(95, "正在加载本地离线模型到内存…")
            if self._load():
                self._set_st(100, "安装完成！本地离线 ASR 已就绪", "", running=False)
            else:
                self._set_st(0, "", "模型已下载但加载失败，请双击 start_win.bat 重启一次即可生效", running=False)
        except Exception as e:
            self._set_st(0, "", str(e)[:180], running=False)

    def transcribe(self, samples_float: list, sample_rate: int = 16000) -> str:
        if not self.ready or self.recognizer is None:
            raise RuntimeError("请先在电脑网页点一键安装离线语音")
        with self.lock:
            stream = self.recognizer.create_stream()
            stream.accept_waveform(sample_rate, samples_float)
            self.recognizer.decode_stream(stream)
            return stream.result.text.strip()


LOCAL_ASR = LocalASR()


_TUN_BENCH_NET = ipaddress.ip_network("198.18.0.0/15")


def _is_real_lan_ipv4(ip_str: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(ip_str)
        return ip.is_private and not ip.is_loopback and not ip.is_link_local and ip not in _TUN_BENCH_NET
    except Exception:
        return False


def get_lan_ip() -> str:
    fallback = "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        s.close()
        if _is_real_lan_ipv4(ip):
            return ip
        fallback = ip
    except Exception:
        pass
    # 代理 TUN 模式下默认路由常返回 198.18.0.1，回退本机真实局域网 IPv4
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            cand = info[4][0]
            if _is_real_lan_ipv4(cand):
                return cand
    except Exception:
        pass
    return fallback


_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def is_allowed_lan_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
        if ip.is_loopback or ip.is_private or ip.is_link_local:
            return True
        if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
            return True
        return False
    except Exception:
        return False


class PairingManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.code = ""
        self.expires_at = 0.0
        self.fail_count = 0

    def open_window(self, ttl: float = 120.0) -> dict:
        with self.lock:
            self.code = f"{secrets.randbelow(1000000):06d}"
            self.expires_at = time.monotonic() + ttl
            self.fail_count = 0
            return self._status_unlocked()

    def is_open(self) -> bool:
        with self.lock:
            return bool(self.code) and time.monotonic() < self.expires_at

    def status(self) -> dict:
        with self.lock:
            return self._status_unlocked()

    def _status_unlocked(self) -> dict:
        rem = self.expires_at - time.monotonic()
        if not self.code or rem <= 0:
            self.code = ""
            return {"open": False, "code": "", "remaining": 0}
        return {"open": True, "code": self.code, "remaining": int(rem)}

    def verify(self, code: str) -> tuple:
        with self.lock:
            if not self.code or time.monotonic() >= self.expires_at:
                self.code = ""
                return False, "电脑未开启配对窗口，请在设置页点击「开启配对」"
            if hmac.compare_digest(str(code).strip(), self.code):
                self.code = ""
                self.expires_at = 0.0
                self.fail_count = 0
                return True, "ok"
            self.fail_count += 1
            if self.fail_count >= 5:
                self.code = ""
                self.expires_at = 0.0
                return False, "错误次数过多，配对码已失效，请在电脑端重新开启"
            return False, "配对码错误"


PAIRING = PairingManager()


def _verify_udp_hmac(token: str, payload_no_sig: str, sig_hex: str) -> bool:
    expected = hmac.new(token.encode("utf-8"), payload_no_sig.encode("utf-8"), hashlib.sha256).hexdigest()[:12]
    return hmac.compare_digest(expected, sig_hex)


class WinVirtualMicPlayer:
    """Windows 原生零依赖 winmm.dll waveOut 实时无线麦播放引擎（精确输出到 VB-Cable CABLE Input，0 啸叫）。"""
    def __init__(self):
        self.lock = threading.Lock()
        self.device_id = -1
        self.device_name = ""
        self.ready = False
        self._hwo = ctypes.c_void_p(0)
        self._active = False
        self._last_feed = 0.0
        self._pcm_q = queue.Queue(maxsize=24)
        self._worker = None
        self._winmm = None
        try:
            self._winmm = ctypes.WinDLL("winmm", use_last_error=True)
            self._setup_winmm_types()
        except Exception:
            pass
        self.detect()

    def _setup_winmm_types(self):
        w = self._winmm
        w.waveOutGetNumDevs.restype = wintypes.UINT
        w.waveOutGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.c_void_p, wintypes.UINT]
        w.waveOutGetDevCapsW.restype = wintypes.UINT
        w.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.UINT, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
        w.waveOutOpen.restype = wintypes.UINT
        w.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
        w.waveOutPrepareHeader.restype = wintypes.UINT
        w.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
        w.waveOutUnprepareHeader.restype = wintypes.UINT
        w.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
        w.waveOutWrite.restype = wintypes.UINT
        w.waveOutReset.argtypes = [ctypes.c_void_p]
        w.waveOutReset.restype = wintypes.UINT
        w.waveOutClose.argtypes = [ctypes.c_void_p]
        w.waveOutClose.restype = wintypes.UINT

    def detect(self) -> bool:
        if not self._winmm:
            self.ready = False
            return False
        try:
            class _WAVEOUTCAPSW(ctypes.Structure):
                _fields_ = [
                    ("wMid", wintypes.WORD),
                    ("wPid", wintypes.WORD),
                    ("vDriverVersion", wintypes.UINT),
                    ("szPname", wintypes.WCHAR * 32),
                    ("dwFormats", wintypes.DWORD),
                    ("wChannels", wintypes.WORD),
                    ("wReserved1", wintypes.WORD),
                    ("dwSupport", wintypes.DWORD),
                ]
            n = self._winmm.waveOutGetNumDevs()
            for i in range(n):
                caps = _WAVEOUTCAPSW()
                if self._winmm.waveOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                    name = caps.szPname.strip()
                    nl = name.lower()
                    if any(k in nl for k in ("cable input", "vb-audio", "virtual cable", "voicemeeter")):
                        self.device_id = i
                        self.device_name = name
                        self.ready = True
                        return True
        except Exception as e:
            _LOG.warning("[VirtualMic] detect error: %s", e)
        self.device_id = -1
        self.device_name = ""
        self.ready = False
        return False

    def _start_locked(self) -> bool:
        if self._active:
            return True
        # 等待旧会话线程彻底退出回收句柄，绝不允许两代会话共享或互相关闭句柄（P0-07）
        old_worker = self._worker
        if old_worker and old_worker.is_alive():
            old_worker.join(timeout=0.6)
            if old_worker.is_alive():
                return False
        if (not self.ready or self.device_id < 0) and not self.detect():
            return False
        dev_id = self.device_id
        if dev_id < 0:
            return False
        try:
            class _WAVEFORMATEX(ctypes.Structure):
                _fields_ = [
                    ("wFormatTag", wintypes.WORD),
                    ("nChannels", wintypes.WORD),
                    ("nSamplesPerSec", wintypes.DWORD),
                    ("nAvgBytesPerSec", wintypes.DWORD),
                    ("nBlockAlign", wintypes.WORD),
                    ("wBitsPerSample", wintypes.WORD),
                    ("cbSize", wintypes.WORD),
                ]
            fmt = _WAVEFORMATEX(1, 1, 16000, 32000, 2, 16, 0)
            hwo = ctypes.c_void_p(0)
            if self._winmm.waveOutOpen(ctypes.byref(hwo), dev_id, ctypes.byref(fmt), 0, 0, 0) != 0 or not hwo.value:
                return False
            stop_ev = threading.Event()
            pcm_q = queue.Queue(maxsize=24)
            self._stop_ev = stop_ev
            self._pcm_q = pcm_q
            self._active = True
            self._worker = threading.Thread(target=self._play_loop, args=(hwo, stop_ev, pcm_q), daemon=True)
            self._worker.start()
            _LOG.info("[VirtualMic] 已启动实时无线麦 -> %s", self.device_name)
            return True
        except Exception as e:
            _LOG.warning("[VirtualMic] start error: %s", e)
            self._active = False
            return False

    def _play_loop(self, hwo, stop_ev: threading.Event, pcm_q: queue.Queue):
        """每代会话独占局部句柄 hwo、缓冲槽、队列与停止事件；绝不覆写仍在播放中的 WAVEHDR（P0-07）。"""
        class _WAVEHDR(ctypes.Structure):
            _fields_ = [
                ("lpData", ctypes.c_char_p),
                ("dwBufferLength", wintypes.DWORD),
                ("dwBytesRecorded", wintypes.DWORD),
                ("dwUser", ctypes.c_size_t),
                ("dwFlags", wintypes.DWORD),
                ("dwLoops", wintypes.DWORD),
                ("lpNext", ctypes.c_void_p),
                ("reserved", ctypes.c_size_t),
            ]
        slots = []
        try:
            for _ in range(4):
                buf = ctypes.create_string_buffer(640)
                hdr = _WAVEHDR(ctypes.cast(buf, ctypes.c_char_p), 640, 0, 0, 0, 0, None, 0)
                if self._winmm.waveOutPrepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
                    return
                slots.append((buf, hdr))
            idx = 0
            while not stop_ev.is_set():
                try:
                    chunk = pcm_q.get(timeout=0.08)
                except queue.Empty:
                    continue
                # 仅寻找驱动已确认归还 (WHDR_INQUEUE=0x10 为 0) 的槽位；全忙时宁可丢帧绝不覆写在播内存！
                chosen = None
                for step in range(len(slots)):
                    cand = (idx + step) % len(slots)
                    if (slots[cand][1].dwFlags & 0x10) == 0:
                        chosen = cand
                        break
                if chosen is None:
                    continue
                buf, hdr = slots[chosen]
                n = min(len(chunk), 640)
                ctypes.memmove(buf, chunk, n)
                hdr.dwBufferLength = n
                if self._winmm.waveOutWrite(hwo, ctypes.byref(hdr), ctypes.sizeof(hdr)) == 0:
                    idx = (chosen + 1) % len(slots)
        finally:
            try:
                self._winmm.waveOutReset(hwo)
                # 最多等待 150ms 让驱动归还所有槽位后再 unprepare
                t_end = time.monotonic() + 0.15
                while any((hdr.dwFlags & 0x10) for _, hdr in slots) and time.monotonic() < t_end:
                    time.sleep(0.005)
                for _, hdr in slots:
                    if (hdr.dwFlags & 0x10) == 0:
                        self._winmm.waveOutUnprepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(hdr))
                self._winmm.waveOutClose(hwo)
            except Exception:
                pass
            if getattr(self, "_stop_ev", None) is stop_ev:
                self._active = False

    def feed(self, pcm_bytes: bytes):
        if not pcm_bytes:
            return
        self._last_feed = time.monotonic()
        if not self._active:
            with self.lock:
                if not self._start_locked():
                    return
        q = self._pcm_q
        try:
            q.put_nowait(pcm_bytes)
        except queue.Full:
            try:
                q.get_nowait()
                q.put_nowait(pcm_bytes)
            except Exception:
                pass

    def check_idle(self):
        if self._active and (time.monotonic() - self._last_feed) > 2.0:
            with self.lock:
                if self._active and (time.monotonic() - self._last_feed) > 2.0:
                    self._active = False
                    ev = getattr(self, "_stop_ev", None)
                    if ev is not None:
                        ev.set()
                    _LOG.info("[VirtualMic] 无线麦空闲已自动休眠")


VIRTUAL_MIC = WinVirtualMicPlayer()


def start_udp_discovery(cfg: dict):
    def watchdog():
        while True:
            time.sleep(0.5)
            VIRTUAL_MIC.check_idle()
            if (_MOUSE_LEFT_DOWN or _MOUSE_RIGHT_DOWN) and (time.monotonic() - _LAST_MOUSE_PKT_AT) > 2.0:
                if _MOUSE_LEFT_DOWN:
                    mouse_button("left", False)
                if _MOUSE_RIGHT_DOWN:
                    mouse_button("right", False)

    def loop():
        global _LAST_MOUSE_PKT_AT
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except Exception:
                pass
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            try:
                sock.ioctl(socket.SIO_UDP_CONNRESET, False)
            except Exception:
                pass
        sock.bind(("", DISCOVERY_PORT))
        _LOG.info("[Discovery] UDP 自动发现、飞鼠与实时无线麦监听端口 %d", DISCOVERY_PORT)
        last_seq = 0
        last_vau_seq = -1
        while True:
            try:
                data, addr = sock.recvfrom(2048)
                if not is_allowed_lan_ip(addr[0]):
                    continue
                if data[:4] == b"VAU2" and len(data) == 656:
                    tok_b = (cfg.get("token") or "").encode("utf-8")
                    if tok_b:
                        hdr = data[:8]
                        tag = data[8:16]
                        pcm = data[16:]
                        expected = hmac.new(tok_b, hdr + pcm, hashlib.sha256).digest()[:8]
                        if hmac.compare_digest(tag, expected):
                            vseq = int.from_bytes(data[4:8], "big")
                            if last_vau_seq < 0 or vseq > last_vau_seq or (last_vau_seq - vseq) > 1000:
                                last_vau_seq = vseq
                                VIRTUAL_MIC.feed(pcm)
                    continue
                if data.strip() == b"VIBE_REMOTE_DISCOVER":
                    resp = json.dumps({
                        "host": socket.gethostname(),
                        "os": "win",
                        "ip": get_lan_ip(),
                        "port": int(cfg.get("port", 18790)),
                        "host_id": cfg["host_id"],
                        "proto": 2,
                        "pairing_open": PAIRING.is_open(),
                    }, ensure_ascii=False).encode("utf-8")
                    sock.sendto(resp, addr)
                elif data.startswith((b"M:", b"B:", b"W:", b"C:")):
                    raw_s = data.decode("utf-8", "ignore").strip()
                    parts = raw_s.split(":")
                    if len(parts) < 3:
                        continue
                    sig = parts[-1]
                    payload_no_sig = ":".join(parts[:-1])
                    if not _verify_udp_hmac(cfg["token"], payload_no_sig, sig):
                        continue
                    seq = int(parts[1])
                    if seq <= last_seq:
                        continue
                    last_seq = seq
                    _LAST_MOUSE_PKT_AT = time.monotonic()
                    if parts[0] == "M" and len(parts) == 5:
                        move_mouse_rel(float(parts[2]), float(parts[3]))
                    elif parts[0] == "B" and len(parts) == 5:
                        mouse_button(parts[2], parts[3] == "1")
                    elif parts[0] == "W" and len(parts) == 4:
                        mouse_scroll(int(parts[2]))
                    elif parts[0] == "C" and len(parts) == 3:
                        center_mouse()
            except OSError:
                time.sleep(0.02)
            except Exception:
                continue

    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()


def load_config() -> dict:
    cfg = None
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                cfg = None
        except Exception as e:
            _LOG.warning("[Config] 配置文件损坏，已备份并重置: %s", e)
            try:
                os.replace(CONFIG_PATH, CONFIG_PATH.with_suffix(".json.bak"))
            except Exception:
                pass
            cfg = None
    if cfg is None:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    else:
        for k, v in DEFAULT_CONFIG.items():
            cfg.setdefault(k, json.loads(json.dumps(v)) if isinstance(v, (dict, list)) else v)
    cur_p = cfg.get("presets")
    if not isinstance(cur_p, list) or not cur_p:
        cfg["presets"] = json.loads(json.dumps(DEFAULT_CONFIG["presets"]))
    elif len(cur_p) < 8:
        upgraded = []
        for i, item in enumerate(cur_p):
            if isinstance(item, dict):
                it = dict(item)
                it.setdefault("type", "switch")
                it["key"] = str(i + 1)
                upgraded.append(it)
        for j in range(len(upgraded), 8):
            upgraded.append(json.loads(json.dumps(DEFAULT_CONFIG["presets"][j])))
        cfg["presets"] = upgraded
    if not cfg.get("token"):
        cfg["token"] = secrets.token_hex(16)
    if not cfg.get("host_id"):
        cfg["host_id"] = secrets.token_hex(8)
    save_config(cfg)
    return cfg


def save_config(cfg: dict):
    with CFG_LOCK:
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)


def extract_mono_samples(wav_bytes: bytes):
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            nch = w.getnchannels()
            sr = w.getframerate()
            sw = w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if sw != 2 or not raw:
            return None, 16000
        samples = array.array("h")
        samples.frombytes(raw)
        if nch == 2:
            ch0 = samples[0::2]
            ch1 = samples[1::2]
            p0 = max((abs(x) for x in ch0[::16]), default=0)
            p1 = max((abs(x) for x in ch1[::16]), default=0)
            mono = ch1 if p1 > p0 else ch0
        else:
            mono = samples
        head_trim = int(sr * 0.035)
        tail_trim = int(sr * 0.03)
        if len(mono) > head_trim + tail_trim + int(sr * 0.25):
            mono = mono[head_trim:len(mono) - tail_trim]
        peak = max((abs(x) for x in mono[::8]), default=0)
        if peak < 45:
            return None, sr
        if peak < 16000:
            gain = min(6.0, 22000.0 / max(peak, 1))
            mono = array.array("h", (max(-32768, min(32767, int(x * gain))) for x in mono))
        return mono, sr
    except Exception:
        return None, 16000


def transcribe_cloud_siliconflow(mono: array.array, sr: int, api_key: str) -> tuple:
    if not api_key:
        return False, "未配置云端 API Key，请按 M 切回本地ASR"
    wav_buf = io.BytesIO()
    with wave.open(wav_buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sr)
        out.writeframes(mono.tobytes())
    boundary = "----VibeRemote" + uuid.uuid4().hex
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="model"\r\n\r\n'
        f"FunAudioLLM/SenseVoiceSmall\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode("utf-8") + wav_buf.getvalue() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        "https://api.siliconflow.cn/v1/audio/transcriptions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=22) as r:
            data = json.loads(r.read().decode("utf-8"))
        if "text" in data:
            return True, data["text"].strip()
        return False, data.get("message", "云端识别失败")
    except Exception as e:
        return False, str(e)


KEY_ACTION_MAP = {
    "return": (VK_RETURN, 0),
    "delete": (VK_BACK, 0),
    "escape": (VK_ESCAPE, 0),
    "up": (VK_UP, 0),
    "down": (VK_DOWN, 0),
    "left": (VK_LEFT, 0),
    "right": (VK_RIGHT, 0),
    "tab": (VK_TAB, 0),
    "cmd_tab": (VK_TAB, VK_MENU),     # Alt + Tab
    "undo": (ord("Z"), VK_CONTROL),   # Ctrl + Z
    "redo": (ord("Y"), VK_CONTROL),   # Ctrl + Y
    "desktop": (ord("D"), VK_LWIN),   # Win + D
    "copy": (ord("C"), VK_CONTROL),   # Ctrl + C
    "paste": (ord("V"), VK_CONTROL),  # Ctrl + V
    "select_all": (ord("A"), VK_CONTROL),  # Ctrl + A
    "focus_ai": (ord("L"), VK_CONTROL),    # Ctrl + L
    "interrupt": (ord("C"), VK_CONTROL),   # Ctrl + C
    "close_tab": (ord("W"), VK_CONTROL),   # Ctrl + W
    "new_tab": (ord("T"), VK_CONTROL),     # Ctrl + T
    "vol_up": (VK_VOLUME_UP, 0),
    "vol_down": (VK_VOLUME_DOWN, 0),
    "vol_mute": (VK_VOLUME_MUTE, 0),
}

ALLOWED_SEMANTIC_KEYS = set(KEY_ACTION_MAP.keys()) | {"clear_input", "ai_approve", "ai_reject"}
ALLOWED_COMBO_MODS = {"primary", "ctrl", "alt", "shift", "meta"}

_WIN_TERMINAL_APPS = {
    "windowsterminal", "wt", "cmd", "powershell", "pwsh",
    "wezterm-gui", "alacritty", "mintty", "conhost", "tabby", "hyper",
}

_WIN_UIA_REVIEW_PS = r"""
$Mode = $env:VIBE_REVIEW_MODE
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinFg {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT lpPoint);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X; public int Y; }
}
"@
[void][WinFg]::SetProcessDPIAware()
function Click-UiaEl($el) {
  if ($null -eq $el) { return $false }
  $pat = $null
  if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
    $pat.Invoke()
    return $true
  }
  $rect = $el.Current.BoundingRectangle
  if ($rect.Width -gt 2 -and $rect.Height -gt 2 -and -not [double]::IsInfinity($rect.X)) {
    $cx = [int]($rect.X + $rect.Width / 2.0)
    $cy = [int]($rect.Y + $rect.Height / 2.0)
    $old = New-Object WinFg+POINT
    [void][WinFg]::GetCursorPos([ref]$old)
    [void][WinFg]::SetCursorPos($cx, $cy)
    Start-Sleep -Milliseconds 25
    [WinFg]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 20
    [WinFg]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 25
    [void][WinFg]::SetCursorPos($old.X, $old.Y)
    return $true
  }
  return $false
}

$hwnd = [WinFg]::GetForegroundWindow()
if ($hwnd -eq [IntPtr]::Zero) { exit 0 }
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if ($null -eq $root) { exit 0 }
$wname = [string]$root.Current.Name
if ($wname -like '*Cardputer Vibe Remote*') { exit 0 }

# 若当前焦点在 IDE 内置终端（VS Code / Cursor / Antigravity），直接返回 __TERMINAL__
$foc = [System.Windows.Automation.AutomationElement]::FocusedElement
if ($null -ne $foc) {
  $fn = ([string]$foc.Current.Name + ' ' + [string]$foc.Current.HelpText).ToLower()
  if ($fn -match 'terminal|xterm|终端') {
    Write-Output '__TERMINAL__'
    exit 0
  }
}

$deny = @('always','auto','forever','never',"don't ask",'do not ask','remember','delete','remove','trash','overwrite','reset','close','quit','exit','settings','preferences','install','update','running','loading','processing','pending','waiting','始终','总是','永久','自动','不再询问','记住','覆盖','重置','删除','移除','关闭','退出','设置','运行中','正在','加载中','等待')
$tiersApprove = @(
  @{ s=100; w=@('submit','提交','allow once','allow this','allow this command','allow for this chat','approve once','yes, proceed','allow','approve','proceed','run command','run','是，仅允许本次','允许一次','允许本次','仅允许','仅此一次','允许此命令','允许运行','允许','同意','批准','运行命令','运行','执行') },
  @{ s=85;  w=@('accept all','accept changes','accept','keep all','keep','apply','confirm','全部接受','接受','保留','应用','确认') },
  @{ s=70;  w=@('continue','yes','ok','继续','确定') }
)
$tiersReject = @(
  @{ s=100; w=@('reject all','reject','deny','decline','disallow',"don't allow",'do not allow','全部拒绝','拒绝此命令','拒绝','不允许','不同意') },
  @{ s=95;  w=@('skip','跳过') },
  @{ s=85;  w=@('discard','cancel','no','放弃','取消','否') }
)
$tiers = if ($Mode -eq 'approve') { $tiersApprove } else { $tiersReject }

$cond = New-Object System.Windows.Automation.PropertyCondition(
  [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
  [System.Windows.Automation.ControlType]::Button
)
$btns = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
$bestEl = $null
$bestScore = 0
$bestLabel = ''
$disabledSubmitEl = $null
$disabledSubmitLabel = ''
$recOptionEl = $null

for ($i = $btns.Count - 1; $i -ge 0; $i--) {
  $el = $btns[$i]
  if ($el.Current.IsOffscreen) { continue }
  $raw = [string]$el.Current.Name
  if ([string]::IsNullOrWhiteSpace($raw)) { continue }
  $lowRaw = $raw.ToLower()
  if ($Mode -eq 'approve' -and $null -eq $recOptionEl -and ($lowRaw.Contains('recommended') -or $raw.Contains('推荐'))) {
    if ($el.Current.IsEnabled) { $recOptionEl = $el }
  }
  $norm = $raw -replace '^\s*(?:[\(\[]?\d+[\)\]\.、:\-\s]+)', ''
  $norm = $norm -replace '[\(\[（【][^)\]）】]{1,20}[\)\]）】]|[⌘⌥⌃⇧⏎↩↵⌅]+|\b(?:cmd|ctrl|alt|opt|shift|enter|return|esc)\b', ' '
  $norm = ($norm -replace '\s+', ' ').Trim().ToLower()
  if ([string]::IsNullOrWhiteSpace($norm) -or $norm.Length -gt 36) { continue }
  $blocked = $false
  foreach ($b in $deny) { if ($norm.Contains($b)) { $blocked = $true; break } }
  if ($blocked) { continue }

  $sc = 0
  foreach ($t in $tiers) {
    foreach ($w in $t.w) {
      if ($norm -eq $w) { $sc = $t.s + 10; break }
      if (($w -match '^[a-z0-9 ,''\-]+$') -and $norm.StartsWith($w + ' ')) { $sc = $t.s; break }
    }
    if ($sc -gt 0) { break }
  }
  if ($sc -gt 0) {
    if (-not $el.Current.IsEnabled) {
      if ($Mode -eq 'approve' -and ($norm -eq 'submit' -or $norm -eq '提交') -and $null -eq $disabledSubmitEl) {
        $disabledSubmitEl = $el
        $disabledSubmitLabel = ($raw -replace '\s+', ' ').Trim()
      }
      continue
    }
    if ($sc -gt $bestScore) {
      $bestScore = $sc
      $bestEl = $el
      $bestLabel = ($raw -replace '\s+', ' ').Trim()
      if ($bestScore -ge 110) { break }
    }
  }
}

# 多选题弹窗场景：若「提交」按钮因未选选项处于禁用态，先自动点选 (Recommended)/推荐 项，再点提交
if ($null -eq $bestEl -and $null -ne $disabledSubmitEl) {
  if ($null -eq $recOptionEl) {
    $allCond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::IsOffscreenProperty, $false
    )
    $allEls = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $allCond)
    for ($j = $allEls.Count - 1; $j -ge 0; $j--) {
      $ae = $allEls[$j]
      $an = [string]$ae.Current.Name
      if ([string]::IsNullOrWhiteSpace($an)) { continue }
      $al = $an.ToLower()
      if ($al.Contains('(recommended)') -or $an.Contains('推荐')) {
        $recOptionEl = $ae
        break
      }
    }
  }
  if ($null -ne $recOptionEl) {
    [void](Click-UiaEl $recOptionEl)
    Start-Sleep -Milliseconds 140
    if (Click-UiaEl $disabledSubmitEl) {
      $short = if ($disabledSubmitLabel.Length -gt 14) { $disabledSubmitLabel.Substring(0, 14) } else { $disabledSubmitLabel }
      Write-Output ('__CLICKED__:推荐+' + $short)
      exit 0
    }
  }
}

if ($null -ne $bestEl) {
  if (Click-UiaEl $bestEl) {
    $short = if ($bestLabel.Length -gt 16) { $bestLabel.Substring(0, 16) } else { $bestLabel }
    Write-Output ('__CLICKED__:' + $short)
  }
}
"""


def _win_uia_click_review_button(approve: bool) -> tuple:
    """零依赖调用 Windows 原生 UIAutomationClient 查找并点击前台窗口中的 AI 审核按钮（隐藏窗口运行，限时 3.5s）。"""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        env = dict(os.environ)
        env["VIBE_REVIEW_MODE"] = "approve" if approve else "reject"
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", _WIN_UIA_REVIEW_PS],
            capture_output=True, text=True, timeout=3.5, creationflags=flags, env=env,
        )
        out = (proc.stdout or "").strip()
        if out == "__TERMINAL__":
            return "terminal", ""
        if out.startswith("__CLICKED__:"):
            return "clicked", out.split(":", 1)[1].strip()
    except Exception:
        pass
    return "none", ""


_REVIEW_LOCK = threading.Lock()


def ai_review_action(approve: bool) -> tuple:
    """Windows 端一键同意 / 拒绝 AI 审核：
    - 独立终端 / IDE 内置终端：发 Enter / Esc；
    - IDE / 桌面 AI（Antigravity / Cursor / VS Code / Windsurf / Claude 等）：优先原生 UIA 点击审核按钮，未命中兜底 Ctrl+Enter / Esc。
    """
    if not _REVIEW_LOCK.acquire(blocking=False):
        return True, "审核处理中..."
    try:
        front = (get_frontmost_app() or "").strip().lower()
        if front.endswith(".exe"):
            front = front[:-4]
        if front in _WIN_TERMINAL_APPS:
            if approve:
                ok, msg = send_vk(VK_RETURN)
                return (True, "终端确认 (Enter)") if ok else (False, msg)
            ok, msg = send_vk(VK_ESCAPE)
            return (True, "终端取消 (Esc)") if ok else (False, msg)

        status, label = _win_uia_click_review_button(approve)
        if status == "terminal":
            if approve:
                ok, msg = send_vk(VK_RETURN)
                return (True, "终端确认 (Enter)") if ok else (False, msg)
            ok, msg = send_vk(VK_ESCAPE)
            return (True, "终端取消 (Esc)") if ok else (False, msg)
        if status == "clicked" and label:
            return True, f"已点击: {label}"

        if approve:
            ok, msg = send_vk(VK_RETURN, VK_CONTROL)
            return (True, "已发 Ctrl+Enter") if ok else (False, msg)
        ok, msg = send_vk(VK_ESCAPE)
        return (True, "已发 Esc") if ok else (False, msg)
    finally:
        _REVIEW_LOCK.release()


def execute_custom_action(body: dict) -> tuple:
    """统一执行 /action 与 /local/test_action 请求。"""
    kind = str(body.get("type", "")).strip()
    if kind == "switch":
        return switch_app(str(body.get("app", ""))[:80])
    if kind == "text":
        return paste_text(str(body.get("text", "")), bool(body.get("auto_enter", False)))
    if kind == "char":
        return type_win_char(str(body.get("char", ""))[:16])
    if kind == "combo":
        return send_win_combo(body.get("mods") or [], str(body.get("key_char") or body.get("key") or ""))
    if kind == "key":
        key_name = str(body.get("key") or body.get("action") or "").strip()
        if key_name == "ai_approve":
            return ai_review_action(True)
        if key_name == "ai_reject":
            return ai_review_action(False)
        if key_name == "clear_input":
            with INJECT_LOCK:
                ok, msg = _send_vk_unlocked(ord("A"), VK_CONTROL)
                if ok:
                    time.sleep(0.04)
                    ok, msg = _send_vk_unlocked(VK_BACK)
                return ok, msg
        if key_name in KEY_ACTION_MAP:
            vk, mod = KEY_ACTION_MAP[key_name]
            return send_vk(vk, mod)
        return False, f"unknown key: {key_name}"
    return False, f"unknown type: {kind}"


def _mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "****"
    return f"{k[:3]}****{k[-4:]}"


def _validate_presets(raw) -> list:
    if not isinstance(raw, list) or not (1 <= len(raw) <= 8):
        raise ValueError("presets 必须为 1~8 项列表")
    cleaned = []
    for i, item in enumerate(raw[:8]):
        if not isinstance(item, dict):
            raise ValueError("preset 项格式错误")
        key_id = str(i + 1)
        ptype = str(item.get("type") or "switch").strip().lower()
        if ptype == "switch":
            app = str(item.get("app", "")).strip()[:80]
            if not app:
                raise ValueError(f"按键 {key_id} 应用名不能为空")
            label = str(item.get("label", "")).strip()[:16] or app[:5]
            cleaned.append({"key": key_id, "label": label, "type": "switch", "app": app})
        elif ptype == "key":
            action = str(item.get("action") or item.get("key_action") or "").strip().lower()
            if action not in ALLOWED_SEMANTIC_KEYS:
                raise ValueError(f"按键 {key_id} 不支持的内置动作: {action}")
            label = str(item.get("label", "")).strip()[:16] or action[:6]
            cleaned.append({"key": key_id, "label": label, "type": "key", "action": action})
        elif ptype == "combo":
            raw_mods = item.get("mods") or []
            if not isinstance(raw_mods, list):
                raise ValueError(f"按键 {key_id} 修饰键格式错误")
            mods = []
            for m in raw_mods:
                ml = str(m).strip().lower()
                if ml in ALLOWED_COMBO_MODS and ml not in mods:
                    mods.append(ml)
            key_char = str(item.get("key_char") or "").strip()[:12]
            k_low = key_char.lower()
            if not key_char or (k_low not in COMBO_SPECIAL_VK and not (len(k_low) == 1 and k_low in CHAR_VK_MAP)):
                raise ValueError(f"按键 {key_id} 不支持的组合键主按键: {key_char or '(空)'}（请填单个字母/数字或 Tab/Enter/F1~F12）")
            label = str(item.get("label", "")).strip()[:16] or key_char.upper()[:6]
            cleaned.append({"key": key_id, "label": label, "type": "combo", "mods": mods, "key_char": key_char})
        elif ptype == "text":
            txt = str(item.get("text", "")).strip()[:300]
            if not txt:
                raise ValueError(f"按键 {key_id} 短语内容不能为空")
            label = str(item.get("label", "")).strip()[:16] or txt[:5]
            cleaned.append({"key": key_id, "label": label, "type": "text", "text": txt, "auto_enter": bool(item.get("auto_enter", True))})
        else:
            raise ValueError(f"按键 {key_id} 不支持的类型: {ptype}")
    return cleaned


_ASR_SEM = threading.Semaphore(2)


def make_handler(cfg: dict):
    port_num = int(cfg.get("port", 18790))
    allowed_hosts = {f"127.0.0.1:{port_num}", f"localhost:{port_num}", "127.0.0.1", "localhost"}
    allowed_origins = {f"http://127.0.0.1:{port_num}", f"http://localhost:{port_num}"}

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            try:
                self.connection.settimeout(15.0)
            except Exception:
                pass
        def log_message(self, fmt, *args):
            msg = fmt % args
            if "/ping" in msg or "/local/asr_status" in msg:
                return
            _LOG.info("%s %s", self.client_address[0], msg)

        def _is_local(self) -> bool:
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return False
            host = (self.headers.get("Host") or "").strip().lower()
            return host in allowed_hosts

        def _check_local_post(self, allow_cli_no_origin: bool = False) -> bool:
            if not self._is_local():
                return False
            origin = (self.headers.get("Origin") or "").strip().lower()
            if origin and origin not in allowed_origins:
                return False
            csrf = self.headers.get("X-Local-CSRF", "")
            if hmac.compare_digest(csrf, LOCAL_CSRF):
                ctype = (self.headers.get("Content-Type") or "").lower()
                return ctype.startswith("application/json")
            if allow_cli_no_origin and not origin:
                return True
            return False

        def _read_body(self, max_bytes: int) -> bytes:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ValueError("无效的 Content-Length")
            if length < 0 or length > max_bytes:
                raise ValueError(f"请求体过大 ({length} > {max_bytes})")
            return self.rfile.read(length) if length > 0 else b""

        def _send_json(self, code: int, payload: dict):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not is_allowed_lan_ip(self.client_address[0]):
                return False
            got = self.headers.get("X-Vibe-Token", "")
            return bool(got) and hmac.compare_digest(got, cfg["token"])

        def do_GET(self):
            if self.path == "/" and self._is_local():
                raw = SETTINGS_HTML.replace("__CSRF_TOKEN__", LOCAL_CSRF).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/local/config" and self._is_local():
                sf_key = cfg.get("siliconflow_api_key", "")
                self._send_json(200, {
                    "presets": cfg["presets"],
                    "installed_apps": list_installed_apps(),
                    "has_cloud_asr": bool(sf_key),
                    "siliconflow_api_key_masked": _mask_key(sf_key),
                    "local_asr_ready": LOCAL_ASR.ready,
                    "asr_install": LOCAL_ASR.install_state,
                    "virtual_mic_ready": VIRTUAL_MIC.ready,
                    "virtual_mic_name": VIRTUAL_MIC.device_name,
                    "autostart": get_autostart(),
                    "pairing": PAIRING.status(),
                    "lan_ip": get_lan_ip(),
                    "port": cfg.get("port", 18790),
                })
                return
            if self.path == "/local/vmic_refresh" and self._is_local():
                VIRTUAL_MIC.detect()
                self._send_json(200, {
                    "virtual_mic_ready": VIRTUAL_MIC.ready,
                    "virtual_mic_name": VIRTUAL_MIC.device_name,
                })
                return
            if self.path == "/local/asr_status" and self._is_local():
                self._send_json(200, {
                    "local_asr_ready": LOCAL_ASR.ready,
                    "asr_install": LOCAL_ASR.install_state,
                })
                return
            if self.path == "/ping":
                if not self._check_auth():
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
                self._send_json(200, {
                    "ok": True,
                    "host": socket.gethostname(),
                    "host_id": cfg["host_id"],
                    "os": "win",
                    "frontmost": get_frontmost_app(),
                    "presets": cfg["presets"],
                    "local_asr_ready": LOCAL_ASR.ready,
                    "has_cloud_asr": bool(cfg.get("siliconflow_api_key")),
                    "virtual_mic_ready": VIRTUAL_MIC.ready,
                    "virtual_mic_name": VIRTUAL_MIC.device_name,
                })
                return
            self._send_json(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            if self.path == "/local/pair_open":
                if not self._check_local_post():
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                self._send_json(200, {"ok": True, "pairing": PAIRING.open_window(120.0)})
                return

            if self.path == "/local/autostart":
                if not self._check_local_post():
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                try:
                    body = json.loads(self._read_body(4096).decode("utf-8"))
                    ok, msg = set_autostart(bool(body.get("enabled", False)))
                    self._send_json(200, {"ok": ok, "autostart": get_autostart(), "message": msg, "error": "" if ok else msg})
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            if self.path == "/local/install_asr":
                if not self._check_local_post():
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                LOCAL_ASR.start_install()
                self._send_json(200, {
                    "ok": True,
                    "local_asr_ready": LOCAL_ASR.ready,
                    "asr_install": LOCAL_ASR.install_state,
                })
                return

            if self.path == "/local/shutdown":
                if not self._check_local_post(allow_cli_no_origin=True):
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                self._send_json(200, {"ok": True})
                threading.Timer(0.2, lambda: os._exit(0)).start()
                return

            if self.path == "/local/test_switch":
                if not self._check_local_post():
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                try:
                    body = json.loads(self._read_body(4096).decode("utf-8"))
                    ok, msg = switch_app(str(body.get("app", ""))[:80])
                    self._send_json(200, {"ok": ok, "error": "" if ok else msg})
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            if self.path == "/local/test_action":
                if not self._check_local_post():
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                try:
                    body = json.loads(self._read_body(8192).decode("utf-8"))
                    ok, msg = execute_custom_action(body)
                    self._send_json(200, {"ok": ok, "message": msg if ok else "", "error": "" if ok else msg})
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            if self.path == "/local/config":
                if not self._check_local_post():
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                try:
                    body = json.loads(self._read_body(65536).decode("utf-8"))
                    if "presets" in body:
                        cfg["presets"] = _validate_presets(body["presets"])
                    if "siliconflow_api_key" in body:
                        new_k = str(body["siliconflow_api_key"]).strip()
                        if new_k and "****" not in new_k:
                            cfg["siliconflow_api_key"] = new_k
                    save_config(cfg)
                    self._send_json(200, {"ok": True})
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            if self.path == "/pair":
                if not is_allowed_lan_ip(self.client_address[0]):
                    self._send_json(403, {"ok": False, "error": "forbidden"})
                    return
                try:
                    body = json.loads(self._read_body(4096).decode("utf-8"))
                    ok, msg = PAIRING.verify(body.get("code", ""))
                    if not ok:
                        self._send_json(403, {"ok": False, "error": msg})
                        return
                    cfg["paired_once"] = True
                    save_config(cfg)
                    self._send_json(200, {
                        "ok": True,
                        "token": cfg["token"],
                        "host_id": cfg["host_id"],
                        "host": socket.gethostname(),
                        "os": "win",
                    })
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return

            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return

            if self.path == "/transcribe":
                if not _ASR_SEM.acquire(blocking=False):
                    self._send_json(429, {"ok": False, "error": "语音识别繁忙，请稍后再试"})
                    return
                try:
                    try:
                        wav_bytes = self._read_body(8 * 1024 * 1024)
                    except Exception as e:
                        self._send_json(400, {"ok": False, "error": str(e)})
                        return

                    mono, sr = extract_mono_samples(wav_bytes)
                    if mono is None:
                        self._send_json(200, {"ok": True, "text": "", "message": "未检测到语音"})
                        return

                    asr_mode = self.headers.get("X-ASR-Mode", "local").strip().lower()
                    t0 = time.monotonic()
                    sf_key = cfg.get("siliconflow_api_key", "").strip()
                    # 严格遵守隐私边界（P0-04）：local 模式绝不自动回退到第三方云端 API！
                    if asr_mode == "cloud":
                        used_engine = "cloud"
                        ok, text_or_err = transcribe_cloud_siliconflow(mono, sr, sf_key)
                    else:
                        used_engine = "local"
                        if not LOCAL_ASR.ready:
                            self._send_json(503, {"ok": False, "error": "本地离线模型未就绪，请先在设置页安装或按 M 切云端", "engine": "local"})
                            return
                        try:
                            floats = [x / 32768.0 for x in mono]
                            text_or_err = LOCAL_ASR.transcribe(floats, sr)
                            ok = True
                        except Exception as e:
                            ok, text_or_err = False, str(e)
                    elapsed_ms = int((time.monotonic() - t0) * 1000)

                    if not ok:
                        self._send_json(500, {"ok": False, "error": text_or_err, "engine": used_engine})
                        return
                    auto_enter = self.headers.get("X-Auto-Enter", "0") == "1"
                    if text_or_err:
                        p_ok, p_msg = paste_text(text_or_err, auto_enter=auto_enter)
                        self._send_json(200 if p_ok else 500, {
                            "ok": p_ok, "text": text_or_err, "elapsed_ms": elapsed_ms, "engine": used_engine, "message": p_msg
                        })
                    else:
                        self._send_json(200, {"ok": True, "text": "", "elapsed_ms": elapsed_ms, "engine": used_engine, "message": "未识别到语音"})
                    return
                finally:
                    _ASR_SEM.release()

            if self.path != "/action":
                self._send_json(404, {"ok": False, "error": "not found"})
                return

            try:
                body = json.loads(self._read_body(65536).decode("utf-8"))
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return

            try:
                ok, msg = execute_custom_action(body)
            except Exception as e:
                ok, msg = False, str(e)

            self._send_json(200 if ok else 500, {"ok": ok, "message": msg})

    return Handler


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False


def main():
    cfg = load_config()
    if not cfg.get("paired_once"):
        PAIRING.open_window(300.0)
    LOCAL_ASR.load_async()
    start_udp_discovery(cfg)
    port = int(cfg.get("port", 18790))
    server = _ExclusiveHTTPServer(("0.0.0.0", port), make_handler(cfg))
    _LOG.info("Cardputer Vibe Remote (Windows) v1.2.0 listening on 0.0.0.0:%d (host_id=%s)", port, cfg["host_id"])
    _LOG.info("设置页：http://127.0.0.1:%d", port)
    server.serve_forever()


if __name__ == "__main__":
    main()
