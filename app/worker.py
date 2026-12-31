# -*- coding: utf-8 -*-
"""子进程：截图 → 定位消息区 → OCR 头部会话名和消息 → 按会话去重，全在这边跑。
一次 OCR 250~800ms，放父进程的 Qt 主线程界面就僵了。
只往队列里丢纯 tuple/str（底色 bg 是 numpy，留在这边不过队列）。帧全程内存，绝不落盘。"""
import ctypes
import time
import traceback

import numpy as np

from app import chatapps, desktop_chat, moments, settings
from app.capture import Capture, chat_area
from app.window_track import host_is_shown
from app.ocr import Reader, _engine as ocr_engine, read_title


def _err(q):
    """异常压成一行发给父进程，子进程的 stderr 一般没人看得见。"""
    q.put(("status", " ".join(traceback.format_exc().split())[-200:]))


def _packet(full, area, title, reader, lines):
    """调试视图的一帧：整帧缩到长边 ≤1100 再走队列（原帧 2560 宽裸传要 20MB），只在内存里传，不落盘。
    整数步长切片够用，不引新依赖；框和坐标照发原始值，画的那边按 scale 折算。"""
    k = max(1, -(-max(full.shape[:2]) // 1100))
    small = np.ascontiguousarray(full[::k, ::k])
    return {"w": small.shape[1], "h": small.shape[0], "rgb": small.tobytes(), "scale": k,
            "area": tuple(int(v) for v in area[:4]) if area else None,
            "pane_top": int(area[5]) if area else 0, "title": title,
            "boxes": reader.last_boxes if reader else [],
            "lines": [(w, n, t) for w, n, t, _ in lines],
            "ocr_ms": reader.last_ms if reader else 0, "ts": time.time()}


class _HostQueue:
    """每条事件都携带绑定序号，A → B → A 时也不会接收第一轮 A 的延迟消息。"""
    def __init__(self, output, generation):
        self.output = output
        self.generation = generation

    def put(self, message):
        self.output.put(("host", self.generation, message))


def follow_hosts(output, commands, enabled, debug_on, generation, verified):
    """一套常驻 OCR 和判重状态，各窗口轮流使用同一个采集进程。"""
    readers = {}
    while True:
        command = commands.get()
        if command is None:
            return
        number, hwnd, key, scope = command
        if generation.value != number or hwnd is None:
            continue
        events = _HostQueue(output, number)
        try:
            run(events, hwnd, enabled, debug_on, key, readers=readers, generation=generation,
                verified=verified, scope=scope)
        except Exception as exc:
            events.put(("dead", f"采集异常：{type(exc).__name__}"))
        finally:
            verified.value = 0


def run(q, hwnd, enabled, debug_on, app_key=None, *, readers=None, generation=None, verified=None, scope=None):
    """enabled 置位=采集，清掉=暂停。暂停时停掉 WGC 会话（Windows 那圈黄色采集边框也跟着没了），
    恢复时重开一个；readers 一直留着，去重状态不丢，恢复后不会把屏幕上的旧消息再报一遍。
    debug_on 置位才往队列里送整帧（一帧 2~3MB），关着一点额外活都不干。"""
    ctypes.windll.user32.SetProcessDPIAware()
    app = chatapps.get(app_key)
    cap = None
    readers = {} if readers is None else readers
    desktop = app.key in chatapps.DESKTOP_CHATS
    aliases = {}
    title, head = "", None  # 当前会话名 / 上一帧的头部像素
    last_area = None  # 上次发给父进程的 4 元组，变了才再发一次
    last_host_theme = None  # 上次根据聊天窗底色亮度算出的主题（"light" | "dark"）
    warned = False  # 消息区识别失败是否已经报过，拖窗口时别每帧刷一条
    # 微信 4.x 内嵌朋友圈识别状态（全程纯内存，零落盘）
    in_moments = False
    last_nav_crop = None
    last_moment_sig = ""
    last_moment_reply = None
    last_moment_box = None
    while True:
        if generation is not None and generation.value != q.generation:
            if cap is not None:
                cap.stop()
            return
        if not enabled.is_set():
            if verified is not None:
                verified.value = 0
            if cap is not None:
                cap.stop()
                cap = None
                q.put(("paused",))
            enabled.wait(0.15)
            continue
        if not host_is_shown(hwnd):
            if verified is not None:
                verified.value = 0
            # 丢弃最小化前尚未处理的帧，保留每个会话的去重状态和用户的采集开关。
            if cap is not None:
                cap.stop()
                cap = None
            if not ctypes.windll.user32.IsWindow(hwnd):
                q.put(("dead", "聊天窗口已关闭"))
                return
            time.sleep(0.15)
            continue
        if cap is None:
            try:
                cap = Capture(hwnd, app_key=app.key, verified=verified) if desktop else Capture(hwnd)
            except Exception as e:
                q.put(("dead", "无法开始采集：" + (" ".join(str(e).split())[:120] or type(e).__name__)))
                return
            q.put(("resumed",))
        if not cap.alive():
            break
        try:
            full = cap.settled()
            if full is not None:
                reader, lines = None, []  # 调试视图要用，消息区没认出来时就是空的
                area = desktop_chat.locate(full, app.key) if desktop else chat_area(full)
                if area is None:
                    if desktop:
                        cap.area = None
                        last_area = None
                        if verified is not None:
                            verified.value = 0
                        if not warned:
                            q.put(("area", None))
                    if title:
                        title, head = "", None
                        q.put(("chat", title))
                    if not warned:
                        q.put(("status", "请打开可识别的普通聊天页面" if desktop else "消息区认不出来（窗口太小？）"))
                        warned = True
                else:
                    warned = False
                    cap.area = area  # 采集线程拿它做 diff
                    x0, y0, x1, y1, bg, y_pane = area
                    luma = 0.299 * float(bg[0]) + 0.587 * float(bg[1]) + 0.114 * float(bg[2])
                    host_theme = "dark" if luma < 128.0 else "light"
                    if host_theme != last_host_theme:
                        last_host_theme = host_theme
                        q.put(("host_theme", host_theme))
                    rect = (x0, y0, x1, y1)
                    if rect != last_area:
                        q.put(("area", rect))
                        last_area = rect

                    # 微信 4.x 内嵌朋友圈模式检测：仅当左侧顶部绿条像素变化时才跑极小区域 OCR
                    if app.key == "wechat":
                        nav_rect = moments.find_moments_nav_bar(full)
                        if nav_rect is None:
                            if in_moments:
                                in_moments = False
                                last_nav_crop = None
                                head = None
                                if last_moment_sig:
                                    last_moment_sig = ""
                                    last_moment_reply = None
                                    last_moment_box = None
                                    q.put(("moment_close",))
                        else:
                            nx0, ny0, nx1, ny1 = nav_rect
                            nav_crop = np.ascontiguousarray(full[ny0:ny1, nx0:nx1])
                            if last_nav_crop is None or nav_crop.shape != last_nav_crop.shape or not np.array_equal(nav_crop, last_nav_crop):
                                last_nav_crop = nav_crop
                                was_moments = in_moments
                                in_moments = moments.is_moments_nav_crop(nav_crop, ocr_engine(app))
                                if was_moments and not in_moments:
                                    head = None
                                    if last_moment_sig:
                                        last_moment_sig = ""
                                        last_moment_reply = None
                                        last_moment_box = None
                                        q.put(("moment_close",))

                    if in_moments:
                        if title != settings.MOMENTS_TITLE:
                            title = settings.MOMENTS_TITLE
                            head = None
                            q.put(("chat", title))
                        cbox = moments.find_comment_box(full, x0, x1)
                        if cbox is not None:
                            post_crop, _ = moments.crop_moment_post(
                                full, cbox, x0, x1, bg, header_y=max(60, min(y0, 120))
                            )
                            img_sig = moments.post_fingerprint(post_crop)
                            need_trigger = img_sig != last_moment_sig
                            reply_to = last_moment_reply
                            if need_trigger:
                                reply_to = moments.detect_reply_target(full, cbox, ocr_engine(app))
                            else:
                                # 同一动态下仅当用户改点回复评论区另一位好友（出现新的非空「回复 XXX:」）才重算
                                probe_reply = moments.detect_reply_target(full, cbox, ocr_engine(app))
                                if probe_reply and probe_reply != last_moment_reply:
                                    reply_to = probe_reply
                                    need_trigger = True
                            if need_trigger:
                                last_moment_sig = img_sig
                                last_moment_reply = reply_to
                                last_moment_box = cbox
                                ocr_lines = moments.extract_ocr_lines(post_crop, ocr_engine(app))
                                jpeg_bytes = moments.encode_jpeg_bytes(post_crop)
                                post_key = f"{img_sig}:{reply_to or ''}"
                                q.put(("moment_open", post_key, cbox, reply_to, ocr_lines, jpeg_bytes, rect))
                            elif cbox != last_moment_box:
                                last_moment_box = cbox
                                q.put(("moment_box", cbox))
                        else:
                            if last_moment_sig:
                                last_moment_sig = ""
                                last_moment_reply = None
                                last_moment_box = None
                                q.put(("moment_close",))
                    else:
                        # 更正时标题像素不变，沿用已读消息，避免把整屏旧消息再同步一遍。
                        current_aliases = settings.chat_aliases()
                        if current_aliases != aliases:
                            aliases = current_aliases
                            for old, new in aliases.items():
                                previous = readers.pop(old, None)
                                if previous is not None:
                                    if new in readers:
                                        combined = readers[new].timeline.entries + previous.timeline.entries
                                        previous.timeline.entries = combined[-Reader.SEEN_LIMIT:]
                                    readers[new] = previous
                            corrected = settings.resolve_title(title, aliases)
                            if corrected != title:
                                title = corrected
                                q.put(("chat", title))
                        crop = full[y_pane:y0, x0:x1]  # 头部：会话名在这里
                        if head is None or not np.array_equal(crop, head):  # 名字没动就别白跑一次 OCR
                            # 标题必须精确匹配。识别失败时清空旧会话，下一帧重试。
                            try:
                                raw = read_title(crop, app)
                                name = settings.conversation_name(chatapps.scoped_title(scope or app.key, raw))
                            except Exception:
                                _err(q)
                                name = ""
                            head = crop.copy() if name else None
                            if name != title:
                                title = name
                                q.put(("chat", title))
                        if title:
                            if title not in readers:
                                readers[title] = Reader(app)
                            reader = readers[title]
                            if desktop:
                                scale = (y0-1)/(65 if app.key == "qq" else 95)
                                lines = reader.read(full[y0:y1, x0:x1], bg, scale=scale)
                                if verified is not None:
                                    ticket = cap.verify_editor(full, area)
                                    if not ticket:
                                        continue
                                    q.put(("editor", title, ticket, full.shape[:2]))
                            else:
                                lines = reader.read(full[y0:y1, x0:x1], bg)
                            if generation is not None and generation.value != q.generation:
                                continue
                            new = reader.new_lines(lines)
                            if reader.last_batch:
                                q.put(("lines", title, new, rect, (cap.frame_started, time.perf_counter()),
                                       reader.last_batch))
                if debug_on.is_set():
                    q.put(("debug", _packet(full, area, title, reader, lines)))
        except Exception:
            _err(q)  # 一帧出错不退出
            time.sleep(0.05)
        else:
            cap.wait_for_settle()
    q.put(("dead", "采集停了（聊天窗口关了？）"))
    try:
        cap.wait()  # 采集线程若是报错死的，这里把错抛出来
    except Exception:
        _err(q)
