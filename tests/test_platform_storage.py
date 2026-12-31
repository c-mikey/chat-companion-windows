"""用独立配置和合成记录验证各聊天应用的会话边界。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import collector, settings
from app.chatapps import scoped_title


class PlatformStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.config = root / "config.json"
        self.history = root / "collected"
        self.history.mkdir()
        for name, value in (("_CONFIG", str(self.config)), ("_DEFAULT_COLLECTED_DIR", str(self.history)),
                            ("win32crypt", None)):
            override = patch.object(settings, name, value)
            override.start()
            self.addCleanup(override.stop)

    def test_app_switches_allow_all_off_and_survive_other_settings(self):
        self.config.write_text('{"theme":"dark"}', encoding="utf-8")
        self.assertEqual(settings.enabled_apps(), {"wechat", "kakaotalk"})
        self.assertEqual(settings.set_app_enabled("wechat", False), {"kakaotalk"})
        self.assertEqual(settings.set_app_enabled("kakaotalk", False), set())
        settings.save(context_n=20)
        self.assertEqual(settings.enabled_apps(), set())
        data = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(data["enabled_apps"], [])
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(settings.set_app_enabled("qq", True), {"qq"})
        self.assertEqual(settings.set_app_enabled("feishu", True), {"qq", "feishu"})
        with self.assertRaises(ValueError):
            settings.set_app_enabled("unknown", True)
        self.assertEqual(settings.enabled_apps(), {"qq", "feishu"})

    def test_platform_paths_and_legacy_wechat_records(self):
        legacy = self.history / "张三.jsonl"
        old_record = '{"chat":"张三","who":"her","text":"原记录"}\n'.encode("utf-8")
        legacy.write_bytes(old_record)
        titles = {"wechat": "张三", "qq": "【QQ】张三", "feishu": "【飞书】张三", "kakaotalk": "【KakaoTalk】张三"}
        folders = {"wechat": "", "qq": "QQ", "feishu": "飞书", "kakaotalk": "KakaoTalk"}
        settings.save(sync_chats_list=list(titles.values()))
        for app, title in titles.items():
            with self.subTest(app=app):
                self.assertTrue(collector.collect(title, "me", None, f"{app} 新记录"))
                path = self.history / folders[app] / "张三.jsonl"
                self.assertEqual(Path(collector.chat_file_path(title)), path)
                rows = [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(rows[-1]["chat"], title)
                self.assertEqual(rows[-1]["text"], f"{app} 新记录")
                if app == "wechat":
                    self.assertEqual(len(rows), 2)
                    self.assertTrue(path.read_bytes().startswith(old_record))
                    self.assertNotIn("app", rows[-1])
                else:
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[-1]["app"], app)

    def test_windows_filename_collision_stays_within_each_platform(self):
        titles = ["【QQ】张/三", "【QQ】张:三", "【飞书】张:三"]
        settings.save(sync_chats_list=titles)
        for title in titles + titles[::-1]:
            self.assertTrue(collector.collect(title, "me", None, title))
        paths = [self.history / "QQ" / "张_三.jsonl", self.history / "QQ" / "张_三 (2).jsonl",
                 self.history / "飞书" / "张_三.jsonl"]
        for title, path in zip(titles, paths):
            self.assertEqual(Path(collector.chat_file_path(title)), path)
            rows = [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["chat"] for row in rows], [title, title])

    def test_defaults_aliases_and_renames_are_scoped_to_the_app(self):
        qq = "【QQ】张三"
        self.config.write_text(json.dumps({"chat_aliases": {"【飞书】旧识别": "张三"}}), encoding="utf-8")
        self.assertEqual(settings.resolve_title("【飞书】旧识别"), "【飞书】旧识别")
        settings.remember_chat_defaults(qq)
        settings.save(default_sync_on_val=True, default_companion_on_val=True)
        settings.set_chat_synced("张三", True)
        settings.set_chat_relationship("张三", "家人")
        settings.set_chat_relationship(qq, "同事")
        settings.set_chat_reply_muted("【飞书】张三", True)

        renamed = "【QQ】新名称"
        self.assertEqual(settings.correct_chat_name(qq, renamed), renamed)
        self.assertEqual(settings.resolve_title(qq), renamed)
        self.assertEqual(settings.relationship_for(renamed), "同事")
        self.assertEqual(settings.relationship_for("张三"), "家人")
        self.assertTrue(settings.is_chat_synced("张三"))
        self.assertFalse(settings.is_chat_synced(qq))
        self.assertTrue(settings.is_chat_reply_muted(renamed))
        self.assertTrue(settings.is_chat_reply_muted("【飞书】张三"))
        self.assertFalse(settings.is_chat_reply_muted("【KakaoTalk】张三"))
        before = self.config.read_bytes()
        for merge in (True, False):
            with self.assertRaisesRegex(ValueError, "同一个聊天应用"):
                settings.correct_chat_name(renamed, "张三", merge=merge)
            self.assertEqual(self.config.read_bytes(), before)

        settings.set_chat_synced(renamed, True)
        self.assertTrue(collector.collect(qq, "me", None, "按别名写入"))
        self.assertTrue((self.history / "QQ" / "新名称.jsonl").exists())
        self.assertFalse((self.history / "QQ" / "张三.jsonl").exists())

    def test_history_default_preservation_only_affects_its_own_app(self):
        qq = self.history / "QQ"
        qq.mkdir()
        (qq / "张三.jsonl").touch()
        (self.history / "李四.jsonl").touch()
        settings.save(default_sync_on_val=True, default_companion_on_val=True)
        for title in ("【QQ】张三", "李四"):
            self.assertFalse(settings.is_chat_synced(title))
            self.assertTrue(settings.is_chat_reply_muted(title))
        for title in ("张三", "【飞书】张三", "【QQ】李四"):
            self.assertTrue(settings.is_chat_synced(title))
            self.assertFalse(settings.is_chat_reply_muted(title))

    def test_non_wechat_contacts_named_moments_are_ordinary_chats(self):
        titles = ["【QQ】朋友圈", "【飞书】朋友圈", "【KakaoTalk】朋友圈"]
        settings.save(moments_comments_on=False)
        for title in titles:
            settings.set_chat_synced(title, True)
            settings.set_chat_reply_muted(title, False)
            settings.set_chat_relationship(title, "家人")
            self.assertEqual(settings.conversation_name(title), title)
            self.assertTrue(collector.collect(title, "me", None, "普通会话"))
        self.assertEqual(settings.sync_chats(), titles)
        self.assertEqual(settings.enabled_reply_chats(), titles)
        self.assertFalse(settings.is_chat_synced("朋友圈"))
        self.assertFalse(settings.moments_comments())
        self.assertEqual(settings.correct_chat_name("【QQ】朋友圈", "【QQ】正式名称"), "【QQ】正式名称")
        self.assertEqual(settings.relationship_for("【QQ】正式名称"), "家人")

    def test_wechat_titles_starting_with_an_app_label_keep_the_legacy_file(self):
        raw_title = "【QQ】张三"
        wechat = scoped_title("wechat", raw_title)
        legacy = self.history / f"{raw_title}.jsonl"
        legacy.write_text(json.dumps({"chat": raw_title}) + "\n", encoding="utf-8")
        settings.set_chat_synced(wechat, True)
        self.assertEqual(settings.conversation_name(wechat), wechat)
        self.assertFalse(settings.is_chat_synced(raw_title))
        self.assertTrue(collector.collect(wechat, "me", None, "微信记录"))
        self.assertEqual(Path(collector.chat_file_path(wechat)), legacy)
        self.assertEqual(len(legacy.read_text(encoding="utf-8").splitlines()), 2)
        self.assertFalse((self.history / "QQ").exists())
