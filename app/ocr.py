# -*- coding: utf-8 -*-
"""消息区截图 → 谁说了什么。RapidOCR 吃 numpy，不落盘。"""
import difflib
import re
import time
from datetime import datetime
from uuid import uuid4

import numpy as np
from rapidocr_onnxruntime import RapidOCR

from app.chat_titles import clean_ocr_title
from app.title_icons import analyze_title, mask_title_prefix, restore_title_prefix
from app.chatapps import DEFAULT, WECHAT, ChatApp
from app import bubbles, chatapps, desktop_chat, timeline

_ENGINES: dict = {}   # backend name -> engine, shared per process
_FELL_BACK = set()    # backends that failed once; don't retry every frame


def _engine(app: ChatApp = DEFAULT):
    """OCR 引擎全进程共用：一个实例 ~40MB，每个会话一个 Reader，不能各带一个。
    det_limit_type 默认 'min' 会把小图放大到短边 736，裁小反而更慢；必须 'max'。

    RapidOCR 的内置模型只有中英文，韩日文全是乱码，所以这类界面走 Windows 自带 OCR
    （离线、随系统语言包装好，见 app/ocr_windows.py）；没有对应识别器就退回 RapidOCR。"""
    want = app.ocr if app.ocr not in _FELL_BACK else "rapidocr"
    if want not in _ENGINES:
        if want == "windows":
            try:
                from app.ocr_windows import WindowsOcr
                _ENGINES[want] = WindowsOcr()
            except Exception:
                _FELL_BACK.add("windows")
                return _engine(app)
        else:
            _ENGINES[want] = RapidOCR(intra_op_num_threads=4, det_limit_type="max",
                                      det_limit_side_len=4000)
    return _ENGINES[want]


_SHORT_CJK_TITLE = re.compile(r"([\u3400-\u9fff]{2,4})([\W\d_]*)")
_TITLE_CONFIDENCE = 0.75
_MAX_TITLE_UPSCALE_SIDE = 1000  # 2 倍放大后不超过 RapidOCR 默认的 2000 像素输入上限


def _title_line(ocr, header, *, left_only=False):
    res, _ = ocr(header, use_cls=False)
    if left_only:
        # 微信标题从左侧起排，工具图标即使被认成一个字也不能单独当标题。
        res = [r for r in res or [] if r[0][0][0] < header.shape[1] / 2]
    if not res:
        return None
    first = min(res, key=lambda r: r[0][0][1])
    row = first[0][2][1]  # 框底：顶在这之上的算同一行
    return min((r for r in res if r[0][0][1] < row), key=lambda r: r[0][0][0])


def _title_crop(header, box):
    # 只重读命中的标题框，留白让检测器看全笔画，也避免把整条工具栏放大。
    margin = 16
    x0, y0 = np.floor(np.min(box, axis=0)).astype(int)
    x1, y1 = np.ceil(np.max(box, axis=0)).astype(int)
    return header[max(0, y0 - margin):y1 + margin, max(0, x0 - margin):x1 + margin]


