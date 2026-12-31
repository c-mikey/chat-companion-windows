"""Exercise Reader with synthetic chat bubbles and OCR boxes."""

import json
import re
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from app import chatapps, ocr


LIGHT_PANE = (238, 238, 238)
LIGHT_INCOMING = (255, 255, 255)
LIGHT_OUTGOING = (149, 236, 105)


class ChatFrame:
    def __init__(self, pane=LIGHT_PANE, *, scale=1.0):
        self.pane = np.array(pane)
        self.scale = scale
        self.image = np.full((round(450 * scale), round(560 * scale), 3), pane, dtype=np.uint8)
        self.ocr_rows = []

    def bubble(self, left, top, right, bottom, color):
        x0, y0, x1, y1 = self.pixels(left, top, right, bottom)
        radius = round(5 * self.scale)
        y, x = np.ogrid[:y1 - y0, :x1 - x0]
        dx = np.maximum(radius - x, x - (x1 - x0 - 1 - radius)).clip(0)
        dy = np.maximum(radius - y, y - (y1 - y0 - 1 - radius)).clip(0)
        self.image[y0:y1, x0:x1][dx**2 + dy**2 <= radius**2] = color

    def text(self, x, y, text, *, color=(24, 24, 24)):
        width = sum(7 if char.isascii() else 14 for char in text) + 4
        x0, y0, x1, y1 = self.pixels(x, y, x + width, y + 20)
        inset = round(2 * self.scale)
        step = round(6 * self.scale)
        stroke = round(2 * self.scale)
        for col in range(x0 + inset, x1 - inset - stroke, step):
            self.image[y0 + inset:y1 - inset, col:col + stroke] = color
        box = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        self.ocr_rows.append((box, text, 0.99))

    def pixels(self, *positions):
        return tuple(round(position * self.scale) for position in positions)

    def read(self, app=chatapps.WECHAT):
        with patch.object(ocr, "_engine") as engine:
            engine.return_value.return_value = (self.ocr_rows, None)
            return ocr.Reader(app).read(self.image, self.pane, scale=self.scale)

    def deliver(self, reader):
        reader.ocr.return_value = self.ocr_rows, None
        return reader.new_lines(reader.read(self.image, self.pane, scale=self.scale))


