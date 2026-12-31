import os
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.title_icons import TitleAnalysis, analyze_title


_WINDOWS_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"


def _box(left, top, right, bottom):
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


def _title(draw, x, y, color, *, q=False):
    draw.rectangle((x, y, x + 8, y + 13), outline=color, width=2)
    draw.rectangle((x + 12, y, x + 20, y + 13), outline=color, width=2)
    if q:
        draw.ellipse((x + 24, y, x + 32, y + 13), outline=color, width=2)
        draw.line((x + 29, y + 9, x + 33, y + 14), fill=color, width=2)


class TitleIconTests(unittest.TestCase):
    @unittest.skipUnless(all((_WINDOWS_FONTS / font).is_file() for font in ("seguiemj.ttf", "msyh.ttc")),
                         "requires Windows emoji and Chinese fonts")
    def test_ocr_reads_text_separately_from_icon_and_group_count(self):
        from app.ocr import read_title

        for glyph, size in (("🏠", 14), ("🏫", 18), ("💻", 16)):
            for background, ink in ((243, 22), (32, 235)):
                with self.subTest(icon=glyph, size=size, background=background):
                    image = Image.new("RGB", (580, 56), (background,) * 3)
                    draw = ImageDraw.Draw(image)
                    x = 20
                    for text, face in ((glyph, "seguiemj.ttf"), ("-读书会 (34)", "msyh.ttc")):
                        font = ImageFont.truetype(str(_WINDOWS_FONTS / face), size)
                        draw.text((x, 28), text, fill=(ink,) * 3, anchor="lm", font=font, embedded_color=True)
                        x += round(font.getlength(text)) + 2
                    self.assertEqual(read_title(np.asarray(image)), glyph + "-读书会")

    def test_text_already_containing_icons_is_preserved(self):
        title = "🏠-示例❤️"
        self.assertEqual(
            analyze_title(np.empty((0, 0, 3)), None, title),
            TitleAnalysis(title, (("prefix", "🏠"), ("suffix", "❤"))),
        )

    def test_unknown_icons_keep_the_text_and_distinguish_conversations(self):
        signatures = []
        for coordinates in (
            [(19, 12), (25, 12), (30, 18), (25, 24), (19, 24), (15, 18)],
            [(15, 12), (27, 12), (30, 23), (20, 24)],
        ):
            results = []
            for offset in (0, 4):
                image = Image.new("RGB", (118, 44), (245, 245, 245))
                draw = ImageDraw.Draw(image)
                draw.polygon([(x + offset, y) for x, y in coordinates], fill=(20, 194, 163))
                draw.rectangle((19 + offset, 16, 24 + offset, 22), fill=(100, 17, 205))
                _title(draw, 34 + offset, 11, "black")
                result = analyze_title(np.asarray(image), _box(33 + offset, 10, 56 + offset, 26), "示例")
                self.assertEqual(result.text, "示例")
                self.assertEqual(result.signature[0][0], "prefix")
                self.assertTrue(result.signature[0][1].startswith("visual:"))
                results.append(result.signature)
            self.assertEqual(*results)
            signatures.append(results[0])
        self.assertNotEqual(*signatures)

    def test_nearby_avatar_and_toolbar_do_not_change_title(self):
        image = Image.new("RGB", (118, 46), (247, 247, 247))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((1, 3, 28, 33), radius=8, fill=(78, 150, 211))
        draw.ellipse((4, 6, 26, 24), fill=(230, 130, 135))
        _title(draw, 34, 11, "black", q=True)
        draw.rectangle((88, 12, 103, 24), fill=(90, 185, 230))
        box = _box(33, 10, 68, 27)
        self.assertEqual(analyze_title(np.asarray(image), box, "示例Q"), TitleAnalysis("示例Q"))

    def test_clipped_artwork_is_not_a_title_suffix(self):
        image = Image.new("RGB", (53, 42), (247, 247, 247))
        draw = ImageDraw.Draw(image)
        _title(draw, 16, 11, "black")
        draw.ellipse((41, 11, 59, 25), fill=(35, 161, 207))
        title = analyze_title(np.asarray(image), _box(15, 10, 39, 26), "示例")
        self.assertEqual(title, TitleAnalysis("示例"))

    def test_search_control_removes_only_ocr_q_inside_its_bounds(self):
        image = Image.new("RGB", (110, 42), (247, 247, 247))
        draw = ImageDraw.Draw(image)
        _title(draw, 16, 11, "black")
        draw.ellipse((42, 11, 53, 21), outline=(91, 127, 196), width=2)
        draw.line((51, 19, 56, 22), fill=(75, 111, 173), width=3)
        result = analyze_title(np.asarray(image), _box(15, 10, 58, 26), "示例Q")
        self.assertEqual(result, TitleAnalysis("示例"))

        # Tool pixels remain in the header after RapidOCR stops at a real Q.
        image.paste((247, 247, 247), (39, 8, 60, 25))
        _title(draw, 16, 11, "black", q=True)
        draw.ellipse((55, 11, 66, 21), outline=(91, 127, 196), width=2)
        draw.line((64, 19, 69, 22), fill=(75, 111, 173), width=3)
        box = _box(15, 10, 50, 27)
        self.assertEqual(analyze_title(np.asarray(image), box, "示例Q"), TitleAnalysis("示例Q"))

    @unittest.skipUnless((_WINDOWS_FONTS / "seguiemj.ttf").is_file(), "requires Segoe UI Emoji")
    def test_segoe_house_school_and_laptop_at_different_scales(self):
        for size in (14, 18, 24):
            for background, ink in (((245, 245, 245), "black"), ((30, 30, 30), "white")):
                for glyph, side in (("🏠", "prefix"), ("🏫", "prefix"), ("💻", "suffix")):
                    with self.subTest(size=size, background=background, glyph=glyph):
                        emoji_font = ImageFont.truetype(str(_WINDOWS_FONTS / "seguiemj.ttf"), size)
                        image = Image.new("RGB", (140, 64), background)
                        draw = ImageDraw.Draw(image)
                        start = 60 if side == "prefix" else 13
                        text_width = size * 2
                        advance = round(emoji_font.getlength(glyph))
                        emoji_left = start - advance - 3 if side == "prefix" else start + text_width + 2
                        draw.text((emoji_left, 19), glyph, font=emoji_font, embedded_color=True, anchor="lt")
                        draw.rectangle((start, 19, start + size - 3, 17 + size), outline=ink, width=2)
                        draw.rectangle((start + size + 1, 19, start + text_width - 2, 17 + size), outline=ink, width=2)
                        result = analyze_title(np.asarray(image), _box(start - 1, 17, start + text_width, 18 + size), "示例")
                        text = glyph + "示例" if side == "prefix" else "示例" + glyph
                        self.assertEqual(result, TitleAnalysis(text, ((side, glyph),)))

    @unittest.skipUnless((_WINDOWS_FONTS / "seguiemj.ttf").is_file(), "requires Segoe UI Emoji")
    def test_suffix_before_member_count_is_part_of_the_name(self):
        image = Image.new("RGB", (150, 42), (247, 247, 247))
        draw = ImageDraw.Draw(image)
        _title(draw, 16, 11, "black")
        emoji_font = ImageFont.truetype(str(_WINDOWS_FONTS / "seguiemj.ttf"), 15)
        draw.text((41, 11), "💻", font=emoji_font, embedded_color=True, anchor="lt")
        count_font = ImageFont.truetype(str(_WINDOWS_FONTS / "segoeui.ttf"), 15)
        draw.text((66, 11), "(35)", font=count_font, fill="black", anchor="lt")
        box = _box(15, 9, 96, 28)
        title = analyze_title(np.asarray(image), box, "示例", raw_text="示例 (35)")
        self.assertEqual(title, TitleAnalysis("示例💻", (("suffix", "💻"),)))


if __name__ == "__main__":
    unittest.main()
