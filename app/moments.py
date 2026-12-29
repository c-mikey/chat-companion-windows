# -*- coding: utf-8 -*-
"""微信 PC 4.x 内嵌朋友圈识别、1px 绿色评论聚焦框像素定位与单条动态精准裁剪。

硬约束：
- 全程纯内存 numpy 操作，绝不将用户朋友圈截图写盘留存；
- 绝不 hook、不注入、不读取数据库或进程内存；
- 仅在用户主动点开某条动态的「评论」框（出现 1px 微信绿聚焦框）时才提取该条动态。
"""
from __future__ import annotations

import io
import re
from typing import Callable

import numpy as np
from PIL import Image

_REPLY_PREFIX_RE = re.compile(r"^回复\s*([^:：\n]{1,24})\s*[:：]?")


def _wechat_green_mask(rgb: np.ndarray) -> np.ndarray:
    """微信 4.x 主题绿像素掩码（#07C160 / #15AC70 等，浅色与深色主题通用）。"""
    r = rgb[:, :, 0].astype(np.int16)
    g = rgb[:, :, 1].astype(np.int16)
    b = rgb[:, :, 2].astype(np.int16)
    return (g > r + 35) & (g > b + 35) & (g > 110)


def find_moments_nav_bar(full: np.ndarray) -> tuple[int, int, int, int] | None:
    """探测微信 4.x 左侧栏「朋友圈」选中条（兼容前台绿色高亮与后台失焦浅灰/深灰高亮）。

    先优先找微信绿高亮条（<1ms）；若微信暂处后台导致高亮条褪为中性灰，
    只要左侧列表顶行存在显著区别于列表底色的选中块，同样返回其区域供极小区域 OCR 确认。
    """
    H, W = full.shape[:2]
    if H < 220 or W < 420:
        return None
    lx0, lx1 = int(W * 0.04), min(int(W * 0.34), 360)
    ly1 = min(int(H * 0.32), 260)
    sub = full[40:ly1, lx0:lx1]
    if sub.size == 0:
        return None

    min_w = max(90, int((lx1 - lx0) * 0.45))

    def _extract_band(mask: np.ndarray) -> tuple[int, int, int, int] | None:
        row_cnt = mask.sum(axis=1)
        hit_rows = np.where(row_cnt >= min_w)[0]
        if len(hit_rows) < 20:
            return None
        y0 = int(hit_rows[0])
        y1 = y0
        for y in hit_rows[1:]:
            if int(y) - y1 <= 3:
                y1 = int(y)
            else:
                break
        if not (24 <= (y1 - y0 + 1) <= 95):
            return None
        cols = np.where(mask[y0:y1 + 1].mean(axis=0) >= 0.4)[0]
        if len(cols) < min_w:
            return None
        return lx0 + int(cols[0]), 40 + y0, lx0 + int(cols[-1]) + 1, 40 + y1 + 1

    # 1. 前台态：微信绿高亮条
    hit = _extract_band(_wechat_green_mask(sub))
    if hit is not None:
        return hit

    # 2. 后台失焦态兜底：取列表下半部主底色，检测顶部第一项是否存在显著异色选中条
    lower = full[min(H - 120, 260):H - 20:6, lx0 + 20:lx1 - 10:6].reshape(-1, 3)
    if lower.size == 0:
        return None
    vals, cnt = np.unique(lower, axis=0, return_counts=True)
    list_bg = vals[cnt.argmax()].astype(np.int16)
    diff = np.abs(sub.astype(np.int16) - list_bg).sum(axis=2)
    return _extract_band((diff >= 18) & (diff <= 140))


def is_moments_nav_crop(nav_crop: np.ndarray, ocr_fn: Callable) -> bool:
    """对左侧顶部绿条跑极小区域 OCR，确认选中项为「朋友圈」。"""
    if nav_crop is None or nav_crop.size == 0:
        return False
    try:
        res, _ = ocr_fn(nav_crop, use_cls=False)
    except Exception:
        return False
    for _box, text, _score in (res or []):
        s = str(text or "").strip()
        if "朋友圈" in s and len(s) <= 8:
            return True
    return False


def _find_horizontal_green_runs(mask_2d: np.ndarray, min_len: int) -> list[tuple[int, int, int]]:
    """找出所有包含长度 >= min_len 的连续/近似连续绿色水平细线的行，返回 [(y, x0, x1)]。"""
    hits: list[tuple[int, int, int]] = []
    row_sums = mask_2d.sum(axis=1)
    cand_ys = np.where(row_sums >= int(min_len * 0.72))[0]
    for y in cand_ys:
        xs = np.where(mask_2d[int(y)])[0]
        if len(xs) < int(min_len * 0.72):
            continue
        # 按小间隙（<=6px，容忍圆角/抗锯齿微断）归并成水平段
        seg_start = int(xs[0])
        seg_end = seg_start
        seg_px = 1
        for x in xs[1:]:
            xi = int(x)
            if xi - seg_end <= 6:
                seg_end = xi
                seg_px += 1
            else:
                if (seg_end - seg_start + 1) >= min_len and seg_px >= int((seg_end - seg_start + 1) * 0.72):
                    hits.append((int(y), seg_start, seg_end))
                seg_start = seg_end = xi
                seg_px = 1
        if (seg_end - seg_start + 1) >= min_len and seg_px >= int((seg_end - seg_start + 1) * 0.72):
            hits.append((int(y), seg_start, seg_end))
    return hits


