"""Exercise WeChat time labels using simulated OCR text and boxes."""

from datetime import datetime, timedelta, timezone
from unittest import TestCase

from app.time_labels import find_labels, parse_label


LOCAL = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 31, 16, 11, 34, tzinfo=LOCAL)


def local(year, month, day, hour, minute):
    return datetime(year, month, day, hour, minute, tzinfo=LOCAL)


class ParseLabelTests(TestCase):
    def test_standalone_clock_and_ocr_spacing(self):
        for text, expected in (
            ("16:11", local(2026, 12, 31, 16, 11)),
            ("  ７ ： ０５  ", local(2026, 12, 31, 7, 5)),
            ("上午12:02", local(2026, 12, 31, 0, 2)),
            ("下午12:02", local(2026, 12, 31, 12, 2)),
            ("今天 下午 3:05", local(2026, 12, 31, 15, 5)),
        ):
            with self.subTest(text=text):
                stamp = parse_label(text, NOW)
                self.assertEqual(stamp, expected)
                self.assertIs(stamp.tzinfo, NOW.tzinfo)

    def test_relative_days_and_weekdays(self):
        for text, expected in (
            ("昨天07:53", local(2026, 12, 30, 7, 53)),
            ("前天 下午1:05", local(2026, 12, 29, 13, 5)),
            ("星期—15:15", local(2026, 12, 28, 15, 15)),
            ("星期二13:05", local(2026, 12, 29, 13, 5)),
            ("周日 上午8:23", local(2026, 12, 27, 8, 23)),
            ("星期天 08:23", local(2026, 12, 27, 8, 23)),
            ("周四16:11", local(2026, 12, 31, 16, 11)),
            ("周四16:12", local(2026, 12, 24, 16, 12)),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_label(text, NOW), expected)

    def test_cross_year_uses_recent_occurrence_and_handles_valid_leap_dates(self):
        now = local(2026, 1, 1, 10, 0)
        for text, expected in (
            ("昨天23:39", local(2025, 12, 31, 23, 39)),
            ("前天23:39", local(2025, 12, 30, 23, 39)),
            ("周日23:39", local(2025, 12, 28, 23, 39)),
            ("12月31日 下午3:05", local(2025, 12, 31, 15, 5)),
            ("1月1日09:30", local(2026, 1, 1, 9, 30)),
            ("2025年 12月 31日23:39", local(2025, 12, 31, 23, 39)),
            ("2025-12-31 23:39", local(2025, 12, 31, 23, 39)),
            ("12／31 23:39", local(2025, 12, 31, 23, 39)),
            ("2月29日 13:05", local(2024, 2, 29, 13, 5)),
            ("2020年2月29日 13:05", local(2020, 2, 29, 13, 5)),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_label(text, now), expected)
        self.assertEqual(parse_label("2月29日 13:05", local(2103, 1, 1, 9, 0)), local(2096, 2, 29, 13, 5))

    def test_undated_clock_can_be_recently_past_midnight(self):
        now = local(2026, 1, 1, 0, 8)
        self.assertEqual(parse_label("23:53", now), local(2025, 12, 31, 23, 53))
        for text in ("17:00", "22:07", "00:09", "今天23:53", "2026年1月1日23:53"):
            with self.subTest(text=text):
                self.assertIsNone(parse_label(text, now))

    def test_incomplete_invalid_future_and_sentence_text_are_rejected(self):
        for text in (
            "", "24:00", "12:60", "13:5", "13: 0 5", "16:12", "12:34:56", "上午0:30", "下午13:01",
            "明天15:05", "昨天", "星期—", "星期八13:05", "12月31日", "2026年2月29日08:30", "2月30日 08:30",
            "0月15日 12:30", "13月1日 12:30", "2027年1月1日 09:20", "2026年12月31日 16:12",
            "2025-12/31 23:39", "12/3123:39", "请昨天15:15来签到", "13:05见", "现在是13:05", "周日\n13:05",
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_label(text, NOW))
        self.assertIsNone(parse_label("13:05", NOW.replace(tzinfo=None)))


class FindLabelsTests(TestCase):
    def test_preserves_vertical_order_and_bottom_of_sample_frame(self):
        boxes = [
            (379, 412, 446, 432, "gray", "昨天07:53"),
            (376, 181, 451, 198, "gray", "星期二13:05"),
            (375, 86, 450, 100, "gray", "星期—15:15"),
        ]
        self.assertEqual(find_labels(boxes, 830, NOW), [
            (100, local(2026, 12, 28, 15, 15)),
            (198, local(2026, 12, 29, 13, 5)),
            (432, local(2026, 12, 30, 7, 53)),
        ])

    def test_excludes_non_panel_off_center_and_same_row_body(self):
        boxes = [
            (394, 24, 436, 41, "me", "14:30"),
            (394, 56, 436, 73, "her", "14:30"),
            (394, 88, 436, 105, "image", "14:30"),
            (394, 120, 436, 137, "name", "14:30"),
            (394, 150, 436, 167, "gray_bubble", "14:30"),
            (95, 180, 137, 197, "gray", "14:30"),
            (375, 210, 455, 227, "gray", "我14:30来。"),
            (394, 240, 436, 257, "gray", "14:30"),
            (468, 242, 522, 256, "gray", "开会"),
            (67, 270, 95, 287, "her", "时间"),
            (394, 272, 436, 290, "gray", "14:30"),
            (394, 302, 436, 320, "panel", "14:30"),
        ]
        self.assertEqual(find_labels(boxes, 830, NOW), [(320, local(2026, 12, 31, 14, 30))])
        self.assertEqual(find_labels(boxes, 0, NOW), [])

    def test_adjacent_ocr_fragments_must_belong_to_one_centered_line(self):
        boxes = [
            (411, 22, 453, 40, "gray", "15:15"),
            (377, 24, 405, 41, "gray", "星期一"),
            (340, 50, 375, 68, "gray", "昨天"),
            (445, 50, 490, 68, "gray", "13:05"),
            (377, 80, 405, 96, "name", "昨天"),
            (411, 81, 453, 97, "gray", "13:05"),
            (377, 110, 405, 126, "gray", "今天"),
            (411, 126, 453, 142, "gray", "13:05"),
            (377, 158, 405, 176, "gray", "昨天"),
            (411, 167, 453, 185, "gray", "13:05"),
            (462, 175, 500, 193, "gray", "的会议"),
            (390, 210, 414, 228, "panel", "15:"),
            (418, 212, 440, 230, "panel", "11"),
        ]
        self.assertEqual(find_labels(boxes, 830, NOW), [
            (41, local(2026, 12, 28, 15, 15)),
            (230, local(2026, 12, 31, 15, 11)),
        ])
