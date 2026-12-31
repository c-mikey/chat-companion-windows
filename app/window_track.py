# -*- coding: utf-8 -*-
"""微信窗口位置追踪与全场景边界自适应计算。

硬约束：仅通过标准 Win32 窗口查询 API 读取位置与可见性，绝不 hook、不注入、不碰目标进程内存。
设计铁律：方案 D 建议条无论单行还是展开，绝不遮挡微信输入框！
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from dataclasses import dataclass

APP_ID = "Jev.ChatCompanion.Windows"
APP_NAME = "Jev 伴聊"
APP_ICON = os.path.join(os.path.dirname(__file__), "jev.ico")

u32 = ctypes.windll.user32
try:
    _dwmapi = ctypes.windll.dwmapi
except Exception:
    _dwmapi = None

_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19

# 显式声明 64 位安全的 Win32 函数签名，杜绝 HWND 在 x64 下被 32 位 c_long 截断
u32.IsWindow.argtypes = (ctypes.c_void_p,)
u32.IsWindow.restype = wintypes.BOOL
u32.IsWindowVisible.argtypes = (ctypes.c_void_p,)
u32.IsWindowVisible.restype = wintypes.BOOL
u32.IsIconic.argtypes = (ctypes.c_void_p,)
u32.IsIconic.restype = wintypes.BOOL
u32.GetForegroundWindow.argtypes = ()
u32.GetForegroundWindow.restype = ctypes.c_void_p
u32.GetWindow.argtypes = (ctypes.c_void_p, ctypes.c_uint)
u32.GetWindow.restype = ctypes.c_void_p
u32.GetWindowRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.RECT))
u32.GetWindowRect.restype = wintypes.BOOL
u32.SetWindowPos.argtypes = (
    ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_uint,
)
u32.SetWindowPos.restype = wintypes.BOOL
_get_wl = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
_get_wl.argtypes = (ctypes.c_void_p, ctypes.c_int)
_get_wl.restype = ctypes.c_ssize_t

if _dwmapi is not None:
    try:
        _dwmapi.DwmGetWindowAttribute.argtypes = (
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        )
        _dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        _dwmapi.DwmSetWindowAttribute.argtypes = (
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        )
        _dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
    except Exception:
        pass


def set_taskbar_identity(hwnd: int, *, clear: bool = False) -> None:
    """让任务栏用 Jev 的名称、图标和启动入口，窗口隐藏时释放这些属性。"""
    try:
        from pywintypes import com_error
        from win32com.propsys import propsys, pscon
    except ImportError:
        return

    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(os.path.join(os.path.dirname(os.path.dirname(__file__)), "main.py"))
    try:
        store = propsys.SHGetPropertyStoreForWindow(hwnd)
        # Shell 在设置 ID 时读取前三项。None 对应 VT_EMPTY，删除该属性。
        for key, value in (
            (pscon.PKEY_AppUserModel_RelaunchCommand, subprocess.list2cmdline(command)),
            (pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, APP_NAME),
            (pscon.PKEY_AppUserModel_RelaunchIconResource, f"{APP_ICON},0"),
            (pscon.PKEY_AppUserModel_ID, APP_ID),
        ):
            store.SetValue(key, propsys.PROPVARIANTType(None if clear else value))
    except com_error:
        return


def set_native_dark_titlebar(hwnd: int, dark: bool) -> None:
    """让 Windows 10/11 原生标题栏随应用深浅色模式同步切换。"""
    if not hwnd or _dwmapi is None:
        return
    val = ctypes.c_int(1 if dark else 0)
    for attr in (_DWMWA_USE_IMMERSIVE_DARK_MODE, _DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
        try:
            hr = _dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
            if hr == 0:
                return
        except Exception:
            pass


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def area(self) -> int:
        return self.width * self.height


@dataclass(frozen=True)
class RailPlacement:
    x: int
    y: int
    side: str  # "right" | "left" | "inner_right"


@dataclass(frozen=True)
class LyricsPlacement:
    x: int
    y: int
    width: int
    mode: str        # "bottom_out" | "side_right" | "side_left" | "top_out" | "above_input"
    expand_dir: str  # "down" | "up"


def _intersection_area(a: Rect, b: Rect) -> int:
    ix0 = max(a.left, b.left)
    iy0 = max(a.top, b.top)
    ix1 = min(a.right, b.right)
    iy1 = min(a.bottom, b.bottom)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0
    return (ix1 - ix0) * (iy1 - iy0)


def get_window_rect(hwnd: int) -> Rect | None:
    """优先用 DWM 扩展帧边界去掉 Win10/11 不可见阴影边，实现像素级紧贴。"""
    if not hwnd or not u32.IsWindow(hwnd):
        return None
    rc = wintypes.RECT()
    if _dwmapi is not None:
        try:
            hr = _dwmapi.DwmGetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(_DWMWA_EXTENDED_FRAME_BOUNDS),
                ctypes.byref(rc),
                ctypes.sizeof(rc),
            )
            if hr == 0 and rc.right > rc.left and rc.bottom > rc.top:
                return Rect(rc.left, rc.top, rc.right, rc.bottom)
        except Exception:
            pass
    if not u32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rc)):
        return None
    if rc.right <= rc.left or rc.bottom <= rc.top:
        return None
    return Rect(rc.left, rc.top, rc.right, rc.bottom)


def host_is_shown(hwnd: int) -> bool:
    """被其他窗口遮挡仍可采集，隐藏或最小化时等待用户自行恢复。"""
    return bool(u32.IsWindowVisible(hwnd) and not u32.IsIconic(hwnd))


def get_host_state(hwnd: int | None, own_hwnds: set[int] | None = None) -> tuple[bool, Rect | None]:
    """返回 (是否应当显示挂件, 微信窗口物理像素矩形)。

    礼仪规则：
    1. 微信不存在、隐藏、最小化 → 不显示；
    2. 前台是微信或我们自己的任一窗口 → 始终显示；
    3. 前台是别的软件，且它盖住了微信超过 65% 的面积 → 自动让位隐藏；
       分屏并排办公（微信大部分露在外面）→ 保持温和显示。
    """
    if not hwnd or not host_is_shown(hwnd):
        return False, None
    rect = get_window_rect(hwnd)
    if rect is None or rect.width < 200 or rect.height < 200:
        return False, None

    own = set(own_hwnds or ())
    fg = int(u32.GetForegroundWindow() or 0)
    if fg and fg != hwnd and fg not in own:
        fg_rect = get_window_rect(fg)
        if fg_rect is not None and rect.area > 0:
            covered = _intersection_area(rect, fg_rect) / rect.area
            if covered >= 0.65:
                return False, rect
    return True, rect


_GW_HWNDPREV = 3
_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_NOOWNERZORDER = 0x0200
_HWND_TOP = 0
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2


def is_window_topmost(hwnd: int) -> bool:
    if not hwnd or not u32.IsWindow(ctypes.c_void_p(hwnd)):
        return False
    return bool(_get_wl(ctypes.c_void_p(hwnd), _GWL_EXSTYLE) & _WS_EX_TOPMOST)


def _is_window_cloaked(hwnd: int) -> bool:
    """检测 Windows 10/11 DWM Cloaked 幽灵窗口（如 DummyDWMListenerWindow、EdgeUi、UWP 挂起窗）。"""
    if not hwnd or _dwmapi is None:
        return False
    cloaked = ctypes.c_int(0)
    try:
        hr = _dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(_DWMWA_CLOAKED),
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def _is_real_visible_window(hwnd: int) -> bool:
    """判断句柄是否为真实可见的桌面应用窗口（排除 Win11 Cloaked 幽灵窗与 0×0 / 10×10 隐形工具窗）。"""
    if not hwnd:
        return False
    h = ctypes.c_void_p(hwnd)
    if not u32.IsWindow(h) or not u32.IsWindowVisible(h) or u32.IsIconic(h):
        return False
    if _is_window_cloaked(hwnd):
        return False
    rc = wintypes.RECT()
    if not u32.GetWindowRect(h, ctypes.byref(rc)):
        return False
    return (rc.right - rc.left) >= 40 and (rc.bottom - rc.top) >= 40


def _is_z_order_already_aligned(host_hwnd: int, ordered_hwnds: list[int], host_topmost: bool) -> bool:
    """脏检查：判断 ordered_hwnds（从上到下）是否已经紧贴在 host_hwnd 正上方且无其它真实可见窗插队。
    若已对齐，直接跳过 SetWindowPos，彻底避免每 70ms 轮询触发系统窗口重排风暴。
    """
    expected_from_host_up = list(reversed(ordered_hwnds))
    cur = int(u32.GetWindow(ctypes.c_void_p(host_hwnd), _GW_HWNDPREV) or 0)
    matched = 0
    steps = 0
    while cur and matched < len(expected_from_host_up) and steps < 4096:
        if cur == expected_from_host_up[matched]:
            if (not host_topmost) and is_window_topmost(cur):
                return False
            matched += 1
        elif _is_real_visible_window(cur):
            # 微信与挂件之间夹了其它真实可见窗口，说明还没紧贴在微信正上方
            return False
        cur = int(u32.GetWindow(ctypes.c_void_p(cur), _GW_HWNDPREV) or 0)
        steps += 1
    return matched == len(expected_from_host_up)


def sync_z_order_with_host(
    host_hwnd: int,
    companion_hwnds: list[int],
    keep_above_hwnds: set[int] | None = None,
) -> bool:
    """将挂件窗口严格绑定在微信窗口正上方的一层，而不是强行置顶（TOPMOST）凌驾于所有窗口之上。

    返回 True 表示本次实际执行了 SetWindowPos，False 表示已对齐直接跳过。
    核心保证：
    - 彻底过滤 Win11 的 Cloaked 幽灵窗（DummyDWMListenerWindow 等）与迷你隐形工具窗，绝不再把挂件错误插到系统幽灵窗或背后软件下面；
    - 微信或挂件本身在前台时，挂件直接位于普通层最顶部（仍在贴图/截图等 TOPMOST 图层下方），绝不被背后窗口遮掉半边；
    - 其它普通软件（含我们的设置页）位于微信上方时，挂件稳稳插在该真实可见窗的紧下方、微信正上方，既不穿模也不被错压。
    """
    if not host_hwnd or not companion_hwnds:
        return False
    valid = [int(h) for h in companion_hwnds if h and u32.IsWindow(ctypes.c_void_p(int(h)))]
    if not valid:
        return False
    host_topmost = is_window_topmost(host_hwnd)
    if _is_z_order_already_aligned(host_hwnd, valid, host_topmost):
        return False

    own = set(valid)
    keep_above = {int(h) for h in (keep_above_hwnds or ()) if h}
    fg = int(u32.GetForegroundWindow() or 0)

    # 若微信或挂件自己就在前台，且没有明确要求保持在上的可见窗（如正处于前台的设置页），直接置于本层最顶
    if fg in (host_hwnd, *own) and fg not in keep_above:
        prev_hwnd = 0
    else:
        # 沿 Z 轴向上找紧挨着微信上方的第一个「真实可见」窗口（自动跳过 Win11 Cloaked 幽灵窗与迷你隐形窗）
        prev_hwnd = int(u32.GetWindow(ctypes.c_void_p(host_hwnd), _GW_HWNDPREV) or 0)
        steps = 0
        while prev_hwnd and steps < 4096:
            if prev_hwnd not in own and _is_real_visible_window(prev_hwnd):
                # 如果微信本身不是置顶窗，遇到 TOPMOST 窗就停下来放普通层顶部（仍在 TOPMOST 下方）；
                # 若遇到需要保持在挂件上方的窗口（如设置页），停在它下面即可。
                if (not host_topmost) and is_window_topmost(prev_hwnd) and prev_hwnd not in keep_above:
                    prev_hwnd = 0
                break
            prev_hwnd = int(u32.GetWindow(ctypes.c_void_p(prev_hwnd), _GW_HWNDPREV) or 0)
            steps += 1
        else:
            prev_hwnd = 0

    flags = _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_NOOWNERZORDER

    if prev_hwnd:
        insert_after = prev_hwnd
        for h in valid:
            # 微信未置顶时确保挂件也不处于 TOPMOST 层
            if not host_topmost and is_window_topmost(h):
                u32.SetWindowPos(ctypes.c_void_p(h), ctypes.c_void_p(_HWND_NOTOPMOST), 0, 0, 0, 0, flags)
            u32.SetWindowPos(ctypes.c_void_p(h), ctypes.c_void_p(insert_after), 0, 0, 0, 0, flags)
            insert_after = h
    elif host_topmost:
        # 微信本身已📌置顶：逆序插到 TOPMOST 顶部，保持 valid[0] 在最上、valid[-1] 最贴微信
        for h in reversed(valid):
            u32.SetWindowPos(ctypes.c_void_p(h), ctypes.c_void_p(_HWND_TOPMOST), 0, 0, 0, 0, flags)
    else:
        # 关键（Win11 前台锁机制）：当微信（另一进程）在前台时，后台进程调 HWND_TOP 会被系统静默忽略！
        # 必须逆序先 TOPMOST 再立刻 NOTOPMOST，才能真正越过所有背后窗口紧贴微信正上方，且绝不残留 TOPMOST。
        for h in reversed(valid):
            u32.SetWindowPos(ctypes.c_void_p(h), ctypes.c_void_p(_HWND_TOPMOST), 0, 0, 0, 0, flags)
            u32.SetWindowPos(ctypes.c_void_p(h), ctypes.c_void_p(_HWND_NOTOPMOST), 0, 0, 0, 0, flags)
    return True


def compute_rail_placement(
    win: Rect,
    screen: Rect,
    rail_w: int,
    rail_h: int,
    top_offset: int = 74,
) -> RailPlacement:
    """矩形右边界不含在窗口内。优先完整外贴，左右都放不下才启用可拖动的浮窗。"""
    y = max(screen.top + 8, min(win.top + top_offset, screen.bottom - rail_h - 8))
    # 窗口变矮时上移挂耳，给窗框上下圆角留出直线衔接段。
    lo = max(screen.top + 8, win.top + 10)
    hi = min(screen.bottom - rail_h - 8, win.bottom - rail_h - 10)
    if lo <= hi:
        y = max(lo, min(y, hi))
    if screen.right - win.right >= rail_w:
        return RailPlacement(x=win.right, y=y, side="right")
    if win.left - screen.left >= rail_w:
        return RailPlacement(x=win.left - rail_w, y=y, side="left")
    inner_x = min(win.right - rail_w - 10, screen.right - rail_w - 10)
    inner_x = max(screen.left + 8, inner_x)
    inner_y = max(screen.top + 52, min(win.top + 52, screen.bottom - rail_h - 12))
    return RailPlacement(x=inner_x, y=inner_y, side="inner_right")


def align_rail_pixels(rail_hwnd: int, host: Rect, side: str) -> None:
    """Qt 整数逻辑坐标无法表达所有物理像素。仅校正挂耳横坐标，不抢焦点或改变层级。"""
    rc = wintypes.RECT()
    if side not in ("right", "left") or not u32.GetWindowRect(rail_hwnd, ctypes.byref(rc)):
        return
    x = host.right if side == "right" else host.left - (rc.right - rc.left)
    if x != rc.left:
        flags = _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_NOOWNERZORDER
        u32.SetWindowPos(rail_hwnd, None, x, rc.top, 0, 0, flags)


def compute_lyrics_placement(
    win: Rect,
    screen: Rect,
    area: tuple | None,
    collapsed_h: int,
    expanded_h: int,
    expanded: bool = False,
) -> LyricsPlacement:
    """方案 D 歌词建议条自适应停靠——两条铁律：
    1. 绝不遮挡微信聊天输入框；
    2. 停靠区域（mode）只由窗口与屏幕空间决定，绝不随 expanded 切换区域，彻底根除悬停时底部↔右侧来回横跳！

    区域选择（按展开后完整高度 expanded_h 一次性选定，收起态与展开态原地伸缩）：
    1. 底部外侧空间够展开（space_below >= expanded_h + 6）：底边外侧，向下展开；
    2. 底部空间不够展开（微信靠下或顶天立地）：
       - 优先停靠微信右侧外侧（贴右下外缘，原地向上展开）；
       - 其次停靠微信左侧外侧（贴左下外缘，原地向上展开）；
       - 其次停靠微信顶边外侧（原地向下展开）；
       - 四边全满（全屏最大化）时严格停靠在输入框分界线 y_in 再往上 12px（原地向上展开，零遮挡输入框）。
    """
    active_h = expanded_h if expanded else collapsed_h

    # 计算对齐微信右侧聊天主区的水平坐标
    if area is not None and len(area) >= 4:
        x0, _y_top, x1, y_in = int(area[0]), int(area[1]), int(area[2]), int(area[3])
        chat_left = win.left + x0 + 10
        chat_right = win.left + x1 - 10
        avail_w = chat_right - chat_left
        if avail_w >= 260:
            w = min(560, avail_w)
            x = chat_left + (avail_w - w) // 2
        else:
            w = min(520, max(280, win.width - 24))
            x = win.left + (win.width - w) // 2
    else:
        y_in = None
        pane_left = win.left + (int(win.width * 0.28) if win.width >= 680 else 12)
        pane_w = max(280, win.right - pane_left - 12)
        w = min(560, pane_w)
        x = pane_left + (pane_w - w) // 2

    x = max(screen.left + 8, min(x, screen.right - w - 8))

    space_below = screen.bottom - win.bottom
    space_above = win.top - screen.top
    space_right = screen.right - win.right
    space_left = win.left - screen.left

    # 区域 1：底边外侧空间够完整展开 → 收起/展开都在底边外侧，原地向下展开
    if space_below >= expanded_h + 6:
        return LyricsPlacement(x=x, y=win.bottom + 6, width=w, mode="bottom_out", expand_dir="down")

    # 区域 2：底边不够展开 → 一次性固定到完全不挡微信的外侧区域，原地向上/向下展开，绝不横跳！
    # 2a. 微信右侧外侧（放宽至 440px，避免中文建议 9 个字就被截断！）
    if space_right >= 290:
        sw = min(440, space_right - 16)
        sx = win.right + 10
        bottom_anchor = min(win.bottom, screen.bottom - 8)
        sy = max(screen.top + 8, bottom_anchor - active_h)
        return LyricsPlacement(x=sx, y=sy, width=sw, mode="side_right", expand_dir="up")

    # 2b. 微信左侧外侧（同样底沿锚定，原地向上展开）
    if space_left >= 290:
        sw = min(440, space_left - 16)
        sx = win.left - sw - 10
        bottom_anchor = min(win.bottom, screen.bottom - 8)
        sy = max(screen.top + 8, bottom_anchor - active_h)
        return LyricsPlacement(x=sx, y=sy, width=sw, mode="side_left", expand_dir="up")

    # 2c. 微信顶边外侧（顶沿锚定，原地向下展开）
    if space_above >= expanded_h + 6:
        ty = max(screen.top + 6, win.top - 6 - expanded_h) if expanded else max(screen.top + 6, win.top - 6 - collapsed_h)
        # 统一锚定在 win.top - 6 - expanded_h 或贴近顶边向下展，保持鼠标始终命中
        top_anchor = max(screen.top + 6, win.top - 6 - collapsed_h)
        if top_anchor + expanded_h <= win.top - 4:
            return LyricsPlacement(x=x, y=top_anchor, width=w, mode="top_out", expand_dir="down")
        return LyricsPlacement(x=x, y=max(screen.top + 6, win.top - 6 - active_h), width=w, mode="top_out", expand_dir="up")

    # 区域 3：四边全满（全屏最大化）→ 严格锚定在输入框分界线 y_in 之上 12px，原地向上展开
    if y_in is not None and 80 < y_in < win.height - 40:
        anchor_bottom = win.top + y_in - 12
    else:
        anchor_bottom = win.bottom - 175
    iy = max(screen.top + 12, anchor_bottom - active_h)
    return LyricsPlacement(x=x, y=iy, width=w, mode="above_input", expand_dir="up")


if __name__ == "__main__":
    scr = Rect(0, 0, 1920, 1040)

    # 1. 常规居中的微信窗口 → 右侧外贴 + 底部外贴向下展
    w_normal = Rect(300, 120, 1180, 760)
    rp = compute_rail_placement(w_normal, scr, 54, 196)
    assert rp.side == "right" and rp.x == w_normal.right
    lp = compute_lyrics_placement(w_normal, scr, (280, 60, 870, 520), 42, 160, expanded=True)
    assert lp.mode == "bottom_out" and lp.expand_dir == "down" and lp.y == 766

    # 2. 底部仅剩 80px（靠下场景）：收起与展开都稳定在右侧外侧，底沿锚定原地向上展开，绝不横跳！
    w_low = Rect(300, 200, 1180, 960)
    lp_c = compute_lyrics_placement(w_low, scr, (280, 60, 870, 600), 42, 160, expanded=False)
    lp_e = compute_lyrics_placement(w_low, scr, (280, 60, 870, 600), 42, 160, expanded=True)
    assert lp_c.mode == "side_right" and lp_e.mode == "side_right"
    assert lp_c.x == lp_e.x and lp_c.y + 42 == lp_e.y + 160  # 原地向上展开，底沿不动，不触发 leaveEvent 横跳！

    # 3. 微信顶天立地全屏最大化 → 吸附栏右上内侧 + 歌词条严格位于输入框分界线 y_in 上方
    w_max = Rect(0, 0, 1920, 1040)
    rp3 = compute_rail_placement(w_max, scr, 54, 196)
    assert rp3.side == "inner_right"
    lp3 = compute_lyrics_placement(w_max, scr, (320, 60, 1910, 840), 42, 160, expanded=True)
    assert lp3.mode == "above_input" and lp3.y + 160 <= 840 - 12  # 严守绝不压输入框

    print("app/window_track.py 自测通过")
