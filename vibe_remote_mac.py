#!/usr/bin/env python3
"""Mac 端 Cardputer Vibe Remote v1.0
特点：
1. 局域网 UDP 自动发现（同 Wi-Fi 开箱即连，同时兼容 Tailscale 远程）
2. 内置常驻内存本地离线中文/英文语音识别（sherpa-onnx SenseVoice，约 0.2~0.4s 出字，0 API）
3. 可选云端 ASR（硅基流动，用户按需在设置页自主开启）
4. 极简本地网页设置页：http://127.0.0.1:18790
"""

import array
import ctypes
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
from xml.sax.saxutils import escape as xml_escape

BASE_DIR = Path(__file__).resolve().parent
# 允许直接用系统 python3 运行并加载 .venv 中的 sherpa_onnx
for _sp in (BASE_DIR / ".venv" / "lib").glob("python*/site-packages"):
    if str(_sp) not in sys.path:
        sys.path.insert(0, str(_sp))
CONFIG_PATH = BASE_DIR / "config.json"
MODEL_DIR = BASE_DIR / "models" / "sense-voice"
DISCOVERY_PORT = 18791

MODEL_SHA256 = "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"
TOKENS_SHA256 = "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"

_LOG = logging.getLogger("vibe_remote_mac")
_LOG.setLevel(logging.INFO)
if not _LOG.handlers:
    try:
        _fh = logging.handlers.RotatingFileHandler(
            BASE_DIR / "vibe_remote_mac.log", maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
        )
        _fh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
        _LOG.addHandler(_fh)
    except Exception:
        pass
    _sh = logging.StreamHandler(sys.stdout)
    _sh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
    _LOG.addHandler(_sh)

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
        {"key": "1", "label": "AGY", "type": "switch", "app": "Antigravity"},
        {"key": "2", "label": "GPT", "type": "switch", "app": "ChatGPT"},
        {"key": "3", "label": "微信", "type": "switch", "app": "WeChat"},
        {"key": "4", "label": "Chrome", "type": "switch", "app": "Google Chrome"},
        {"key": "5", "label": "复制", "type": "key", "action": "copy"},
        {"key": "6", "label": "粘贴", "type": "key", "action": "paste"},
        {"key": "7", "label": "聚焦AI", "type": "key", "action": "focus_ai"},
        {"key": "8", "label": "继续改", "type": "text", "text": "继续，直接帮我改", "auto_enter": True},
    ],
}

# macOS 虚拟键码映射 (keyCode, modifierFlags)
KEY_MAP = {
    "return": (36, 0),
    "delete": (51, 0),
    "escape": (53, 0),
    "up": (126, 0),
    "down": (125, 0),
    "left": (123, 0),
    "right": (124, 0),
    "tab": (48, 0),
    "cmd_tab": (48, 0x100000),      # Command + Tab
    "undo": (6, 0x100000),          # Command + Z
    "redo": (6, 0x100000 | 0x20000),# Command + Shift + Z
    "desktop": (103, 0),            # F11
    "copy": (8, 0x100000),          # Command + C
    "paste": (9, 0x100000),         # Command + V
    "select_all": (0, 0x100000),    # Command + A
    "focus_ai": (37, 0x100000),     # Command + L
    "interrupt": (8, 0x40000),      # Control + C
    "close_tab": (13, 0x100000),    # Command + W
    "new_tab": (17, 0x100000),      # Command + T
}

_CG = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
_CG.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
_CG.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
_CG.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
_CG.CGEventKeyboardSetUnicodeString.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_uint16)]
_CG.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
_CG.CFRelease.argtypes = [ctypes.c_void_p]


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


_CG.CGEventCreate.argtypes = [ctypes.c_void_p]
_CG.CGEventCreate.restype = ctypes.c_void_p
_CG.CGEventGetLocation.argtypes = [ctypes.c_void_p]
_CG.CGEventGetLocation.restype = _CGPoint
_CG.CGMainDisplayID.restype = ctypes.c_uint32
_CG.CGGetActiveDisplayList.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)]
_CG.CGGetActiveDisplayList.restype = ctypes.c_int32
_CG.CGDisplayBounds.argtypes = [ctypes.c_uint32]
_CG.CGDisplayBounds.restype = _CGRect
_CG.CGWarpMouseCursorPosition.argtypes = [_CGPoint]
_CG.CGWarpMouseCursorPosition.restype = ctypes.c_int32
_CG.CGAssociateMouseAndMouseCursorPosition.argtypes = [ctypes.c_bool]
_CG.CGAssociateMouseAndMouseCursorPosition.restype = ctypes.c_int32
_CG.CGDisplayShowCursor.argtypes = [ctypes.c_uint32]
_CG.CGDisplayShowCursor.restype = ctypes.c_int32
_CG.CGEventSourceCreate.argtypes = [ctypes.c_int32]
_CG.CGEventSourceCreate.restype = ctypes.c_void_p
_CG.CGEventSourceSetLocalEventsSuppressionInterval.argtypes = [ctypes.c_void_p, ctypes.c_double]
_CG.CGSetLocalEventsSuppressionInterval.argtypes = [ctypes.c_double]
_CG.CGSetLocalEventsSuppressionInterval.restype = ctypes.c_int32
_CG.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
_CG.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _CGPoint, ctypes.c_uint32]
_CG.CGEventCreateMouseEvent.restype = ctypes.c_void_p
# 严格声明 4 个固定参数 (source, units, wheelCount, wheel1)，符合 macOS SDK CGEvent.h 与 ARM64 ABI（P1-06）
_CG.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
_CG.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p

# 模块级加载 ApplicationServices / CoreFoundation / Objective-C（避免重复加载与内存泄漏）
_AS = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
_CF = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
_AS.AXIsProcessTrusted.restype = ctypes.c_bool
_AS.AXUIElementCreateApplication.argtypes = [ctypes.c_int32]
_AS.AXUIElementCreateApplication.restype = ctypes.c_void_p
_AS.AXUIElementCopyAttributeValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
_AS.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
_AS.AXUIElementSetAttributeValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
_AS.AXUIElementSetAttributeValue.restype = ctypes.c_int32
_AS.AXUIElementSetMessagingTimeout.argtypes = [ctypes.c_void_p, ctypes.c_float]
_AS.AXUIElementSetMessagingTimeout.restype = ctypes.c_int32
_AS.AXUIElementPerformAction.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_AS.AXUIElementPerformAction.restype = ctypes.c_int32
_CF.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
_CF.CFStringCreateWithCString.restype = ctypes.c_void_p
_CF.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
_CF.CFStringGetCString.restype = ctypes.c_bool
_CF.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
_CF.CFBooleanGetValue.restype = ctypes.c_bool
_CF.CFArrayGetCount.argtypes = [ctypes.c_void_p]
_CF.CFArrayGetCount.restype = ctypes.c_long
_CF.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
_CF.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
_CF.CFRetain.argtypes = [ctypes.c_void_p]
_CF.CFRetain.restype = ctypes.c_void_p
_CF.CFRelease.argtypes = [ctypes.c_void_p]
_kCFBooleanTrue = ctypes.c_void_p.in_dll(_CF, "kCFBooleanTrue")

try:
    _OBJC = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    _OBJC.objc_getClass.argtypes = [ctypes.c_char_p]
    _OBJC.objc_getClass.restype = ctypes.c_void_p
    _OBJC.sel_registerName.argtypes = [ctypes.c_char_p]
    _OBJC.sel_registerName.restype = ctypes.c_void_p
    _objc_msgSend_ptr = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", _OBJC))
    _objc_msgSend_str = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", _OBJC))
    _CLS_NSWORKSPACE = _OBJC.objc_getClass(b"NSWorkspace")
    _SEL_SHARED_WS = _OBJC.sel_registerName(b"sharedWorkspace")
    _SEL_FRONT_APP = _OBJC.sel_registerName(b"frontmostApplication")
    _SEL_LOC_NAME = _OBJC.sel_registerName(b"localizedName")
    _SEL_UTF8 = _OBJC.sel_registerName(b"UTF8String")
except Exception:
    _CLS_NSWORKSPACE = None


def _cf_release(ref):
    if ref:
        _CG.CFRelease(ref)


def is_ax_trusted() -> bool:
    try:
        return bool(_AS.AXIsProcessTrusted())
    except Exception:
        return False


# 创建 HID 级别 EventSource 并关闭 0.25s 压制期，确保黑色鼠标箭头立刻解除隐藏显示出来
_HID_SRC = _CG.CGEventSourceCreate(1)  # kCGEventSourceStateHIDSystemState
if _HID_SRC:
    _CG.CGEventSourceSetLocalEventsSuppressionInterval(_HID_SRC, 0.0)
_CG.CGSetLocalEventsSuppressionInterval(0.0)

_MOUSE_LEFT_DOWN = False
_MOUSE_RIGHT_DOWN = False
_MOUSE_ACC_X = 0.0
_MOUSE_ACC_Y = 0.0
_LAST_LEFT_DOWN_AT = 0.0
_LAST_LEFT_DOWN_POS = (0.0, 0.0)
_LEFT_CLICK_COUNT = 1
_LAST_MOUSE_PKT_AT = 0.0


def _get_mouse_pos() -> _CGPoint:
    ev = _CG.CGEventCreate(None)
    if not ev:
        return _CGPoint(0.0, 0.0)
    pt = _CG.CGEventGetLocation(ev)
    _cf_release(ev)
    return pt


def _get_all_display_bounds() -> list:
    ids = (ctypes.c_uint32 * 8)()
    cnt = ctypes.c_uint32(0)
    if _CG.CGGetActiveDisplayList(8, ids, ctypes.byref(cnt)) == 0 and cnt.value > 0:
        return [_CG.CGDisplayBounds(ids[i]) for i in range(cnt.value)]
    return [_CG.CGDisplayBounds(_CG.CGMainDisplayID())]


def _find_display_for_point(pt: _CGPoint, displays: list):
    for b in displays:
        if (b.origin.x <= pt.x < b.origin.x + b.size.width
                and b.origin.y <= pt.y < b.origin.y + b.size.height):
            return b
    return displays[0]


