"""从微信标题同一行恢复 OCR 漏掉的彩色 emoji。"""

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


_SIZE = 20
_GLYPHS = (
    "🏠🏡🏚🏘🏢🏫🏩🏛🏥🏤🏣🏪🏨🏬🏭🏰⛪⛺"
    "💻🖥🖨⌨📱📲💾💼📘📚📕🔦🔑🪞🔗📎"
    "❤️💙💚💛💜🧡⭐🌟🌈🔥☀🌻🌸🌹🍀🍎🍓🍉🎉🎈🎁"
    "😀😂😊🙂🥰🤔😎😄🙃🐱🐶🐼🐻🦊🐰"
)
_EMOJI_CHAR = r"[\U0001f000-\U0001faff\u2600-\u27ff]"
_EMOJI_UNIT = _EMOJI_CHAR + r"[\ufe0e\ufe0f]?[\U0001f3fb-\U0001f3ff]?"
_EMOJI = re.compile(_EMOJI_UNIT + r"(?:\u200d" + _EMOJI_UNIT + ")*")
_MEMBERS_TAIL = re.compile(r"\s*[(（]\s*\d{1,4}\s*[)）]\s*[QＱqｑ]?$")


@dataclass(frozen=True)
class TitleAnalysis:
    text: str
    signature: tuple[tuple[str, str], ...] = ()


def _edge_icons(text):
    """OCR 本身读到的 Unicode 保留原样，匹配特征忽略显示形式选择符。"""
    prefix, suffix = [], []
    matches = list(_EMOJI.finditer(text))
    pos = 0
    for match in matches:
        if text[pos:match.start()].strip():
            break
        prefix.append(match.group().replace("\ufe0f", "").replace("\ufe0e", ""))
        pos = match.end()
    end = len(text)
    for match in reversed(matches[len(prefix):]):
        if text[match.end():end].strip():
            break
        suffix.insert(0, match.group().replace("\ufe0f", "").replace("\ufe0e", ""))
        end = match.start()
    return prefix, suffix


def _resize(array, size):
    return np.asarray(Image.fromarray(array).resize((size, size), Image.Resampling.BOX))


def _features(mask, rgb):
    height, width = mask.shape
    centered = rgb.astype(np.int16) - rgb.mean(axis=-1, keepdims=True).astype(np.int16)
    color = np.where(mask[..., None], centered, 0).astype(np.float32)
    shape = _resize(mask.astype(np.uint8) * 255, _SIZE).astype(np.float32) / 255
    chroma = np.stack([_resize(color[..., channel], _SIZE) for channel in range(3)], axis=-1) / 110
    return shape, chroma, width / height


