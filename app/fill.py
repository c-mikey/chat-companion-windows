# -*- coding: utf-8 -*-
"""把选中的候选填进微信输入框：写剪贴板 → 点输入框 → Ctrl+V。绝不发回车、绝不点发送。"""
import ctypes
import ctypes.wintypes as w
import time

from app.window_track import host_is_shown

u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32

# 64 位下 ctypes.windll 默认 restype 是 32 位 c_int，而 GlobalAlloc 返回 64 位 HGLOBAL——
# 不声明类型句柄会被截断成垃圾值，GlobalLock(垃圾) 返回 NULL，memmove(NULL,…) 就是
# "access violation writing 0x0"。所有带句柄/指针的函数必须显式声明。
k32.GlobalAlloc.restype = ctypes.c_void_p
k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalLock.argtypes = [ctypes.c_void_p]
k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
k32.GlobalFree.argtypes = [ctypes.c_void_p]
u32.SetClipboardData.restype = ctypes.c_void_p
u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]


def set_clipboard(text):
    """写剪贴板。剪贴板可能被别的程序占着（剪贴板管理器、截图工具），重试几次。"""
    data = text.encode("utf-16-le") + b"\0\0"
    for attempt in range(10):
        if not u32.OpenClipboard(None):
            time.sleep(0.05)
            continue
        try:
            u32.EmptyClipboard()
            h = k32.GlobalAlloc(0x2, len(data))  # GMEM_MOVEABLE
            if not h:
                raise RuntimeError("GlobalAlloc 失败")
            p = k32.GlobalLock(h)
            if not p:
                k32.GlobalFree(h)
                raise RuntimeError("GlobalLock 失败")
            ctypes.memmove(p, data, len(data))
            k32.GlobalUnlock(h)
            if not u32.SetClipboardData(13, h):  # CF_UNICODETEXT；成功后句柄归系统，不能 Free
                k32.GlobalFree(h)
                raise RuntimeError(f"SetClipboardData 失败 (attempt {attempt})")
            return
        finally:
            u32.CloseClipboard()
    raise RuntimeError("OpenClipboard 连续失败，剪贴板被其他程序占用")


def _compute_input_click_point(win_rect: tuple[int, int, int, int], area: tuple[int, int, int, int]) -> tuple[int, int]:
    """按聊天窗口物理矩形与消息区底线计算输入框安全点击坐标（自适应高分屏 DPI 缩放，避开工具栏与发送键）。"""
    left, top, right, bottom = win_rect
    x0, _y0, x1, y1 = area
    win_h = max(0, bottom - top)
    pane_w = max(0, x1 - x0)
    input_h = max(0, win_h - y1)
    dx = max(60, min(120, int(pane_w * 0.16))) if pane_w else 60
    if input_h >= 96:
        # 落在输入区垂直正中偏上，既跨过 150%/200% DPI 下的顶部工具栏，又远离底部发送按钮
        dy = max(48, min(int(input_h * 0.50), input_h - 38))
    elif input_h > 20:
        dy = max(16, int(input_h * 0.55))
    else:
        dy = 40
    cx = min(right - 20, left + x0 + dx)
    cy = min(bottom - 18, top + y1 + dy)
    return int(cx), int(cy)


def _focus_and_paste(hwnd, cx: int, cy: int, text: str, *, guard=None) -> None:
    """写剪贴板 → 激活窗口 → 点击目标输入区 → Ctrl+End → Ctrl+V（绝不按回车/发送）。"""
    if not host_is_shown(hwnd):
        raise RuntimeError("聊天窗口已隐藏或最小化")
    if guard:
        guard()
    set_clipboard(text)

    # SetForegroundWindow 有前台窗口保护，普通后台进程会被拒；AttachThreadInput 绕过
    fg = u32.GetForegroundWindow()
    if fg != hwnd:
        fg_tid = u32.GetWindowThreadProcessId(fg, None)
        our_tid = k32.GetCurrentThreadId()
        u32.AttachThreadInput(our_tid, fg_tid, True)
        u32.SetForegroundWindow(hwnd)
        u32.AttachThreadInput(our_tid, fg_tid, False)
        time.sleep(0.15)  # 给聊天窗口一点时间响应前台切换

    def check_target():
        if not host_is_shown(hwnd) or u32.GetForegroundWindow() != hwnd:
            raise RuntimeError("聊天窗口已离开前台，已取消填入")
        if guard:
            guard()

    check_target()
    old = w.POINT()
    u32.GetCursorPos(ctypes.byref(old))
    try:
        u32.SetCursorPos(int(cx), int(cy))
        time.sleep(0.05)
        check_target()
        u32.mouse_event(0x2, 0, 0, 0, 0)  # 左键按下
        u32.mouse_event(0x4, 0, 0, 0, 0)  # 抬起
        time.sleep(0.05)
    finally:
        u32.SetCursorPos(old.x, old.y)
    time.sleep(0.05)
    check_target()
    # 光标移到已有文本的绝对末尾：避免点击落在中间导致串行错乱
    u32.keybd_event(0x11, 0, 0, 0)  # Ctrl 按下
    u32.keybd_event(0x23, 0, 0, 0)  # End 按下（VK_END）
    u32.keybd_event(0x23, 0, 2, 0)  # End 抬起
    u32.keybd_event(0x11, 0, 2, 0)  # Ctrl 抬起
    time.sleep(0.05)
    check_target()
    u32.keybd_event(0x11, 0, 0, 0)  # Ctrl
    u32.keybd_event(0x56, 0, 0, 0)  # V
    u32.keybd_event(0x56, 0, 2, 0)
    u32.keybd_event(0x11, 0, 2, 0)
    # 到此为止。发不发、改不改，人来。


def _compute_box_click_point(win_rect: tuple[int, int, int, int], box: tuple[int, int, int, int]) -> tuple[int, int]:
    """朋友圈绿色评论框 (cx0, cy0, cx1, cy1) 的安全点击坐标：落在左上文字区，远离右下「发送」按钮。"""
    left, top, right, bottom = win_rect
    cx0, cy0, cx1, cy1 = box
    bw = max(0, cx1 - cx0)
    bh = max(0, cy1 - cy0)
    dx = max(24, min(88, int(bw * 0.16)))
    dy = max(18, min(34, int(bh * 0.28)))
    cx = min(right - 20, left + cx0 + dx)
    cy = min(bottom - 18, top + cy0 + dy)
    return int(cx), int(cy)


def fill(hwnd, area, text, *, app_key=None, guard=None):
    """area = 消息区 (x0, y0, x1, y1)；输入框就在底线 y1 下面。"""
    from app import window_track
    r = window_track.get_window_rect(hwnd)
    if not r:
        raise RuntimeError("聊天窗口不可用")
    rect = (r.left, r.top, r.right, r.bottom)
    if app_key:
        from app.desktop_chat import editor_point
        cx, cy = editor_point(rect, area, app_key)
        _focus_and_paste(hwnd, cx, cy, text, guard=guard)
    else:
        cx, cy = _compute_input_click_point(rect, area)
        _focus_and_paste(hwnd, cx, cy, text)


def fill_box(hwnd, box, text):
    """将朋友圈评论建议精准填入指定的绿色评论输入框 box=(x0, y0, x1, y1)，绝不触碰右下「发送」。"""
    r = w.RECT()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        u32.GetWindowRect(hwnd, ctypes.byref(r))
    cx, cy = _compute_box_click_point((r.left, r.top, r.right, r.bottom), box)
    _focus_and_paste(hwnd, cx, cy, text)
