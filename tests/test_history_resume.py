"""用合成 JSONL 验证首次采集的续写判重。"""

import json
import tempfile
import unittest
from pathlib import Path

from app.history_resume import skip_replayed_prefix


TITLE = "项目讨论"
FIRST = ("her", "小夏", "文件已经上传到会议目录")
SECOND = ("me", None, "我下午三点前会核对")
NEW = ("her", "小林", "收到新的修改意见")


class HistoryResumeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "history.jsonl"

    def write(self, *lines, chat=TITLE, **scope):
        with self.path.open("wb") as file:
            for who, name, text in lines:
                row = {"chat": chat, "who": who, "name": name, "text": text, **scope}
                file.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))

    def skipped(self, *lines, title=TITLE):
        return skip_replayed_prefix(str(self.path), title, list(lines))

    def test_replayed_tail_is_skipped_and_new_message_is_preserved(self):
        self.write(("me", None, "上周的内容"), FIRST, SECOND, ts="2026-12-30T23:59:00+08:00")
        before = self.path.read_bytes()
        self.assertEqual(self.skipped(FIRST, SECOND, NEW), 2)
        self.assertEqual(self.path.read_bytes(), before)

    def test_entire_first_screen_matches_an_earlier_run_after_scrolling_up(self):
        self.write(FIRST, SECOND, NEW)
        self.assertEqual(self.skipped(FIRST, SECOND), 2)
        self.assertEqual(self.skipped(FIRST, SECOND, ("me", None, "内容已经更改")), 0)

    def test_group_names_roles_and_exact_text_prevent_false_matches(self):
        self.write(FIRST, SECOND)
        self.assertEqual(self.skipped(("her", "小林", FIRST[2]), SECOND), 0)
        self.assertEqual(self.skipped(("her", None, FIRST[2]), SECOND), 0)
        self.assertEqual(self.skipped(FIRST, ("her", None, SECOND[2])), 0)
        self.assertEqual(self.skipped(FIRST, ("me", None, SECOND[2] + "。")), 0)

    def test_single_generic_and_ambiguous_matches_are_kept(self):
        self.write(FIRST, SECOND)
        self.assertEqual(self.skipped(SECOND, NEW), 0)
        self.write(FIRST, ("me", None, FIRST[2]))
        self.assertEqual(self.skipped(FIRST, ("me", None, FIRST[2]), NEW), 0)
        generic = ("her", "小夏", "收到"), ("me", None, "好")
        self.write(*generic)
        self.assertEqual(self.skipped(*generic, NEW), 0)
        self.write(FIRST, SECOND, FIRST, SECOND)
        self.assertEqual(self.skipped(FIRST, SECOND), 0)

    def test_platform_account_and_exact_title_are_checked(self):
        title = "【QQ·team】项目讨论"
        self.write(FIRST, SECOND, chat=title, app="qq", account="team")
        self.assertEqual(self.skipped(FIRST, SECOND, NEW, title=title), 2)
        self.assertEqual(self.skipped(FIRST, SECOND, NEW, title=TITLE), 0)
        self.assertEqual(self.skipped(FIRST, SECOND, NEW, title="【飞书·team】项目讨论"), 0)
        self.assertEqual(self.skipped(FIRST, SECOND, NEW, title="【QQ·other】项目讨论"), 0)
        self.write(FIRST, SECOND, chat=title, app="qq", account="other")
        self.assertEqual(self.skipped(FIRST, SECOND, NEW, title=title), 0)

    def test_unreadable_file_and_corrupt_gaps_do_not_trigger_skips(self):
        self.assertEqual(self.skipped(FIRST, SECOND), 0)
        self.write(FIRST, SECOND)
        data = self.path.read_bytes().replace(b"\n", b"\ninvalid json\n", 1)
        self.path.write_bytes(data)
        self.assertEqual(self.skipped(FIRST, SECOND), 0)

    def test_old_records_outside_bounded_tail_are_ignored(self):
        self.write(FIRST, SECOND, ("me", None, "过大的记录" * 300_000))
        self.assertEqual(self.skipped(FIRST, SECOND), 0)
