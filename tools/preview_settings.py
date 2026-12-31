# -*- coding: utf-8 -*-
"""设置界面交互预览：内存数据，退出即丢弃，不操作本机服务。"""
from __future__ import annotations

import argparse
from copy import deepcopy
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from app import persona, settings, window_track
from app.settings_win import SettingsWindow
from core import cli_agents

_DATA = {"connection_mode": "cli", "cli_agent": "codex", "codex_speed": "standard",
         "sync_chats": ["示例会话", "周末徒步小队"], "enabled_reply_chats": ["示例会话"],
         "collected_dir": "预览目录（仅示意）", "theme": "light"}
_KEYS = {}
settings._load_config = lambda path=None: deepcopy(_DATA)
settings._read_config = lambda: _DATA
settings._preserve_disabled_history = lambda *_args: None
settings._write_config = lambda data: (_DATA.clear(), _DATA.update(data))
settings._read_env = lambda name: _KEYS.get(name, "")
settings._set_key = lambda name, value: _KEYS.__setitem__(name, value)
settings._notify_env = lambda: None
settings.default_collected_dir = lambda: "预览目录（仅示意）"
settings._DEFAULT_COLLECTED_DIR = "预览目录（仅示意）"
persona.stats = lambda: {"samples": 3, "corrections": 1, "profile": ""}
persona.clear = lambda: None
window_track.set_taskbar_identity = lambda *args, **kwargs: None


def statuses():
    result = []
    for aid, spec in cli_agents.CLI_AGENTS.items():
        installed = aid not in ("antigravity", "qwen")
        logged = aid in ("codex", "claude")
        result.append(dict(id=aid, name=spec.name, vendor=spec.vendor,
                           installed=installed, logged_in=logged,
                           status_text="已登录" if logged else "待登录" if installed else "未安装"))
    return result


class Preview(SettingsWindow):
    def blocked(self, *_args, **_kwargs):
        self._show_feedback("此操作在预览中不可用。")

    def _refresh_cli_cards_async(self, auto_link=False):
        self._apply_cli_statuses(statuses(), auto_link=False)
        if auto_link:
            self.blocked()

    _refresh_cli_cards = _refresh_cli_cards_async
    _auto_detect_and_link_cli = blocked
    _install_selected_cli = blocked
    _login_selected_cli = blocked
    _test_selected_cli = blocked
    _fetch_models = blocked
    _open_jev_keys = blocked
    _pick_collected_dir = blocked
    _open_selected_dir = blocked
    _open_update_url = blocked
    _correct_name = blocked
    _clear_persona = blocked

    def _show_feedback(self, text, error=False):
        super()._show_feedback(text + ("（仅预览）" if text and "预览" not in text else ""), error)

    def closeEvent(self, event):
        event.accept()
        QApplication.quit()


class Owner:
    _sample_count = 3
    on_toggle_debug = None
    lyrics = SimpleNamespace(hide=lambda: None)

    def current_chat(self):
        return "示例会话"

    def set_theme(self, mode):
        self.window.apply_theme("light" if mode == "auto" else mode, mode)

    def _open_collected_dir(self):
        self.window.blocked()

    def _refresh_rail_buttons(self):
        pass

    def _refresh_glow_visibility(self):
        pass

    def _set_chat_synced(self, chat, on):
        settings.set_chat_synced(chat, on)
        self.window.refresh_sync_summary()

    def _set_chat_reply_enabled(self, chat, on):
        settings.set_chat_reply_muted(chat, not on)
        self.window.refresh_sync_summary()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--page", type=int, choices=range(4), default=0)
    parser.add_argument("--theme", choices=("dark", "light"), default="light")
    parser.add_argument("--smoke", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Jev.ChatCompanion.Preview")
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(True)
    app.setWindowIcon(QIcon(str(Path(__file__).resolve().parents[1] / "app" / "jev.ico")))
    owner = Owner()
    window = Preview(owner)
    owner.window = window
    window.setWindowIcon(app.windowIcon())
    window.setWindowTitle("Jev 伴聊 · 设置（界面预览）")
    window.feed.setPlainText("10:30  对方  周末要不要一起去徒步？\n10:31  我  好呀，几点出发？")
    window.load()
    window.apply_theme(args.theme, args.theme)
    window._select_tab(args.page)
    window.show()
    if args.smoke:
        QTimer.singleShot(200, app.quit)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