def read_title(header, app: ChatApp = DEFAULT):
    """返回面板顶行最靠左的会话名。识别失败时返回空字符串。"""
    if not header.size:
        return ""
    wechat = app.key == WECHAT.key
    ocr = _engine(app)
    if app.key in chatapps.DESKTOP_CHATS:
        res, _ = ocr(header, use_cls=False)
        return desktop_chat.title_from_ocr(res, header.shape[1])
    if not wechat:
        result = _title_line(ocr, header)
        return re.sub(r"\s*[（(]\d+[)）]\s*$", "", result[1].strip()) if result else ""

    header, prefix = mask_title_prefix(header)
    result = _title_line(ocr, header, left_only=True)
    box, raw, score = result or (None, "", 0.0)

    def finish(text):
        analyzed = analyze_title(header, box, text, raw_text=raw)
        return restore_title_prefix(prefix, box, analyzed.text)

    title = clean_ocr_title(raw) if score >= _TITLE_CONFIDENCE else ""
    short = _SHORT_CJK_TITLE.fullmatch(title)
    if title and not short:
        return finish(title)

    crop = _title_crop(header, box) if short else header
    if not crop.size or max(crop.shape[:2]) > _MAX_TITLE_UPSCALE_SIDE:
        return finish(title)
    # 最近邻放大保留小字号的笔画。原图识别失败时，仍可在整个头部找标题。
    enlarged = crop.repeat(2, axis=0).repeat(2, axis=1)
    retry = _title_line(ocr, enlarged, left_only=not short)
    if not retry or retry[2] < _TITLE_CONFIDENCE:
        return finish(title)
    alternate = clean_ocr_title(retry[1])
    if not short:
        box, raw = np.asarray(retry[0]) / 2, retry[1]
        return finish(alternate)

    # 只采用结构一致、置信度至多低一个百分点的重读，保留标题中的数字或符号。
    second = _SHORT_CJK_TITLE.fullmatch(alternate)
    if (second and len(short[1]) == len(second[1]) and short[2] == second[2]
            and retry[2] >= score - 0.01
            and sum(a != b for a, b in zip(short[1], second[1])) <= 1):
        return finish(alternate)
    return finish(title)


def who_said(chat, box, app: ChatApp = DEFAULT):
    """按 OCR 框里的颜色分类，不看 x 坐标。返回 (谁, 底色, 墨高)：
    先看底色平不平：众数颜色不足 45% 时核实文字两侧留白，过滤头像、照片和表情包。
    绿底 → me；非绿且文字对底色对比度 ≥150 → her；其余（引用块、群里的发言人名、时间戳、系统提示、
    链接卡片描述——都是灰字，对比度 80~95）→ "gray"。
    实测：气泡正文对比度 178~208，me 绿泡 142~150，灰字 ≤ 93。深浅主题都靠这套。
    哪种底色算 "me" 由 app.is_me 决定（微信绿 / KakaoTalk 黄）。
    墨高 = 框里最长一段连续有字的行数（OCR 框对小字有固定 padding、还会蹭到上下行，不能拿框高比大小）。"""
    xs, ys = [p[0] for p in box], [p[1] for p in box]
    rect = left, top, right, bottom = int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))
    reg = chat[top:bottom, left:right]
    if reg.size == 0:
        return None, None, 0
    # RGB 按原字典序打包，众数并列时仍取最小颜色。计算通道差时保持有符号数。
    rgb = reg.astype(np.int32)
    packed = (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]
    vals, cnt = np.unique(packed, return_counts=True)
    color = int(vals[cnt.argmax()])
    bg = np.array([color >> 16, (color >> 8) & 255, color & 255])
    coverage = cnt.max() / packed.size
    if coverage < 0.45 and (coverage < 0.10 or not bubbles.has_text_padding(chat, rect, tuple(map(int, bg)))):
        return None, bg, 0
    diff = np.abs(reg @ [0.299, 0.587, 0.114] - bg @ [0.299, 0.587, 0.114])
    ink_h = best = 0
    for r in (diff > 60).any(axis=1):
        best = best + 1 if r else 0
        ink_h = max(ink_h, best)
    if app.is_me(bg):  # 自己的气泡：微信是绿色，KakaoTalk 是 #FEE500（见 app/chatapps.py）
        return "me", bg, ink_h
    return ("her" if diff.max() >= 150 else "gray"), bg, ink_h


def similar(a, b):
    """同一段像素挪个位置 OCR 会抖（「傻逼了」↔「傻逼」、「不好意思」↔「不好竟思」），按相似度判同一条。"""
    # 即使短串全部匹配也达不到 0.75 时，跳过逐字符比对。
    if 8 * min(len(a), len(b)) < 3 * (len(a) + len(b)):
        return False
    if a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.75:
        return True
    return len(a) == len(b) >= 3 and sum(x != y for x, y in zip(a, b)) <= 1  # 短句错一个字


