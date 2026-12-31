"""从 OCR 文字框还原消息边界。只检查相邻框之间的小块原图。"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Fragment:
    who: str
    name: str | None
    text: str
    rect: tuple[int, int, int, int]
    ink_height: int
    background: tuple[int, int, int]
    section: int  # 遇到昵称、时间戳等面板文字时切段


def _background(region, color):
    return cv2.inRange(region, tuple(v - 2 for v in color), tuple(v + 2 for v in color))


def has_text_padding(chat, rect, color) -> bool:
    """插值后笔画边缘占比变大。仅在两侧仍有连续的同色竖向留白时接纳密集文字。"""
    left, top, right, bottom = rect
    pad = (bottom - top) // 2
    if pad < 4 or right - left < pad * 2:
        return False
    for edge in (left, right):
        strip = chat[top:bottom, max(0, edge - pad):edge + pad]
        if not strip.size:
            return False
        flat = _background(strip, color).astype(bool).mean(axis=0) >= 0.9
        if not (flat[:-2] & flat[1:-1] & flat[2:]).any():
            return False
    return True


def touches_edge(chat, item: Fragment, *, top: bool) -> bool:
    """只把底色一直延伸至视口边缘的气泡视为可能被滚动裁切。"""
    left, y, right, bottom = item.rect
    region = chat[:y + 1, left:right] if top else chat[bottom - 1:, left:right]
    if not region.size:
        return False
    edge = region[:1] if top else region[-1:]
    return bool(_background(edge, item.background).any()
                and _background(region, item.background).any(axis=1).all())


def _same_bubble(chat, a: Fragment, b: Fragment) -> bool:
    if a.who != b.who or a.section != b.section or (a.name and b.name and a.name != b.name):
        return False
    # 容差不能吃掉聊天面板。识别正文时已排除与面板 RGB 总差不超过 6 的底色。
    if any(abs(u - v) > 2 for u, v in zip(a.background, b.background)):
        return False

    left, top, right, bottom = a.rect
    x, y, r, d = b.rect
    pad = max(3, max(a.ink_height, b.ink_height) // 2)
    x0, y0 = max(0, min(left, x) - pad), max(0, min(top, y) - pad)
    region = chat[y0:max(bottom, d) + pad, x0:max(right, r) + pad]
    mask = _background(region, a.background)
    # 气泡中的空行与正文底色连通。相邻气泡即使只隔一行面板像素也有各自的区域。
    _, labels = cv2.connectedComponents(mask, connectivity=4)

    def dominant(rect):
        x, y, r, d = rect
        part = labels[y - y0:d - y0, x - x0:r - x0]
        counts = np.bincount(part.ravel())[1:]  # 0 是文字、面板等非气泡像素
        if not len(counts) or counts.max() < part.size * 0.10:
            return None
        return counts.argmax() + 1

    label = dominant(a.rect)
    return label is not None and label == dominant(b.rect)


def _body(fragments: list[Fragment], join: str) -> str:
    """同一行可能有多个框。自动折行沿用平台拼接方式，明确的段落空白保留下来。"""
    if len(fragments) == 1:
        return fragments[0].text
    rows = []
    for item in fragments:
        _, top, _, bottom = item.rect
        if rows and min(bottom, rows[-1][1]) - top >= (bottom - top) * 0.5:
            rows[-1][1] = max(rows[-1][1], bottom)
            rows[-1][2].append(item)
        else:
            rows.append([top, bottom, [item]])

    height = max(1, float(np.median([item.ink_height for item in fragments])))
    edge = max(item.rect[2] for item in fragments)
    parts = []
    for index, (top, bottom, row) in enumerate(rows):
        if index:
            _, previous_bottom, previous = rows[index - 1]
            if top - previous_bottom >= height * 0.6:
                parts.append("\n\n")
            elif edge - max(item.rect[2] for item in previous) > height * 2:
                parts.append("\n")
            else:
                parts.append(join)
        parts.append(join.join(item.text for item in sorted(row, key=lambda item: item.rect[0])))
    return "".join(parts)


def messages(chat, fragments: list[Fragment], join: str):
    """按画面顺序，每个气泡产出一条 (方向, 群成员, 正文, 首框纵坐标)。"""
    result = []
    start = 0
    for index, item in enumerate(fragments):
        if index + 1 < len(fragments) and _same_bubble(chat, item, fragments[index + 1]):
            continue
        first = fragments[start]
        text = _body(fragments[start:index + 1], join)
        result.append((first.who, first.name, text, first.rect[1]))
        start = index + 1
    return result
