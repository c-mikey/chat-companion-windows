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
              patch.object(worker, "unminimize"), patch.object(worker.time, "sleep"),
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


if __name__ == "__main__":
    unittest.main()
