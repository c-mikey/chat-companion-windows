"""Select a capture target using read-only window metadata."""
from __future__ import annotations

import ctypes
import ntpath
import time
from ctypes import wintypes

import win32con
import win32gui
import win32process
from pywintypes import error as Win32Error

from app import chatapps
from app.chatapps import ChatApp
from app.window_track import _is_window_cloaked


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_LEGACY_APPS = ("wechat", "kakaotalk")
_SCAN_INTERVAL = 1.0
_last_scan = (frozenset(), float("-inf"))

_kernel = ctypes.WinDLL("kernel32")
_kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel.OpenProcess.restype = wintypes.HANDLE
_kernel.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
)
_kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel.CloseHandle.restype = wintypes.BOOL


def _window_app(hwnd: int) -> ChatApp | None:
    if not hwnd or not win32gui.IsWindow(hwnd):
        return None
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
    except Win32Error:
        return None  # The window can close after IsWindow.
    if not pid:
        return None
    handle = _kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        path = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(path))
        if _kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return chatapps.by_exe(ntpath.basename(path.value).lower())
        return None
    finally:
        _kernel.CloseHandle(handle)


def foreground_is_chat(hwnd: int) -> bool:
    return _window_app(hwnd) is not None


def belongs_to_app(hwnd: int, key: str) -> bool:
    """Check the live owning process, irrespective of visibility or focus."""
    app = _window_app(hwnd)
    return app is not None and app.key == key


def _chat_area(hwnd: int, app: ChatApp) -> int:
    """Return the area of a plausible visible chat window, or zero."""
    if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd) or _is_window_cloaked(hwnd):
        return 0
    ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    if ex_style & (win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE):
        return 0
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    is_desktop_chat = app.key in chatapps.DESKTOP_CHATS
    min_width, min_height = (320, 280) if is_desktop_chat else (200, 200)
    if width < min_width or height < min_height:
        return 0
    window_class = win32gui.GetClassName(hwnd)
    if window_class == "#32770":
        return 0
    if is_desktop_chat and window_class != "Chrome_WidgetWin_1":
        return 0
    skip_captions = app.skip_titles
    if app.key == "wechat":
        skip_captions += ("图片和视频",)
    if any(_has_caption(hwnd, caption) for caption in skip_captions):
        return 0
    return width * height


def _has_caption(hwnd: int, caption: str) -> bool:
    # Compare known public captions inside Win32. No window title is read into Python.
    if not caption:
        return win32gui.GetWindowTextLength(hwnd) == 0
    match = 0
    while True:
        try:
            match = win32gui.FindWindowEx(0, match, None, caption)
        except Win32Error:
            return False  # A prior match can disappear while searching for the next one.
        if match == hwnd:
            return True
        if not match:
            return False


def _visible_chat_area(hwnd: int, app: ChatApp) -> int:
    try:
        return _chat_area(hwnd, app)
    except Win32Error:
        return 0  # The window closed during inspection.


def _find_legacy_host(keys: frozenset[str]) -> tuple[int, ChatApp] | None:
    best: dict[str, tuple[tuple[bool, int], int, ChatApp]] = {}

    def inspect(hwnd: int, _context) -> bool:
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return True
        app = _window_app(hwnd)
        if app is None or app.key not in keys:
            return True
        area = _visible_chat_area(hwnd, app)
        if not area:
            return True
        rank = (bool(app.main_title) and _has_caption(hwnd, app.main_title), area)
        if app.key not in best or rank > best[app.key][0]:
            best[app.key] = rank, hwnd, app
        return True

    win32gui.EnumWindows(inspect, None)
    for key in _LEGACY_APPS:
        if key in best:
            _, hwnd, app = best[key]
            return hwnd, app
    return None


def select_host(enabled: set[str], current: int | None = None) -> tuple[int, ChatApp] | None:
    """Follow enabled chat windows and keep the last live target across other foregrounds."""
    global _last_scan

    if not enabled:
        return None
    foreground = win32gui.GetForegroundWindow()
    app = _window_app(foreground)
    if app is not None and app.key in enabled:
        if foreground == current or _visible_chat_area(foreground, app):
            return foreground, app

    if current and current != foreground:
        app = _window_app(current)
        if app is not None and app.key in enabled:
            return current, app

    # Full desktop scans are only useful when there is no usable target.
    keys = frozenset(enabled.intersection(_LEGACY_APPS))
    if not keys:
        return None
    now = time.monotonic()
    last_keys, last_scan = _last_scan
    if last_keys == keys and now - last_scan < _SCAN_INTERVAL:
        return None
    _last_scan = keys, now
    return _find_legacy_host(keys)
