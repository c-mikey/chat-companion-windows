# -*- coding: utf-8 -*-
"""找聊天窗口 + Windows Graphics Capture 盯着它 + 从帧里定位消息区。帧全程内存，绝不落盘。"""
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

import numpy as np

from app import chatapps

u32 = ctypes.windll.user32
_HEADER_HEIGHT = 60


def find_chat_hwnd(want=None):
    """枚举可见顶层窗口，按进程名认出聊天软件，返回 (hwnd, ChatApp)。
    微信：同进程还有工具窗和看图窗，面积可能更大，所以按标题挑主窗口。
    KakaoTalk：一个对话一个窗口，主列表窗（标题「카카오톡」）不是目标，挑剩下最大的那个。
    want=某个 ChatApp 时只找它，None 时先到先得（两个都开着就按 APPS 顺序）。"""
    k32 = ctypes.windll.kernel32
    found = []

    def exe_of(pid):
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint(1024)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        k32.CloseHandle(h)
        return os.path.basename(buf.value).lower() if ok else ""

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        if not u32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app = chatapps.by_exe(exe_of(pid.value))
        if app and (want is None or app is want):
            title = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(hwnd, title, 256)
            rect = wintypes.RECT()
            u32.GetWindowRect(hwnd, ctypes.byref(rect))
            area = (rect.right - rect.left) * (rect.bottom - rect.top)
            found.append((hwnd, title.value, area, app))
        return True

    u32.EnumWindows(cb, 0)
    if not found:
        raise RuntimeError("没找到聊天窗口，开着吗？")
    for app in chatapps.APPS.values():
        mine = [f for f in found if f[3] is app]
        if not mine:
            continue
        if app.main_title:
            hit = next((f for f in mine if f[1] == app.main_title), None)
            if hit:
                return hit[0], app
        rooms = [f for f in mine if f[1] not in app.skip_titles] or mine
        best = max(rooms, key=lambda f: f[2])
        return best[0], app
    raise RuntimeError("没找到聊天窗口，开着吗？")


def find_wechat_hwnd():
    """老名字：只返回 hwnd，给还没改过来的调用方用。"""
    return find_chat_hwnd()[0]


