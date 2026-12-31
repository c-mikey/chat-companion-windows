"""密钥初始化、引导与来源切换。只用临时配置，不读写真实密钥或访问网络。"""
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox

from app import persona, settings, settings_win
from core import engine, jev_client, providers


class KeySetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {"CODEX_HOME": str(root)}))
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

    def test_codex_speed_is_independent_and_only_visible_for_codex(self):
        cfg = self.cfg.with_suffix(".toml")
        cfg.write_text('service_tier = "fast"', encoding="utf-8")
        settings.save(connection_mode_text="cli", cli_agent_text="codex")
        w = self.window()
        buttons = w.codexSpeedButtons
        self.assertTrue(w.codexSpeedRow.isVisible())
        self.assertEqual(set(buttons), {"standard", "fast"})
        self.assertTrue(buttons["fast"].isChecked())
        self.assertIn("额度", w.codexSpeedHint.text())
        cfg.write_text('service_tier = "default"', encoding="utf-8")
        w.load()
        self.assertTrue(buttons["fast"].isChecked())
        for pref in ("standard", "fast"):
            buttons[pref].click()
            self.assertEqual(settings.codex_speed(), pref)
            settings.save(thinking_on=True)
            w.load()
            self.assertTrue(buttons[pref].isChecked())
            self.assertTrue(settings.thinking())
        self.assertEqual(cfg.read_text(encoding="utf-8"), 'service_tier = "default"')
        agents = {w.agentBox.itemData(i) for i in range(w.agentBox.count())}
        self.assertEqual(agents, set(settings_win.cli_agents.CLI_AGENTS))
        for aid in agents - {"codex"}:
            w._select_cli_agent(aid)
            self.assertFalse(w.codexSpeedRow.isVisible())
        w._select_cli_agent("codex")
        self.assertTrue(w.codexSpeedRow.isVisible())
        self.assertTrue(buttons["fast"].isChecked())
        w._switch_conn_mode("api")
        self.assertFalse(w.codexSpeedRow.isVisible())
        self.assertEqual(self.env, {})

    def test_old_codex_settings_are_initialized_once_without_touching_other_settings(self):
        base = {"connection_mode": "cli", "cli_agent": "codex", "other": 7}
        cfg = self.cfg.with_suffix(".toml")
        for old, expected in ((None, "fast"), ("follow", "fast"), ("standard", "standard"), ("fast", "fast")):
            with self.subTest(old=old):
                cfg.write_text('service_tier = "fast"', encoding="utf-8")
                self.cfg.write_text(json.dumps({**base, **({"codex_speed": old} if old else {})}), encoding="utf-8")
                settings.initialize_codex_speed()
                cfg.write_text('service_tier = "default"', encoding="utf-8")
                settings.initialize_codex_speed()
                self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8")), {**base, "codex_speed": expected})
        self.cfg.write_text(json.dumps({**base, "cli_agent": "gemini"}), encoding="utf-8")
        settings.initialize_codex_speed()
        self.assertNotIn("codex_speed", json.loads(self.cfg.read_text(encoding="utf-8")))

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

    def test_google_clis_keep_separate_models_and_ignore_old_connection_result(self):
        self.cfg.write_text(json.dumps({"connection_mode": "cli", "cli_agent": "codex",
                                        "cli_model": "example-codex", "codex_speed": "fast"}), encoding="utf-8")
        w = self.window()
        agents = [{"id": aid, "name": spec.name, "installed": True, "logged_in": True}
                  for aid, spec in settings_win.cli_agents.CLI_AGENTS.items()]
        w._apply_cli_statuses(agents)
        w._select_cli_agent("antigravity")
        self.assertEqual(w.cliModelEdit.text(), "")
        self.assertFalse(w.codexSpeedRow.isVisible())
        self.assertFalse(w.momentsVisionSwitch.isEnabled())
        w.cliModelEdit.setText("example-agy")
        w.saveButton.click()
        self.assertEqual(settings.cli_model(), "example-agy")
        self.assertTrue(settings.moments_vision())
        self.assertFalse(w.has_pending_edits())
        w._tested_model = "example-agy"
        w._select_cli_agent("gemini")
        w._on_cli_test_done("antigravity", True, "过时的结果")
        self.assertNotIn("过时", w.cliStatusLabel.text())
        self.assertEqual(settings.cli_agent(), "gemini")
        self.assertEqual(settings.cli_model(), "")
        self.assertEqual(w.momentsVisionSwitch.isEnabled(), settings_win.cli_agents.supports_vision("gemini"))
        w._select_cli_agent("codex")
        self.assertEqual(w.cliModelEdit.text(), "example-codex")
        self.assertTrue(w.codexSpeedButtons["fast"].isChecked())
        self.assertEqual(settings.cli_model("antigravity"), "example-agy")

    def test_antigravity_setup_flow_keeps_current_provider_until_ready(self):
        settings.save(connection_mode_text="cli", cli_agent_text="codex")
        w = self.window()
        agy = dict(id="antigravity", name="Antigravity CLI", installed=False, logged_in=False)
        states = [dict(id="codex", name="Codex CLI", installed=True, logged_in=True), agy]
        w._apply_cli_statuses(states)
        w._select_cli_agent("antigravity")
        self.assertTrue(w.cliInstallBtn.isVisible())
        self.assertFalse(w.cliLoginBtn.isVisible())
        w.cliInstallBtn.click()
        self.assertEqual(self.browser.call_args.args[0].host(), "antigravity.google")
        agy.update(installed=True, auth_state="unverified")
        w._apply_cli_statuses(states, auto_link=True)
        self.assertEqual(w.cliBadgeLbl.text(), "待验证")
        self.assertEqual(w.agentBox.currentData(), "antigravity")
        self.assertEqual(settings.cli_agent(), "codex")
        self.assertTrue(w.cliLoginBtn.isVisible() and w.cliTestBtn.isVisible())
        with patch.object(settings_win.cli_agents, "launch_login_terminal", return_value=(True, "登录")) as login:
            w.cliLoginBtn.click()
            login.assert_called_once_with("antigravity")
        agy.update(auth_state="signed_in", logged_in=True)
        w._apply_cli_statuses(states, auto_link=True)
        self.assertEqual(settings.cli_agent(), "antigravity")
        self.assertFalse(w.cliInstallBtn.isVisible())
        self.assertFalse(w.codexSpeedRow.isVisible())

    def test_unsupported_switches_do_not_overwrite_existing_preferences(self):
        settings.save(connection_mode_text="cli", cli_agent_text="codex", thinking_on=True, moments_vision_on=True)
        w = self.window()
        agents = [{"id": aid, "name": spec.name, "installed": True, "logged_in": True}
                  for aid, spec in settings_win.cli_agents.CLI_AGENTS.items()]
        w._apply_cli_statuses(agents)
        for aid in settings_win.cli_agents.CLI_AGENTS:
            with self.subTest(agent=aid):
                w._select_cli_agent(aid)
                for switch, supported in (
                    (w.thinkingSwitch, settings_win.cli_agents.supports_thinking(aid)),
                    (w.momentsVisionSwitch, settings_win.cli_agents.supports_vision(aid)),
                ):
                    self.assertEqual(switch.isEnabled(), supported)
                    self.assertEqual(switch.isChecked(), supported)
                    if not supported:
                        switch.click()
                        self.assertFalse(switch.isChecked())
                w.styleEdit.setText("示例 " + aid)
                w.saveButton.click()
                self.assertTrue(settings.thinking() and settings.moments_vision())
        w._select_cli_agent("codex")
        self.assertTrue(w.momentsVisionSwitch.isChecked() and w.thinkingSwitch.isChecked())

    def test_api_support_follows_saved_source_for_vision(self):
        settings.save(connection_mode_text="api", draft_provider_text="deepseek", thinking_on=True)
        w = self.window()
        self.assertFalse(w.momentsVisionSwitch.isEnabled())
        self.assertIn("DeepSeek", w.visionNote.text())
        self.assertTrue(w.thinkingSwitch.isChecked())
        w.draft.providerBox.setCurrentIndex(w.draft.ids.index("custom_openai"))
        self.assertFalse(w.thinkingSwitch.isEnabled())
        self.assertFalse(w.momentsVisionSwitch.isEnabled())
        w.baseEdit.setText("https://example.invalid")
        w.draft.modelBox.setCurrentText("fiction")
        w.draft.keyEdit.setText("fake")
        w.saveButton.click()
        self.assertTrue(w.momentsVisionSwitch.isEnabled())
        self.assertTrue(settings.thinking())

    def test_at_prefix_survives_a_new_window_and_target_toggle(self):
        settings.save(reply_target_on=True)
        w = self.window()
        self.assertTrue(w.atCheck.isChecked())
        w.atCheck.click()
        self.assertFalse(settings.at_prefix())
        w.targetSwitch.click()
        rebuilt = self.window()
        self.assertFalse(rebuilt.atCheck.isEnabled())
        rebuilt.targetSwitch.click()
        self.assertFalse(rebuilt.atCheck.isChecked())
        rebuilt.atCheck.click()
        self.assertTrue(settings.at_prefix())

    def test_cli_test_requires_expected_reply_before_switching(self):
        settings.save(connection_mode_text="cli", cli_agent_text="codex", thinking_on=True)
        w = self.window()
        w._apply_cli_statuses([
            dict(id="codex", name="Codex CLI", installed=True, logged_in=True),
            dict(id="antigravity", name="Antigravity CLI", installed=True, logged_in=False, auth_state="unverified")
        ])
        self.assertIn("凭据", w.cliBadgeLbl.text())
        w._select_cli_agent("antigravity")
        with patch.object(settings_win.threading, "Thread", side_effect=lambda target, daemon: Mock(start=target)), \
             patch.object(settings_win.cli_agents, "chat", side_effect=["please log in", '["连接成功"]']) as send:
            w.cliTestBtn.click()
            self.assertEqual(settings.cli_agent(), "codex")
            self.assertIn("未收到", w.cliStatusLabel.text())
            self.assertTrue(send.call_args.kwargs["thinking"])
            self.assertEqual(send.call_args.args[2], ["测试连接"])
            w.cliTestBtn.click()
            self.assertEqual(settings.cli_agent(), "antigravity")
            self.assertIn("已登录", w.cliBadgeLbl.text())

    def test_unsaved_directory_opens_selection_without_applying_it(self):
        w = self.window()
        path = self.cfg.parent
        saved = settings.collected_dir()
        w.dirEdit.setText(str(path))
        w._open_selected_dir()
        self.assertEqual(Path(self.browser.call_args.args[0].toLocalFile()), path)
        w.dirEdit.setText(str(path / "missing"))
        w._open_selected_dir()
        self.browser.assert_called_once()
        w.owner._open_collected_dir.assert_not_called()
        self.assertEqual(settings.collected_dir(), saved)

    def test_invalid_repo_cannot_silently_disable_updates(self):
        w = self.window()
        saved = settings.update_repo()
        for bad in ("", "https://example.invalid/repo", "../repo"):
            w.repoEdit.setText(bad)
            w.saveButton.click()
            self.assertEqual(settings.update_repo(), saved)
            self.assertTrue(w.has_pending_edits())
        w.repoEdit.setText("example/companion")
        w.saveButton.click()
        self.assertEqual(settings.update_repo(), "example/companion")

    def test_editing_and_immediate_actions_do_not_overwrite_each_other(self):
        settings.save(connection_mode_text="cli", cli_agent_text="codex")
        w = self.window()
        self.assertFalse(w.has_pending_edits())
        w.targetSwitch.click()
        self.assertEqual(w.targetSwitch.isChecked(), w.atCheck.isEnabled())
        self.assertFalse(w.has_pending_edits())
        w.styleEdit.setText("简短")
        self.assertTrue(w.has_pending_edits())
        w.revertButton.click()
        self.assertTrue(settings.reply_target())
        self.assertEqual(w.styleEdit.text(), "")
        self.assertFalse(w.has_pending_edits())
        w._select_tab(0)
        self.assertFalse(w.feed.isVisible())
        w.ocrButton.click()
        self.assertTrue(w.feed.isVisible())

    def test_unsaved_changes_close_choices_and_unconfigured_provider(self):
        w = self.window()
        w.styleEdit.setText("只说重点")

        def choose(role):
            box = self.app.activeModalWidget()
            for button in box.buttons():
                if box.buttonRole(button) == role:
                    button.click()
                    return
            box.reject()

        for role in (QMessageBox.RejectRole, QMessageBox.AcceptRole):
            QTimer.singleShot(0, lambda: choose(role))
            w.close()
            if role == QMessageBox.RejectRole:
                self.assertTrue(w.isVisible())
                self.assertEqual(settings.style(), "")
                self.assertTrue(w.has_pending_edits())
        self.assertFalse(w.isVisible())
        self.assertEqual(settings.style(), "只说重点")
        self.assertFalse(settings.has_llm_key())

    def test_antigravity_unavailable_does_not_prevent_other_settings(self):
        settings.save(connection_mode_text="cli", cli_agent_text="codex", cli_model_text="test")
        w = self.window()
        w._apply_cli_statuses([dict(id="antigravity", installed=False, logged_in=False)])
        w._select_cli_agent("antigravity")
        self.assertFalse(w.has_pending_edits())
        w.styleEdit.setText("自然")
        w.saveButton.click()
        self.assertEqual(settings.style(), "自然")
        self.assertEqual(settings.cli_agent(), "codex")
        self.assertEqual(settings.cli_model(), "test")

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

    def _pick_model(self, w, group, row):
        box = group.modelBox
        w.stack.currentWidget().ensureWidgetVisible(box)
        view = box.view()
        view.window().setAttribute(Qt.WA_DontShowOnScreen)
        self.app.processEvents()
        # 点绘制出的箭头，不能用 showPopup 或 setCurrentIndex 绕开实际点击区。
        point = QPoint(box.width() - 14, box.height() // 2)
        self.assertFalse(box.lineEdit().geometry().contains(point))
        QTest.mouseClick(box, Qt.LeftButton, pos=point)
        self.app.processEvents()
        self.assertTrue(view.isVisible())
        # Qt 刚打开菜单时会屏蔽首次鼠标释放。
        QTest.qWait(QApplication.doubleClickInterval() + 50)
        pos = view.visualRect(box.model().index(row, 0)).center()
        QTest.mouseMove(view.viewport(), pos)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
        self.app.processEvents()
        self.assertFalse(view.isVisible())
        self.assertEqual(box.currentText(), box.itemText(row))

    def test_openrouter_model_click_save_reopen_and_request(self):
        self.env[providers.JEV_ENV] = "fake-or"
        settings.save(connection_mode_text="cli", cli_agent_text="codex", use_jev_on=True)
        w = self.window()
        g = w.jev
        alias = "~typesafe/jev-latest"
        fixed = "typesafe/jev-1.13"
        self.list_models.assert_not_called()
        self.assertEqual(g.modelBox.count(), 2)
        self.list_models.return_value = [alias, fixed]
        w._list_models(g, g.revision, "openrouter", "fake-or", None)
        self.assertIn("密钥验证通过", g.status.text())
        self.assertEqual(g.modelBox.currentText(), fixed)
        self.assertFalse(w.has_pending_edits())
        self._pick_model(w, g, 0)
        self.assertTrue(w.has_pending_edits())
        self.assertEqual(g.modelBox.currentText(), alias)
        self.assertEqual(settings.jev_model(), fixed)
        self.assertEqual(w.jevStateChip.text(), "待保存")
        w.saveButton.click()
        self.assertFalse(w.has_pending_edits())
        self.assertEqual(settings.jev_model(), alias)
        self.assertEqual(g.modelBox.count(), 2)
        reopened = self.window()
        self.assertEqual(reopened.jev.modelBox.currentText(), alias)
        self.assertEqual(reopened.jev.modelBox.findText(fixed), 1)
        self.assertEqual(reopened.jev.fetchButton.text(), "验证密钥")
        self.list_models.assert_called_once()
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(engine, "draft_candidates", return_value=["好", "可以", "几点"]), \
             patch.object(jev_client.urllib.request, "urlopen") as send:
            send.return_value.__enter__.return_value.read.return_value = b'{"answers": {}}'
            engine.analyze([("her", "明天见？")], "friends", on_partial=lambda _: None,
                           jev_provider=settings.jev_provider(), jev_model=settings.jev_model())
            self.assertEqual([json.loads(call.args[0].data)["model"] for call in send.call_args_list],
                             [alias, alias])  # 情绪判断和候选排序

    def test_api_model_dropdown_preserves_manual_entry_and_clears_stale_options(self):
        self.env[providers.LLM_ENV] = "fake-llm"
        settings.save(connection_mode_text="api", draft_provider_text="deepseek", draft_model_text="custom-id")
        w = self.window()
        w.apply_theme("dark")
        g = w.draft
        w._models_fetched(g, g.revision, ["model-a", "model-b"], "")
        self.assertEqual(g.modelBox.currentText(), "custom-id")
        self.assertFalse(w.has_pending_edits())
        self._pick_model(w, g, 0)
        self.assertEqual(g.modelBox.currentText(), "model-a")
        w.saveButton.click()
        self.assertEqual(settings.draft_model(), "model-a")
        self.assertEqual(g.modelBox.count(), 2)
        g.keyEdit.setText("fake-new")
        self.assertEqual(g.modelBox.count(), 0)
        self.assertEqual(g.modelBox.currentText(), "model-a")
        g.modelBox.lineEdit().selectAll()
        QTest.keyClicks(g.modelBox.lineEdit(), "manual-id")
        w.saveButton.click()
        self.assertEqual(settings.draft_model(), "manual-id")

    def test_model_options_follow_provider_and_ignore_late_response(self):
        w = self.window()
        g = w.jev
        w.jevEnableSwitch.setChecked(True)
        g.providerBox.setCurrentIndex(g.ids.index("typesafe"))
        self.assertEqual(g.fetchButton.text(), "获取模型")
        self.assertEqual(g.modelBox.count(), 0)
        g.keyEdit.setText("fake-ts")
        self.list_models.return_value = ["jev-latest", "jev-other"]
        w._list_models(g, g.revision, "typesafe", "fake-ts", None)
        self.assertEqual(g.modelBox.count(), 2)
        self.assertEqual(g.modelBox.currentText(), "jev-latest")
        revision = g.revision
        g.providerBox.setCurrentIndex(g.ids.index("openrouter"))
        self.assertEqual(g.fetchButton.text(), "验证密钥")
        self.assertEqual(g.modelBox.findText("jev-other"), -1)
        self.assertEqual(g.modelBox.count(), 2)
        g.keyEdit.setText("fake-or")
        with patch.object(settings_win.threading, "Thread"):
            g.fetchButton.click()
        self.assertFalse(g.fetchButton.isEnabled())
        w._models_fetched(g, revision, ["old"], "")
        self.assertFalse(g.fetchButton.isEnabled())
        self.assertEqual(g.modelBox.findText("old"), -1)
        w._models_fetched(g, g.revision, [], "密钥被拒")
        self.assertTrue(g.fetchButton.isEnabled())
        self.assertEqual(g.modelBox.count(), 2)
        self.assertIn("密钥被拒", g.status.text())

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