def find_comment_box(full: np.ndarray, pane_x0: int, pane_x1: int) -> tuple[int, int, int, int] | None:
    """在右侧朋友圈主内容区内定位 1px~3px 微信绿空心聚焦评论框，返回整帧坐标 (x0, y0, x1, y1)。

    特征（微信 4.x 真机实测）：
    - 顶边与底边为等宽的绿色水平细线（宽 >= 220px，约占主区 35%~85%）；
    - 左右两边为连续绿色竖线（覆盖率 >= 65%）；
    - 框高约 48~240px，且内部为空心（中心区绿色占比 < 12%），彻底过滤绿色风景图与头像。
    """
    H, W = full.shape[:2]
    px0 = max(0, int(pane_x0))
    px1 = min(W, int(pane_x1))
    pane_w = px1 - px0
    if pane_w < 260 or H < 200:
        return None

    sub = full[40:H - 6, px0:px1]
    if sub.size == 0:
        return None
    mask = _wechat_green_mask(sub)
    min_w = max(200, int(pane_w * 0.32))
    runs = _find_horizontal_green_runs(mask, min_len=min_w)
    if len(runs) < 2:
        return None

    # 合并相邻 1~3px 粗的边框行（DPI 缩放时边框可能 2px 粗）
    lines: list[tuple[int, int, int]] = []
    for y, x0, x1 in runs:
        if lines and abs(y - lines[-1][0]) <= 3 and abs(x0 - lines[-1][1]) <= 10 and abs(x1 - lines[-1][2]) <= 10:
            py, px_a, px_b = lines[-1]
            lines[-1] = (y, min(px_a, x0), max(px_b, x1))
        else:
            lines.append((y, x0, x1))

    best: tuple[float, tuple[int, int, int, int]] | None = None
    for i in range(len(lines)):
        y0, x0_a, x1_a = lines[i]
        for j in range(i + 1, len(lines)):
            y1, x0_b, x1_b = lines[j]
            bh = y1 - y0
            if bh < 46 or bh > 260:
                continue
            if abs(x0_a - x0_b) > 14 or abs(x1_a - x1_b) > 14:
                continue
            bx0 = min(x0_a, x0_b)
            bx1 = max(x1_a, x1_b)
            bw = bx1 - bx0
            if bw < min_w or bw > pane_w - 8:
                continue

            # 微信评论框带 4~12px 圆角，水平直线段两端会比左右竖边缩进一个圆角半径；
            # 因此在 [bx0-14, bx0+4] 和 [bx1-4, bx1+14] 内搜索真实左右竖边（100%~200% DPI 全兼容）
            vy0, vy1 = y0 + 8, y1 - 8
            if vy1 <= vy0 + 14:
                continue
            l0, l1 = max(0, bx0 - 14), min(pane_w, bx0 + 5)
            r0, r1 = max(0, bx1 - 4), min(pane_w, bx1 + 15)
            if l1 <= l0 or r1 <= r0:
                continue
            left_cols = mask[vy0:vy1, l0:l1].mean(axis=0)
            right_cols = mask[vy0:vy1, r0:r1].mean(axis=0)
            left_idx = int(np.argmax(left_cols))
            right_idx = int(np.argmax(right_cols))
            left_strip = float(left_cols[left_idx])
            right_strip = float(right_cols[right_idx])
            if left_strip < 0.60 or right_strip < 0.60:
                continue

            real_x0 = l0 + left_idx
            real_x1 = r0 + right_idx
            if real_x1 - real_x0 < min_w:
                continue

            # 校验内部空心（绝不能是实心绿色卡片/照片）
            ix0, ix1 = real_x0 + 12, real_x1 - 12
            iy0, iy1 = y0 + 10, y1 - 10
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            inner_green = float(mask[iy0:iy1, ix0:ix1].mean())
            if inner_green > 0.12:
                continue

            score = float(left_strip + right_strip) * 100.0 - inner_green * 50.0 + (real_x1 - real_x0) * 0.01
            rect = (px0 + real_x0, 40 + y0, px0 + real_x1, 40 + y1)
            if best is None or score > best[0]:
                best = (score, rect)

    return best[1] if best is not None else None