def move_mouse_rel(dx: float, dy: float):
    """纯粹通过 HID 级 CGEventPost 发送相对鼠标移动/拖动（完整支持多屏及左/右键长按拖拽）。"""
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

        pt = _get_mouse_pos()
        displays = _get_all_display_bounds()
        cand = _CGPoint(pt.x + ix, pt.y + iy)
        # 若目标点落在任意一块屏幕内则自由跨屏；否则夹紧在当前屏幕边缘
        in_any = any(
            b.origin.x <= cand.x < b.origin.x + b.size.width and b.origin.y <= cand.y < b.origin.y + b.size.height
            for b in displays
        )
        if in_any:
            new_pt = cand
        else:
            cur = _find_display_for_point(pt, displays)
            nx = max(cur.origin.x, min(cur.origin.x + cur.size.width - 1.0, cand.x))
            ny = max(cur.origin.y, min(cur.origin.y + cur.size.height - 1.0, cand.y))
            new_pt = _CGPoint(nx, ny)
        if _MOUSE_LEFT_DOWN:
            ev_type, bcode = 6, 0  # kCGEventLeftMouseDragged
        elif _MOUSE_RIGHT_DOWN:
            ev_type, bcode = 7, 1  # kCGEventRightMouseDragged
        else:
            ev_type, bcode = 5, 0  # kCGEventMouseMoved
        ev = _CG.CGEventCreateMouseEvent(_HID_SRC, ev_type, new_pt, bcode)
        if ev:
            _CG.CGEventSetIntegerValueField(ev, 4, ix)
            _CG.CGEventSetIntegerValueField(ev, 5, iy)
            _CG.CGEventPost(0, ev)
            _cf_release(ev)


def mouse_button(btn: str, down: bool):
    """完整模拟鼠标左/右键按下与抬起（支持单击、双击、三击、长按拖动）。"""
    global _MOUSE_LEFT_DOWN, _MOUSE_RIGHT_DOWN
    global _LAST_LEFT_DOWN_AT, _LAST_LEFT_DOWN_POS, _LEFT_CLICK_COUNT
    with MOUSE_LOCK:
        pt = _get_mouse_pos()
        if btn == "right":
            if down == _MOUSE_RIGHT_DOWN:
                return
            _MOUSE_RIGHT_DOWN = down
            ev_type = 3 if down else 4  # RightMouseDown / Up
            bcode = 1
            click_state = 1
        else:
            if down == _MOUSE_LEFT_DOWN:
                return
            if down:
                now = time.monotonic()
                lx, ly = _LAST_LEFT_DOWN_POS
                if (now - _LAST_LEFT_DOWN_AT) <= 0.45 and abs(pt.x - lx) <= 10.0 and abs(pt.y - ly) <= 10.0:
                    _LEFT_CLICK_COUNT = min(3, _LEFT_CLICK_COUNT + 1)
                else:
                    _LEFT_CLICK_COUNT = 1
                _LAST_LEFT_DOWN_AT = now
                _LAST_LEFT_DOWN_POS = (pt.x, pt.y)
            _MOUSE_LEFT_DOWN = down
            ev_type = 1 if down else 2  # LeftMouseDown / Up
            bcode = 0
            click_state = _LEFT_CLICK_COUNT
        ev = _CG.CGEventCreateMouseEvent(_HID_SRC, ev_type, pt, bcode)
        if ev:
            _CG.CGEventSetIntegerValueField(ev, 1, click_state)  # kCGMouseEventClickState
            _CG.CGEventPost(0, ev)
            _cf_release(ev)


def mouse_scroll(dy: int):
    """鼠标滚轮滚动（正数向上，负数向下；兼容 Intel 与 Apple Silicon 可变参数 ABI）。"""
    dy = max(-2000, min(2000, int(dy)))
    if dy == 0:
        return
    with MOUSE_LOCK:
        ev = _CG.CGEventCreateScrollWheelEvent(None, 0, 1, ctypes.c_int32(dy))
        if ev:
            _CG.CGEventPost(0, ev)
            _cf_release(ev)


def center_mouse():
    """将鼠标光标瞬间移动回当前所在屏幕的正中央（多屏友好），并重置相对位移小数累加器。"""
    global _MOUSE_ACC_X, _MOUSE_ACC_Y
    with MOUSE_LOCK:
        _MOUSE_ACC_X = 0.0
        _MOUSE_ACC_Y = 0.0
        pt = _get_mouse_pos()
        bounds = _find_display_for_point(pt, _get_all_display_bounds())
        cx = bounds.origin.x + bounds.size.width / 2.0
        cy = bounds.origin.y + bounds.size.height / 2.0
        center_pt = _CGPoint(cx, cy)
        ev = _CG.CGEventCreateMouseEvent(_HID_SRC, 5, center_pt, 0)
        if ev:
            _CG.CGEventPost(0, ev)
            _cf_release(ev)


# macOS 原生硬件虚拟键码映射 (keyCode, need_shift) —— 走系统输入法，支持直接敲拼音打中文
CHAR_KEYCODE_MAP = {
    "a": (0, False), "s": (1, False), "d": (2, False), "f": (3, False),
    "h": (4, False), "g": (5, False), "z": (6, False), "x": (7, False),
    "c": (8, False), "v": (9, False), "b": (11, False), "q": (12, False),
    "w": (13, False), "e": (14, False), "r": (15, False), "y": (16, False),
    "t": (17, False), "1": (18, False), "2": (19, False), "3": (20, False),
    "4": (21, False), "6": (22, False), "5": (23, False), "=": (24, False),
    "9": (25, False), "7": (26, False), "-": (27, False), "8": (28, False),
    "0": (29, False), "]": (30, False), "o": (31, False), "u": (32, False),
    "[": (33, False), "i": (34, False), "p": (35, False), "l": (37, False),
    "j": (38, False), "'": (39, False), "k": (40, False), ";": (41, False),
    "\\": (42, False), ",": (43, False), "/": (44, False), "n": (45, False),
    "m": (46, False), ".": (47, False), " ": (49, False), "`": (50, False),
    "!": (18, True), "@": (19, True), "#": (20, True), "$": (21, True),
    "%": (23, True), "^": (22, True), "&": (26, True), "*": (28, True),
    "(": (25, True), ")": (29, True), "_": (27, True), "+": (24, True),
    "{": (33, True), "}": (30, True), "|": (42, True), ":": (41, True),
    '"': (39, True), "<": (43, True), ">": (47, True), "?": (44, True),
    "~": (50, True),
}


def type_cg_char(text: str) -> tuple:
    """发送原生 macOS 硬件按键事件，完整走系统输入法（可直接敲拼音选字打中文）。"""
    if not text:
        return True, "ok"
    try:
        with INJECT_LOCK:
            for ch in text:
                low = ch.lower()
                if ch in CHAR_KEYCODE_MAP:
                    kc, need_shift = CHAR_KEYCODE_MAP[ch]
                elif low in CHAR_KEYCODE_MAP:
                    kc, need_shift = CHAR_KEYCODE_MAP[low][0], ch.isupper()
                else:
                    continue
                flags = 0x20000 if need_shift else 0  # kCGEventFlagMaskShift
                if need_shift:
                    s_down = _CG.CGEventCreateKeyboardEvent(None, 56, True)
                    if s_down:
                        _CG.CGEventSetFlags(s_down, flags)
                        _CG.CGEventPost(0, s_down)
                        _cf_release(s_down)
                    time.sleep(0.01)
                ev_down = _CG.CGEventCreateKeyboardEvent(None, kc, True)
                if ev_down:
                    if flags:
                        _CG.CGEventSetFlags(ev_down, flags)
                    _CG.CGEventPost(0, ev_down)
                    _cf_release(ev_down)
                time.sleep(0.01)
                ev_up = _CG.CGEventCreateKeyboardEvent(None, kc, False)
                if ev_up:
                    if flags:
                        _CG.CGEventSetFlags(ev_up, flags)
                    _CG.CGEventPost(0, ev_up)
                    _cf_release(ev_up)
                if need_shift:
                    time.sleep(0.01)
                    s_up = _CG.CGEventCreateKeyboardEvent(None, 56, False)
                    if s_up:
                        _CG.CGEventSetFlags(s_up, 0)
                        _CG.CGEventPost(0, s_up)
                        _cf_release(s_up)
        return True, "ok"
    except Exception as e:
        return False, str(e)


def _send_cg_key_unlocked(keycode: int, flags: int = 0) -> tuple:
    """调用方需已持有 INJECT_LOCK；支持多修饰键并用 finally 逆序释放确保永不卡死（P1-07）。"""
    mod_specs = [
        (0x100000, 55),  # Command
        (0x40000, 59),   # Control
        (0x80000, 58),   # Option / Alt
        (0x20000, 56),   # Shift
    ]
    pressed_mods = []
    try:
        acc_flags = 0
        for mask, mkc in mod_specs:
            if flags & mask:
                acc_flags |= mask
                m_down = _CG.CGEventCreateKeyboardEvent(None, mkc, True)
                if not m_down:
                    return False, "创建修饰键事件失败"
                _CG.CGEventSetFlags(m_down, acc_flags)
                _CG.CGEventPost(0, m_down)
                _cf_release(m_down)
                pressed_mods.append((mask, mkc))
                time.sleep(0.015)

        ev_down = _CG.CGEventCreateKeyboardEvent(None, keycode, True)
        if not ev_down:
            return False, "创建按键事件失败（请检查辅助功能权限）"
        _CG.CGEventSetFlags(ev_down, flags)
        if keycode == 36 and flags == 0:
            u = (ctypes.c_uint16 * 1)(13)
            _CG.CGEventKeyboardSetUnicodeString(ev_down, 1, u)
        _CG.CGEventPost(0, ev_down)
        _cf_release(ev_down)
        time.sleep(0.025)

        ev_up = _CG.CGEventCreateKeyboardEvent(None, keycode, False)
        if not ev_up:
            return False, "创建抬键事件失败"
        _CG.CGEventSetFlags(ev_up, flags)
        if keycode == 36 and flags == 0:
            u = (ctypes.c_uint16 * 1)(13)
            _CG.CGEventKeyboardSetUnicodeString(ev_up, 1, u)
        _CG.CGEventPost(0, ev_up)
        _cf_release(ev_up)
        return True, "ok"
    except Exception as e:
        return False, str(e)
    finally:
        rem_flags = flags
        for mask, mkc in reversed(pressed_mods):
            try:
                rem_flags &= ~mask
                time.sleep(0.015)
                m_up = _CG.CGEventCreateKeyboardEvent(None, mkc, False)
                if m_up:
                    _CG.CGEventSetFlags(m_up, rem_flags)
                    _CG.CGEventPost(0, m_up)
                    _cf_release(m_up)
            except Exception:
                pass


def send_cg_key(keycode: int, flags: int = 0) -> tuple:
    """直接通过 CoreGraphics CGEventPost 发送完整按键序列（兼容 Electron/微信/终端）。"""
    with INJECT_LOCK:
        return _send_cg_key_unlocked(keycode, flags)


COMBO_SPECIAL_KC = {
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}