@lru_cache(maxsize=1)
def _templates():
    path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "seguiemj.ttf"
    try:
        font = ImageFont.truetype(str(path), 64)
    except OSError:
        return ()

    templates = []
    for match in _EMOJI.finditer(_GLYPHS):
        glyph = match.group()
        canvas = Image.new("RGBA", (112, 112))
        try:
            ImageDraw.Draw(canvas).text((16, 16), glyph, font=font, embedded_color=True, fill="black")
        except (OSError, ValueError):
            return ()
        arr = np.asarray(canvas)
        mask = arr[..., 3] > 28
        ys, xs = np.nonzero(mask)
        if not len(xs):
            continue
        crop = np.s_[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        rgb = arr[crop][..., :3]
        if np.count_nonzero(np.ptp(rgb, axis=-1) > 25) > 9:
            templates.append((glyph.replace("\ufe0f", ""), _features(mask[crop], rgb)))
    return tuple(templates)


def _distance(features, template):
    shape, color, ratio = features
    ref_shape, ref_color, ref_ratio = template
    return (
        np.abs(shape - ref_shape).mean()
        + 1.15 * np.abs(color - ref_color).mean()
        + 0.35 * abs(np.log(ratio / ref_ratio))
    )


def _green_base(features):
    bottom = features[1][-4:]
    green = (bottom[..., 1] - bottom[..., 0] > 0.22) & (bottom[..., 1] - bottom[..., 2] > 0.22)
    return green.mean(axis=1).max() >= 0.65


def _identify(mask, rgb):
    features = _features(mask, rgb)
    ranked = sorted((_distance(features, template), char) for char, template in _templates())
    if ranked:
        distance, glyph = ranked[0]
        margin = ranked[1][0] - distance if len(ranked) > 1 else 1
        # 非整数缩放会加粗抗锯齿边缘，仅在候选间距足够大时容许额外偏差。
        if (distance < 0.25 and margin > 0.058) or (distance < 0.28 and margin > 0.18):
            return glyph
        # 小号房屋的草坪可能被压成一条，仍可与没有绿底的建筑区分。
        if _green_base(features):
            green_glyphs = {char for char, template in _templates() if _green_base(template)}
            green_ranked = [(gap, char) for gap, char in ranked if char in green_glyphs]
            if len(green_ranked) >= 2 and green_ranked[0][1] == "🏠":
                nearest, runner_up = green_ranked[:2]
                if nearest[0] < 0.39 and runner_up[0] - nearest[0] > 0.055:
                    return "🏠"

    # 像素取整和小幅缩放不会影响主体轮廓。保留粗粒度空间特征，供未知图标比对。
    silhouette = _resize(mask.astype(np.uint8) * 255, 8) >= 100
    _, color, _ = features
    color = np.stack([_resize(color[..., c], 6) for c in range(3)], axis=-1)
    bits = np.concatenate((silhouette.ravel(), (color > 0.22).ravel(), (color < -0.22).ravel()))
    return "visual:" + np.packbits(bits).tobytes().hex()


def _column_runs(columns):
    changes = np.flatnonzero(np.diff(columns, prepend=False, append=False))
    return zip(changes[::2], changes[1::2])


def _candidates(pixels, foreground, color, y_start, height):
    """投影保留 emoji 的中性色边框，例如电脑键盘和放大镜手柄。"""
    for left, right in _column_runs(foreground.any(axis=0)):
        width = right - left
        if left == 0 or right == pixels.shape[1] or not 0.42 * height <= width <= 1.55 * height:
            continue
        chromatic = color[:, left:right]
        # 至少有一个连续色块，避免把 LCD 文字的亚像素边缘当成图标。
        square = chromatic[:-1, :-1] & chromatic[:-1, 1:] & chromatic[1:, :-1] & chromatic[1:, 1:]
        if not square.any():
            continue
        rows = np.flatnonzero(foreground[:, left:right].any(axis=1))
        top, bottom = rows[0], rows[-1] + 1
        if not 0.53 * height <= bottom - top <= 1.48 * height:
            continue
        if abs((top + bottom) / 2 - y_start - height / 2) > 0.34 * height:
            continue
        if chromatic.sum() < (bottom - top) * width * 0.08:
            continue
        crop = np.s_[top:bottom, left:right]
        yield left, right, foreground[crop], pixels[crop]


def _search_tool(mask):
    """工具图标有空心镜片和位于其右下的手柄。"""
    height, width = mask.shape
    if not 1.03 <= width / height <= 1.55:
        return False
    coverage = _resize(mask.astype(np.uint8) * 255, 16) / 255
    return (
        coverage[4:10, 4:10].mean() < 0.20
        and coverage[:4, 4:10].mean() > 0.42
        and coverage[4:10, :4].mean() > 0.42
        and coverage[10:15, 4:9].mean() > 0.31
        and coverage[10:, 12:].mean() > 0.24
        and coverage[:6, 13:].mean() < 0.12
    )


def _layers(pixels):
    background = np.median(pixels, axis=(0, 1)).astype(np.int16)
    delta = pixels.astype(np.int16) - background
    foreground = np.abs(delta).max(axis=-1) > 10
    color = foreground & (np.ptp(delta, axis=-1) > 25)
    return background, foreground, color


def mask_title_prefix(header):
    """先隔离左侧紧邻文字的已知图标，防止 OCR 把图标当作姓名中的汉字。"""
    pixels = header[:, :160, :3]
    background, ink, color = _layers(pixels)
    if not color.any():
        return header, None
    # 忽略窗口分隔线，按实际字高提取。OCR 框自身的上下留白有时比字还高。
    ink[ink.mean(axis=1) > 0.93, :] = False
    ink[:, ink.mean(axis=0) > 0.93] = False
    for top, bottom in _column_runs(ink.any(axis=1)):
        height = bottom - top
        if height < 7:
            continue
        stripe = ink[top:bottom]
        runs = list(_column_runs(stripe.any(axis=0)))
        if len(runs) < 2:
            continue
        left, right = runs[0]
        start, end = runs[1]
        if start - right > 0.55 * height:
            continue
        candidates = _candidates(pixels[top:bottom], stripe, color[top:bottom], 0, height)
        first = next(candidates, None)
        if first is None or first[0] != left:
            continue
        glyph = _identify(first[2], first[3])
        if glyph.startswith("visual:"):
            continue
        # 图标消隐后靠左的细短横线可能被 OCR 漏掉。要求有真实笔画，排除下划线和句点。
        rows = np.flatnonzero(stripe[:, start:end].any(axis=1))
        dash = (0.18 * height <= end - start <= 0.50 * height and len(rows) <= 0.18 * height
                and 0.32 <= (rows.mean() + 0.5) / height <= 0.68 and len(runs) > 2)
        masked = header.copy()
        masked[top:bottom, left:right, :3] = background
        return masked, (glyph, start, top, bottom, dash)
    return header, None


def restore_title_prefix(prefix, box, text):
    if not prefix or box is None or not text:
        return text
    glyph, start, top, bottom, dash = prefix
    x, y = np.min(box, axis=0)
    if abs(x - start) > bottom - top or y >= bottom or np.max(box, axis=0)[1] <= top:
        return text
    if dash and not text.startswith(("-", "–", "—", "－")):
        text = "-" + text
    return glyph + text


def analyze_title(header_rgb, box, text, *, raw_text=None):
    """用原图 OCR 标题框查找紧挨文字的彩色前后缀，返回可显示文字和身份特征。"""
    prefix, suffix = [], []
    if box is not None and text and header_rgb.size:
        text, prefix, suffix = _scan(header_rgb, box, text, raw_text)
    seen_prefix, seen_suffix = _edge_icons(text)
    prefix = seen_prefix or prefix
    suffix = seen_suffix or suffix
    display_prefix = "" if seen_prefix else "".join(value for value in prefix if not value.startswith("visual:"))
    display_suffix = "" if seen_suffix else "".join(value for value in suffix if not value.startswith("visual:"))
    signature = tuple(("prefix", value) for value in prefix) + tuple(("suffix", value) for value in suffix)
    return TitleAnalysis(display_prefix + text + display_suffix, signature)


def _scan(header, box, text, raw_text):
    x0, y0 = np.floor(np.min(box, axis=0)).astype(int)
    x1, y1 = np.ceil(np.max(box, axis=0)).astype(int)
    height = y1 - y0
    if height < 7 or x1 <= x0:
        return text, [], []

    h, w = header.shape[:2]
    start_x, end_x = max(0, x0 - round(height * 1.6)), min(w, x1 + round(height * 1.6))
    start_y, end_y = max(0, y0 - round(height * 0.32)), min(h, y1 + round(height * 0.32))
    pixels = header[start_y:end_y, start_x:end_x, :3]
    if not pixels.size:
        return text, [], []
    _, foreground, color = _layers(pixels)
    if not color.any():
        return text, [], []

    candidates = list(_candidates(pixels, foreground, color, y0 - start_y, height))
    neutral = foreground.any(axis=0)
    for left, right, _, _ in candidates:
        neutral[left:right] = False
    neutral[:max(0, x0 - start_x)] = False
    neutral[max(0, x1 - start_x):] = False
    anchors = np.flatnonzero(neutral)
    if not len(anchors):
        return text, [], []

    stripped_tail = raw_text and raw_text.strip() != text and _MEMBERS_TAIL.search(raw_text.strip())
    prefix, suffix = [], []
    prefix_start = anchors[0]
    for left, right, mask, rgb in reversed(candidates):
        if right <= prefix_start and prefix_start - right <= 0.42 * height:
            prefix.insert(0, _identify(mask, rgb))
            prefix_start = left

    suffix_end = anchors[-1] + 1
    for left, right, mask, rgb in candidates:
        if stripped_tail:
            after = anchors[anchors >= right]
            before = anchors[anchors < left]
            if not len(after) or not len(before):
                continue
            tail_width = (len(stripped_tail.group().strip()) * 0.65 + 0.5) * height
            if (left - before[-1] - 1 <= 0.42 * height and after[-1] - right <= tail_width
                    and not _search_tool(mask)):
                suffix.append(_identify(mask, rgb))
        elif suffix_end <= left and left - suffix_end <= 0.58 * height:
            if _search_tool(mask):
                if text.endswith(("Q", "Ｑ", "q", "ｑ")) and left + (right - left) / 2 < x1 - start_x:
                    text = text[:-1].rstrip()
            elif left - suffix_end <= 0.42 * height:
                suffix.append(_identify(mask, rgb))
            suffix_end = right
    return text, prefix, suffix
