# -*- coding: utf-8 -*-
"""Windows 单实例守护：保证同一时刻严格只运行一个 Jev 伴聊进程，杜绝多开重叠与闪烁。

策略：新实例启动时若检测到已有旧实例（通过命名互斥体、PID 文件或既有「Jev 伴聊」窗口），
先优雅关闭旧实例及其 OCR worker 子进程树，再由新实例独占运行，确保双击重启或误双开永远只有一个实例。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import tempfile
import time

_MUTEX_NAME = "Local\\JevChatCompanion_SingleInstance_v1"
_PID_FILE = os.path.join(tempfile.gettempdir(), "jev_chat_companion.pid")
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_ERROR_ALREADY_EXISTS = 183
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_mutex_handle: int | None = None


def _is_jev_process(pid: int) -> bool:
    """确认目标 PID 属于 python / pythonw / JevChat 进程，防止 PID 复用误杀无关程序。"""
    if pid <= 0 or pid == os.getpid() or pid == os.getppid():
        return False
    if sys.platform != "win32":
        return False
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    k32.CloseHandle.restype = wintypes.BOOL
    k32.QueryFullProcessImageNameW.argtypes = (
        ctypes.c_void_p, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return False
        exe = os.path.basename(buf.value).lower()
        return exe in (
            "python.exe", "pythonw.exe",
            "chat-companion-windows.exe", "jev-chat-windows.exe", "jevchat.exe", "jev.exe",
        )
    finally:
        k32.CloseHandle(h)


def _find_existing_jev_pids() -> set[int]:
    """收集所有已存在的旧 Jev 伴聊进程 PID（来自 PID 文件 + 窗口标题兜底，兼容旧版进程）。"""
    pids: set[int] = set()
    me = os.getpid()
    parent = os.getppid()

    try:
        if os.path.isfile(_PID_FILE):
            with open(_PID_FILE, encoding="utf-8") as f:
                old_pid = int(f.read().strip())
            if old_pid not in (me, parent) and _is_jev_process(old_pid):
                pids.add(old_pid)
    except Exception:
        pass

    if sys.platform == "win32":
        u32 = ctypes.windll.user32
        u32.GetWindowTextW.argtypes = (ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int)
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD

        @ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _):
            buf = ctypes.create_unicode_buffer(128)
            if u32.GetWindowTextW(hwnd, buf, 128) > 0:
                if buf.value in ("Jev 伴聊", "Jev 伴聊 · 设置", "Jev 建议条"):
                    pid = wintypes.DWORD()
                    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    p = int(pid.value)
                    if p not in (me, parent) and _is_jev_process(p):
                        pids.add(p)
            return True

        try:
            u32.EnumWindows(_enum_cb, 0)
        except Exception:
            pass

    return pids


def _terminate_pid_tree(pid: int) -> None:
    """结束旧实例及其 OCR worker 子进程树。"""
    if sys.platform != "win32" or pid <= 0 or pid in (os.getpid(), os.getppid()):
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=4,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception:
        pass


def acquire_single_instance(replace_existing: bool = True) -> bool:
    """获取单实例锁。若 replace_existing=True，则先清理旧实例再独占；否则已有实例时直接返回 False。"""
    global _mutex_handle
    if sys.platform != "win32":
        return True

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    k32.CloseHandle.restype = wintypes.BOOL

    def _try_lock() -> tuple[int | None, bool]:
        ctypes.set_last_error(0)
        h = k32.CreateMutexW(None, True, _MUTEX_NAME)
        already = ctypes.get_last_error() == _ERROR_ALREADY_EXISTS
        return h, already

    existing_pids = _find_existing_jev_pids()
    h, already = _try_lock()

    if already or existing_pids:
        if not replace_existing:
            if h:
                k32.CloseHandle(h)
            return False
        if h:
            k32.CloseHandle(h)
            h = None
        for pid in existing_pids:
            _terminate_pid_tree(pid)
        # 等待旧进程彻底释放句柄与系统托盘图标
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            h, already = _try_lock()
            if h and not already:
                break
            if h:
                k32.CloseHandle(h)
                h = None
            time.sleep(0.1)
        if not h:
            h, _ = _try_lock()

    _mutex_handle = h
    try:
        with open(_PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass
    return True


def release_single_instance() -> None:
    """退出时释放互斥体并清理自己的 PID 文件。"""
    global _mutex_handle
    if sys.platform == "win32" and _mutex_handle:
        try:
            k32 = ctypes.windll.kernel32
            k32.ReleaseMutex.argtypes = (ctypes.c_void_p,)
            k32.ReleaseMutex.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = (ctypes.c_void_p,)
            k32.CloseHandle.restype = wintypes.BOOL
            k32.ReleaseMutex(_mutex_handle)
            k32.CloseHandle(_mutex_handle)
        except Exception:
            pass
        _mutex_handle = None
    try:
        if os.path.isfile(_PID_FILE):
            with open(_PID_FILE, encoding="utf-8") as f:
                owner_pid = f.read().strip()
            if owner_pid == str(os.getpid()):
                os.remove(_PID_FILE)
    except Exception:
        pass