def _scroll_position(chat, pane):
    """微信右侧窄灰滑块。只在旁边仍然是面板底色时判断是否离开底部。"""
    h, w = chat.shape[:2]
    if h < 80 or w < 64:
        return None
    strip = chat[:, -14:].astype(np.int16)
    column = strip[:, -3]
    delta = np.abs(column - pane).mean(axis=1)
    on_track = (np.abs(strip[:, 0] - pane).max(axis=1) <= 3)
    solid = (np.abs(strip[:, -5:-2] - column[:, None]).max(axis=(1, 2)) <= 4)
    bar = solid & on_track & (delta > 24) & (delta < 150) & (np.ptp(column, axis=1) < 12)
    edges = np.flatnonzero(np.diff(bar, prepend=False, append=False))
    runs = [(a, b) for a, b in zip(edges[::2], edges[1::2]) if 16 <= b-a < h * 0.96]
    if len(runs) != 1:
        return None
    start, end = runs[0]
    travel = h - (end - start)
    return 1.0 if h-end <= 6 else float(start / travel)


class Reader:
    """一个会话一个 Reader：lh/seen 各自算各自的，切走再切回来不会把旧消息当新的重报一遍。"""

    SEEN_LIMIT = timeline.Timeline.LIMIT

    def __init__(self, app: ChatApp = DEFAULT):
        self.app = app
        self.ocr = _engine(app)
        self.lh = None  # 正常气泡字高，头一帧定
        self.timeline = timeline.Timeline()
        self.last_batch = None
        self._time_boxes = []
        self._width = 0
        self._position = self._captured = None
        self._cut_top = self._cut_bottom = None
        self.last_boxes = []  # 调试视图用：[(x0,y0,x1,y1,kind,text)]，消息区裁剪坐标
        self.last_ms = 0  # 上一帧 OCR 耗时

    @property
    def seen(self):
        return list(dict.fromkeys(row.message for row in self.timeline.entries))

    @seen.setter
    def seen(self, messages):
        now = datetime.now().astimezone()
        self.timeline.entries = [timeline.Entry(uuid4().hex, m, now) for m in messages[-self.SEEN_LIMIT:]]

    def read(self, chat, pane_bg, *, scale=1.0):
        """→ [(who, name, text, y)]，同一气泡的多行已合并。who ∈ me/her；name 群聊里是发言人，单聊 None。
        顺带把每个框的分类记进 self.last_boxes（调试视图画框用，几十个 tuple，不开也不亏）。"""
        skip = self.app.trim_top(chat)   # 群聊置顶公告等：不是消息，整块跳过
        if skip:
            chat = chat[skip:]
        self._captured = datetime.now().astimezone()
        self._position = _scroll_position(chat, pane_bg) if self.app.key == "wechat" else None
        t0 = time.perf_counter()
        res, _ = self.ocr(chat, use_cls=False)
        self.last_ms = int((time.perf_counter() - t0) * 1000)
        self.last_boxes = []
        W = self._width = chat.shape[1]
        bubble_gray = set()
        # 群聊：每条 her 气泡上方一行灰色发言人名（靠左、短、不带冒号、印在面板底色上），从上往下扫，名字带给后面的气泡。
        # 引用块/时间戳/公告带冒号，链接卡片灰字印在气泡底色上，都不会被当成名字。
        # ponytail: 名字行被 OCR 漏掉时会挂到上一个人头上。
        name, raw = None, []
        desktop = self.app.key in chatapps.DESKTOP_CHATS
        name_bottom = None
        section = 0
        for box, text, _ in sorted(res or [], key=lambda r: r[0][0][1]):
            kind, bg, h = who_said(chat, box, self.app)
            xs, ys = [p[0] for p in box], [p[1] for p in box]
            rect = (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))
            if desktop:
                kind = desktop_chat.classify(self.app, bg, pane_bg, rect, W, scale, kind, text)
                self.last_boxes.append(rect + (kind or "image", text))
                if kind in ("name", "gray"):
                    section += 1
                if kind == "name":
                    name, name_bottom = text, rect[3]
                elif kind in ("me", "her"):
                    if kind == "me" or (name_bottom and rect[1]-name_bottom > 48*scale):
                        name = name_bottom = None
                    raw.append(bubbles.Fragment(kind, name, text, rect, h, tuple(map(int, bg)), section))
                    if name:
                        name_bottom = rect[3]
                continue
            # 印在面板底色上的字都不是消息：气泡自带底色。微信的发言人名是灰字，
            # KakaoTalk 的是深色（对比度跟正文一样），所以不能只看 kind == "gray"。
            on_pane = bg is not None and np.abs(bg - pane_bg).sum() <= 6
            if kind == "gray" or (on_pane and kind == "her"):
                if on_pane:
                    section += 1
                else:
                    bubble_gray.add(rect)
                taken = bool(on_pane and box[0][0] < 0.25 * W and len(text) <= 16
                             and not re.search("[:：]", text))
                if taken:
                    name = text
                self.last_boxes.append(rect + ("name" if taken else "gray", text))
                continue
            # 微信右侧图片卡片里的小块白底字有时会被当作左侧发言人的正文。
            # 只在紧邻同一列、已确认为图片的框时排除，避免给图片时间挂错发言人。
            if (kind == "her" and self.app.key == "wechat" and rect[0] > W / 2
                    and any(k == "image" and x < rect[2] and r > rect[0]
                            and 0 <= rect[1] - d <= 2 * (rect[3] - rect[1])
                            for x, _, r, d, k, _ in self.last_boxes[-3:])):
                kind = None
            if kind is None or (self.lh and h < 0.6 * self.lh):
                # 字比正常气泡小得多 = 图片消息（截图/表情包）里的字，不是气泡
                self.last_boxes.append(rect + ("image" if kind is None else "tiny", text))
                continue
            self.last_boxes.append(rect + (kind, text))
            raw.append(bubbles.Fragment(kind, name if kind == "her" else None, text, rect, h,
                                        tuple(map(int, bg)), section))
        if not self.lh and len(raw) >= 3:
            self.lh = float(np.median([item.ink_height for item in raw]))
        lines = bubbles.messages(chat, raw, self.app.join)
        self._time_boxes = [(x, y, r, d, "gray_bubble" if (x, y, r, d) in bubble_gray else kind, text)
                            for x, y, r, d, kind, text in self.last_boxes]
        self._cut_top = lines[0] if raw and bubbles.touches_edge(chat, raw[0], top=True) else None
        self._cut_bottom = lines[-1] if raw and bubbles.touches_edge(chat, raw[-1], top=False) else None
        return lines

    def new_lines(self, lines):
        """返回实时新消息。补录和时间校正通过 last_batch 送到父进程，不能触发起草。"""
        now = self._captured or datetime.now().astimezone()
        frame = timeline.observed(lines, self._time_boxes, self._width, now)

        def fragment(index, previous):
            line = lines[index]
            top, bottom = line == self._cut_top, line == self._cut_bottom
            if not (top or bottom):
                return False
            part = "".join(line[2].split())
            size = len(part)
            full = "".join(previous.split())
            if size < 8 or len(full) <= size:
                return False

            def matches(edge, anchor):
                # 远离裁切处的 6 个字符必须一致，长段才容忍截断行的漏字或多字。
                return edge == part or (size >= 24 and edge[anchor] == part[anchor]
                                        and difflib.SequenceMatcher(None, part, edge, autojunk=False).ratio() >= 0.94)

            return ((top and bottom and size >= 16 and part in full)
                    or (top and matches(full[-size:], slice(-6, None)))
                    or (bottom and matches(full[:size], slice(6))))

        self.last_batch = self.timeline.ingest(frame, similar, fragment, self._position)
        return [e.message for e in self.last_batch.live] if self.last_batch else []
