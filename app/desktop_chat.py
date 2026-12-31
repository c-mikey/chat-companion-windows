"""QQ / 飞书桌面端。只接受同时有聊天标题分界和可定位编辑器的面板。"""
from __future__ import annotations

import re
import numpy as np


def _rules(image, start, stop, min_width):
    """找长水平边界，返回 (y, x0, x1)，避免把短气泡或图标作为分隔线。"""
    start = max(1, start)
    a = image[start - 1:stop].astype(np.int16)
    edge = np.max(np.abs(np.diff(a, axis=0)), axis=2) >= 4
    for i in np.flatnonzero(edge.sum(1) >= min_width):
        spans = np.flatnonzero(np.diff(np.r_[False, edge[i], False])).reshape(-1, 2)
        for left, right in spans:
            if right - left >= min_width:
                yield int(start+i), int(left), int(right)


def _dominant(pixels):
    rgb = pixels.reshape(-1, 3).astype(np.int32)
    colors, n = np.unique((rgb[:, 0] << 16) + (rgb[:, 1] << 8) + rgb[:, 2], return_counts=True)
    v = int(colors[n.argmax()])
    return np.array([v >> 16, v >> 8 & 255, v & 255], dtype=np.int16)


def _feishu_editor(rules, h, left, right, scale):
    # 输入框左右缩进近似相同，取靠近底部的一对圆角边线。
    for bottom, x, end in reversed(rules):
        if not 5*scale < h-bottom < 72*scale:
            continue
        if not (6*scale < x-left < 62*scale and 6*scale < right-end < 62*scale):
            continue
        if abs((x-left)-(right-end)) > 15*scale:
            continue
        for top, l, r in rules:
            if (32*scale <= bottom-top <= min(0.48*h, 390*scale)
                    and abs(l-x) <= 7*scale and abs(r-end) <= 7*scale):
                return top
    return None


def locate(image, key):
    h, w = image.shape[:2]
    if h < 240 or w < 260:
        return None
    qq = key == "qq"
    width = max(210, int(w * .21))
    headers = list(_rules(image, 36, min(h//3, 235), width))
    inputs = list(_rules(image, int(h*.44), h-2, width-40))
    for y, left, right in headers:
        if right < .57*w or left > .76*w:
            continue
        # 标题边缘应延伸到聊天面板的左右边界，排除内容里的长气泡。
        if qq:
            matches = [(t,l,r) for t,l,r in inputs if abs(l-left) <= 5 and r <= right+5
                       and r-l >= width and h-t >= max(72, y*1.24)]
            if not matches:
                continue
            t,l,r = matches[-1]
            if not any(abs(t-t2) <= 3 and t2 != t and abs(r-r2)<6 for t2,_,r2 in matches):
                continue
            scale = y / 65
            if not .65 <= scale <= 2.9:
                continue
            # QQ 群聊标题下方还可能有成员栏，按编辑框右边界裁掉。
            left, right = max(left,l), min(right,r)
            button = image[h-int(scale*56):h-int(scale*10), right-int(153*scale):right-5].astype(np.int16)
            if not button.size or np.sum((button[:,:,2]-button[:,:,0]>65) &
                                         (button[:,:,1]-button[:,:,0]>20)) < 75*scale**2:
                continue
            pane = max(1, int(y*.34))
        else:
            scale = y / 95
            if not .53 <= scale <= 2.8:
                continue
            t = _feishu_editor(inputs,h,left,right,scale)
            if t is None:
                continue
            pane = max(1, int(y*.32))
        if t-y < 60 or right-left < 210:
            continue
        # 面板两侧留白不受宽气泡、文件和图片面积影响。
        band = min(10, max(4, int(scale*7)))
        bg = _dominant(np.concatenate([image[y+3:t-1:3,left+2:left+band+2],
                                       image[y+3:t-1:3,right-2-band:right-2]], axis=1))
        return left, y+1, right, t, bg, pane
    return None


def editor_point(win_rect, area, key):
    """输入框内相对左上角的一处安全位置，刻意避开工具栏和右侧发送键。"""
    left, top, right, bottom = win_rect
    x, y, r, t = area
    if not (0 <= x < r <= right-left+3 and 0 < y < t < bottom-top):
        raise RuntimeError("聊天窗口尺寸已改变，请等重新识别")
    qq = key == "qq"
    scale = (y-1)/(65 if qq else 95)
    dx = min((r-x)//3, int((78 if qq else 86)*scale))
    dy = int((57 if qq else 23)*scale)
    if t+dy >= bottom-top-10 or r-x < 200:
        raise RuntimeError("输入区域不明确，已取消填入")
    return left+x+dx, top+t+dy


def title_from_ocr(rows, width):
    # 左侧头像后的第一行，排除标题栏右侧工具图标和第二行状态。
    candidates = [(b, s.strip(), score) for b,s,score in rows or []
                  if b[0][0] < width*.43 and score >= .72 and s.strip()]
    if not candidates:
        return ""
    first_y = min(b[0][1] for b,_,_ in candidates)
    box, text, _ = min((row for row in candidates if row[0][0][1] <= first_y+8),
                       key=lambda row: row[0][0][0])
    title = re.sub(r"\s*[（(]\s*\d{1,6}\s*[)）]\s*$", "", text).strip()
    if title in {"QQ", "飞书", "联系人", "通讯录", "群聊", "消息", "搜索", "工作台", "设置", "聊天记录"}:
        return ""
    return title if re.search(r"[\w\u3400-\u9fff]",title) else ""


def classify(app, bg, pane, rect, width, scale, kind, text):
    """飞书可选全左对齐，自己的浅蓝气泡不能单靠横坐标判成对方。"""
    if bg is None:
        return None
    l,t,r,b = rect
    if l < 18*scale or r > width-9*scale or b-t < 8*scale:
        return None
    delta = np.asarray(bg,dtype=int)-np.asarray(pane,dtype=int)
    if np.max(np.abs(delta)) <= 6:
        if (35*scale < l < 85*scale and r < .66*width and len(text)<=24
                and not re.search(r"[:：]|\d{1,2}月\d{1,2}日",text)):
            return "name"
        return "gray"
    if kind is None:
        return None
    if app.is_me(bg):
        if app.key == "qq" and r < width*.4:
            return None
        return "me"
    # 限制底色、对比度与位置，排除图片内的文字、深色卡片和气泡外时间戳。
    if kind != "her" or abs(int(delta.mean())) > 72 or np.ptp(bg) > 32:
        return None
    if l < min(width*.46, 138*scale):
        return "her"
    return None