def crop_moment_post(
    full: np.ndarray,
    comment_box: tuple[int, int, int, int],
    pane_x0: int,
    pane_x1: int,
    bg: np.ndarray,
    header_y: int = 80,
) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """从评论框正上方精准切出「仅这一条朋友圈动态」（含头像/昵称/正文/配图/点赞与已有评论）。"""
    H, W = full.shape[:2]
    cx0, cy0, cx1, _cy1 = comment_box
    px0 = max(0, int(pane_x0))
    px1 = min(W, int(pane_x1))

    # 水平范围：向左多延 92px 包住发布者头像，向右略留余量
    crop_x0 = max(px0 + 6, cx0 - 92)
    crop_x1 = min(px1 - 6, cx1 + 26)
    crop_y1 = max(header_y + 40, cy0 - 2)

    # 向上寻找上一条动态底部的横跨水平细分隔线（横跨范围包含头像左侧区域，区别于点赞/评论区内部短线）
    scan_x0 = max(px0 + 24, crop_x0)
    scan_x1 = min(px1 - 24, crop_x1)
    top_limit = max(header_y, crop_y1 - 660)
    crop_y0 = top_limit

    if crop_y1 - top_limit > 80 and scan_x1 - scan_x0 > 180:
        band = full[top_limit:crop_y1 - 55, scan_x0:scan_x1].astype(np.int16)
        row_std = band.std(axis=(1, 2))
        diff_bg = np.abs(band - bg.astype(np.int16)).mean(axis=(1, 2))
        # 横跨整条动态的 1~3px 细分隔线：色差温和（2.0~35）且整行高度一致（std < 6.0）
        div_rows = np.where((row_std < 6.0) & (diff_bg > 2.0) & (diff_bg < 36.0))[0]
        if len(div_rows) > 0:
            crop_y0 = top_limit + int(div_rows[-1]) + 2

    crop_y0 = max(header_y, min(crop_y0, crop_y1 - 40))
    crop = np.ascontiguousarray(full[crop_y0:crop_y1, crop_x0:crop_x1])
    return crop, (crop_x0, crop_y0, crop_x1, crop_y1)


def detect_reply_target(full: np.ndarray, comment_box: tuple[int, int, int, int], ocr_fn: Callable) -> str | None:
    """读取评论框左上角占位提示（如「回复 小明:」），判断是主评还是回复评论区某位好友。"""
    H, W = full.shape[:2]
    cx0, cy0, cx1, cy1 = comment_box
    x0 = max(0, cx0 + 3)
    y0 = max(0, cy0 + 3)
    x1 = min(W, cx0 + min(260, int((cx1 - cx0) * 0.72)))
    y1 = min(H, cy0 + min(42, max(24, int((cy1 - cy0) * 0.48))))
    if x1 <= x0 + 16 or y1 <= y0 + 12:
        return None
    try:
        res, _ = ocr_fn(np.ascontiguousarray(full[y0:y1, x0:x1]), use_cls=False)
    except Exception:
        return None
    for _box, text, _score in (res or []):
        s = str(text or "").strip()
        m = _REPLY_PREFIX_RE.match(s)
        if m:
            who = m.group(1).strip()
            if who and who not in ("评论", "发送"):
                return who
    return None


def extract_ocr_lines(post_crop: np.ndarray, ocr_fn: Callable) -> list[str]:
    """用离线 RapidOCR 读出该条动态里的可见文字（昵称、正文、时间戳、点赞与已有评论）。"""
    if post_crop is None or post_crop.size == 0:
        return []
    try:
        res, _ = ocr_fn(post_crop, use_cls=False)
    except Exception:
        return []
    items = []
    for box, text, _score in sorted(res or [], key=lambda r: (r[0][0][1], r[0][0][0])):
        s = str(text or "").strip()
        if s:
            items.append(s)
    return items[:60]


def post_fingerprint(post_crop: np.ndarray, reply_to: str | None = None) -> str:
    """计算单条动态的轻量感知哈希指纹（防静置或框内打字时重复触发 AI）。"""
    if post_crop is None or post_crop.size == 0:
        return f"empty:{reply_to or ''}"
    im = Image.fromarray(post_crop).convert("L").resize((16, 16), Image.Resampling.BILINEAR)
    arr = np.asarray(im, dtype=np.float32)
    bits = (arr >= float(arr.mean())).flatten()
    val = 0
    for b in bits:
        val = (val << 1) | int(b)
    return f"{val:064x}:{reply_to or ''}"


def encode_jpeg_bytes(post_crop: np.ndarray, max_side: int = 1024, quality: int = 82) -> bytes:
    """将动态裁剪画面在纯内存中缩放并编码为轻量 JPEG 字节（绝不写盘）。"""
    im = Image.fromarray(post_crop).convert("RGB")
    w, h = im.size
    longest = max(w, h)
    if longest > max_side:
        scale = max_side / float(longest)
        im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()
