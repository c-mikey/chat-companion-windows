"""密钥初始化、引导与来源切换。只用临时配置，不读写真实密钥或访问网络。"""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit

from app import persona, settings, settings_win
from core import jev_client, providers


class KeySetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.cfg = root / "config.json"
        self.env = {}
        stack.enter_context(patch.object(settings, "_CONFIG", str(self.cfg)))
        stack.enter_context(patch.object(persona, "_PERSONA_PATH", str(root / "persona.json")))
        stack.enter_context(patch.object(settings, "_read_env", lambda k: self.env.get(k, "")))
        stack.enter_context(patch.object(settings, "_set_key", self.env.__setitem__))
        stack.enter_context(patch.object(settings, "_notify_env"))
        stack.enter_context(patch.object(settings_win.SettingsWindow, "_refresh_cli_cards_async"))
        self.browser = stack.enter_context(patch.object(settings_win.QDesktopServices, "openUrl", return_value=True))
        self.list_models = stack.enter_context(patch.object(jev_client, "list_models"))

    def window(self):
        w = settings_win.SettingsWindow(Mock(current_chat=Mock(return_value=""), _sample_count=0))
        self.addCleanup(w.deleteLater)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.apply_theme("light")
        w.load()
        w._select_tab(2)
        w.show()
        self.app.processEvents()
        return w

    def test_clean_profile_and_official_key_links(self):
        self.assertFalse(settings.has_jev_key() or settings.has_llm_key() or settings.use_jev())
        w = self.window()
        self.assertFalse(w.jevDetailWrap.isVisible())
        w.jevEnableSwitch.setChecked(True)
        self.assertEqual(w.jevStateChip.text(), "待填密钥")
        self.assertEqual(w.jev.keyEdit.echoMode(), QLineEdit.Password)
        for provider, url in (("openrouter", "https://openrouter.ai/settings/keys"),
                              ("typesafe", "https://console.typesafe.ai/settings/keys")):
            w.jev.providerBox.setCurrentIndex(w.jev.ids.index(provider))
            self.assertTrue(w.jev.status.isVisible())
            self.assertIn("保存设置", w.jev.status.text())
            w.jev.createKey.click()
            self.assertEqual(self.browser.call_args.args[0].toString(), url)
        self.assertFalse(self.cfg.exists())
        self.assertEqual(self.env, {})
        self.list_models.assert_not_called()
        self.browser.return_value = False
        w.jev.createKey.click()
        self.assertIn(url, w.jev.status.text())

    def test_save_reopen_and_switch_only_use_matching_provider(self):
        w = self.window()
        w._switch_conn_mode("cli")
        w.jevEnableSwitch.setChecked(True)
        w.jev.keyEdit.setText("fake-or")
        self.assertEqual(w.jevStateChip.text(), "待保存")
        self.assertFalse(settings.use_jev())
        w.saveButton.click()
        self.assertEqual(self.env, {providers.JEV_ENV: "fake-or"})
        self.assertNotIn("fake-or", self.cfg.read_text(encoding="utf-8"))
        w.load()
        self.assertTrue(settings.use_jev())
        self.assertEqual(w.jevStateChip.text(), "● 已开启")
        self.assertEqual(w.jev.keyEdit.text(), "")
        w.jev.keyEdit.setText("unsaved-or")
        w.jev.providerBox.setCurrentIndex(w.jev.ids.index("typesafe"))
        self.assertEqual(w.jev.keyEdit.text(), "")
        with patch.object(settings_win.threading, "Thread") as worker:
            w.jev.fetchButton.click()
            worker.assert_not_called()
        w.saveButton.click()
        self.assertEqual(settings.jev_provider(), "openrouter")
        self.assertEqual(settings.jev_key(), "fake-or")
        w.jev.keyEdit.setText("fake-ts")
        w.saveButton.click()
        self.assertEqual(settings.jev_provider(), "typesafe")
        self.assertEqual(settings.jev_key(), "fake-ts")
        self.assertNotIn("fake-ts", self.cfg.read_text(encoding="utf-8"))
        w.jev.providerBox.setCurrentIndex(w.jev.ids.index("openrouter"))
        w.jevEnableSwitch.setChecked(False)
        w.saveButton.click()
        self.assertFalse(settings.use_jev())
        self.assertEqual(settings.jev_provider(), "typesafe")

    def test_legacy_variables_do_not_enable_judging_or_follow_provider_changes(self):
        self.env.update(OPENROUTER_API_KEY="fake-or", DEEPSEEK_API_KEY="fake-ds")
        self.assertTrue(settings.has_jev_key() and settings.has_llm_key())
        self.assertFalse(settings.use_jev())
        settings.save(thinking_on=True)
        self.assertEqual(len(self.env), 2)
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(jev_client._api_key(providers.JEV_ENV, "openrouter"), "fake-or")
            self.assertEqual(jev_client._api_key(providers.LLM_ENV, "deepseek"), "fake-ds")
            for slot, provider in ((providers.JEV_ENV, "typesafe"), (providers.LLM_ENV, "openai")):
                with self.assertRaises(jev_client.JevError):
                    jev_client._api_key(slot, provider)

    def test_key_error_redaction_and_late_results(self):
        w = self.window()
        w.jevEnableSwitch.setChecked(True)
        group = w.jev
        group.keyEdit.setText("fake-secret")
        rev = group.revision
        self.list_models.side_effect = RuntimeError("拒绝 fake-secret")
        w._list_models(group, rev, "openrouter", "fake-secret", None)
        self.assertNotIn("fake-secret", group.status.text())
        self.assertIn("已隐藏", group.status.text())
        group.providerBox.setCurrentIndex(group.ids.index("typesafe"))
        w._models_fetched(group, rev, ["old-result"], "")
        self.assertEqual(group.modelBox.findText("old-result"), -1)
        self.assertIn("TypeSafe", group.status.text())

    def test_failed_provider_save_preserves_old_credential(self):
        self.env[providers.JEV_ENV] = "fake-or"
        with patch.object(settings, "_write_config", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                settings.save(jev_provider_text="typesafe", jev_key_text="fake-ts")
        self.assertEqual(settings.jev_provider(), "openrouter")
        self.assertEqual(settings.jev_key(), "fake-or")

    def test_draft_key_cannot_follow_custom_base_url(self):
        settings.save(draft_provider_text="custom_openai", draft_base_url_text="https://first.invalid/v1",
                      llm_key_text="fake-first", draft_model_text="model")
        w = self.window()
        self.assertEqual(w._stored_key(w.draft), "fake-first")
        w.baseEdit.setText("https://other.invalid/v1")
        with patch.object(settings_win.threading, "Thread") as worker:
            w.draft.fetchButton.click()
            worker.assert_not_called()
        w.saveButton.click()
        self.assertEqual(settings.draft_base_url(), "https://first.invalid/v1")
        self.assertNotIn("fake-first", self.cfg.read_text(encoding="utf-8"))
