"""只使用虚构会话、模拟画面和临时文件。"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

import main
from app import collector, ocr, settings, timeline

NOW = datetime(2026, 12, 31, 16, 1, 35, tzinfo=timezone(timedelta(hours=8)))
CHAT = "测试出游"


def stamp(day, hour, minute):
    return NOW.replace(day=day, hour=hour, minute=minute, second=0)


def screen(reader, *items, position=None):
    reader._width = 800
    reader._captured = NOW
    reader._time_boxes = []
    reader._position = position
    lines = []
    for i, item in enumerate(items):
        y = 10 + 36 * i
        if isinstance(item, str):
            reader._time_boxes.append((350, y, 450, y + 15, "gray", item))
        else:
            lines.append((*item, y))
    return reader.new_lines(lines)


class TimeTests(TestCase):
    def setUp(self):
        mock_ocr = patch.object(ocr, "_engine")
        mock_ocr.start()
        self.addCleanup(mock_ocr.stop)
        self.reader = ocr.Reader()

    def test_dates_before_first_marker_and_bubble_times(self):
        lines = [("her", None, "消息一", 20), ("me", None, "晚六点半", 130),
                 ("me", None, "具体见群公告", 168), ("her", None, "明天几点", 255)]
        boxes = [(375, 86, 450, 100, "gray", "星期—15:15"),
                 (375, 147, 451, 161, "gray_bubble", "12:12"),
                 (376, 181, 451, 198, "gray", "星期二13:05"),
                 (379, 412, 446, 432, "gray", "昨天07:53")]
        entries = timeline.observed(lines, boxes, 830, NOW)
        self.assertEqual([e.display_time(NOW.date()) for e in entries],
                         ["12月28日 15:15 前", "12月28日 15:15", "约 12月28日 15:15", "12月29日 13:05"])
        self.assertIsNone(entries[0].stamp)
        self.assertEqual(entries[1].stamp, stamp(28, 15, 15))
        self.assertEqual(entries[2].source, "group")
        self.assertEqual(entries[-1].stamp, stamp(29, 13, 5))

    def test_scrollbar_only_when_there_is_an_isolated_right_hand_track(self):
        bg = np.array([250] * 3)
        image = np.full((550, 780, 3), 250, np.uint8)
        self.assertIsNone(ocr._scroll_position(image, bg))
        image[350:420, -6:] = 170
        self.assertLess(ocr._scroll_position(image, bg), .9)
        image[350:420, -24:] = 170
        self.assertIsNone(ocr._scroll_position(image, bg))
        image[350:420] = 250
        image[477:547, -6:] = 170
        self.assertEqual(ocr._scroll_position(image, bg), 1)

    def test_nonoverlap_older_page_plus_missing_labels(self):
        latest = ("her", "林曦", "今天去拍照吧")
        old = ("her", "林曦", "早上去了公园")
        earlier = ("me", None, "我已经到家啦")
        self.assertEqual(screen(self.reader, latest, position=1), [latest])
        self.assertEqual(screen(self.reader, "昨天 08:23", old, position=.70), [])
        self.assertEqual(screen(self.reader, earlier, position=.48), [])
        rows = self.reader.timeline.entries
        self.assertEqual([e.message for e in rows], [earlier, old, latest])
        self.assertEqual(rows[-1].display_time(NOW.date()), "采集 16:01")
        self.assertEqual(screen(self.reader, latest, position=1), [])

    def test_overlap_without_labels_updates_time_without_reposting(self):
        old, current = ("me", None, "周末见"), ("her", None, "几点集合")
        screen(self.reader, current)
        self.assertEqual(screen(self.reader, old, "昨天 17:32", current), [])
        batch = self.reader.last_batch
        self.assertEqual([e.message for e in batch.added], [old])
        self.assertEqual(batch.updated[0].stamp, stamp(30, 17, 32))
        self.assertEqual(screen(self.reader, "昨天 17:32", current), [])
        self.assertIsNone(self.reader.last_batch)

    def test_same_text_different_dates_and_authors_remain_distinct(self):
        msg = ("her", "小张", "收到")
        other = ("her", "小王", "收到")
        screen(self.reader, "昨天 10:10", msg)
        screen(self.reader, "星期一 09:00", msg, other)
        self.assertEqual([r.message for r in self.reader.timeline.entries], [msg, other, msg])
        self.assertEqual(screen(self.reader, "昨天 10:10", msg), [])
        self.assertIsNone(self.reader.last_batch)

    def test_same_minute_repeated_bubbles_and_numeric_changes_are_preserved(self):
        once = ("her", None, "到东门集合")
        self.assertEqual(screen(self.reader, "15:20", once), [once])
        self.assertEqual(screen(self.reader, "15:20", once, once), [once])
        self.assertEqual(screen(self.reader, "15:20", once, once), [])
        item = ("her", None, "转到西门 1 号出口")
        update = ("her", None, "转到西门 2 号出口")
        screen(self.reader, item)
        self.assertEqual(screen(self.reader, update), [update])

    def test_different_day_with_no_adjacent_anchor_inserts_by_source_time(self):
        rows = [("me", None, text) for text in ("先上车", "今天到站", "明天出发")]
        screen(self.reader, "昨天08:10", rows[2])
        self.assertEqual(screen(self.reader, "星期一 08:20", rows[0]), [])
        self.assertEqual(screen(self.reader, "星期二 08:40", rows[1]), [])
        self.assertEqual([r.message for r in self.reader.timeline.entries], rows)


class TimelineFlowTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / f"{CHAT}.jsonl"
        self.inbox, self.ov = SimpleQueue(), Mock()
        self.ov.current_chat.return_value = CHAT
        self.ov.has_active_suggestions.return_value = False
        self.analyze, self.learn = Mock(), Mock(return_value={})
        for p in (patch.object(settings, "_CONFIG", str(self.root / "config.json")),
                  patch.object(ocr, "_engine"),
                  patch.multiple(main, create=True, inbox=self.inbox, chats={}, ov=self.ov,
                                 state={**main.state, "chat": CHAT, "app": "wechat", "debounce": {}}),
                  patch.object(main, "request_analysis", self.analyze),
                  patch.object(main.persona, "stats", return_value={"samples": 0}),
                  patch.object(main.persona, "record_human_reply", self.learn)):
            p.start()
            self.addCleanup(p.stop)
        settings.save(collected_dir_text=str(self.root), sync_chats_list=[CHAT], enabled_reply_chats_list=[CHAT])
        self.reader = ocr.Reader()

    def deliver(self, *items, position=None):
        new = screen(self.reader, *items, position=position)
        if self.reader.last_batch:
            self.inbox.put(("lines", CHAT, new, (0, 0, 800, 600), None, self.reader.last_batch))
            main.drain()

    def rows(self):
        return [json.loads(line) for line in self.log.read_bytes().splitlines()]

    def test_read_newer_first_backfill_and_return_to_live(self):
        a, b, c, d = (("me", None, "记得早起"), ("her", None, "目的地是北门"),
                      ("her", None, "那我们先去吃饭"), ("her", None, "刚刚下车了"))
        self.deliver("昨天 07:53", c)
        initial = self.log.read_bytes()
        self.assertEqual(self.analyze.call_count, 1)
        self.deliver("星期二 13:05", b, "昨天 07:53", c)
        self.deliver("星期—15:15", a, "星期二 13:05", b)
        self.assertEqual(self.analyze.call_count, 1)
        self.learn.assert_not_called()
        self.assertTrue(self.log.read_bytes().startswith(initial))
        self.deliver("昨天 07:53", c, "16:00", d)
        self.assertEqual(self.analyze.call_count, 2)
        self.assertEqual([m[1] for m in self.analyze.call_args.args[1]], [r[2] for r in (a, b, c, d)])
        entries = self.ov.show_timeline.call_args.args[1]
        self.assertEqual([e.message for e in entries], [a, b, c, d])
        rows = self.rows()
        self.assertEqual([r["text"] for r in rows], [m[2] for m in (c, b, a, d)])
        self.assertEqual([r["text"] for r in sorted(rows, key=lambda row: row["order"])],
                         [m[2] for m in (a, b, c, d)])
        self.assertEqual(rows[2]["ts"], "2026-12-28T15:15:00+08:00")
        self.assertEqual(rows[2]["captured_at"], NOW.isoformat())
        self.assertTrue(all(row["time_source"] == "label" for row in rows))

    def test_sync_off_backfill_does_not_draft_or_write(self):
        settings.set_chat_synced(CHAT, False)
        self.deliver("星期二 13:05", ("her", None, "应该在北门见"), position=.45)
        self.assertFalse(self.log.exists())
        self.analyze.assert_not_called()
        self.ov.show_timeline.assert_called_once()

    def test_late_label_refreshes_list_and_piggybacks_on_next_append(self):
        msg = ("her", None, "周五见面吧")
        self.deliver(msg)
        first, = self.rows()
        self.assertEqual(first["time_source"], "capture")
        original = self.log.read_bytes()
        self.deliver("昨天 18:10", msg)
        self.assertEqual(self.log.read_bytes(), original)
        self.assertEqual(self.analyze.call_count, 1)
        self.assertEqual(self.ov.show_timeline.call_args.args[1][0].stamp, stamp(30, 18, 10))
        self.deliver("昨天 18:10", msg, "15:01", ("her", None, "先去吃点东西"))
        _, appended = self.rows()
        self.assertTrue(self.log.read_bytes().startswith(original))
        self.assertEqual(appended["time_updates"], [{"msg_id": first["msg_id"], "time_source": "label",
                                                   "ts": stamp(30, 18, 10).isoformat()}])

    def test_explicit_merge_retains_relative_order_of_backfilled_rows(self):
        self.deliver("昨天 08:15", ("her", None, "第三条"))
        self.deliver("星期一 08:15", ("her", None, "第一条"))
        other = "另一测试会话"
        settings.set_chat_synced(other, True)
        row = timeline.Entry("independent", ("her", None, "第二条"), NOW, stamp(29, 8, 15), "label")
        collector.collect_batch(other, timeline.Batch([row.uid], [row], [], [row]), first=True)
        settings.correct_chat_name(other, CHAT, merge=True)
        rows = self.rows()
        self.assertEqual([r["text"] for r in rows], ["第一条", "第二条", "第三条"])
        self.assertEqual(len({r["order"] for r in rows}), 3)

    def test_restart_after_disordered_physical_append(self):
        a, b, c, d = [("her", None, text) for text in ("篮球馆先占位置", "晚饭记得订桌", "我要先回学校", "等一会儿再来")]
        self.deliver("昨天 07:53", b, c)
        self.deliver("星期一 11:12", a, "昨天 07:53", b)
        original = self.log.read_bytes()
        self.reader = ocr.Reader()
        main.chats.clear()
        collector._indexes.clear()
        self.deliver("昨天 07:53", b, c, "15:34", d)
        self.assertTrue(self.log.read_bytes().startswith(original))
        self.assertEqual([r["text"] for r in sorted(self.rows(), key=lambda r: r["order"])],
                         [m[2] for m in (a, b, c, d)])

    def test_restart_with_a_single_distinctive_timestamped_message(self):
        item = ("her", None, "今天要不要打羽毛球")
        self.deliver("昨天 10:10", item)
        self.reader = ocr.Reader()
        main.chats.clear()
        self.deliver("昨天 10:10", item)
        self.assertEqual(len(self.rows()), 1)
        self.deliver("今天 10:10", item)
        self.assertEqual(len(self.rows()), 2)
