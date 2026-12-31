"""以隔离配置验证已识别会话的默认值和单设开关。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import settings


class ChatPreferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.config = root / "config.json"
        self.history = root / "collected"
        self.history.mkdir()
        for field, value in (("_CONFIG", self.config), ("_DEFAULT_COLLECTED_DIR", self.history)):
            temporary_setting = patch.object(settings, field, str(value))
            temporary_setting.start()
            self.addCleanup(temporary_setting.stop)

    def set_config(self, **fields):
        self.config.write_text(json.dumps(fields), encoding="utf-8")

    def assert_state(self, title, *, sync, companion):
        self.assertIs(settings.is_chat_synced(title), sync)
        self.assertIs(not settings.is_chat_reply_muted(title), companion)

    def test_confirmed_chats_keep_defaults_in_both_directions(self):
        old, new, next_chat = "未开功能的旧会话", "首次识别的新会话", "下次首次识别"
        settings.remember_chat_defaults(old)
        with patch.object(settings, "_write_config") as write:
            settings.remember_chat_defaults(old)
            write.assert_not_called()
        self.assertNotIn(old, self.config.read_text(encoding="utf-8"))

        settings.save(default_sync_on_val=True, default_companion_on_val=True)
        self.assert_state(old, sync=False, companion=False)
        settings.remember_chat_defaults(new)
        self.assert_state(new, sync=True, companion=True)
        if settings.win32crypt is not None:
            self.assertEqual(settings.muted_sync_chats(), [old])
            self.assertEqual(settings.muted_reply_chats(), [old])

        settings.save(default_sync_on_val=False, default_companion_on_val=False)
        self.assert_state(old, sync=False, companion=False)
        self.assert_state(new, sync=True, companion=True)
        self.assert_state(next_chat, sync=False, companion=False)
        self.assertEqual(settings.sync_chats(), [new])
        self.assertEqual(settings.enabled_reply_chats(), [new])

        settings.set_chat_synced(new, False)
        settings.set_chat_reply_muted(new, True)
        settings.save(default_sync_on_val=True, default_companion_on_val=True)
        self.assert_state(new, sync=False, companion=False)
        self.assertIn(new, settings.muted_sync_chats())
        self.assertIn(new, settings.muted_reply_chats())

    def test_old_configuration_preserves_explicit_and_other_known_chats(self):
        self.set_config(
            sync_chats=["同比冲突", "正式同步（8）Q"],
            muted_sync_chats=["同比冲突", "明确关闭"],
            enabled_reply_chats=["明确开启", "朋友圈"],
            chat_aliases={"旧识别": "有别名会话"},
            chat_relationships={"有关系会话": "朋友"},
        )
        settings.save(default_sync_on_val=True, default_companion_on_val=True)
        self.assert_state("同比冲突", sync=True, companion=False)
        self.assert_state("正式同步", sync=True, companion=False)
        self.assert_state("明确关闭", sync=False, companion=False)
        self.assert_state("明确开启", sync=False, companion=True)
        self.assert_state("旧识别", sync=False, companion=False)
        self.assert_state("有关系会话", sync=False, companion=False)
        self.assert_state("朋友圈", sync=False, companion=True)
        self.assertNotIn("朋友圈", settings.enabled_reply_chats())
        self.assertEqual(settings.sync_chats(), ["同比冲突", "正式同步"])

        settings.set_chat_reply_muted("朋友圈", True)
        settings.save(default_companion_on_val=False)
        self.assert_state("朋友圈", sync=False, companion=False)

    def test_aliases_and_correction_use_one_snapshot(self):
        self.set_config(chat_aliases={"旧识别": "曾用名"})
        settings.remember_chat_defaults("旧识别")
        settings.save(default_sync_on_val=True, default_companion_on_val=True)
        settings.correct_chat_name("曾用名", "新名称")
        for title in ("旧识别", "曾用名", "新名称"):
            with patch.object(settings, "_write_config") as write:
                settings.remember_chat_defaults(title)
                write.assert_not_called()
            self.assert_state(title, sync=False, companion=False)
        self.assertEqual(settings.muted_sync_chats(), ["新名称"])

        settings.remember_chat_defaults("合并目标")
        with self.assertRaises(settings.ChatNameConflict):
            settings.correct_chat_name("新名称", "合并目标")
        settings.set_chat_synced("新名称", False)
        settings.correct_chat_name("新名称", "合并目标", merge=True)
        self.assert_state("旧识别", sync=False, companion=True)
        self.assert_state("合并目标", sync=False, companion=True)

    def test_history_checks_only_the_configured_directory_during_default_changes(self):
        configured = self.history / "configured"
        configured.mkdir()
        (configured / "原落盘.jsonl").write_bytes(b"synthetic data that must not be read")
        (configured / "碰撞 (2).jsonl").touch()
        (configured / "清洗_会话.jsonl").touch()
        (configured / "朋友圈.jsonl").touch()
        (configured / "子目录.jsonl").mkdir()
        (self.history / "非配置目录.jsonl").touch()
        self.set_config(collected_dir=str(configured))
        actual_open = open

        def config_file_only(path, *args, **kwargs):
            self.assertNotEqual(Path(path).suffix, ".jsonl")
            return actual_open(path, *args, **kwargs)

        with patch.object(settings.os, "scandir", wraps=settings.os.scandir) as scan, patch(
            "builtins.open", side_effect=config_file_only
        ):
            settings.save(at_prefix_on=False)
            settings.save(default_sync_on_val=False)
            scan.assert_not_called()
            settings.save(default_companion_on_val=True, default_sync_on_val=True)
            scan.assert_called_once_with(str(configured))
        self.assert_state("原落盘", sync=False, companion=False)
        if settings.win32crypt is not None:
            self.assertIn("原落盘", settings.muted_sync_chats())
            self.assertIn("原落盘", settings.muted_reply_chats())
        for title in ("碰撞 (2)", "清洗_会话", "子目录", "非配置目录"):
            self.assert_state(title, sync=True, companion=True)
        self.assert_state("朋友圈", sync=False, companion=False)

    def test_history_filenames_do_not_grant_sync_after_default_off(self):
        (self.history / "只有旧记录.jsonl").touch()
        self.set_config(default_sync_on=True, sync_chats=["明确开启"])
        settings.save(default_sync_on_val=False)
        self.assertFalse(settings.is_chat_synced("只有旧记录"))
        self.assertTrue(settings.is_chat_synced("明确开启"))

    def test_at_prefix_is_persisted_independently(self):
        self.assertTrue(settings.at_prefix())
        settings.save(at_prefix_on=False, reply_target_on=True)
        settings.save(theme_text="dark")
        self.assertFalse(settings.at_prefix())
        self.assertTrue(settings.reply_target())
        settings.save(at_prefix_on=True, reply_target_on=False)
        self.assertTrue(settings.at_prefix())
        self.assertFalse(settings.reply_target())

    def test_no_dpapi_fallback_keeps_double_off_title_out_of_config(self):
        with patch.object(settings, "win32crypt", None):
            settings.remember_chat_defaults("双关且未单设")
            self.assertNotIn("双关且未单设", self.config.read_text(encoding="utf-8"))
            settings.save(default_sync_on_val=True, default_companion_on_val=True)
            self.assert_state("双关且未单设", sync=False, companion=False)
            settings.remember_chat_defaults("默认已开启")
            settings.save(default_sync_on_val=False, default_companion_on_val=False)
            self.assert_state("默认已开启", sync=True, companion=True)
            self.assertEqual(settings.sync_chats(), ["默认已开启"])

    def test_non_chats_and_unreadable_config_are_not_written(self):
        for title in (None, "", "当前会话", "朋友圈"):
            settings.remember_chat_defaults(title)
        self.assertFalse(self.config.exists())
        self.config.write_bytes(b'{"truncated":')
        settings.remember_chat_defaults("候选名称")
        self.assertEqual(self.config.read_bytes(), b'{"truncated":')

    def test_settings_saved_elsewhere_replace_cached_values(self):
        self.set_config(at_prefix=False, default_sync_on=True)
        self.assertFalse(settings.at_prefix())
        self.assertTrue(settings.is_chat_synced("新会话"))
        replacement = self.config.with_suffix(".tmp")
        replacement.write_text(json.dumps({"at_prefix": True, "default_sync_on": False}), encoding="utf-8")
        replacement.replace(self.config)
        self.assertTrue(settings.at_prefix())
        self.assertFalse(settings.is_chat_synced("新会话"))

    @unittest.skipIf(settings.win32crypt is None, "Windows DPAPI unavailable")
    def test_clearing_relationship_keeps_chat_in_actual_state_list(self):
        title = "从关系设置升级的会话"
        self.set_config(chat_relationships={title: "朋友"})
        settings.save(default_companion_on_val=True)
        self.assertIn(title, settings.muted_reply_chats())
        settings.set_chat_relationship(title, None)
        self.assertFalse(settings.has_chat_relationship(title))
        self.assertIn(title, settings.muted_reply_chats())
        self.assertNotIn(title, self.config.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
