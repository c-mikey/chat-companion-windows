# -*- coding: utf-8 -*-
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import persona, settings, window_track
from app.settings_win import SettingsWindow


class PlatformSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        context = ExitStack()
        self.addCleanup(context.close)
        tmp = context.enter_context(TemporaryDirectory())
        context.enter_context(patch.object(settings, "_CONFIG", str(Path(tmp) / "config.json")))
        context.enter_context(patch.object(settings, "jev_key", return_value=""))
        context.enter_context(patch.object(settings, "llm_key", return_value=""))
        context.enter_context(patch.object(persona, "stats", return_value={"samples": 0, "corrections": 0, "profile": ""}))
        context.enter_context(patch.object(window_track, "set_native_dark_titlebar"))
        context.enter_context(patch.object(window_track, "set_taskbar_identity"))
        context.enter_context(patch.object(SettingsWindow, "_refresh_cli_cards_async"))

        self.owner = Mock(_sample_count=0)
        self.owner.current_chat.return_value = "【QQ】张三"
        self.window = SettingsWindow(self.owner)
        self.addCleanup(self.window.deleteLater)
        self.window.apply_theme("dark")
        self.window.load()
        self.window.resize(self.window.minimumSize())
        self.window.show()
        self.app.processEvents()

    def test_platforms_apply_immediately_and_allow_all_off(self):
        self.assertTrue(self.window.chatAppsButton.isVisible())
        self.assertIn("已开启 2 个", self.window.chatAppsButton.accessibleName())
        QTest.mouseClick(self.window.chatAppsButton, Qt.LeftButton)
        dialog = self.window.chatAppsDialog
        self.assertIs(self.app.activeModalWidget(), dialog)
        switches = dialog.switches
        self.assertEqual({key for key, toggle in switches.items() if toggle.isChecked()}, {"wechat", "kakaotalk"})
        for key in ("qq", "feishu"):
            QTest.mouseClick(switches[key], Qt.LeftButton)
            self.assertIn(key, settings.enabled_apps())
        self.assertFalse(self.window.has_pending_edits())

        for toggle in switches.values():
            QTest.mouseClick(toggle, Qt.LeftButton)
        self.assertEqual(settings.enabled_apps(), set())
        self.assertIn("全部关闭", self.window.chatAppsButton.accessibleName())

        QTest.keyClick(dialog, Qt.Key_Escape)
        self.assertFalse(dialog.isVisible())
        QTest.mouseClick(self.window.chatAppsButton, Qt.LeftButton)
        self.assertFalse(any(toggle.isChecked() for toggle in switches.values()))
        with patch.object(settings, "set_app_enabled", side_effect=OSError):
            QTest.mouseClick(switches["qq"], Qt.LeftButton)
        self.assertFalse(switches["qq"].isChecked())
        self.assertIn("无法保存", dialog.feedback.text())
        dialog.accept()

    def test_correction_only_edits_name_and_preserves_platform(self):
        self.owner.correct_chat_name.return_value = "【QQ】阅读群"
        self.assertIn("【QQ】张三", self.window.curChatLabel.toolTip())
        QTest.mouseClick(self.window.correctNameButton, Qt.LeftButton)
        dialog = self.app.activeModalWidget()
        self.assertEqual(dialog.nameEdit.selectedText(), "张三")
        self.assertFalse(dialog.confirm.isEnabled())
        dialog.nameEdit.setText(" 阅读群 ")
        QTest.keyClick(dialog.nameEdit, Qt.Key_Return)
        self.owner.correct_chat_name.assert_called_once_with("【QQ】张三", "【QQ】阅读群", merge=False)

    def test_account_label_survives_dialog_reopen_and_rename(self):
        self.window.chatAppsButton.click()
        dialog = self.window.chatAppsDialog
        edit = dialog.accounts["qq"]
        edit.setFocus()
        edit.setText("工作")
        QTest.keyClick(edit, Qt.Key_Tab)
        dialog.accept()
        self.assertEqual(settings.app_scope("qq"), "qq:工作")
        self.window.chatAppsButton.click()
        self.assertEqual(edit.text(), "工作")
        dialog.accept()
        self.owner.current_chat.return_value = "【QQ·工作】张三"
        self.owner.correct_chat_name.return_value = "【QQ·工作】小张"
        self.window.refresh_sync_summary()
        self.window.correctNameButton.click()
        popup = self.app.activeModalWidget()
        self.assertEqual(popup.nameEdit.text(), "张三")
        popup.nameEdit.setText("小张")
        popup.accept()
        self.owner.correct_chat_name.assert_called_once_with("【QQ·工作】张三", "【QQ·工作】小张", merge=False)


if __name__ == "__main__":
    unittest.main()