def send_cg_combo(mods: list, key_char: str) -> tuple:
    """发送跨平台自定义组合键（primary/meta→Cmd, ctrl→Ctrl, alt→Option, shift→Shift）。"""
    k = str(key_char or "").strip().lower()
    if not k:
        return False, "组合键主按键为空"
    need_shift = False
    if k in COMBO_SPECIAL_KC:
        kc = COMBO_SPECIAL_KC[k]
    elif len(k) == 1 and k in CHAR_KEYCODE_MAP:
        kc, need_shift = CHAR_KEYCODE_MAP[k]
    else:
        return False, f"不支持的组合键主按键: {key_char}"
    flags = 0x20000 if need_shift else 0
    for m in (mods or []):
        ml = str(m).strip().lower()
        if ml in ("primary", "meta", "cmd"):
            flags |= 0x100000
        elif ml == "ctrl":
            flags |= 0x40000
        elif ml in ("alt", "option"):
            flags |= 0x80000
        elif ml == "shift":
            flags |= 0x20000
    return send_cg_key(kc, flags)


def execute_custom_action(body: dict) -> tuple:
    """统一执行 /action 与 /local/test_action 请求。"""
    kind = str(body.get("type", "")).strip()
    if kind == "switch":
        return switch_app(str(body.get("app", ""))[:80])
    if kind == "text":
        return paste_text(str(body.get("text", "")), bool(body.get("auto_enter", False)))
    if kind == "char":
        return type_cg_char(str(body.get("char", ""))[:16])
    if kind == "combo":
        return send_cg_combo(body.get("mods") or [], str(body.get("key_char") or body.get("key") or ""))
    if kind == "key":
        key_name = str(body.get("key") or body.get("action") or "").strip()
        if key_name in ("vol_up", "vol_down", "vol_mute"):
            return adjust_volume(key_name)
        if key_name == "ai_approve":
            return ai_review_action(True)
        if key_name == "ai_reject":
            return ai_review_action(False)
        if key_name == "clear_input":
            with INJECT_LOCK:
                ok, msg = _send_cg_key_unlocked(0, 0x100000)
                if ok:
                    time.sleep(0.04)
                    ok, msg = _send_cg_key_unlocked(51, 0)
                return ok, msg
        if key_name in KEY_MAP:
            kc, fl = KEY_MAP[key_name]
            return send_cg_key(kc, fl)
        return False, f"unknown key: {key_name}"
    return False, f"unknown type: {kind}"

