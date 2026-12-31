"""以合成名称和画面验证会话切换、偏好和本地同步。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from queue import SimpleQueue
from threading import Event
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import collector, ocr, settings, worker
from app.chat_titles import clean_ocr_title


class ChatTitleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Path(tmp.name) / "config.json"
        config = patch.object(settings, "_CONFIG", str(self.cfg))
        config.start()
        self.addCleanup(config.stop)
        env = patch.object(settings, "_read_env", return_value="")
        env.start()
        self.addCleanup(env.stop)

    def write_config(self, **fields):
        self.cfg.write_text(json.dumps(fields), encoding="utf-8")

    def test_member_count_and_icon(self):
        for suffix in ("（4）Q", " ( 35 ) Q", "(50)", " （２６）", "（11）α"):
            self.assertEqual(clean_ocr_title("产品 2 组" + suffix), "产品 2 组")
        for name in ("项目 Q", "设计（北区）", "小夏25.11.01", "群（3）讨论", "Q"):
            self.assertEqual(clean_ocr_title(name), name)
        self.assertEqual(clean_ocr_title("测试（2）（35）Q"), "测试（2）")

    def test_title_ocr_ignores_tools_and_keeps_distinct_numbers(self):
        header = np.full((60, 480, 3), 245, np.uint8)
        left = [[12, 10], [155, 10], [155, 34], [12, 34]]
        icon = np.array([[411, 1], [435, 1], [435, 8], [411, 8]])
        with patch.object(ocr, "_engine") as engine:
            engine.return_value.side_effect = lambda image, **_: (
                [(icon * (image.shape[1] / header.shape[1]), "Q", 0.99)], None
            )
            self.assertEqual(ocr.read_title(header), "")
            engine.return_value.side_effect = None
            engine.return_value.return_value = ([(left, "测试项目群（12）Q", 0.98), (icon, "Q", 0.99)], None)
            self.assertEqual(ocr.read_title(header), "测试项目群")
            engine.return_value.side_effect = [
                ([(left, "林安25.12.11", 0.97)], None),
                ([(left, "林安25.12.17", 0.99)], None),
            ]
            self.assertEqual(ocr.read_title(header), "林安25.12.11")

    def test_rosters_settings_and_output_share_confirmed_names(self):
        wrong, right = "小春25.11.01", "小昊25.11.01"
        group, variant = "设计群", "设计群（5）Q"
        self.write_config(
            chat_aliases={wrong: right}, sync_chats=[group, variant, wrong, right, "当前会话"],
            enabled_reply_chats=[wrong, right], muted_reply_chats=[group, variant],
            muted_sync_chats=["编辑群（3）Q", "编辑群"], chat_relationships={wrong: "同事"},
        )
        self.assertEqual(settings.sync_chats(), [group, right])
        self.assertEqual(settings.enabled_reply_chats(), [right])
        self.assertEqual(settings.muted_reply_chats(), [group])
        self.assertEqual(settings.muted_sync_chats(), ["编辑群"])
        self.assertEqual(settings.relationship_for(right), "同事")
        self.assertTrue(settings.is_chat_synced(variant))
        self.assertTrue(settings.is_chat_synced(wrong))
        self.assertFalse(settings.is_chat_reply_muted(right))
        self.assertTrue(settings.is_chat_reply_muted(right + "、小林"))

        for name in (wrong, right):
            self.assertTrue(collector.collect(name, "her", None, "测试", base_dir=str(self.cfg.parent)))
        files = list(self.cfg.parent.glob("*.jsonl"))
        self.assertEqual([p.stem for p in files], [right])
        rows = files[0].read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(row)["chat"] for row in rows], [right, right])
        settings.set_chat_synced(wrong, False)
        settings.set_chat_reply_muted(right, True)
        settings.save(default_companion_on_val=True, default_sync_on_val=True)
        self.assertFalse(settings.is_chat_synced(right))
        self.assertTrue(settings.is_chat_reply_muted(wrong))
        self.assertEqual(settings.chat_aliases(), {wrong: right})
        self.assertEqual(settings.chat_relationships(), {right: "同事"})
        self.assertFalse(settings.is_chat_synced("当前会话"))

    def test_correction_uses_exact_names_and_keeps_old_names_resolving(self):
        self.assertEqual(settings.correct_chat_name("  项目A  ", "  项目B  "), "项目B")
        self.assertEqual(settings.correct_chat_name("项目B", "项目C"), "项目C")
        self.assertEqual(settings.chat_aliases(), {"项目A": "项目C", "项目B": "项目C"})
        self.assertEqual(settings.resolve_title("项目a"), "项目a")
        self.assertEqual(settings.resolve_title("项目A 2"), "项目A 2")
        self.assertEqual(settings.correct_chat_name("项目C", "项目A"), "项目A")
        settings.save(context_n=20)
        self.assertEqual(settings.chat_aliases(), {"项目B": "项目A", "项目C": "项目A"})
        for name in ("项目A", "项目B", "项目C"):
            self.assertEqual(settings.resolve_title(name), "项目A")

    def test_sync_keeps_distinct_chats_with_the_same_windows_filename_separate(self):
        root = self.cfg.parent
        names = ["项目/甲", "项目_甲", "项目:甲", "长" * 120 + "甲", "长" * 120 + "乙"]
        if sys.platform == "win32":
            names.extend(["Team", "team"])
        self.write_config(sync_chats=names)
        for name in names + names[::-1]:
            self.assertTrue(collector.collect(name, "her", None, "测试", base_dir=str(root)))
        self.assertEqual(len(list(root.glob("*.jsonl"))), len(names))
        for name in names:
            path = Path(collector.chat_file_path(name, str(root)))
            records = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual([json.loads(row)["chat"] for row in records], [name, name])

    def test_invalid_and_stale_corrections_do_not_write(self):
        self.write_config(chat_aliases={"旧名": "现名", "别的旧名": "别的现名"})
        original = self.cfg.read_bytes()
        cases = (("", "新名"), ("现名", "　"), ("现名", " 现名 "), ("当前会话", "新名"),
                 ("朋友圈", "新名"), ("现名", "当前会话"), ("现名", " 朋友圈 "),
                 ("现名", "新\x00名"), ("现名", "新名\n"), ("现名", "新\u202e名"),
                 ("旧名", "新名"), ("现名", "别的旧名"))
        for old, new in cases:
            with self.subTest(old=old, new=new):
                with self.assertRaises(ValueError) as error:
                    settings.correct_chat_name(old, new, merge=True)
                self.assertNotIsInstance(error.exception, settings.ChatNameConflict)
                self.assertEqual(self.cfg.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "正式名称“别的现名”"):
            settings.correct_chat_name("现名", "别的旧名")

    def test_correction_can_replace_an_existing_malformed_ocr_name(self):
        old = "项目\x00名\ud800"
        self.write_config(sync_chats=[old])
        self.assertEqual(settings.correct_chat_name(old, "项目名"), "项目名")
        self.assertEqual(settings.resolve_title(old), "项目名")
        self.assertEqual(settings.sync_chats(), ["项目名"])

    def test_existing_target_requires_confirmation_for_each_settings_source(self):
        sources = (
            {"chat_aliases": {"目标旧名": "目标"}},
            {"sync_chats": ["目标"]}, {"muted_sync_chats": ["目标"]},
            {"enabled_reply_chats": ["目标"]}, {"muted_reply_chats": ["目标"]},
            {"chat_relationships": {"目标": "家人"}},
        )
        for source in sources:
            with self.subTest(source=source):
                self.write_config(**source)
                original = self.cfg.read_bytes()
                with self.assertRaises(settings.ChatNameConflict):
                    settings.correct_chat_name("来源", "目标")
                self.assertEqual(self.cfg.read_bytes(), original)
                self.assertEqual(settings.correct_chat_name("来源", "目标", merge=True), "目标")
                self.assertEqual(settings.resolve_title("来源"), "目标")

    def test_merge_preserves_target_settings_and_inherits_unset_preferences(self):
        self.write_config(
            chat_aliases={"来源别名": "来源", "目标别名": "目标", "其他别名": "其他", "扩展字段": [1]},
            sync_chats=["来源", "其他", "来源别名"],
            muted_sync_chats=["第一个", "目标别名", "目标", "最后一个"],
            enabled_reply_chats=["第一个", "来源别名", "来源", "最后一个", "朋友圈"],
            muted_reply_chats=["其他"],
            chat_relationships={"来源": "家人", "目标别名": "客户", "目标": "同事", "其他": "朋友"},
            default_sync_on=True, future_setting={"保留": [1, False, None]},
        )
        history = self.cfg.parent / "来源.jsonl"
        history.write_bytes(b'{"chat":"synthetic"}\n')

        self.assertEqual(settings.correct_chat_name("来源", "目标", merge=True), "目标")
        persisted = json.loads(self.cfg.read_bytes())
        self.assertEqual(persisted["sync_chats"], ["其他"])
        self.assertEqual(persisted["muted_sync_chats"], ["第一个", "目标", "最后一个"])
        self.assertEqual(persisted["enabled_reply_chats"], ["第一个", "目标", "最后一个", "朋友圈"])
        self.assertEqual(persisted["muted_reply_chats"], ["其他"])
        self.assertEqual(persisted["chat_relationships"], {"目标": "同事", "其他": "朋友"})
        self.assertEqual(persisted["future_setting"], {"保留": [1, False, None]})
        self.assertEqual(persisted["chat_aliases"]["扩展字段"], [1])
        self.assertTrue(settings.moments_comments())
        self.assertFalse(settings.is_chat_synced("来源别名"))
        self.assertFalse(settings.is_chat_reply_muted("来源"))
        self.assertEqual(settings.chat_aliases(), {"来源别名": "目标", "目标别名": "目标", "来源": "目标",
                                                    "其他别名": "其他"})
        self.assertEqual(history.read_bytes(), b'{"chat":"synthetic"}\n')
        self.assertFalse((self.cfg.parent / "目标.jsonl").exists())

    def test_merge_inherits_relationship_when_target_has_none(self):
        self.write_config(chat_aliases={"来源别名": "来源", "目标别名": "目标"},
                          chat_relationships={"来源别名": "家人"}, moments_comments=False,
                          enabled_reply_chats=["朋友圈", "来源"], muted_reply_chats=["目标"])
        settings.correct_chat_name("来源", "目标", merge=True)
        self.assertEqual(settings.chat_relationships(), {"目标": "家人"})
        self.assertEqual(settings.enabled_reply_chats(), [])
        self.assertEqual(settings.muted_reply_chats(), ["目标"])
        self.assertFalse(settings.moments_comments())
        settings.save(theme_text="dark")
        self.assertEqual(settings.resolve_title("来源别名"), "目标")
        self.assertFalse(settings.moments_comments())

    def test_correction_preserves_config_on_read_or_replace_failure(self):
        for invalid in (b'{"truncated":', b'[]', b'null', b'\xff', b'{"chat_aliases": []}'):
            with self.subTest(invalid=invalid):
                self.cfg.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    settings.correct_chat_name("来源", "目标")
                self.assertEqual(self.cfg.read_bytes(), invalid)

        self.write_config(sync_chats=["来源"], future_setting="保留")
        original = self.cfg.read_bytes()
        with patch.object(settings.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                settings.correct_chat_name("来源", "目标")
        self.assertEqual(self.cfg.read_bytes(), original)
        self.assertEqual(list(self.cfg.parent.iterdir()), [self.cfg])

    def test_worker_separates_similar_chats_and_skips_unreadable_frames(self):
        self.write_config(chat_aliases={"产品冢": "产品家"})
        names = ["项目101", "项目102", "", "项目102", "产品冢", "产品家", "项目101"]
        capture = Mock()
        capture.alive.side_effect = [True] * len(names) + [False]
        capture.settled.side_effect = [np.full((100, 160, 3), i, np.uint8) for i in (1, 2, 3, 3, 4, 5, 6)]
        area = (0, 40, 160, 90, [240] * 3, 0)
        q, enabled = SimpleQueue(), Event()
        enabled.set()
        with (patch.object(worker, "Capture", return_value=capture),
              patch.object(worker, "host_is_shown", return_value=True), patch.object(worker.time, "sleep"),
              patch.object(worker, "chat_area", return_value=area),
              patch.object(worker.moments, "find_moments_nav_bar", return_value=None),
              patch.object(worker, "read_title", side_effect=names),
              patch("app.ocr._engine"), patch.object(worker.Reader, "read", return_value=[("her", None, "相同消息", 1)])):
            worker.run(q, 1, enabled, Event())
        events = []
        while not q.empty():
            events.append(q.get())
        self.assertEqual([e[1] for e in events if e[0] == "chat"],
                         ["项目101", "项目102", "", "项目102", "产品家", "项目101"])
        self.assertEqual([e[1] for e in events if e[0] == "lines"], ["项目101", "项目102", "产品家"])

    def test_correction_with_unchanged_header_keeps_seen_messages(self):
        frame = np.full((100, 160, 3), 230, np.uint8)
        before = ("her", None, "改名以前", 1)
        after = ("her", None, "另一条新消息", 2)

        def frames():
            yield frame
            settings.correct_chat_name("林木木", "林木")
            yield frame

        capture = Mock()
        capture.alive.side_effect = [True, True, False]
        capture.settled.side_effect = frames()
        q, enabled = SimpleQueue(), Event()
        enabled.set()
        with (patch.object(worker, "Capture", return_value=capture),
              patch.object(worker, "host_is_shown", return_value=True), patch.object(worker.time, "sleep"),
              patch.object(worker, "chat_area", return_value=(0, 40, 160, 90, [240] * 3, 0)),
              patch.object(worker.moments, "find_moments_nav_bar", return_value=None),
              patch.object(worker, "read_title", return_value="林木木"),
              patch("app.ocr._engine"), patch.object(worker.Reader, "read", side_effect=[[before], [before, after]])):
            worker.run(q, 1, enabled, Event())
        delivered = []
        while not q.empty():
            event = q.get()
            if event[0] == "lines":
                delivered.append(event[1:3])
        self.assertEqual(delivered, [("林木木", [before[:3]]), ("林木", [after[:3]])])


if __name__ == "__main__":
    unittest.main()
