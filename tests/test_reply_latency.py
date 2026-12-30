import queue
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

import main
from app import ocr
from core import engine


class MessageTests(unittest.TestCase):
    def test_exact_and_fuzzy_duplicates_keep_scroll_boundary_and_speakers(self):
        with patch.object(ocr, "_engine"):
            reader = ocr.Reader()
        reader.seen = [("her", "甲", "明天下午打篮球吗"), ("me", None, "几点")]
        lines = [("her", None, "翻到更早的记录", 4), ("her", None, "明天下午打蓝球吗", 8),
                 ("me", None, "几点", 12), ("her", None, "几点", 16),
                 ("her", "乙", "三点在门口等你", 20), ("her", "乙", "三点在门口等你", 24)]
        self.assertEqual(reader.new_lines(lines), [line[:3] for line in lines[3:]])
        self.assertEqual(reader.new_lines(lines), [])
        self.assertEqual(len(reader.seen), 5)
        self.assertTrue(ocr.similar("甲乙丙", "甲乙丙丁戊"))
        self.assertFalse(ocr.similar("甲乙丙", "甲乙丙丁戊己"))

    def test_bubble_colors_keep_lexicographic_ties_and_signed_differences(self):
        image = np.empty((10, 12, 3), dtype=np.uint8)
        image[:, :6] = [255, 255, 255]
        image[:, 6:] = [149, 236, 105]
        box = [(0, 0), (12, 0), (12, 10), (0, 10)]
        who, bg, _ = ocr.who_said(image, box)
        self.assertEqual(who, "me")
        self.assertEqual(bg.tolist(), [149, 236, 105])
        image[1:9, 1:11] = [250, 255, 253]
        image[2:8, 4:6] = 0
        self.assertEqual(ocr.who_said(image, box)[0], "her")


class ReplySchedulingTests(unittest.TestCase):
    def setUp(self):
        self.jobs = []
        self.ov = Mock()
        self.ov.current_chat.return_value = "项目"
        self.enabled = threading.Event()
        self.enabled.set()
        for p in (
            patch.multiple(main, ov=self.ov, capture_on=self.enabled, child=object(), create=True,
                           state={**main.state, "debounce": {}}, chats={},
                           inbox=queue.SimpleQueue(), results=queue.SimpleQueue()),
            patch.object(main.settings, "is_chat_reply_muted", return_value=False),
            patch.object(main.settings, "conversation_name", side_effect=lambda s: s),
            patch.object(main.settings, "connection_mode", return_value="cli"),
            patch.object(main.settings, "cli_agent", return_value="codex"),
            patch.object(main.settings, "reply_target", return_value=True),
            patch.object(main.settings, "group_noise_filter", return_value=True),
            patch.object(main.settings, "protect_pending_reply", return_value=True),
            patch.object(main.collector, "collect"),
            patch.object(main.persona, "stats", return_value={"samples": 0}),
            patch.object(main.persona, "record_human_reply", return_value={}),
            patch.object(main.threading, "Thread", side_effect=self._submit),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _submit(self, target, args, daemon):
        self.jobs.append(args)
        return Mock()

    def line(self, text, who="her", name=None):
        main.inbox.put(("lines", "项目", [(who, name, text)], (0, 0, 800, 600)))
        main.pump()

    def finish(self, idx, kind="ok"):
        _, title, rev, job_id, *_ = self.jobs[idx]
        main.results.put((kind, {"candidates": [str(idx)]}, title, rev, job_id))
        main.pump()

    def test_slow_previous_result_cannot_replace_new_draft_or_ranking(self):
        self.line("第一句")
        self.finish(0, "partial")
        self.line("对方的补充")
        self.assertEqual(len(self.jobs), 2)
        self.assertEqual([m[1] for m in self.jobs[1][0]], ["第一句", "对方的补充"])
        self.finish(1, "partial")
        self.finish(0)
        self.finish(1)
        self.assertEqual([c.args[0]["candidates"][0] for c in self.ov.show.call_args_list], ["0", "1", "1"])

    def test_burst_bounded_and_keeps_full_context_with_either_completion_order(self):
        for index in (0, 1):
            start = len(self.jobs)
            for text in "甲乙丙丁":
                self.line(text)
            self.assertEqual(len(self.jobs), start + 2)
            self.finish(start + index)
            self.assertEqual(len(self.jobs), start + 3)
            self.assertEqual([m[1] for m in self.jobs[-1][0][-4:]], list("甲乙丙丁"))
            self.finish(start + 2)
            self.finish(start + 1 - index)
            self.ov.show.assert_called_once_with({"candidates": [str(start + 2)]})
            self.ov.show.reset_mock()

    def test_pause_resume_and_reply_mute_reject_late_results(self):
        self.line("在吗")
        main.on_toggle_capture(False)
        self.enabled.set()
        self.finish(0)
        self.line("周末有空吗")
        main.on_toggle_reply_mute("项目", True)
        self.finish(1, "partial")
        self.finish(1)
        self.ov.show.assert_not_called()

    def test_manual_reply_drops_pending_request(self):
        for text in ("甲", "乙", "丙"):
            self.line(text)
        self.line("收到，明天见", who="me")
        self.finish(0)
        self.finish(1)
        self.assertEqual(len(self.jobs), 2)
        self.ov.show.assert_not_called()

    def test_group_burst_still_waits_and_targets_latest_speaker(self):
        self.ov.has_active_suggestions.return_value = False
        with patch.object(main.time, "monotonic", return_value=1.0) as clock:
            self.line("大家周六下午有空吗", name="甲")
            clock.return_value = 1.35
            self.line("换到周日可以吗", name="乙")
            clock.return_value = 1.8
            main.pump()
            self.assertFalse(self.jobs)
            clock.return_value = 2.0
            main.pump()
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(self.jobs[0][4], "乙")
        self.assertEqual([m[2] for m in self.jobs[0][0]], ["甲", "乙"])

    def test_moment_close_does_not_rerun_old_comment(self):
        self.line("第一句")
        self.line("第二句")
        main.inbox.put(("moment_open", "key", (0, 0, 10, 10), None, ["动态"], b"jpg", (0, 0, 40, 60)))
        main.inbox.put(("moment_close",))
        main.pump()
        self.finish(0)
        self.finish(1)
        self.assertEqual(len(self.jobs), 2)


class JudgeTests(unittest.TestCase):
    def test_only_superseded_request_skips_followup_judge(self):
        for cancelled in (True, False):
            with patch.object(engine, "draft_candidates", return_value=["甲", "乙", "丙"]), \
                 patch.object(engine, "ask", return_value={"answers": {"best_reply": {"choice": "reply_b"}}}) as judge:
                engine.analyze([("her", "周末去哪儿", None)], "friends", on_partial=lambda r: None,
                               cancelled=lambda: cancelled)
                self.assertEqual(judge.call_count, 1 if cancelled else 2)


if __name__ == "__main__":
    unittest.main()