SETTINGS_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cardputer Vibe Remote · 管理控制台</title>
<style>
  *{box-sizing:border-box}
  body{font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text",sans-serif;background:#0b101b;color:#e2e8f0;margin:0;padding:24px 16px 40px;font-size:14px}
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

  /* 离线 ASR 横幅 */
  .asr-card{background:#102238;border:1px solid #2563eb;border-radius:14px;padding:16px}
  .bar-bg{height:8px;background:#0b1220;border-radius:99px;overflow:hidden;margin-top:10px;display:none}
  .bar-fg{height:100%;width:0%;background:#38bdf8;transition:width .25s}

  /* 键位映射主舞台 */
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

  /* 机身贴纸图 */
  .shell-wrap{width:100%;display:flex;justify-content:center;overflow-x:auto;position:relative;z-index:10;padding-bottom:2px}
  .shell{width:760px;min-width:760px;border-radius:20px;border:2px solid #2b3b58;background:#162033;padding:14px;box-shadow:0 16px 36px rgba(0,0,0,.45);user-select:none}
  .shell-top{display:flex;align-items:stretch;gap:12px;margin-bottom:10px}
  .side-col{width:148px;display:flex;flex-direction:column;justify-content:space-between;gap:8px}
  .brand-box{flex:1;border-radius:10px;border:1px solid #283754;background:#0e1524;padding:8px 10px;display:flex;flex-direction:column;justify-content:space-between}
  .lcd{flex:1;min-width:0;height:132px;border-radius:11px;border:2px solid #2a3a58;background:#070a10;color:#f1f5f9;padding:10px 12px;display:flex;flex-direction:column;justify-content:space-between;overflow:hidden}
  .lcd-hd{display:flex;justify-content:space-between;align-items:center;font-size:12px;border-bottom:1px solid rgba(255,255,255,.1);padding-bottom:5px}
  .lcd-ft{display:flex;justify-content:space-between;font-size:11px;color:#94a3b8;border-top:1px solid rgba(255,255,255,.1);padding-top:4px;font-family:ui-monospace,SFMono-Regular,monospace}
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

  /* 下方两列系统设置区 */
  .settings-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
  @media(max-width:860px){.settings-grid{grid-template-columns:1fr}}
  .col-stack{display:flex;flex-direction:column;gap:14px}

  /* 编辑弹窗 */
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

  <!-- 顶部栏 -->
  <header class="topbar">
    <div class="brand">
      <div class="logo">VR</div>
      <div>
        <h1>Cardputer Vibe Remote · macOS 控制台</h1>
        <div class="badges">
          <span class="badge" id="asrStatus">本地离线ASR加载中...</span>
          <span class="badge" id="axStatus">辅助功能检测中...</span>
          <span class="badge" id="lanIp">局域网自动发现已开启</span>
        </div>
      </div>
    </div>
    <div class="top-actions">
      <div id="msg"></div>
      <button id="btnSaveTop" class="save-btn" type="button" onclick="save()">保存并同步到掌机</button>
    </div>
  </header>

  <!-- 离线语音一键安装横幅（未安装时显示） -->
  <div class="asr-card" id="asrInstallCard" style="display:none">
    <div style="font-size:15px;font-weight:600;color:#93c5fd;margin-bottom:4px">一键开启免费本地离线语音（0 API · 0 费用）</div>
    <div style="font-size:13px;color:#cbd5e1;margin-bottom:12px;line-height:1.5">首次使用无需注册 API Key，点击下方按钮自动安装离线识别引擎与 SenseVoice 模型（约 230MB），装完立即可用。</div>
    <button class="btn-primary" id="btnInstallAsr" onclick="installAsr()">一键安装本地离线语音（免费）</button>
    <div class="bar-bg" id="asrBarBg"><div class="bar-fg" id="asrBarFg"></div></div>
    <div id="asrLog" style="font-size:12px;color:#7dd3fc;margin-top:8px;min-height:16px"></div>
  </div>

  <!-- 核心模块：CardputerZero 键位映射与速查 -->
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
                <span style="font-family:ui-monospace,monospace;color:#34d399">● MAC</span>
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
                <div style="font-size:10px;color:#64748b;font-family:ui-monospace,monospace">USB-C2 5V CHG</div>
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

  <!-- 下方两列系统设置区 -->
  <section class="settings-grid">
    <!-- 左列：连接与服务 -->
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
            <div class="card-sub">开启后 Mac 开机即自动后台就绪，无需手动启动</div>
          </div>
          <button id="btnAuto" class="toggle-btn off" type="button" onclick="toggleAutostart()">已关闭</button>
        </div>
        <div style="padding-top:12px;border-top:1px solid #1e293b;display:flex;justify-content:space-between;align-items:center;gap:12px">
          <span style="font-size:12px;color:#94a3b8">需要彻底退出后台监听进程时可点击右侧按钮</span>
          <button class="btn-danger" type="button" onclick="shutdownSvc()">停止后台服务</button>
        </div>
      </div>
    </div>

    <!-- 右列：语音与进阶 -->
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
          本功能需配合开源虚拟声卡 <b>BlackHole 2ch</b>（不影响核心语音/飞鼠/键盘）：<br>
          ① 终端执行 <code style="background:#0b1220;padding:2px 6px;border-radius:4px;color:#e2e8f0">brew install blackhole-2ch</code>，或前往 <a href="https://github.com/ExistentialAudio/BlackHole" target="_blank" rel="noopener" style="color:#38bdf8;font-weight:600">BlackHole GitHub ↗</a><br>
          ② 装完点右侧「检测声卡」变绿后，在通话软件中将麦克风选为 <b>BlackHole 2ch</b>，掌机按 <b>V</b> 即可开麦。
        </div>
      </div>

      <div class="card">
        <div class="card-title" style="margin-bottom:4px">云端语音 API Key（选填）</div>
        <div class="card-sub" style="margin-bottom:10px">不填即可默认使用本机极速离线识别；填写硅基流动 API Key 后可在掌机按 M 切云端</div>
        <input id="sfkey" type="password" placeholder="选填：硅基流动 API Key (SenseVoiceSmall)">
      </div>
    </div>
  </section>
</div>

<!-- 键位编辑弹窗 -->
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
      <input id="mLabel" maxlength="10" placeholder="如：AGY / 复制">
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
const HOST_OS = "mac";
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
  copy:        { name: '复制',       mac: 'Cmd + C',         win: 'Ctrl + C' },
  paste:       { name: '粘贴',       mac: 'Cmd + V',         win: 'Ctrl + V' },
  select_all:  { name: '全选',       mac: 'Cmd + A',         win: 'Ctrl + A' },
  clear_input: { name: '清空输入框', mac: 'Cmd + A → Del',   win: 'Ctrl + A → Back' },
  undo:        { name: '撤销',       mac: 'Cmd + Z',         win: 'Ctrl + Z' },
  redo:        { name: '重做',       mac: 'Cmd + Shift + Z', win: 'Ctrl + Y' },
  focus_ai:    { name: '聚焦AI对话', mac: 'Cmd + L',         win: 'Ctrl + L' },
  ai_approve:  { name: 'AI同意审核', mac: '智能点确认/Cmd+↵', win: '智能点确认/Ctrl+↵' },
  ai_reject:   { name: 'AI拒绝审核', mac: '智能点拒绝/Esc',  win: '智能点拒绝/Esc' },
  interrupt:   { name: '终端中断',   mac: 'Ctrl + C',        win: 'Ctrl + C' },
  close_tab:   { name: '关闭标签',   mac: 'Cmd + W',         win: 'Ctrl + W' },
  new_tab:     { name: '新建标签',   mac: 'Cmd + T',         win: 'Ctrl + T' },
  cmd_tab:     { name: '切上个应用', mac: 'Cmd + Tab',       win: 'Alt + Tab' },
  desktop:     { name: '显示桌面',   mac: 'F11',             win: 'Win + D' }
};

const DEFAULT_8 = [
  { key: '1', label: 'AGY',    type: 'switch', app: 'Antigravity' },
  { key: '2', label: 'GPT',    type: 'switch', app: 'ChatGPT' },
  { key: '3', label: '微信',   type: 'switch', app: 'WeChat' },
  { key: '4', label: 'Chrome', type: 'switch', app: 'Google Chrome' },
  { key: '5', label: '复制',   type: 'key',    action: 'copy' },
  { key: '6', label: '粘贴',   type: 'key',    action: 'paste' },
  { key: '7', label: '聚焦AI', type: 'key',    action: 'focus_ai' },
  { key: '8', label: '继续改', type: 'text',   text: '继续，直接帮我改', auto_enter: true }
];

const SYSTEM_KEYS = {
  ESC:   { tag: '退出',   title: 'ESC · 取消 / 退出',      desc: '短按取消录音或退出子模式；长按 1 秒退出 App' },
  '9':   { tag: '5-8表',  title: '9 · 5~8 快捷键速查',     desc: '在掌机屏幕上弹出/关闭 5~8 自定义快捷键 2×2 速查浮层' },
  TAB:   { tag: '免提',   title: 'TAB · 免提语音开关',     desc: '点按免提说长句，再按 TAB / OK / 空格 发送' },
  DEL:   { tag: '删除',   title: 'DEL · 退格 / 取消录音',  desc: '录音中取消录音；空闲时发送 Delete' },
  Q:     { tag: '扫码',   title: 'Q · 扫码配对模式',       desc: '打开掌机二维码供扫码配对或下载电脑端' },
  E:     { tag: '回车',   title: 'E · 切换自动回车发送',   desc: '在「识别后自动回车」与「手动 OK 确认」间切换' },
  R:     { tag: '清草稿', title: 'R · 清空掌机本地草稿',   desc: '仅清空掌机预览草稿，防误删电脑内容' },
  T:     { tag: '上个App',title: 'T · 切换上一个应用',     desc: '发送 cmd_tab → macOS 映射为 Cmd + Tab' },
  Y:     { tag: '同意',   title: 'Y · AI 审核一键同意',    desc: '自动点击当前 AI 审核确认按钮（终端发 Enter，IDE 无按钮时兜底 Cmd+Enter）' },
  U:     { tag: '撤销',   title: 'U · 撤销 (Cmd+Z)',       desc: '快速撤回刚粘贴的语音文字' },
  A:     { tag: '静音',   title: 'A · 系统静音切换',       desc: '切换 Mac 静音状态' },
  S:     { tag: '音-',    title: 'S · 音量减小',           desc: '调低 Mac 系统音量' },
  D:     { tag: '音+',    title: 'D · 音量增大',           desc: '调高 Mac 系统音量' },
  F:     { tag: '↑',      title: 'F · 方向 ↑',             desc: '发送上方向键' },
  G:     { tag: '飞鼠',   title: 'G · 空中飞鼠模式',       desc: '竖握陀螺仪飞鼠（J 左键 / U 右键 / YI 滚轮 / N 抬鼠 / B 归中）' },
  H:     { tag: '桌面',   title: 'H · 显示桌面 (F11)',     desc: '切换显示/隐藏桌面' },
  K:     { tag: '打字',   title: 'K · 键盘直通模式',       desc: '原生键码直通打字，完整支持中文输入法与 SYM 标点' },
  L:     { tag: '切设备', title: 'L · 多设备切换列表',     desc: '秒切局域网/Tailscale 下的 Mac 或 Windows' },
  OK:    { tag: '确认',   title: 'OK · 回车 / 结束录音',   desc: '发送 Return，或在免提录音时结束并识别' },
  Z:     { tag: '←',      title: 'Z · 方向 ←',             desc: '发送左方向键' },
  X:     { tag: '↓',      title: 'X · 方向 ↓',             desc: '发送下方向键' },
  C:     { tag: '→',      title: 'C · 方向 →',             desc: '发送右方向键' },
  V:     { tag: '实时麦', title: 'V · 实时麦克风流',       desc: '配合 BlackHole 2ch 实时无线开麦' },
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
function shortName(app) {
  const map = {'Antigravity':'AGY','ChatGPT':'GPT','WeChat':'微信','Google Chrome':'Chrome','Terminal':'终端','Cursor':'Cursor','Visual Studio Code':'VSCode','Safari':'Safari'};
  return map[app] || (app || '').slice(0, 5);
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
function escapeHtml(s) {
  return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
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

/* 弹窗逻辑 */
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
        <div style="font-size:12px;color:#94a3b8;margin-bottom:6px">选择本机已安装应用（已在前台时再按一次自动收纳）</div>
        <select id="mAppSel"></select>
      </div>
    `;
    const sel = document.getElementById('mAppSel');
    list.forEach(a => {
      const opt = document.createElement('option');
      opt.value = a; opt.textContent = a;
      if (a === draft.app) opt.selected = true;
      sel.appendChild(opt);
    });
    if (!draft.app && list.length) draft.app = list[0];
    sel.addEventListener('change', () => {
      draft.app = sel.value;
      document.getElementById('mLabel').value = shortName(sel.value);
    });
  } else if (draft.type === 'key') {
    if (!draft.action) draft.action = 'copy';
    body.innerHTML = `<div style="font-size:12px;color:#94a3b8">选择跨平台语义动作（macOS / Windows 自动适配键码）：</div><div class="preset-grid" id="mSemGrid"></div>`;
    const g = document.getElementById('mSemGrid');
    Object.entries(SEMANTIC_KEYS).forEach(([k, m]) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'p-item' + (draft.action === k ? ' sel' : '');
      btn.innerHTML = `<b>${m.name}</b><span style="color:#94a3b8;font-family:ui-monospace,monospace">${m[HOST_OS]}</span>`;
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
        <input id="mComboKey" value="${escapeHtml(draft.key_char)}" maxlength="10" placeholder="如 C / V / Tab / F5" style="text-transform:uppercase;font-family:ui-monospace,monospace">
      </div>
      <div id="mComboPrev" style="font-size:12px;color:#93c5fd;background:#0b1220;border:1px solid #24334d;padding:7px 10px;border-radius:8px;font-family:ui-monospace,monospace"></div>
    `;
    const modsMeta = [
      {id:'primary', txt:'主修饰 (Mac:Cmd / Win:Ctrl)'},
      {id:'ctrl', txt:'Ctrl'},
      {id:'alt', txt:'Option (Alt)'},
      {id:'shift', txt:'Shift'},
      {id:'meta', txt:'Cmd'}
    ];
    const chips = document.getElementById('mChips');
    const prev = document.getElementById('mComboPrev');
    const updPrev = () => {
      prev.textContent = `Mac: ${formatCombo(draft.mods, draft.key_char, 'mac')}  |  Win: ${formatCombo(draft.mods, draft.key_char, 'win')}`;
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
    kInp.placeholder = '点击此处直接按键盘组合键（如 Cmd+Shift+P）';
    kInp.addEventListener('keydown', (e) => {
      if (['Control','Meta','Alt','Shift'].includes(e.key)) return;
      e.preventDefault();
      const mapSpecial = {
        'Enter':'ENTER', 'Tab':'TAB', ' ':'SPACE', 'Backspace':'BACKSPACE',
        'Escape':'ESC', 'ArrowUp':'UP', 'ArrowDown':'DOWN', 'ArrowLeft':'LEFT', 'ArrowRight':'RIGHT'
      };
      let norm = mapSpecial[e.key] || (/^F([1-9]|1[0-2])$/i.test(e.key) ? e.key.toUpperCase() : (e.key.length === 1 ? e.key.toUpperCase() : ''));
      if (norm) {
        if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) {
          const recMods = [];
          if (e.metaKey) recMods.push('primary');
          if (e.ctrlKey) recMods.push('ctrl');
          if (e.altKey) recMods.push('alt');
          if (e.shiftKey) recMods.push('shift');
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
  // 只保留当前类型的干净字段，彻底消除切类型后的字段残留（P1-16）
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
  // 立即失焦并禁用按钮，文本测试强制不自动回车，防浏览器回车循环自触发（P0-06）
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

/* 原有设备/ASR/配对/自启逻辑 */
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
    desc.textContent = '已就绪 (' + (name || 'BlackHole 2ch') + ') · 掌机按 V 即可实时开麦';
    desc.style.color = '#6ee7b7'; help.style.display = 'none';
    btn.className = 'toggle-btn on'; btn.textContent = '已就绪';
  } else {
    desc.textContent = '未检测到 BlackHole 2ch 虚拟声卡（可选功能，按需安装）';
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
  if (ready) { badge.textContent = '本地离线ASR就绪 (0.3s)'; card.style.display = 'none'; return; }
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
  const axEl = document.getElementById('axStatus');
  if (cfg.ax_trusted) {
    axEl.textContent = '辅助功能: 已授权';
    axEl.style.background = '#064e3b'; axEl.style.color = '#6ee7b7';
  } else {
    axEl.textContent = '辅助功能: 未授权（请到系统设置勾选）';
    axEl.style.background = '#7f1d1d'; axEl.style.color = '#fca5a5';
  }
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
    """常驻内存的本地离线中英混合语音识别器（sherpa-onnx SenseVoice）。"""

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
            print("[ASR] 未找到本地模型文件，可在网页设置页一键安装", flush=True)
            return False
        for _sp in (BASE_DIR / ".venv" / "lib").glob("python*/site-packages"):
            if str(_sp) not in sys.path:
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

    def _install_worker(self):
        try:
            need_pkg = False
            try:
                import sherpa_onnx  # noqa: F401
            except Exception:
                need_pkg = True

            if need_pkg:
                venv_py = BASE_DIR / ".venv" / "bin" / "python"
                if not venv_py.exists():
                    self._set_st(12, "正在创建隔离虚拟环境 .venv…")
                    r = subprocess.run([sys.executable, "-m", "venv", str(BASE_DIR / ".venv")], capture_output=True, text=True, timeout=60)
                    if r.returncode != 0:
                        raise RuntimeError("创建虚拟环境失败: " + (r.stderr or r.stdout)[-180:])
                self._set_st(20, "正在安装离线语音引擎 sherpa-onnx（清华源）…")
                r = subprocess.run(
                    [str(venv_py), "-m", "pip", "install", "-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "sherpa-onnx==2.0.4"],
                    capture_output=True, text=True, timeout=300,
                )
                if r.returncode != 0:
                    self._set_st(24, "清华源失败，正在尝试官方 PyPI…")
                    r = subprocess.run(
                        [str(venv_py), "-m", "pip", "install", "sherpa-onnx==2.0.4"],
                        capture_output=True, text=True, timeout=300,
                    )
                if r.returncode != 0:
                    raise RuntimeError("安装 sherpa-onnx 失败: " + (r.stderr or r.stdout)[-180:])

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

            self._set_st(95, "正在加载本地离线模型到内存…")
            if self._load():
                self._set_st(100, "安装完成！本地离线 ASR 已就绪", "", running=False)
            else:
                self._set_st(0, "", "模型已下载，请重新双击 start_mac.command 即可生效", running=False)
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
    # 1. 优先查物理网卡 en0/en1，避开 Clash/mihomo 等代理 TUN 的 198.18.0.0/15 虚拟网段
    for iface in ("en0", "en1"):
        try:
            r = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=1.0)
            cand = (r.stdout or "").strip()
            if _is_real_lan_ipv4(cand):
                return cand
        except Exception:
            pass
    # 2. 回退 UDP 路由探测（过滤 198.18.0.0/15）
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
    """一次性 6 位配对码管理：仅在配对窗口开启期间允许新掌机通过 /pair 换取 token。"""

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


class MacVirtualMicPlayer:
    """macOS 原生零依赖 CoreAudio + AudioQueue 实时无线麦接收播放引擎（精确输出到 BlackHole / VB-Cable 虚拟声卡）。"""
    def __init__(self):
        self.lock = threading.Lock()
        self.device_name = ""
        self.device_uid = ""
        self.ready = False
        self._queue = None
        self._bufs = []
        self._cb_ref = None
        self._pcm_q = queue.Queue(maxsize=24)
        self._active = False
        self._last_feed = 0.0
        self._at = None
        self._ca = None
        self._cf = None
        try:
            self._ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
            self._at = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
            self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except Exception:
            pass
        self.detect()

    @staticmethod
    def _fourcc(s: str) -> int:
        return (ord(s[0]) << 24) | (ord(s[1]) << 16) | (ord(s[2]) << 8) | ord(s[3])

    def detect(self) -> bool:
        """枚举 macOS 音频设备，查找 BlackHole / VB-Cable 等虚拟声卡输出设备 UID。"""
        if not (self._ca and self._cf):
            self.ready = False
            return False
        try:
            class _AOPA(ctypes.Structure):
                _fields_ = [("mSelector", ctypes.c_uint32), ("mScope", ctypes.c_uint32), ("mElement", ctypes.c_uint32)]
            self._ca.AudioObjectGetPropertyDataSize.argtypes = [ctypes.c_uint32, ctypes.POINTER(_AOPA), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            self._ca.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_AOPA), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
            self._cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
            self._cf.CFStringGetCString.restype = ctypes.c_bool
            self._cf.CFRelease.argtypes = [ctypes.c_void_p]

            addr = _AOPA(self._fourcc("dev#"), self._fourcc("glob"), 0)
            sz = ctypes.c_uint32(0)
            if self._ca.AudioObjectGetPropertyDataSize(1, ctypes.byref(addr), 0, None, ctypes.byref(sz)) != 0 or sz.value < 4:
                self.ready = False
                return False
            cnt = sz.value // 4
            devs = (ctypes.c_uint32 * cnt)()
            self._ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(sz), devs)

            def _get_str(dev_id, sel):
                a = _AOPA(self._fourcc(sel), self._fourcc("glob"), 0)
                ref = ctypes.c_void_p(0)
                s = ctypes.c_uint32(ctypes.sizeof(ref))
                if self._ca.AudioObjectGetPropertyData(dev_id, ctypes.byref(a), 0, None, ctypes.byref(s), ctypes.byref(ref)) != 0 or not ref.value:
                    return ""
                buf = ctypes.create_string_buffer(256)
                self._cf.CFStringGetCString(ref, buf, 256, 0x08000100)
                self._cf.CFRelease(ref)
                return buf.value.decode("utf-8", "ignore")

            for d in devs:
                name = _get_str(d, "lnam")
                uid = _get_str(d, "uid ")
                nl = name.lower()
                if any(k in nl for k in ("blackhole", "vb-cable", "soundflower", "loopback", "virtual")):
                    self.device_name = name
                    self.device_uid = uid
                    self.ready = True
                    return True
        except Exception as e:
            _LOG.warning("[VirtualMic] detect error: %s", e)
        self.device_name = ""
        self.device_uid = ""
        self.ready = False
        return False

    def _start_queue_locked(self) -> bool:
        if self._active:
            return True
        if not self.ready and not self.detect():
            return False
        try:
            class _ASBD(ctypes.Structure):
                _fields_ = [
                    ("mSampleRate", ctypes.c_double),
                    ("mFormatID", ctypes.c_uint32),
                    ("mFormatFlags", ctypes.c_uint32),
                    ("mBytesPerPacket", ctypes.c_uint32),
                    ("mFramesPerPacket", ctypes.c_uint32),
                    ("mBytesPerFrame", ctypes.c_uint32),
                    ("mChannelsPerFrame", ctypes.c_uint32),
                    ("mBitsPerChannel", ctypes.c_uint32),
                    ("mReserved", ctypes.c_uint32),
                ]
            class _AQBuf(ctypes.Structure):
                _fields_ = [
                    ("mAudioDataBytesCapacity", ctypes.c_uint32),
                    ("mAudioData", ctypes.c_void_p),
                    ("mAudioDataByteSize", ctypes.c_uint32),
                    ("mUserData", ctypes.c_void_p),
                    ("mPacketDescriptionCapacity", ctypes.c_uint32),
                    ("mPacketDescriptions", ctypes.c_void_p),
                    ("mPacketDescriptionCount", ctypes.c_uint32),
                ]
            # 16kHz 16-bit Signed Int Packed Mono PCM
            fmt = _ASBD(16000.0, self._fourcc("lpcm"), 12, 2, 1, 2, 1, 16, 0)
            CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_AQBuf))
            silence = b"\x00" * 640

            def _cb(_ud, q_ref, buf_ptr):
                if not self._active:
                    return
                try:
                    chunk = self._pcm_q.get_nowait()
                except queue.Empty:
                    chunk = silence
                n = min(len(chunk), buf_ptr.contents.mAudioDataBytesCapacity)
                ctypes.memmove(buf_ptr.contents.mAudioData, chunk, n)
                buf_ptr.contents.mAudioDataByteSize = n
                self._at.AudioQueueEnqueueBuffer(q_ref, buf_ptr, 0, None)

            self._cb_ref = CB_TYPE(_cb)
            self._at.AudioQueueNewOutput.argtypes = [ctypes.POINTER(_ASBD), CB_TYPE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
            self._at.AudioQueueSetProperty.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
            self._at.AudioQueueAllocateBuffer.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.POINTER(_AQBuf))]
            self._at.AudioQueueEnqueueBuffer.argtypes = [ctypes.c_void_p, ctypes.POINTER(_AQBuf), ctypes.c_uint32, ctypes.c_void_p]
            self._at.AudioQueueStart.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self._at.AudioQueueStop.argtypes = [ctypes.c_void_p, ctypes.c_bool]
            self._at.AudioQueueDispose.argtypes = [ctypes.c_void_p, ctypes.c_bool]
            self._cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
            self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p

            q_ref = ctypes.c_void_p(0)
            if self._at.AudioQueueNewOutput(ctypes.byref(fmt), self._cb_ref, None, None, None, 0, ctypes.byref(q_ref)) != 0:
                return False
            # 精确绑定到虚拟声卡 UID（强校验：绑定失败立刻中止，绝不允许回退到本机扬声器产生回声）
            self._at.AudioQueueSetProperty.restype = ctypes.c_int32
            uid_cf = self._cf.CFStringCreateWithCString(None, self.device_uid.encode("utf-8"), 0x08000100)
            if not uid_cf:
                self._at.AudioQueueDispose(q_ref, True)
                return False
            uid_ptr = ctypes.c_void_p(uid_cf)
            bind_rc = self._at.AudioQueueSetProperty(q_ref, self._fourcc("aqcd"), ctypes.byref(uid_ptr), ctypes.sizeof(uid_ptr))
            self._cf.CFRelease(uid_cf)
            if bind_rc != 0:
                _LOG.warning("[VirtualMic] 绑定虚拟声卡失败(rc=%d)，已中止以防扬声器回声", bind_rc)
                self._at.AudioQueueDispose(q_ref, True)
                return False

            # 清空上次残留 PCM，逐条校验缓冲分配与启动返回值，失败完整回滚（P1-02）
            while True:
                try:
                    self._pcm_q.get_nowait()
                except queue.Empty:
                    break
            self._at.AudioQueueAllocateBuffer.restype = ctypes.c_int32
            self._at.AudioQueueEnqueueBuffer.restype = ctypes.c_int32
            self._at.AudioQueueStart.restype = ctypes.c_int32
            bufs = []
            for _ in range(4):
                bptr = ctypes.POINTER(_AQBuf)()
                if self._at.AudioQueueAllocateBuffer(q_ref, 640, ctypes.byref(bptr)) != 0 or not bptr:
                    self._at.AudioQueueDispose(q_ref, True)
                    return False
                ctypes.memset(bptr.contents.mAudioData, 0, 640)
                bptr.contents.mAudioDataByteSize = 640
                bufs.append(bptr)
                if self._at.AudioQueueEnqueueBuffer(q_ref, bptr, 0, None) != 0:
                    self._at.AudioQueueDispose(q_ref, True)
                    return False
            self._queue = q_ref
            self._bufs = bufs
            self._active = True
            start_rc = self._at.AudioQueueStart(q_ref, None)
            if start_rc != 0:
                self._active = False
                self._at.AudioQueueDispose(q_ref, True)
                self._queue = None
                self._bufs = []
                _LOG.warning("[VirtualMic] AudioQueueStart 失败(rc=%d)", start_rc)
                return False
            _LOG.info("[VirtualMic] 已启动实时无线麦 -> %s", self.device_name)
            return True
        except Exception as e:
            _LOG.warning("[VirtualMic] start error: %s", e)
            self._active = False
            return False

    def feed(self, pcm_bytes: bytes):
        if not pcm_bytes:
            return
        self._last_feed = time.monotonic()
        if not self._active:
            with self.lock:
                if not self._start_queue_locked():
                    return
        try:
            self._pcm_q.put_nowait(pcm_bytes)
        except queue.Full:
            try:
                self._pcm_q.get_nowait()
                self._pcm_q.put_nowait(pcm_bytes)
            except Exception:
                pass

    def check_idle(self):
        if self._active and (time.monotonic() - self._last_feed) > 2.0:
            with self.lock:
                if self._active and (time.monotonic() - self._last_feed) > 2.0:
                    self._active = False
                    try:
                        if self._queue:
                            self._at.AudioQueueStop(self._queue, True)
                            self._at.AudioQueueDispose(self._queue, True)
                    except Exception:
                        pass
                    self._queue = None
                    self._bufs = []
                    _LOG.info("[VirtualMic] 无线麦空闲已自动休眠")


VIRTUAL_MIC = MacVirtualMicPlayer()


def start_udp_discovery(cfg: dict):
    """局域网 UDP 广播发现与 HMAC 签名飞鼠监听（发现回包绝不泄露 token）。"""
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
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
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
                            # 防重放且容忍重连后新会话序号跳跃（>1000 帧即视为新通话）
                            if last_vau_seq < 0 or vseq > last_vau_seq or (last_vau_seq - vseq) > 1000:
                                last_vau_seq = vseq
                                VIRTUAL_MIC.feed(pcm)
                    continue
                if data.strip() == b"VIBE_REMOTE_DISCOVER":
                    resp = json.dumps({
                        "host": socket.gethostname().replace(".local", ""),
                        "os": "mac",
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
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_PATH)


LAUNCH_AGENT_PLIST = Path.home() / "Library" / "LaunchAgents" / "com.cardputer.viberemote.plist"


def get_autostart() -> bool:
    return LAUNCH_AGENT_PLIST.exists()


def set_autostart(enabled: bool) -> tuple:
    try:
        if enabled:
            LAUNCH_AGENT_PLIST.parent.mkdir(parents=True, exist_ok=True)
            script_path = xml_escape(str(Path(__file__).resolve()))
            log_path = xml_escape(str(BASE_DIR / "vibe_remote_mac.log"))
            plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.cardputer.viberemote</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>{script_path}</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
  <key>StandardOutPath</key><string>{log_path}</string>
  <key>StandardErrorPath</key><string>{log_path}</string>
</dict>
</plist>
"""
            LAUNCH_AGENT_PLIST.write_text(plist, encoding="utf-8")
            return True, "已开启 Mac 开机自动后台启动"
        else:
            if LAUNCH_AGENT_PLIST.exists():
                LAUNCH_AGENT_PLIST.unlink()
            return True, "已关闭开机自动启动"
    except Exception as e:
        return False, str(e)


def run_osascript(script: str) -> tuple:
    try:
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout).strip()
        return True, proc.stdout.strip()
    except subprocess.TimeoutExpired:
        return False, "osascript timeout"
    except Exception as e:
        return False, str(e)


_FRONT_CACHE = ("", 0.0)


def get_frontmost_app(use_cache: bool = True) -> str:
    """用 macOS 原生 lsappinfo 9ms 实时获取当前前台应用的英文 .app 名（优先取 bundlepath 的 .stem，彻底消除「微信 vs WeChat」「终端 vs Terminal」等中英文显示名不一致问题）。"""
    global _FRONT_CACHE
    now = time.monotonic()
    if use_cache and (now - _FRONT_CACHE[1]) < 1.5:
        return _FRONT_CACHE[0]
    name = ""
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=1.5).stdout.strip()
        if asn:
            info = subprocess.run(
                ["lsappinfo", "info", "-only", "bundlepath", "-only", "name", asn],
                capture_output=True, text=True, timeout=1.5,
            ).stdout
            disp_name = ""
            for line in info.splitlines():
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip()
                if "bundlepath" in k.lower() and v.endswith(".app"):
                    name = Path(v).stem
                    break
                elif "name" in k.lower() and v:
                    disp_name = v
            if not name:
                name = disp_name
    except Exception:
        name = ""
    if not name:
        ok, front = run_osascript(
            'tell application "System Events" to get name of first process whose frontmost is true'
        )
        name = front if ok else ""
    _FRONT_CACHE = (name, now)
    return name


def list_installed_apps() -> list:
    """自动扫描本机已安装的 macOS 应用，下拉选择确保 100% 可切换、不输错名。"""
    priority = [
        "Antigravity", "ChatGPT", "Codex", "Cursor", "Visual Studio Code",
        "WeChat", "Google Chrome", "Safari", "Terminal", "iTerm", "Warp",
        "Claude", "Notion", "Slack", "Feishu", "Lark", "DingTalk",
    ]
    found = set()
    dirs = [
        Path("/Applications"),
        Path.home() / "Applications",
        Path("/System/Applications"),
        Path("/System/Applications/Utilities"),
    ]
    for d in dirs:
        if not d.exists():
            continue
        try:
            for item in d.iterdir():
                if item.suffix == ".app":
                    found.add(item.stem)
        except Exception:
            pass
    ordered = [a for a in priority if a in found]
    rest = sorted(a for a in found if a not in ordered)
    return ordered + rest


def _focus_ax_textarea(app_name: str) -> bool:
    """尝试通过 macOS Accessibility 将焦点置入目标应用最底部的多行聊天输入框 (AXTextArea)，严格释放 CF 引用并限时 0.8s。"""
    app_el = None
    target = None
    preferred = None
    owned = []

    def cfstr(s: str):
        return _CF.CFStringCreateWithCString(None, s.encode("utf-8"), 0x08000100)

    def py_str(ref) -> str:
        if not ref:
            return ""
        buf = ctypes.create_string_buffer(256)
        return buf.value.decode("utf-8", "ignore") if _CF.CFStringGetCString(ref, buf, 256, 0x08000100) else ""

    def get_attr(el, name: str):
        out = ctypes.c_void_p()
        k = cfstr(name)
        err = _AS.AXUIElementCopyAttributeValue(el, k, ctypes.byref(out))
        _CF.CFRelease(k)
        return out.value if err == 0 and out.value else None

    try:
        ps = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=2).stdout
        pid = None
        needle = f"/{app_name}.app/Contents/MacOS/"
        for line in ps.splitlines():
            if needle in line and "Helper" not in line:
                parts = line.strip().split(None, 1)
                if parts and parts[0].isdigit():
                    pid = int(parts[0])
                    break
        if not pid:
            return False

        app_el = _AS.AXUIElementCreateApplication(pid)
        if not app_el:
            return False
        _AS.AXUIElementSetMessagingTimeout(app_el, ctypes.c_float(0.3))
        k_man = cfstr("AXManualAccessibility")
        _AS.AXUIElementSetAttributeValue(app_el, k_man, _kCFBooleanTrue)
        _CF.CFRelease(k_man)

        # 0. 若当前焦点本身已是 AXTextArea，直接复用（0ms 返回）
        cur_foc = get_attr(app_el, "AXFocusedUIElement")
        if cur_foc:
            owned.append(cur_foc)
            fr_ref = get_attr(cur_foc, "AXRole")
            fr = py_str(fr_ref)
            if fr_ref:
                _CF.CFRelease(fr_ref)
            if fr == "AXTextArea":
                return True

        wins = get_attr(app_el, "AXWindows")
        if not wins:
            return False
        owned.append(wins)
        if _CF.CFArrayGetCount(wins) == 0:
            return False

        # Electron/Chromium 应用（如 Antigravity/Cursor/VS Code）DOM 嵌套较深（实测约 35 层、~2000 节点）
        deadline = time.monotonic() + 1.0
        first_win = _CF.CFArrayGetValueAtIndex(wins, 0)
        q = [(first_win, 0)]
        visited = 0
        preferred = None
        chat_kw = ("消息", "输入", "chat", "message", "ask", "prompt", "composer")
        while q and visited < 4000 and time.monotonic() < deadline:
            el, d = q.pop(0)
            visited += 1
            role_ref = get_attr(el, "AXRole")
            role = py_str(role_ref)
            if role_ref:
                _CF.CFRelease(role_ref)
            if role == "AXTextArea":
                if target:
                    _CF.CFRelease(target)
                target = _CF.CFRetain(el)
                desc_ref = get_attr(el, "AXDescription")
                desc_s = py_str(desc_ref).lower()
                if desc_ref:
                    _CF.CFRelease(desc_ref)
                if any(kw in desc_s for kw in chat_kw):
                    if preferred:
                        _CF.CFRelease(preferred)
                    preferred = _CF.CFRetain(el)
            if d < 45:
                ch = get_attr(el, "AXChildren")
                if ch:
                    owned.append(ch)
                    cnt = min(_CF.CFArrayGetCount(ch), 80)
                    for i in range(cnt):
                        child = _CF.CFArrayGetValueAtIndex(ch, i)
                        if child:
                            q.append((child, d + 1))

        pick = preferred or target
        if pick:
            k_foc = cfstr("AXFocused")
            err = _AS.AXUIElementSetAttributeValue(pick, k_foc, _kCFBooleanTrue)
            _CF.CFRelease(k_foc)
            return err == 0
        return False
    except Exception:
        return False
    finally:
        if preferred:
            _CF.CFRelease(preferred)
        if target:
            _CF.CFRelease(target)
        for ref in owned:
            _CF.CFRelease(ref)
        if app_el:
            _CF.CFRelease(app_el)


_TERMINAL_APPS = {
    "terminal", "iterm2", "iterm", "warp", "ghostty",
    "alacritty", "kitty", "wezterm", "wezterm-gui", "hyper", "tabby", "rio",
}

_AI_APPROVE_DENY_WORDS = (
    "always", "auto", "forever", "never", "don't ask", "do not ask", "remember",
    "delete", "remove", "trash", "overwrite", "reset",
    "close", "quit", "exit", "settings", "preferences", "install", "update",
    "running", "loading", "processing", "pending", "waiting",
    "始终", "总是", "永久", "自动", "不再询问", "记住", "覆盖", "重置",
    "删除", "移除", "关闭", "退出", "设置",
    "运行中", "正在", "加载中", "等待",
)

_AI_APPROVE_TIERS = (
    (100, (
        "submit", "提交",
        "allow once", "allow this", "allow this command", "allow for this chat",
        "approve once", "yes, proceed", "allow", "approve", "proceed",
        "run command", "run",
        "是，仅允许本次", "允许一次", "允许本次", "仅允许", "仅此一次", "允许此命令", "允许运行", "允许",
        "同意", "批准", "运行命令", "运行", "执行",
    )),
    (85, (
        "accept all", "accept changes", "accept", "keep all", "keep",
        "apply", "confirm", "全部接受", "接受", "保留", "应用", "确认",
    )),
    (70, (
        "continue", "yes", "ok", "继续", "确定",
    )),
)

_AI_REJECT_TIERS = (
    (100, (
        "reject all", "reject", "deny", "decline", "disallow",
        "don't allow", "do not allow", "全部拒绝", "拒绝此命令", "拒绝", "不允许", "不同意",
    )),
    (95, (
        "skip", "跳过",
    )),
    (85, (
        "discard", "cancel", "no", "放弃", "取消", "否",
    )),
)

_SHORTCUT_HINT_RE = re.compile(r"[\(\[（【][^)\]）】]{1,20}[\)\]）】]|[⌘⌥⌃⇧⏎↩↵⌅]+|\b(?:cmd|ctrl|alt|opt|shift|enter|return|esc)\b", re.I)
_LEADING_NUM_RE = re.compile(r"^\s*(?:[\(\[]?\d+[\)\]\.、:\-\s]+)")


def _normalize_btn_text(raw: str) -> str:
    s = _LEADING_NUM_RE.sub("", raw or "")
    s = _SHORTCUT_HINT_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _score_review_button(raw_label: str, approve: bool) -> int:
    """对候选按钮文案打分；返回 0 表示不匹配或命中安全黑名单。"""
    norm = _normalize_btn_text(raw_label)
    if not norm or len(norm) > 36:
        return 0
    if any(bad in norm for bad in _AI_APPROVE_DENY_WORDS):
        return 0
    tiers = _AI_APPROVE_TIERS if approve else _AI_REJECT_TIERS
    for score, words in tiers:
        for w in words:
            if norm == w:
                return score + 10
            if w.isascii() and norm.startswith(w + " "):
                return score
    return 0


def _get_frontmost_app_and_pid() -> tuple:
    """实时获取当前前台应用的 (英文名, pid)，耗时约 9ms。"""
    name = ""
    pid = None
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=1.5).stdout.strip()
        if asn:
            info = subprocess.run(
                ["lsappinfo", "info", "-only", "pid", "-only", "bundlepath", "-only", "name", asn],
                capture_output=True, text=True, timeout=1.5,
            ).stdout
            disp_name = ""
            for line in info.splitlines():
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                kl = k.strip().lower()
                v = v.strip().strip('"').strip()
                if "pid" in kl and v.isdigit():
                    pid = int(v)
                elif "bundlepath" in kl and v.endswith(".app"):
                    name = Path(v).stem
                elif "name" in kl and v and not disp_name:
                    disp_name = v
            if not name:
                name = disp_name
    except Exception:
        pass
    if not name:
        name = get_frontmost_app(use_cache=False)
    return name, pid


_AI_IDE_PROCESS_NAMES = ("Antigravity", "Codex", "ChatGPT", "Claude", "Cursor", "Visual Studio Code", "Code", "Windsurf", "Trae", "Zed")


def _is_focused_in_ide_terminal(pid: int) -> bool:
    """检测当前焦点是否位于 IDE 内置终端（如 VS Code / Cursor / Antigravity 底部终端跑 Codex/Claude CLI）。"""
    if not pid or not is_ax_trusted():
        return False
    app_el = None
    foc = None
    try:
        app_el = _AS.AXUIElementCreateApplication(pid)
        if not app_el:
            return False
        _AS.AXUIElementSetMessagingTimeout(app_el, ctypes.c_float(0.15))
        out = ctypes.c_void_p()
        k_foc = _CF.CFStringCreateWithCString(None, b"AXFocusedUIElement", 0x08000100)
        err = _AS.AXUIElementCopyAttributeValue(app_el, k_foc, ctypes.byref(out))
        _CF.CFRelease(k_foc)
        if err != 0 or not out.value:
            return False
        foc = out.value
        for attr in (b"AXDescription", b"AXTitle", b"AXHelp"):
            o2 = ctypes.c_void_p()
            k = _CF.CFStringCreateWithCString(None, attr, 0x08000100)
            e2 = _AS.AXUIElementCopyAttributeValue(foc, k, ctypes.byref(o2))
            _CF.CFRelease(k)
            if e2 == 0 and o2.value:
                buf = ctypes.create_string_buffer(256)
                s = buf.value.decode("utf-8", "ignore").lower() if _CF.CFStringGetCString(o2.value, buf, 256, 0x08000100) else ""
                _CF.CFRelease(o2.value)
                if "terminal" in s or "终端" in s or "xterm" in s:
                    return True
        return False
    except Exception:
        return False
    finally:
        if foc:
            _CF.CFRelease(foc)
        if app_el:
            _CF.CFRelease(app_el)


def _find_running_ide_pids(exclude_pid: int = None) -> list:
    """查找当前正在运行的常见 AI IDE 进程 (name, pid)，用于当前前台非 IDE 时隔空点审核。"""
    found = []
    seen_pids = set()
    if exclude_pid:
        seen_pids.add(exclude_pid)
    try:
        ps = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=1.5).stdout
        for ide in _AI_IDE_PROCESS_NAMES:
            needle = f"/{ide}.app/Contents/MacOS/"
            for line in ps.splitlines():
                if needle in line and "Helper" not in line and "Crashpad" not in line:
                    parts = line.strip().split(None, 1)
                    if parts and parts[0].isdigit():
                        p = int(parts[0])
                        if p not in seen_pids:
                            seen_pids.add(p)
                            found.append((ide, p))
                        break
    except Exception:
        pass
    return found


def _click_ax_review_button(pid: int, approve: bool, app_name: str = "") -> tuple:
    """通过 macOS Accessibility 在指定进程窗口内查找 AI 审核按钮并直接 AXPress 点击。"""
    if not pid or not is_ax_trusted():
        return False, ""

    app_el = None
    best_btn = None
    best_score = 0
    best_label = ""
    owned = []

    def cfstr(s: str):
        return _CF.CFStringCreateWithCString(None, s.encode("utf-8"), 0x08000100)

    def py_str(ref) -> str:
        if not ref:
            return ""
        buf = ctypes.create_string_buffer(256)
        return buf.value.decode("utf-8", "ignore") if _CF.CFStringGetCString(ref, buf, 256, 0x08000100) else ""

    def get_attr(el, name: str):
        out = ctypes.c_void_p()
        k = cfstr(name)
        err = _AS.AXUIElementCopyAttributeValue(el, k, ctypes.byref(out))
        _CF.CFRelease(k)
        return out.value if err == 0 and out.value else None

    def get_btn_label(el) -> str:
        for attr in ("AXTitle", "AXDescription", "AXHelp"):
            ref = get_attr(el, attr)
            s = py_str(ref).strip()
            if ref:
                _CF.CFRelease(ref)
            if s:
                return s
        # 递归 3 层提取 Electron/React 按钮内部嵌套的 <div><span> 文本
        parts = []
        sub_q = [(el, 0)]
        sub_seen = 0
        while sub_q and sub_seen < 24 and len(parts) < 4:
            node, sd = sub_q.pop(0)
            sub_seen += 1
            ch = get_attr(node, "AXChildren")
            if not ch:
                continue
            owned.append(ch)
            cnt = min(_CF.CFArrayGetCount(ch), 12)
            for i in range(cnt):
                c = _CF.CFArrayGetValueAtIndex(ch, i)
                if not c:
                    continue
                got = ""
                for attr in ("AXValue", "AXTitle", "AXDescription"):
                    ref = get_attr(c, attr)
                    s = py_str(ref).strip()
                    if ref:
                        _CF.CFRelease(ref)
                    if s:
                        got = s
                        break
                if got:
                    parts.append(got)
                elif sd < 3:
                    sub_q.append((c, sd + 1))
        return " ".join(parts)

    try:
        app_el = _AS.AXUIElementCreateApplication(pid)
        if not app_el:
            return False, ""
        _AS.AXUIElementSetMessagingTimeout(app_el, ctypes.c_float(0.3))
        k_man = cfstr("AXManualAccessibility")
        _AS.AXUIElementSetAttributeValue(app_el, k_man, _kCFBooleanTrue)
        _CF.CFRelease(k_man)

        root_win = get_attr(app_el, "AXFocusedWindow")
        if root_win:
            owned.append(root_win)
        else:
            wins = get_attr(app_el, "AXWindows")
            if wins:
                owned.append(wins)
                if _CF.CFArrayGetCount(wins) > 0:
                    root_win = _CF.CFArrayGetValueAtIndex(wins, 0)
        if not root_win:
            return False, ""

        wtitle_ref = get_attr(root_win, "AXTitle")
        wtitle = py_str(wtitle_ref)
        if wtitle_ref:
            _CF.CFRelease(wtitle_ref)
        # 跳过本工具自己的网页设置控制台，避免浪费时间或误匹配
        if "Cardputer Vibe Remote" in wtitle:
            return False, ""

        deadline = time.monotonic() + 1.2
        q = [(root_win, 0)]
        visited = 0
        seen_labels = []
        disabled_submit_btn = None
        disabled_submit_lbl = ""
        rec_option_btn = None
        while q and visited < 10000 and time.monotonic() < deadline:
            el, d = q.pop(0)
            visited += 1
            role_ref = get_attr(el, "AXRole")
            role = py_str(role_ref)
            if role_ref:
                _CF.CFRelease(role_ref)

            if role in ("AXButton", "AXMenuButton", "AXPopUpButton", "AXRadioButton", "AXMenuItem"):
                en_ref = get_attr(el, "AXEnabled")
                enabled = True
                if en_ref:
                    enabled = bool(_CF.CFBooleanGetValue(en_ref))
                    _CF.CFRelease(en_ref)
                lbl = get_btn_label(el)
                if approve and enabled and not rec_option_btn and lbl:
                    ll = lbl.lower()
                    if "(recommended)" in ll or "recommended" in ll or "推荐" in lbl:
                        rec_option_btn = _CF.CFRetain(el)
                if not enabled:
                    if approve and not disabled_submit_btn and lbl:
                        norm_l = _normalize_btn_text(lbl)
                        if norm_l in ("submit", "提交"):
                            disabled_submit_btn = _CF.CFRetain(el)
                            disabled_submit_lbl = lbl
                    continue
                if lbl:
                    seen_labels.append(lbl[:24])
                sc = _score_review_button(lbl, approve)
                # 子节点倒序遍历，越靠后/越新的浮层和底部审核卡片越先命中，高优先级直接采用
                if sc > best_score:
                    if best_btn:
                        _CF.CFRelease(best_btn)
                    best_btn = _CF.CFRetain(el)
                    best_score = sc
                    best_label = lbl
                    if best_score >= 110:
                        break
                continue

            if d < 45:
                ch = get_attr(el, "AXChildren")
                if ch:
                    owned.append(ch)
                    cnt = min(_CF.CFArrayGetCount(ch), 80)
                    for i in range(cnt - 1, -1, -1):
                        child = _CF.CFArrayGetValueAtIndex(ch, i)
                        if child:
                            q.append((child, d + 1))

        # 多选题卡片：若「提交」因未选选项处于禁用态，自动先点 (Recommended)/推荐 项，再点提交
        if not best_btn and disabled_submit_btn and rec_option_btn:
            k_press = cfstr("AXPress")
            _AS.AXUIElementPerformAction(rec_option_btn, k_press)
            time.sleep(0.12)
            err = _AS.AXUIElementPerformAction(disabled_submit_btn, k_press)
            _CF.CFRelease(k_press)
            if err == 0:
                short_lbl = re.sub(r"\s+", " ", disabled_submit_lbl).strip()[:12]
                return True, f"已选推荐+{short_lbl}"

        if best_btn:
            k_press = cfstr("AXPress")
            err = _AS.AXUIElementPerformAction(best_btn, k_press)
            _CF.CFRelease(k_press)
            if err == 0:
                short_lbl = re.sub(r"\s+", " ", best_label).strip()[:16]
                return True, f"已点击: {short_lbl}"
            _LOG.info("[AI审核] AXPress 失败 app=%s err=%s label=%r", app_name, err, best_label)
        else:
            _LOG.info("[AI审核] 未命中(%s) app=%s win=%r visited=%d btns=%d tail=%s",
                      "同意" if approve else "拒绝", app_name, wtitle[:24], visited, len(seen_labels), seen_labels[-15:])
        return False, ""
    except Exception:
        return False, ""
    finally:
        if disabled_submit_btn:
            _CF.CFRelease(disabled_submit_btn)
        if rec_option_btn:
            _CF.CFRelease(rec_option_btn)
        if best_btn:
            _CF.CFRelease(best_btn)
        for ref in owned:
            _CF.CFRelease(ref)
        if app_el:
            _CF.CFRelease(app_el)


_REVIEW_LOCK = threading.Lock()


def ai_review_action(approve: bool) -> tuple:
    """智能一键同意 / 拒绝 AI 审核：
    - 终端（Claude Code / Codex 等）：Enter / Esc；
    - IDE / 桌面 AI（Antigravity / Cursor / VS Code / Windsurf 等）：优先 AX 精准点击审核按钮（提交/Submit/跳过/Allow/Run 等，支持跨窗口隔空点击），未命中兜底 Cmd+Enter / Esc。
    """
    if not _REVIEW_LOCK.acquire(blocking=False):
        return True, "审核处理中..."
    try:
        app_name, pid = _get_frontmost_app_and_pid()
        app_l = app_name.lower()
        if app_l in _TERMINAL_APPS or (pid and _is_focused_in_ide_terminal(pid)):
            if approve:
                ok, msg = send_cg_key(36, 0)
                _LOG.info("[AI审核] 终端确认 (%s) -> Enter", app_name)
                return (True, "终端确认 (Enter)") if ok else (False, msg)
            ok, msg = send_cg_key(53, 0)
            _LOG.info("[AI审核] 终端取消 (%s) -> Esc", app_name)
            return (True, "终端取消 (Esc)") if ok else (False, msg)

        if pid:
            clicked, label_msg = _click_ax_review_button(pid, approve, app_name=app_name)
            if clicked:
                _LOG.info("[AI审核] %s (%s) -> %s", "同意" if approve else "拒绝", app_name, label_msg)
                return True, label_msg

        # 若前台是浏览器/微信等非 AI 应用窗口，才自动扫描正在运行的 AI IDE 窗口实现隔空点审核；
        # 若前台本身已是 AI 应用（如 Codex/ChatGPT），直接快速走快捷键兜底，避免多耗 1 秒扫别的窗口
        is_front_ai = any(ide.lower() in app_l for ide in _AI_IDE_PROCESS_NAMES)
        if not is_front_ai:
            for ide_name, ide_pid in _find_running_ide_pids(exclude_pid=pid):
                clicked, label_msg = _click_ax_review_button(ide_pid, approve, app_name=ide_name)
                if clicked:
                    _LOG.info("[AI审核] 隔空%s (%s) -> %s", "同意" if approve else "拒绝", ide_name, label_msg)
                    return True, label_msg

        # 兜底通用快捷键：同意 Cmd+Enter，拒绝 Esc
        if approve:
            ok, msg = send_cg_key(36, 0x100000)
            return (True, "已发 Cmd+Enter") if ok else (False, msg)
        ok, msg = send_cg_key(53, 0)
        return (True, "已发 Esc") if ok else (False, msg)
    finally:
        _REVIEW_LOCK.release()


_LAST_SWITCH_APP = ""
_LAST_SWITCH_AT = 0.0


def switch_app(app_name: str) -> tuple:
    global _LAST_SWITCH_APP, _LAST_SWITCH_AT
    with INJECT_LOCK:
        now = time.monotonic()
        front = get_frontmost_app(use_cache=False)
        low = app_name.strip().lower()
        safe_app = app_name.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")

        # 1. 若该应用当前已在最前台（严格匹配进程名，且距上次切入 >0.35s 防抖），直接发原生 Cmd+H 瞬间收纳！
        if front:
            fl = front.strip().lower()
            is_same = (fl == low) or (fl.replace(" ", "") == low.replace(" ", ""))
            if is_same and fl != "finder":
                if not (_LAST_SWITCH_APP == low and (now - _LAST_SWITCH_AT) < 0.35):
                    _send_cg_key_unlocked(4, 0x100000)  # keyCode 4 = 'h', 0x100000 = Command (原生 Cmd+H 100% 瞬间隐藏)
                    _LAST_SWITCH_APP = ""
                    _LAST_SWITCH_AT = now
                    _LOG.info("[Switch] Toggle 收纳(Cmd+H): %s (front=%s)", app_name, front)
                    return True, f"已收纳 {app_name}"

        # 2. 优先精确查找正在运行的同名进程并获取其真实 Bundle ID + 取消隐藏 + 恢复最小化窗口 + 置顶
        ok_bid, bid = run_osascript(
            f'tell application "System Events"\n'
            f'  set matched to every process whose name is "{safe_app}" and background only is false\n'
            f'  if (count of matched) > 0 then\n'
            f'    set p to item 1 of matched\n'
            f'    set visible of p to true\n'
            f'    set frontmost of p to true\n'
            f'    try\n'
            f'      repeat with w in windows of p\n'
            f'        try\n'
            f'          if value of attribute "AXMinimized" of w is true then\n'
            f'            set value of attribute "AXMinimized" of w to false\n'
            f'          end if\n'
            f'          perform action "AXRaise" of w\n'
            f'        end try\n'
            f'      end repeat\n'
            f'    end try\n'
            f'    try\n'
            f'      return bundle identifier of p\n'
            f'    on error\n'
            f'      return "RUNNING"\n'
            f'    end try\n'
            f'  end if\n'
            f'end tell\n'
            f'return ""'
        )
        bid = (bid or "").strip() if ok_bid else ""
        if bid and bid not in ("RUNNING", "missing value"):
            # 用 macOS 原生 open -b <bundle_id> 唤醒：零 AppleEvents 自动化权限门槛、100% 绕开汉化启动器、强制恢复隐藏/最小化窗口！
            try:
                subprocess.run(["open", "-b", bid], capture_output=True, text=True, timeout=5)
            except Exception as e:
                _LOG.warning("[Switch] open -b 失败: %s -> %s", bid, e)
        elif not bid:
            # 进程未运行：优先用 /Applications/<app_name>.app 绝对路径精确启动
            exact_app = f"/Applications/{app_name}.app"
            target_arg = exact_app if os.path.exists(exact_app) else app_name
            try:
                proc = subprocess.run(["open", "-a", target_arg], capture_output=True, text=True, timeout=5)
                if proc.returncode != 0:
                    _LOG.warning("[Switch] open -a 失败: %s -> %s", target_arg, proc.stderr)
                    return False, (proc.stderr or f"无法打开 {app_name}").strip()
            except Exception as e:
                return False, str(e)
        _LAST_SWITCH_APP = low
        _LAST_SWITCH_AT = time.monotonic()
        _LOG.info("[Switch] 唤醒: %s (prev_front=%s, bid=%s)", app_name, front, bid)
        # 切换后稍等窗口激活，通过无障碍 AX 静默聚焦聊天输入框（不再盲发 Cmd+L 避免触发系统「咚」无效键提示音）
        time.sleep(0.16)
        if any(k in low for k in ("antigravity", "cursor", "chatgpt", "wechat", "claude", "slack", "feishu", "lark", "dingtalk")):
            _focus_ax_textarea(app_name)
        return True, f"已切换到 {app_name}"


def paste_text(text: str, auto_enter: bool = False) -> tuple:
    if not text:
        return True, "空文本"
    with INJECT_LOCK:
        try:
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=3)
        except Exception as e:
            return False, f"写入剪贴板失败: {e}"
        time.sleep(0.05)
        # keyCode 9 = 'v', 0x100000 = Command
        ok, msg = _send_cg_key_unlocked(9, 0x100000)
        if ok and auto_enter:
            time.sleep(0.18)
            e_ok, e_msg = _send_cg_key_unlocked(36, 0)
            if not e_ok:
                return False, f"已粘贴但回车发送失败: {e_msg}"
        return ok, msg or "已粘贴"


def adjust_volume(action: str) -> tuple:
    if action == "vol_up":
        script = "set nv to (output volume of (get volume settings)) + 6\nif nv > 100 then set nv to 100\nset volume output volume nv\nreturn nv"
    elif action == "vol_down":
        script = "set nv to (output volume of (get volume settings)) - 6\nif nv < 0 then set nv to 0\nset volume output volume nv\nreturn nv"
    else:
        script = "set m to output muted of (get volume settings)\nset volume output muted (not m)\nreturn not m"
    return run_osascript(script)


def extract_mono_samples(wav_bytes: bytes):
    """从原始双声道/单声道 WAV 内存中提取最佳单声道 PCM（无临时文件并发竞争）。"""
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
        # 裁掉开头 35ms 和结尾 30ms 的物理按键“咔哒”声（不伤开头第一个字）
        head_trim = int(sr * 0.035)
        tail_trim = int(sr * 0.03)
        if len(mono) > head_trim + tail_trim + int(sr * 0.25):
            mono = mono[head_trim:len(mono) - tail_trim]
        sub = mono[::8]
        peak = max((abs(x) for x in sub), default=0)
        if peak < 45:
            return None, sr
        # 温和归一化：即使离麦克风较远轻声说话，也能放大到 SenseVoice 最佳识别响度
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
        # 绕过系统代理直连国内 API，避免代理干扰且不通过 curl 命令行暴露 API Key
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=22) as r:
            data = json.loads(r.read().decode("utf-8"))
        if "text" in data:
            return True, data["text"].strip()
        return False, data.get("message", "云端识别失败")
    except Exception as e:
        return False, str(e)


def _mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "****"
    return f"{k[:3]}****{k[-4:]}"


ALLOWED_SEMANTIC_KEYS = set(KEY_MAP.keys()) | {"clear_input", "vol_up", "vol_down", "vol_mute", "ai_approve", "ai_reject"}
ALLOWED_COMBO_MODS = {"primary", "ctrl", "alt", "shift", "meta"}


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
            if not key_char or (k_low not in COMBO_SPECIAL_KC and not (len(k_low) == 1 and k_low in CHAR_KEYCODE_MAP)):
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
            # 允许本机命令行 curl（无 Origin 头）调用 /local/shutdown，防止启动脚本中断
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
                    "ax_trusted": is_ax_trusted(),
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
                    "host": socket.gethostname().replace(".local", ""),
                    "host_id": cfg["host_id"],
                    "os": "mac",
                    "frontmost": get_frontmost_app(use_cache=True),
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
                        "host": socket.gethostname().replace(".local", ""),
                        "os": "mac",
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


def main():
    cfg = load_config()
    if not cfg.get("paired_once"):
        PAIRING.open_window(300.0)
    LOCAL_ASR.load_async()
    start_udp_discovery(cfg)
    port = int(cfg.get("port", 18790))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(cfg))
    _LOG.info("Cardputer Vibe Remote v1.2.0 listening on 0.0.0.0:%d (host_id=%s)", port, cfg["host_id"])
    server.serve_forever()


if __name__ == "__main__":
    main()