def chat_area(full, header_h=_HEADER_HEIGHT):
    """消息列表区 (x0, y_top, x1, y_in, 面板底色, y_pane)，全靠像素锚点，不写死坐标，深浅主题通用：
    - 面板底色 = 右半边最常见的颜色（抽样算，全量 np.unique 在 2560 宽的图上要半秒）
    - 面板左/右边界 = 第一/最后一根「底色占比 > 30%」的列（联系人列表是另一种底色，占比 0）
    - y_pane = 面板第一行；会话名就印在 y_pane~y_top 这条头部里（公告条也在里面）
    - 横向分隔线 = 整行单色且非底色；输入框顶 y_in = 面板 45% 高度以下第一根；
      公告条下面那根（有的话）= 消息区顶 y_top，没有就用 header_h
    认不出（窗口太小 / 拖到一半布局没铺好）返回 None。
    ponytail: 输入框拉高超过面板一半会认错；header_h 按 100% DPI 给的，缩放了按比例调。"""
    H, W = full.shape[:2]
    right = full[::8, W // 2::8].reshape(-1, 3)
    vals, cnt = np.unique(right, axis=0, return_counts=True)
    bg = vals[cnt.argmax()]
    red = np.abs(np.subtract(full[:, :, 0], bg[0], dtype=np.int16))
    green = np.abs(np.subtract(full[:, :, 1], bg[1], dtype=np.int16))
    blue = np.abs(np.subtract(full[:, :, 2], bg[2], dtype=np.int16))
    isbg = red + green + blue <= 6
    col = isbg[H // 4: H * 3 // 4].mean(0)
    x0 = int(np.argmax(col > 0.3))
    x1 = W - int(np.argmax(col[::-1] > 0.3))
    row = isbg[:, x0:x1].mean(1)
    y0 = int(np.argmax(row > 0.9))
    y1 = H - int(np.argmax(row[::-1] > 0.9))
    candidates = y0 + np.flatnonzero(row[y0:y1] < 0.1)
    band = full[candidates, x0:x1].astype(int)
    seps = candidates[band.std(axis=(1, 2)) < 4]
    seps = [int(s) for i, s in enumerate(seps) if i == 0 or s - seps[i - 1] > 3]
    below = [s for s in seps if s > y0 + 0.45 * (y1 - y0)]
    y_in = below[0] if below else y1
    above = [s for s in seps if y0 + header_h < s < y_in - 50]
    y_top = above[-1] if above else y0 + header_h
    if x1 - x0 < 100 or y_in - y_top < 40:
        return None
    return x0, y_top, x1, y_in, bg, y0


class Capture:
    """WGC 盯窗口。采集线程只做「跟上一帧比」；settled() 在画面停稳后交出整帧，中间帧（滚动动画、
    新消息滑入的半截气泡）全跳过。动图表情永远停不稳，所以最多等 max_wait 秒照样交。"""

    def __init__(self, hwnd, settle=0.25, max_wait=1.0, *, app_key="wechat", verified=None):
        from windows_capture import WindowsCapture

        self.settle, self.max_wait = settle, max_wait
        self._desktop = app_key in chatapps.DESKTOP_CHATS
        self._verified = verified
        self.shape = self.area = self._last_frame = self.pending = None
        self.t = self.t0 = 0.0
        self._pending_since = self.frame_started = 0.0
        self._pending_ready = threading.Condition()
        # Win11 (build >= 22000) 支持关闭系统自带的粗黄框（draw_border=False），
        # 改由我们自绘纤细的蓝紫渐变微光边框；Win10 2004 以下自动回退 None，绝不抛错。
        win_build = getattr(sys.getwindowsversion(), "build", 0) if sys.platform == "win32" else 0
        want_border = False if win_build >= 22000 else None
        try:
            cap = WindowsCapture(cursor_capture=None, draw_border=want_border, window_hwnd=hwnd)
        except Exception:
            cap = WindowsCapture(cursor_capture=None, draw_border=None, window_hwnd=hwnd)
        cap.event(self.on_frame_arrived)
        cap.event(self.on_closed)
        self.ctl = cap.start_free_threaded()

    def on_frame_arrived(self, frame, control):
        arrived = time.perf_counter()
        full = np.ascontiguousarray(frame.frame_buffer[:, :, :3][:, :, ::-1])  # BGRA → RGB；缓冲区回调后就没了，必须拷
        if self._desktop:
            # 首帧先交给工作线程定位。之后只比较标题与消息区，忽略编辑光标。
            previous = self._last_frame
            area = self.area
            if previous is None or previous.shape != full.shape or area is None:
                changed = previous is None or not np.array_equal(previous, full)
                title_changed = changed
            else:
                x, top, r, bottom, _, pane = area
                title = np.s_[pane:top, x:r]
                title_changed = not np.array_equal(previous[title], full[title])
                changed = title_changed or not np.array_equal(
                    previous[top:bottom+2, x:r], full[top:bottom+2, x:r])
            with self._pending_ready:
                if title_changed and self._verified is not None:
                    self._verified.value = 0
                self._last_frame = full
                self._schedule(full, arrived, changed)
            return
        if full.max() == 0:
            return
        if self.area is None or full.shape != self.shape:
            self.shape, self.area = full.shape, chat_area(full)
        if self.area is None:
            return
        x0, y0, x1, y1, _, y_pane = self.area
        # 标题取头部左侧，避开下方滚动公告和右侧工具按钮。
        title_bottom = min(y0, y_pane + _HEADER_HEIGHT)
        title_right = x1 - min((x1 - x0) // 4, 2 * _HEADER_HEIGHT)
        title = np.s_[y_pane:title_bottom, x0:title_right]
        chat = np.s_[y0:y1, x0:x1]
        previous, self._last_frame = self._last_frame, full
        changed = (
            previous is None or previous.shape != full.shape
            or not np.array_equal(full[title], previous[title])
            or not np.array_equal(full[chat], previous[chat])
        )
        self._schedule(full, arrived, changed)

    def _schedule(self, full, arrived, changed):
        with self._pending_ready:
            if changed:
                self.t = time.perf_counter()
                if self.pending is None:
                    self.t0 = self.t
                    self._pending_since = arrived
                    self._pending_ready.notify()
            if changed or self.pending is not None:
                self.pending = full

    def verify_editor(self, frame, area):
        """标题从 OCR 开始到现在始终一致，才允许本次填入。"""
        x, top, r, _, _, pane = area
        header = np.s_[pane:top, x:r]
        with self._pending_ready:
            current = self._last_frame
            if (current is not None and current.shape == frame.shape
                    and np.array_equal(current[header], frame[header])):
                ticket = time.monotonic_ns()
                self._verified.value = ticket
                return ticket
        return 0

    def on_closed(self):
        pass

    def settled(self):
        """停稳了就返回整帧，否则 None。"""
        with self._pending_ready:
            if self.pending is None:
                return None
            now = time.perf_counter()
            if now - self.t < self.settle and now - self.t0 < self.max_wait:
                return None
            full, self.pending = self.pending, None
            self.frame_started = self._pending_since
            return full

    def wait_for_settle(self, timeout=0.05):
        """等停稳截止时刻，同时定期检查窗口和暂停状态。"""
        until = time.perf_counter() + timeout
        with self._pending_ready:
            while True:
                deadline = until
                if self.pending is not None:
                    deadline = min(deadline, self.t + self.settle, self.t0 + self.max_wait)
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    return
                self._pending_ready.wait(remaining)

    def alive(self):
        return not self.ctl.is_finished()

    def stop(self):
        self.ctl.stop()

    def wait(self):
        self.ctl.wait()  # 采集线程若是报错死的，这里把错误抛出来
