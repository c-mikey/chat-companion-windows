"""会话更名、合并和首次重新采集，仅使用临时配置和虚构记录。"""
import json
from pathlib import Path
from queue import SimpleQueue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import collector, settings


class RenameTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / "config.json"
        self.log = self.root / "history"
        self.log.mkdir()
        config = patch.object(settings, "_CONFIG", str(self.cfg))
        config.start()
        self.addCleanup(config.stop)
        self.init()

    def init(self, **kwargs):
        self.cfg.write_text(json.dumps(dict(collected_dir=str(self.log), **kwargs)), encoding="utf-8")

    def seed(self, name, times):
        path = Path(collector.chat_file_path(name))
        with path.open("w", encoding="utf-8") as out:
            for t in times:
                row = dict(ts=f"2025-01-01T01:02:{t:02d}+08:00", chat=name, who="her",
                           name="成员", text="同一段文字", extra={"t": t})
                out.write(json.dumps(row) + "\n")
        return path

    def rows(self, file):
        return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]

    def snapshot(self):
        return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_rename_then_reopen_using_original_ocr_and_intermediate_names(self):
        old, mid, new = "-读书", "📚-读书", "📚-读书会"
        self.init(sync_chats=[old], muted_reply_chats=[old], chat_relationships={old: "同事"})
        path = self.seed(old, [1, 2])
        settings.correct_chat_name(old, mid)
        self.assertFalse(path.exists())
        self.assertTrue((self.log / f"{mid}.jsonl").is_file())
        settings.correct_chat_name(mid, new)
        settings._config_snapshot.cache_clear()
        for name in (old, mid, new):
            self.assertEqual(settings.conversation_name(name), new)
            self.assertTrue(settings.is_chat_reply_muted(name))
            self.assertEqual(settings.relationship_for(name), "同事")
            self.assertTrue(collector.collect(name, "me", None, "新消息"))
        final = self.log / f"{new}.jsonl"
        self.assertEqual(list(self.log.iterdir()), [final])
        self.assertEqual([r["chat"] for r in self.rows(final)], [new] * 5)

    def test_merge_existing_alias_files_retains_equal_rows_and_metadata(self):
        self.init(sync_chats=["📘笔记"], chat_aliases={"旧名": "📘笔记"})
        self.seed("旧名", [1, 3, 4, 5, 5])
        target = self.seed("📘笔记", [2, 6, 7, 8])
        settings.correct_chat_name("别名", "📘笔记", merge=True)
        self.assertEqual(list(self.log.iterdir()), [target])
        rows = self.rows(target)
        self.assertEqual([r["extra"]["t"] for r in rows], [1, 2, 3, 4, 5, 5, 6, 7, 8])
        self.assertTrue(all(r["chat"] == "📘笔记" and r["text"] == "同一段文字" for r in rows))
        self.assertTrue(collector.collect("旧名", "her", None, "新记录"))
        self.assertEqual(len(self.rows(target)), 10)

    def test_destination_file_alone_needs_confirmation(self):
        self.seed("来源", [1])
        self.seed("目标", [2])
        before = self.snapshot()
        with self.assertRaises(settings.ChatNameConflict):
            settings.correct_chat_name("来源", "目标")
        self.assertEqual(self.snapshot(), before)

    def test_broken_and_unrelated_history_cannot_be_overwritten(self):
        source = self.seed("来源", [1])
        for bad in (b"{", b'{"chat":"else"}', b'{"app":"qq"}', b'{"chat":[]}', b'\xff'):
            with self.subTest(row=bad):
                source.write_bytes(bad if bad == b"{" else self.seed("来源", [1]).read_bytes() + bad)
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    settings.correct_chat_name("来源", "新名")
                self.assertEqual(self.snapshot(), before)

    def test_configuration_failure_restores_original_bytes(self):
        self.init(sync_chats=["来源"])
        self.seed("来源", [1])
        self.seed("目标", [2])
        before = self.snapshot()
        with patch.object(settings, "_write_config", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                settings.correct_chat_name("来源", "目标", merge=True)
        self.assertEqual(self.snapshot(), before)

    def test_locked_source_after_staging_destination_restores_both_files(self):
        source = self.seed("来源", [1])
        self.seed("目标", [2])
        before = self.snapshot()
        rename = Path.rename

        def blocked(path, target):
            if path == source:
                raise PermissionError("文件被占用")
            return rename(path, target)

        with patch.object(Path, "rename", blocked), self.assertRaises(PermissionError):
            settings.correct_chat_name("来源", "目标", merge=True)
        self.assertEqual(self.snapshot(), before)

    def test_rename_does_not_orphan_a_numbered_file_or_mix_owners(self):
        self.init(sync_chats=["海/边", "海:边"])
        base = self.seed("海/边", [1])
        other = self.seed("海:边", [2])
        settings.correct_chat_name("海/边", "海_边")
        self.assertEqual(self.rows(base)[0]["chat"], "海_边")
        settings.correct_chat_name("海_边", "新名称")
        self.assertTrue(collector.collect("海:边", "me", None, "下次识别"))
        self.assertFalse(base.exists())
        self.assertEqual([r["chat"] for r in self.rows(other)], ["海:边", "海:边"])

    def test_account_and_platform_specific_rename(self):
        name = "【QQ·个人】小伙伴"
        self.init(sync_chats=[name, "【QQ·工作】小伙伴", "小伙伴"])
        for item in settings.sync_chats():
            self.assertTrue(collector.collect(item, "me", None, "内容"))
        before = self.snapshot()
        settings.correct_chat_name(name, "【QQ·个人】好友")
        for p, content in before.items():
            if p.parent.name == "个人":
                self.assertFalse(p.exists())
                row, = self.rows(p.with_name("好友.jsonl"))
                self.assertEqual((row["chat"], row["app"], row["account"]), ("【QQ·个人】好友", "qq", "个人"))
            elif p != self.cfg:
                self.assertEqual(p.read_bytes(), content)

    def test_first_screen_skips_only_confirmed_replay_and_retains_context(self):
        import main

        old, new = "原名", "💻新名"
        self.init(sync_chats=[old], muted_reply_chats=[old])
        batch = [("her", None, "明天上午开会"), ("me", None, "好的已记下")]
        for row in batch:
            self.assertTrue(collector.collect(old, *row))
        settings.correct_chat_name(old, new)
        inbox = SimpleQueue()
        inbox.put(("lines", old, [*batch, ("her", None, "这是新消息")], None))
        with (patch.multiple(main, create=True, inbox=inbox, chats={}, ov=Mock(),
                             state={**main.state, "chat": new, "app": "wechat"}),
              patch.object(main, "request_analysis") as analyze,
              patch.object(main.persona, "stats", return_value={"samples": 0}),
              patch.object(main.persona, "record_human_reply") as learn):
            main.drain()
            self.assertEqual(len(main.chat_of(new)["history"]), 3)
            learn.assert_not_called()
            analyze.assert_not_called()
        self.assertEqual([r["text"] for r in self.rows(self.log / f"{new}.jsonl")],
                         ["明天上午开会", "好的已记下", "这是新消息"])