class BubbleGroupingTests(TestCase):
    def assert_paragraphs(self, text, paragraphs):
        self.assertEqual(re.split(r"[ \t]*\n(?:[ \t]*\n)*[ \t]*", text), paragraphs)

    def test_wechat_group_long_message_keeps_paragraphs_and_signature(self):
        frame = ChatFrame()
        frame.text(62, 15, "阿沐", color=(145, 145, 145))
        frame.bubble(56, 39, 281, 284, LIGHT_INCOMING)
        first = "周六先到北门集合，遇到大雨"
        wrapped = "就改在一楼大厅等。"
        second = "我会提前把钥匙交给值班同事。"
        third = "到了请在群里留条消息。"
        signature = "阿沐"
        frame.text(68, 45, first)
        frame.text(68, 68, wrapped)
        frame.text(68, 124, second)
        frame.text(68, 180, third)
        frame.text(105, 258, signature)

        messages = frame.read()
        self.assertEqual(len(messages), 1)
        who, name, text, y = messages[0]
        self.assertEqual((who, name, y), ("her", "阿沐", 45))
        self.assert_paragraphs(text, [first + chatapps.WECHAT.join + wrapped, second, third, signature])

    def test_same_row_fragments_keep_horizontal_order(self):
        frame = ChatFrame()
        frame.bubble(56, 32, 311, 112, LIGHT_INCOMING)
        frame.text(188, 41, "下午三点")
        frame.text(68, 43, "开始时间")
        frame.text(68, 83, "地点在图书馆")
        message, = frame.read()
        self.assert_paragraphs(message[2], ["开始时间下午三点", "地点在图书馆"])

    def test_dense_antialiased_text_needs_flat_padding_on_both_sides(self):
        frame = ChatFrame()
        frame.bubble(56, 32, 263, 165, LIGHT_INCOMING)
        frame.text(68, 42, "这里是较密集的文字")
        frame.text(68, 112, "下一段")
        # 模拟插值后文字笔画边缘，纯底色占比低于 45%。
        right = frame.ocr_rows[0][0][2][0]
        frame.image[42:62, 68:right] = 255
        for x, value in enumerate((16, 100, 253, 255)):
            frame.image[42:62, 71 + x:right - 2:4] = value
        message, = frame.read()
        self.assert_paragraphs(message[2], ["这里是较密集的文字", "下一段"])
        frame.image[42:62, right - 2:right + 14] = (90, 160, 200)
        self.assertEqual([line[2] for line in frame.read()], ["下一段"])

    def test_colorful_photo_and_avatar_never_become_text_messages(self):
        frame = ChatFrame()
        rng = np.random.default_rng(8)
        frame.text(15, 32, "图")
        frame.text(68, 45, "图片内的文字")
        frame.image[22:64, 9:53] = rng.integers(0, 256, (42, 44, 3), dtype=np.uint8)
        frame.image[34:180, 56:206] = rng.integers(0, 256, (146, 150, 3), dtype=np.uint8)
        frame.image[34:180:4, 56:206] = LIGHT_INCOMING
        frame.bubble(56, 200, 221, 237, LIGHT_INCOMING)
        frame.text(68, 208, "照片拍得怎么样")
        self.assertEqual(frame.read(), [("her", None, "照片拍得怎么样", 208)])

    def test_scrolling_a_known_bubble_does_not_report_its_tail_as_a_new_message(self):
        with patch.object(ocr, "_engine"):
            reader = ocr.Reader()
        tail = "回到家以后记得给我报平安"
        original = ChatFrame()
        original.text(62, 10, "小周", color=(145, 145, 145))
        original.bubble(56, 36, 400, 174, LIGHT_INCOMING)
        original.text(69, 44, "周末可以提前来集合，记得带身份证。")
        original.text(69, 80, "天气预报说傍晚可能会下大雨。")
        original.text(69, 140, tail)
        self.assertEqual(len(original.deliver(reader)), 1)
        self.assertEqual(original.deliver(reader), [])
        scrolled = ChatFrame()
        scrolled.bubble(56, 0, 400, 48, LIGHT_INCOMING)
        scrolled.text(69, 13, tail)
        scrolled.bubble(56, 73, 258, 110, LIGHT_INCOMING)
        scrolled.text(69, 82, "还要带把伞")
        self.assertEqual(scrolled.deliver(reader), [("her", None, "还要带把伞")])
        # 另发一条同样的落款，完整气泡不能被当作裁切残段。
        independent = ChatFrame()
        independent.bubble(56, 6, 281, 49, LIGHT_INCOMING)
        independent.text(69, 16, tail)
        self.assertEqual(independent.deliver(reader), [("her", None, tail)])

    def test_bottom_clipping_and_small_ocr_insertion_only_match_the_same_speaker(self):
        with patch.object(ocr, "_engine"):
            reader = ocr.Reader()
        start = "春季出游安排请仔细阅读，周日早上八点在车站出口集合。"
        reader.seen = [("her", "阿沐", start + "每个人带上自己的午餐和饮料。请记得带水杯和餐具。" * 3)]
        for name in ("阿沐", "林曦"):
            cropped = ChatFrame()
            cropped.text(62, 376, name, color=(145, 145, 145))
            cropped.bubble(56, 400, 500, 450, LIGHT_INCOMING)
            partial = start.replace("车站", "车车站")
            cropped.text(68, 414, partial)
            self.assertEqual(cropped.deliver(reader), [] if name == "阿沐" else [("her", name, partial)])

    def test_pipeline_one_feed_entry_one_json_record_and_one_context_message(self):
        import main
        from app import settings

        frame = ChatFrame()
        frame.bubble(56, 22, 272, 189, LIGHT_INCOMING)
        parts = ["下周的活动安排", "上午九点在大厅集合", "请提前签到", "活动小组"]
        for i, text in enumerate(parts):
            frame.text(68, 30 + 44 * i, text)
        with patch.object(ocr, "_engine"):
            reader = ocr.Reader()
        title = "临时活动会话"
        inbox, overlay = SimpleQueue(), Mock()
        inbox.put(("lines", title, frame.deliver(reader), None))
        with (TemporaryDirectory() as tmp,
              patch.object(settings, "_CONFIG", str(Path(tmp) / "config.json")),
              patch.multiple(main, create=True, inbox=inbox, chats={}, ov=overlay,
                             state={**main.state, "chat": title, "app": "wechat"}),
              patch.object(main.persona, "stats", return_value={"samples": 0}),
              patch.object(main, "request_analysis") as analyze):
            settings.save(collected_dir_text=tmp, sync_chats_list=[title], enabled_reply_chats_list=[title])
            main.drain()
            row, = (Path(tmp) / f"{title}.jsonl").read_text(encoding="utf-8").splitlines()
            text = json.loads(row)["text"]
            self.assert_paragraphs(text, parts)
            overlay.log_message.assert_called_once_with("her", text, None, chat=title)
            self.assertEqual(list(main.chat_of(title)["history"]), [("her", text, None)])
            analyze.assert_called_once()
            self.assertEqual(analyze.call_args.args[1], [("her", text, None)])

    def test_wechat_own_green_bubble_keeps_paragraphs(self):
        frame = ChatFrame()
        frame.bubble(315, 28, 512, 154, LIGHT_OUTGOING)
        frame.text(327, 35, "我会带一份纸质签到表。")
        frame.text(327, 91, "需要代签的同事留个名字。")
        frame.text(327, 126, "谢谢！")

        messages = frame.read()
        self.assertEqual(len(messages), 1)
        who, name, text, y = messages[0]
        self.assertEqual((who, name, y), ("me", None, 35))
        self.assert_paragraphs(text, ["我会带一份纸质签到表。", "需要代签的同事留个名字。", "谢谢！"])

    def test_wechat_close_bubbles_of_the_same_color_stay_separate(self):
        sides = (("her", 56, 56, LIGHT_INCOMING), ("me", 398, 384, LIGHT_OUTGOING))
        for who, first_left, second_left, color in sides:
            with self.subTest(who=who):
                frame = ChatFrame()
                frame.bubble(first_left, 35, first_left + 112, 60, color)
                frame.bubble(second_left, 64, second_left + 126, 89, color)
                frame.text(first_left + 12, 38, "入口在东侧。")
                frame.text(second_left + 12, 66, "电梯已经修好。")

                self.assertEqual(frame.read(), [
                    (who, None, "入口在东侧。", 38),
                    (who, None, "电梯已经修好。", 66),
                ])

    def test_wechat_sender_labels_and_timestamp_keep_message_order(self):
        frame = ChatFrame()
        frame.text(62, 17, "小雨", color=(145, 145, 145))
        frame.bubble(56, 41, 218, 74, LIGHT_INCOMING)
        frame.text(68, 47, "我到楼下了。")
        frame.text(260, 86, "15:06", color=(150, 150, 150))
        frame.bubble(365, 116, 510, 149, LIGHT_OUTGOING)
        frame.text(377, 122, "我去接你。")
        frame.text(62, 156, "林曦", color=(145, 145, 145))
        frame.bubble(56, 180, 202, 213, LIGHT_INCOMING)
        frame.text(68, 186, "我也到了。")

        self.assertEqual(frame.read(), [
            ("her", "小雨", "我到楼下了。", 47),
            ("me", None, "我去接你。", 122),
            ("her", "林曦", "我也到了。", 186),
        ])

    def test_wechat_dark_bubble_at_fractional_scale(self):
        frame = ChatFrame((25, 25, 25), scale=1.5)
        bubble = (52, 52, 52)
        ink = (232, 232, 232)
        frame.bubble(56, 20, 225, 101, bubble)
        frame.text(68, 25, "照片已整理好。", color=ink)
        frame.text(68, 76, "明天发给你。", color=ink)
        frame.bubble(56, 104, 126, 134, bubble)
        frame.text(68, 108, "晚安。", color=ink)

        messages = frame.read()
        self.assertEqual(len(messages), 2)
        who, name, text, y = messages[0]
        self.assertEqual((who, name, y), ("her", None, round(25 * frame.scale)))
        self.assert_paragraphs(text, ["照片已整理好。", "明天发给你。"])
        self.assertEqual(messages[1], ("her", None, "晚安。", round(108 * frame.scale)))

    def test_kakaotalk_keeps_word_spacing_for_normal_wraps(self):
        app = chatapps.KAKAOTALK
        frame = ChatFrame((186, 206, 224))
        frame.bubble(270, 33, 510, 140, (254, 229, 0))
        first, wrapped, second = "오늘 회의는 오후", "세 시에 시작해요.", "회의실에서 만나요."
        frame.text(282, 39, first)
        frame.text(282, 62, wrapped)
        frame.text(282, 114, second)

        messages = frame.read(app)
        self.assertEqual(len(messages), 1)
        who, name, text, y = messages[0]
        self.assertEqual((who, name, y), ("me", None, 39))
        self.assert_paragraphs(text, [first + app.join + wrapped, second])

    def test_qq_and_feishu_keep_paragraphs_inside_a_gray_bubble(self):
        for app in (chatapps.QQ, chatapps.FEISHU):
            with self.subTest(app=app.key):
                frame = ChatFrame((252, 252, 252))
                frame.text(62, 17, "小周", color=(145, 145, 145))
                frame.bubble(56, 41, 236, 166, (230, 230, 230))
                frame.text(68, 47, "样品已经寄出。")
                frame.text(68, 137, "明天可以查物流。")

                messages = frame.read(app)
                self.assertEqual(len(messages), 1)
                who, name, text, y = messages[0]
                self.assertEqual((who, name, y), ("her", "小周", 47))
                self.assert_paragraphs(text, ["样品已经寄出。", "明天可以查物流。"])
